"""Publish a Chinese, self-contained local report from a Rhino review JSON."""

import argparse
from collections import Counter
from html import escape
import json
from pathlib import Path


STATUS = {
    "measured": "已实测",
    "within_tolerance": "在允许偏差内",
    "outside_tolerance": "超出允许偏差",
    "within_limits": "满足所填限值",
    "outside_limits": "超出所填限值",
    "partial": "部分测得",
    "not_measured": "待补信息或复核",
    "obstruction_found": "发现遮挡点",
    "clear_at_samples": "采样未见目标遮挡",
}
REASONS = {
    "pull_direction_required": "缺少开模方向",
    "invalid_check_parameters": "检查参数有误",
    "multiple_features_near_pick": "定位附近有多个候选部位",
    "no_matching_feature_near_pick": "定位点附近未找到对应部位",
    "target_index_does_not_match_confirmed_pick": "编号与确认的定位点不一致",
    "part_name_does_not_match_confirmed_target": "对象名称与确认记录不一致",
    "closed_oriented_brep_required_for_obstruction": "遮挡检查需要闭合且朝向明确的实体",
    "units_not_comparable": "改前改后单位无法比较",
    "part_missing": "工程中未找到对应零件",
    "bounds_unavailable": "零件的包围盒不可用",
    "section_does_not_cross_part": "截面未穿过该零件",
    "probe_requires_one_intersection_per_part": "探针需要与每个零件有唯一的截面交点",
    "picks_outside_section_plane": "选点或探针端点偏离指定截面",
    "probe_overlaps_section": "探针与截面边界重合",
    "picked_same_hole_twice": "两个定位点落在同一个孔上",
}
KIND = {"seam": "接缝", "draft": "拔模角", "undercut": "开模遮挡"}
METRICS = {"gap": "最大间距", "tangent_degrees": "最大法线夹角", "curvature_delta": "最大法曲率差"}
UNIT = {"Millimeters": "mm", "Centimeters": "cm", "Meters": "m", "Inches": "in", "Feet": "ft"}
EXTENTS = {"span": "跨度", "min": "下端", "max": "上端", "center": "中心"}


def text(value):
    return escape(str(value))


def numeric(value):
    return f"{value:.6g}"


def report_reason(row):
    reason = row.get("reason", "")
    details = [REASONS.get(reason, reason)]
    if row.get("at") in ("before", "after"):
        details.insert(0, {"before": "原工程", "after": "改型"}[row["at"]])
    if row.get("detail"):
        details.append(row["detail"])
    return " · ".join(filter(None, details))


def dimension_table(title, rows, parts, model_unit):
    if not rows:
        return ""
    headings = ("部位或量测项", "改前", "改后", "实测变化", "目标与公差", "结果")
    header = "".join(f'<th scope="col">{label}</th>' for label in headings)
    table = [f'<section><h2>{title}</h2><div class="table-wrap"><table><thead><tr>{header}</tr></thead><tbody>']
    for number, row in enumerate(rows, 1):
        if row.get("name"):
            name = row["name"]
        else:
            part = parts.get(row.get("id"), {})
            label = part.get("name") or row.get("id") or f"第 {number} 项"
            metric = row.get("metric", "span")
            name = f'{label} · {row["axis"]} 向{EXTENTS.get(metric, metric)}' if row.get("axis") else label
        unit_name = row.get("unit", model_unit)
        unit = UNIT.get(unit_name, unit_name or "模型单位")
        values = []
        for key in ("before", "after", "delta"):
            value = f'{numeric(row[key])} {unit}' if key in row else "—"
            values.append(f'<td class="value">{text(value)}</td>')
        criteria = []
        for key, label in (("expected_delta", "目标变化"), ("expected_after", "目标值"),
                           ("deviation", "偏差"), ("tolerance", "允许偏差 ±")):
            if key in row:
                criteria.append(text(f"{label} {numeric(row[key])} {unit}"))
        status = row["status"]
        status_label = "未测" if status == "not_measured" else STATUS.get(status, status)
        detail = report_reason(row)
        reason = f'<small>{text(detail)}</small>' if detail else ""
        status_class = ' class="state"' if status in ("outside_tolerance", "not_measured") else ""
        table.append(f'<tr><th scope="row">{text(name)}</th>{"".join(values)}'
                     f'<td>{"<br>".join(criteria) or "—"}</td><td{status_class}>{text(status_label)}{reason}</td></tr>')
    table.append('</tbody></table></div></section>')
    return "\n".join(table)


