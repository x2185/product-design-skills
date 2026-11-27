"""Prepare a KeyShot job and a comparison board from a confirmed project profile."""

import argparse
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4


SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
HEX = re.compile(r"#[0-9a-fA-F]{6}\Z")
OPTIONS = ("width", "height", "samples", "transparent", "cpu_threads")


def read_json(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object in " + str(path))
    return value


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def confirmed_file(root, record, label):
    path = (root / record["path"]).resolve()
    if not path.is_file():
        raise ValueError(f"Missing {label}: {path}")
    actual = file_hash(path)
    if actual != record.get("sha256", "").lower():
        raise ValueError(f"{label} differs from the confirmed project profile: {path}")
    return {"path": str(path), "sha256": actual}


def same_settings(previous_report, previous_job, job):
    if (previous_report.get("status") != "complete"
            or not previous_report.get("render_signature")
            or previous_report.get("source_scene_sha256") != job["scene_sha256"]
            or previous_report.get("input_assets", []) != job["assets"]):
        return False
    defaults = {"transparent": False}
    return all(previous_job.get(key, defaults.get(key)) == job.get(key, defaults.get(key)) for key in OPTIONS)


def resources_current(entries):
    return all(Path(entry["path"]).is_file() and file_hash(Path(entry["path"])) == entry["sha256"]
               for entry in entries)


def original_images(profile_dir, profile, job):
    if not profile.get("original_report"):
        return {}, "no_confirmed_original_report"
    report_path = (profile_dir / profile["original_report"]).resolve()
    try:
        checked = read_json(report_path)
        earlier_job = read_json(report_path.with_name("job.json"))
        if not same_settings(checked, earlier_job, job):
            return {}, "original_render_settings_differ"
        if not resources_current(checked.get("external_files", [])):
            return {}, "original_render_resources_differ"
        earlier_views = {view["slug"]: view for view in earlier_job["views"]}
        entries = {entry["view"]: entry for entry in checked["renders"]
                   if entry["variant"] == "original" and "target_assignments" in entry
                   and all(part["mode"] == "original" for part in entry["target_assignments"])}
        result = {}
        for view in job["views"]:
            slug = view["slug"]
            entry = entries.get(slug)
            name = "original--" + slug + ".png"
            if not entry or entry["file"] != name or earlier_views.get(slug) != view:
                continue
            image = report_path.with_name(name)
            if (image.is_file() and file_hash(image) == entry.get("sha256")
                    and resources_current(entry.get("external_files", []))):
                result[slug] = {"source": "existing-render", "report": str(report_path), "file": name}
        return result, "checked_original_report"
    except (OSError, ValueError, KeyError, TypeError):
        return {}, "original_report_or_images_unavailable"


def digital_hex(selection):
    if not isinstance(selection, dict) or set(selection) not in ({"hex"}, {"rgb"}):
        raise ValueError("Use one approved HEX or RGB value.")
    if "rgb" in selection:
        channels = selection["rgb"]
        if (not isinstance(channels, list) or len(channels) != 3
                or not all(type(channel) is int and 0 <= channel <= 255 for channel in channels)):
            raise ValueError("RGB channels must be three integers from 0 to 255.")
        return "#{:02X}{:02X}{:02X}".format(*channels)
    shade = selection["hex"]
    if not isinstance(shade, str) or not HEX.fullmatch(shade):
        raise ValueError("Use exactly #RRGGBB for an explicit HEX color.")
    return shade.upper()


def color_assignment(part, selection, color_codes=None):
    palette = part.get("palette", {})
    codes = {}
    if isinstance(color_codes, dict):
        for identifier, value in color_codes.items():
            codes.setdefault(identifier.strip(), []).append(value)
    if isinstance(selection, str):
        if selection.startswith("#"):
            selection = {"hex": selection}
        elif selection.strip() in codes:
            if selection in palette:
                raise ValueError(f"{selection!r} is both a palette name and a color code. Specify the source explicitly.")
            selection = {"code": selection}
        elif selection in palette:
            selection = palette[selection]
        else:
            raise ValueError(f"Unknown color '{selection}' in the part palette.")
    code = None
    source = None
    if isinstance(selection, dict) and "code" in selection:
        code = selection["code"]
        if not isinstance(code, str) or not code.strip():
            raise ValueError("Provide the full color code as text.")
        supplied = {key: value for key, value in selection.items() if key != "code"}
        if supplied:
            selection, source = supplied, "request"
        else:
            entries = codes.get(code.strip())
            if not entries:
                raise ValueError(f"No approved RGB or HEX mapping for color code {code!r}.")
            shades = {digital_hex(entry) for entry in entries}
            if len(shades) != 1:
                raise ValueError(f"Conflicting project RGB or HEX mappings for color code {code!r}.")
            selection, source = {"hex": shades.pop()}, "project"
    if isinstance(selection, dict) and set(selection) == {"material"}:
        if code is not None:
            raise ValueError(f"Color code {code!r} needs an approved digital value.")
        material = selection["material"]
        if not isinstance(material, str) or not material.strip():
            raise ValueError("Provide a valid scene material name.")
        return {"target_id": part["id"], "material": material}
    result = {"target_id": part["id"], "hex": digital_hex(selection)}
    if code is not None:
        result["color_code"] = code
        result["color_source"] = source
    return result


def prepare(profile_path, request):
    profile = read_json(profile_path)
    root = profile_path.parent
    scene = confirmed_file(root, profile["scene"], "KeyShot scene")
    if Path(scene["path"]).suffix.lower() != ".bip":
        raise ValueError("Use a confirmed BIP. Open and save a KSP copy in KeyShot first.")
    assets = [confirmed_file(root, entry, "render asset") for entry in profile["scene"].get("assets", [])]

    view_labels = request.get("views", profile.get("default_views"))
    if (not isinstance(view_labels, list) or not view_labels or not all(
            isinstance(label, str) and label in profile["views"] for label in view_labels)):
        raise ValueError("Select one or more named views from the project profile.")
    views = [profile["views"][label] for label in view_labels]
    if (any(not isinstance(view.get("slug"), str) or not SLUG.fullmatch(view["slug"]) for view in views)
            or len({view["slug"] for view in views}) != len(views)):
        raise ValueError("The selected views need distinct, valid slugs.")
    board_profile = profile.get("board", {})
    detail = None
    if request.get("detail"):
        detail = board_profile.get("details", {}).get(request["detail"])
        if detail is None or detail["view"] not in view_labels:
            raise ValueError(f"Choose a detail preset with its matching view: {request['detail']}")
    baseline = request.get("baseline", "none")
    if baseline not in ("none", "auto", "render"):
        raise ValueError("Baseline must be none, auto, or render.")
    overrides = request.get("render_options", {})
    if set(overrides) - set(OPTIONS):
        raise ValueError("Unknown render option.")
    settings = {key: profile["defaults"][key] for key in OPTIONS if key in profile["defaults"]}
    settings.update(overrides)
    if not all(key in settings for key in ("width", "height", "samples")):
        raise ValueError("Confirm width, height, and samples in the profile.")

    parts = profile["parts"]
    used_parts = {}
    variants = []
    labels = {}
    notes = {}
    exact_colors = {}
    color_values = {}
    for choice in request.get("variants", []):
        slug = choice["slug"]
        colors = choice["colors"]
        label = choice["label"]
        if (not isinstance(slug, str) or not SLUG.fullmatch(slug) or slug in labels or slug == "original"
                or not isinstance(colors, dict) or not colors or not isinstance(label, str) or not label.strip()):
            raise ValueError("Each variant needs its own slug, label, and one or more part colors.")
        assignments = []
        swatches = []
        exact_colors[slug] = []
        for part_name, selection in colors.items():
            part = parts.get(part_name)
            if not part:
                raise ValueError(f"Unknown part '{part_name}'. Choose from {', '.join(parts)}.")
            target = {key: part[key] for key in ("id", "expected_material", "expected_name") if key in part}
            if target["id"] in used_parts and used_parts[target["id"]] != target:
                raise ValueError(f"Conflicting profiles for part {part_name}.")
            used_parts[target["id"]] = target
            assignment = color_assignment(part, selection, profile.get("color_codes"))
            if "color_code" in assignment:
                code, shade = assignment["color_code"], assignment["hex"]
                previous = color_values.setdefault(code.strip(), shade)
                if previous != shade:
                    raise ValueError(f"Color code {code!r} has two values in this review: {previous} and {shade}.")
            assignments.append(assignment)
            if "hex" in assignment:
                exact_colors[slug].append({**assignment, "part": part_name})
                suffix = assignment["hex"]
            else:
                suffix = str(selection) if isinstance(selection, str) else assignment["material"]
            swatches.append(f"{part_name} {suffix}")
        if len({assignment["target_id"] for assignment in assignments}) != len(assignments):
            raise ValueError(f"Two names refer to the same part in variant {slug}.")
        variants.append({"slug": slug, "assignments": assignments})
        labels[slug] = label
        notes[slug] = " · ".join(swatches)

    job = {**settings, "scene_sha256": scene["sha256"], "assets": assets,
           "targets": list(used_parts.values()), "variants": variants, "views": views}
    originals, reuse_status = original_images(root, profile, job) if baseline == "auto" else ({}, baseline)
    original_candidates = []
    if baseline != "none":
        if variants or len(originals) != len(views):
            variants.insert(0, {"slug": "original", "assignments": []})
            if originals:
                original_candidates = list(originals)
                job["original_report"] = {"path": next(iter(originals.values()))["report"],
                                          "views": original_candidates}
                originals = {}
        labels = {"original": "原版", **labels}
    if not labels:
        raise ValueError("Request an original render or provide at least one variant.")

    items = []
    output_files = set()
    for view_label, view in zip(view_labels, views):
        for slug, label in labels.items():
            existing = originals.get(view["slug"]) if slug == "original" else None
            if slug == "original":
                label = "原材质（复用）" if existing else "原材质"
            item = {"label": label, "view": view_label, "view_slug": view["slug"], **(existing or {
                "source": "render", "report": "renders/report.json", "file": f"{slug}--{view['slug']}.png"
            })}
            if slug in notes:
                item["note"] = notes[slug]
            if exact_colors.get(slug):
                item["expected_colors"] = exact_colors[slug]
            if detail and detail["view"] == view_label:
                item["detail"] = {"label": request["detail"], "rect": detail["rect"]}
            if item["file"] in output_files:
                raise ValueError(f"Two variant and view pairs would write {item['file']}. Change one of their slugs.")
            output_files.add(item["file"])
            items.append(item)

    board = {"title": f"{profile['project']}｜效果对照",
             "subtitle": board_profile.get("subtitle", "按机位查看原款、方案与局部细节"),
             "columns": board_profile.get("columns", min(4, len(labels))),
             "compare_render_conditions": True, "group_by_view": True, "items": items}
    plan = {"scene": scene["path"], "render_needed": bool(variants),
            "original_views_reused": list(originals), "original_views_to_verify": original_candidates,
            "original_lookup": reuse_status}
    return plan, job, board


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    destination = args.output.resolve()
    try:
        if destination.exists():
            raise ValueError("Choose a new output directory.")
        plan, job, board = prepare(args.profile.resolve(), read_json(args.request))
        destination.parent.mkdir(parents=True, exist_ok=True)
        outputs = {"plan.json": plan, "board-job.json": board}
        if plan["render_needed"]:
            outputs["render-job.json"] = job
        pending = destination.parent / (".review-plan-" + uuid4().hex)
        pending.mkdir()
        try:
            for name, value in outputs.items():
                (pending / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            pending.rename(destination)
        finally:
            if pending.exists():
                for name in outputs:
                    path = pending / name
                    if path.exists():
                        path.unlink()
                pending.rmdir()
        print(destination)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
