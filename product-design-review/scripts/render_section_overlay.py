"""Draw an SVG comparison from the two Rhino section profiles in a review report."""

import argparse
from html import escape
import json
from pathlib import Path


STYLES = {
    "before": ("#3775a3", ' stroke-dasharray="7 4"'),
    "after": ("#d4582b", ""),
}
UNITS = {"Millimeters": "mm", "Centimeters": "cm", "Meters": "m", "Inches": "in", "Feet": "ft"}


def text(x, y, value, size=16, color="#273d48"):
    return (f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" '
            f'font-family="Microsoft YaHei UI, Noto Sans CJK SC, sans-serif">{escape(value)}</text>')


def bounds(points):
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def evidence_points(row, tag):
    evidence = row["evidence"][tag]
    points = evidence.get("points", evidence.get("centers"))
    if points is None:
        points = [evidence[key] for key in ("start", "center", "end")]
    plane = row["plane"]
    result = []
    for point in points:
        delta = [value - origin for value, origin in zip(point, plane["origin"])]
        result.append(tuple(sum(a * b for a, b in zip(delta, plane[axis])) for axis in ("x_axis", "y_axis")))
    return result


def panel(row, key, label, x, box, anchors):
    left, bottom, right, top = box
    y, width, height = 166, 456, 345
    assert right > left or top > bottom
    scale = min((width - 44) / max(right - left, 1e-9), (height - 44) / max(top - bottom, 1e-9))
    cx = (left + right) / 2
    cy = (bottom + top) / 2

    def map_point(point):
        return (x + width / 2 + (point[0] - cx) * scale,
                y + height / 2 - (point[1] - cy) * scale)

    frame = f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="5" '
    markup = [text(x, y - 15, label, 19), frame + 'fill="#f5f8fa"/>',
              f'<clipPath id="{key}">' + frame + '/></clipPath>',
              f'<g clip-path="url(#{key})" fill="none" stroke-linecap="round" stroke-linejoin="round">']
    for tag in ("before", "after"):
        color, dash = STYLES[tag]
        for curve in row["section_profiles"][tag]:
            coords = " ".join(f"{u:.3f},{v:.3f}" for u, v in map(map_point, curve))
            markup.append(f'<polyline points="{coords}" stroke="{color}" stroke-width="2.3"{dash}/>')
        picks = [map_point(point) for point in anchors[tag]]
        points = " ".join(f"{u:.3f},{v:.3f}" for u, v in picks)
        markup.append(f'<polyline points="{points}" stroke="{color}" stroke-width="1.1" opacity="0.55"/>')
        markup.extend(f'<circle cx="{u:.3f}" cy="{v:.3f}" r="3" fill="{color}" stroke="white"/>'
                      for u, v in picks)
    markup.append("</g>")
    return markup


def make_svg(row):
    unit = UNITS.get(row["unit"], row["unit"])
    result = {"within_tolerance": "在允许偏差内", "outside_tolerance": "超出允许偏差",
              "measured": "已实测"}[row["status"]]
    criteria = (("expected_delta", "目标改动"), ("expected_after", "目标值"),
                ("deviation", "偏差"), ("tolerance", "允许偏差 ±"))
    notes = [f'{label} {row[key]:.4g} {unit}' for key, label in criteria if key in row]
    anchors = {tag: evidence_points(row, tag) for tag in STYLES}
    overall = bounds([point for profiles in row["section_profiles"].values() for curve in profiles for point in curve])
    local = bounds([point for group in anchors.values() for point in group])
    margin = max(local[2] - local[0], local[3] - local[1],
                 (overall[2] - overall[0] + overall[3] - overall[1]) * 0.15) * 0.45
    focus = (local[0] - margin, local[1] - margin, local[2] + margin, local[3] + margin)
    markup = ['<svg xmlns="http://www.w3.org/2000/svg" width="992" height="588" viewBox="0 0 992 588">',
              '<rect width="992" height="588" fill="#ffffff"/>', text(28, 46, row["name"], 27),
              text(28, 79, f'改前 {row["before"]:.4g} {unit}　改后 {row["after"]:.4g} {unit}'
                            f'　实测变化 {row["delta"]:+.4g} {unit}', 20),
              text(28, 108, "　".join([*notes, result]))]
    markup.extend(panel(row, "overall", "同一截面", 28, overall, anchors))
    markup.extend(panel(row, "focus", "量测位置放大", 508, focus, anchors))
    markup.extend([text(28, 550, "蓝色虚线为改前", color=STYLES["before"][0]),
                   text(192, 550, "橙色实线为改后", color=STYLES["after"][0]),
                   text(370, 550, "数值来自 Rhino 量测，截面线按模型坐标绘制。"), "</svg>"])
    return "\n".join(markup)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--check", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = json.loads(args.report.read_text(encoding="utf-8-sig"))
        rows = [row for row in report["comparison"]["feature_checks"]
                if row.get("name") == args.check and row["status"] != "not_measured"]
        if len(rows) != 1:
            raise ValueError("Select one completed feature check.")
        if set(rows[0].get("section_profiles", {})) != {"before", "after"}:
            raise ValueError("Run the feature check with section profiles enabled.")
        if args.output.suffix.lower() != ".svg":
            raise ValueError("Use a new SVG path.")
        content = make_svg(rows[0])
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(content)
        print(args.output)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