def evidence(row):
    if row.get("kind") == "seam":
        model_unit = UNIT.get(row.get("unit"), "模型单位")
        units = {"gap": model_unit, "tangent_degrees": "°", "curvature_delta": "1/" + model_unit}
        measured = []
        for key, metric in row.get("metrics", {}).items():
            if metric.get("maximum") is not None:
                value = numeric(metric["maximum"]) + " " + units[key]
                measured.append((METRICS[key], value, metric["locations"][0]))
        return measured
    if row.get("kind") == "draft" and "minimum_angle" in row:
        return [("最小拔模角", numeric(row["minimum_angle"]) + "°", row["minimum_location"])]
    witness = row.get("witness")
    if witness:
        values = [("被遮挡测点", str(row["blocked_samples"]) + " 个", witness["location"])]
        values.extend(("射线与实体相交位置", "", location) for location in witness["blockers"])
        return values
    return []


def draw_outline(outlines, marks):
    points = [point for line in outlines for point in line] + [point for _, _, point in marks]
    if len(points) < 2:
        return ""
    lo = [min(point[index] for point in points) for index in range(3)]
    hi = [max(point[index] for point in points) for index in range(3)]
    x, y = sorted(range(3), key=lambda index: hi[index] - lo[index], reverse=True)[:2]
    scale = min(356 / max(hi[x] - lo[x], 1e-9), 155 / max(hi[y] - lo[y], 1e-9))

    def project(point):
        return (26 + (point[x] - lo[x]) * scale, 170 - (point[y] - lo[y]) * scale)

    parts = ['<svg viewBox="0 0 410 197" role="img" aria-label="测点与选定边界投影">']
    for line in outlines:
        coords = " ".join(f"{px:.2f},{py:.2f}" for px, py in (project(point) for point in line))
        parts.append(f'<polyline points="{coords}" fill="none" stroke="#426472" stroke-width="1.4"/>')
    for i, (_, _, point) in enumerate(marks, 1):
        px, py = project(point)
        parts.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="4.5" fill="#b84d29"/>')
        parts.append(f'<text x="{px + 7:.2f}" y="{py - 6:.2f}">{i}</text>')
    parts.append(f'<text x="26" y="191">世界坐标 {"XYZ"[x]} / {"XYZ"[y]} 投影</text></svg>')
    return "".join(parts)


def render_html(data):
    comparison = data.get("comparison", {})
    dimensions = comparison.get("checks", [])
    sections = comparison.get("feature_checks", [])
    rows = data.get("surface_checks", [])
    counts = Counter(row["status"] for row in [*dimensions, *sections, *rows])
    model_unit = data.get("before", {}).get("units")
    parts = {**data.get("before", {}).get("parts", {}), **data.get("after", {}).get("parts", {})}
    document = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">',
        '<title>Rhino 工程核对</title><style>body{font:16px system-ui,"Microsoft YaHei UI",sans-serif;',
        'background:#edf1f2;color:#16313b;margin:0}main{max-width:1050px;margin:auto;padding:28px}',
        'h1{margin:0 0 12px}h2{font-size:19px}nav{display:flex;flex-wrap:wrap;gap:8px;margin:22px 0}',
        'nav span,section{background:white;padding:12px 16px;border-radius:7px}section{margin:13px 0}',
        '.state{color:#754221}svg{display:block;width:410px;max-width:100%;background:#f7f9fa}',
        'svg text{font-size:12px;fill:#294752}li{line-height:1.55}.small,small{color:#536774}',
        '.table-wrap{overflow-x:auto}table{width:100%;border-collapse:collapse}th,td{text-align:left;',
        'padding:9px;border-bottom:1px solid #e5ecef;vertical-align:top}thead{background:#f7f9fa}',
        'td.value{white-space:nowrap}th[scope=row]{font-weight:500;overflow-wrap:anywhere}small{display:block}</style><main>',
        '<h1>Rhino 工程核对</h1>',
    ]
    if data.get("rhino_version"):
        document.append(f'<p class="small">Rhino {text(data["rhino_version"])}</p>')
    document.append('<section><h2>工程单位与建模公差</h2><ul>')
    for key, label in (("before", "原工程"), ("after", "改型")):
        if key not in data:
            continue
        model = data[key]
        unit_name = model.get("units")
        unit = UNIT.get(unit_name, unit_name or "未记录")
        tolerance = model.get("model_absolute_tolerance")
        details = [f'{label} {Path(model["path"]).name}', f"单位 {unit}"]
        if tolerance is not None:
            details.append(f"建模公差 {numeric(tolerance)} {unit}")
        document.append(f'<li>{text(" · ".join(details))}</li>')
    document.append('</ul>')
    if comparison.get("units_match") is False:
        document.append('<p class="state">两份工程的单位不同。尺寸结果按各量测项的状态核对。</p>')
    if comparison.get("model_absolute_tolerance_match") is False:
        document.append('<p class="state">两份工程的建模公差不同。</p>')
    document.append('</section>')
    if counts:
        counts_html = "".join(f'<span>{text(STATUS.get(key, key))} <b>{count}</b></span>' for key, count in counts.items())
        document.append(f'<nav aria-label="检查结果统计">{counts_html}</nav>')
    document.append(dimension_table("外廓与位置量测", dimensions, parts, model_unit))
    document.append(dimension_table("截面量测", sections, parts, model_unit))
    outside = comparison.get("outside_target_ids_to_review") or []
    if outside:
        document.append(f'<section><h2>改动范围外待核对的对象 {len(outside)} 个</h2><ul>')
        for part_id in outside:
            name = parts.get(part_id, {}).get("name")
            document.append(f'<li>{text(name + " · " if name else "")}{text(part_id)}</li>')
        document.append('</ul></section>')
    for row in rows:
        title = row.get("name") or KIND.get(row.get("kind"), "检查项")
        tag = {"before": "原工程", "after": "改型"}.get(row.get("model"), "")
        status = STATUS.get(row["status"], row["status"])
        document.append(f'<section><h2>{text(title)}</h2><p class="state">{text(tag)} · {text(status)}</p>')
        detail = report_reason(row)
        if detail:
            document.append(f'<p>{text(detail)}</p>')
        if "pull_direction" in row:
            direction = ", ".join(numeric(value) for value in row["pull_direction"])
            side = {"one": " · 指定模侧", "both": " · 主轴两侧"}.get(row.get("sides"), "")
            document.append(f'<p class="small">开模方向 ({text(direction)}){side}</p>')
        marks = evidence(row)
        figure = draw_outline(row.get("outline", []), marks)
        document.append(figure)
        if marks:
            document.append('<ol>')
            for label, value, location in marks:
                where = ", ".join(numeric(coordinate) for coordinate in location)
                document.append(f'<li>{text(label)} {text(value)} <span class="small">({text(where)})</span></li>')
            document.append('</ol>')
        if "sample_count" in row:
            details = [f"{row['sample_count']} 个有效测点"]
            if "samples_below_minimum" in row:
                details.append(f"{row['samples_below_minimum']} 个低于 {numeric(row['minimum_degrees'])}°")
            if "blocked_samples" in row:
                details.append(f"{row['blocked_samples']} 个有遮挡")
            if row.get("unavailable_samples"):
                details.append(f"{row['unavailable_samples']} 个缺测")
            document.append(f'<p class="small">{text(" · ".join(details))}</p>')
        document.append('</section>')
    for candidate in comparison.get("face_changes", []):
        part = data.get("after", {}).get("parts", {}).get(candidate["id"], {})
        document.append(f'<section><h2>{text(part.get("name") or candidate["id"])} 的候选面</h2>')
        if "changed_face_indices" in candidate:
            changed = candidate["changed_face_indices"]
            adjacent = candidate["adjacent_face_indices"]
            for label, indices in (("几何有差异的候选面", changed), ("相邻面", adjacent),
                                   ("待核对的面", candidate.get("unverified_face_indices", []))):
                names = ", ".join(map(str, indices))
                document.append(f'<details><summary>{label} {len(indices)} 个</summary><p>{text(names)}</p></details>')
        else:
            state = {"face_mapping_needs_review": "拓扑有变化，核对待测面的位置", "part_added": "新增部件",
                     "part_removed": "移除部件", "part_missing": "未定位部件"}.get(candidate["status"], "待复核")
            detail = report_reason(candidate)
            document.append(f'<p>{text(" · ".join(filter(None, [state, detail])))}</p>')
        document.append('</section>')
    document.append('<p class="small">曲面数据来自有效采样点。模侧、分型以及开模放行按项目要求确认。</p></main></html>')
    return "\n".join(document)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = json.loads(args.report.read_text(encoding="utf-8-sig"))
    if data.get("status") != "complete":
        parser.error("Provide a completed Rhino review report.")
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(render_html(data))


if __name__ == "__main__":
    main()
