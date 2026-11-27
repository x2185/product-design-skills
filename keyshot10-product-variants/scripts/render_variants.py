"""Run inside KeyShot 10 with the job and source scene in this directory."""

import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import time
import traceback

import lux


ROOT = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(ROOT, "report.json")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
HEX = re.compile(r"#[0-9a-fA-F]{6}\Z")
PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
report = {"status": "starting", "renders": []}


class MaterialRegistrationError(RuntimeError):
    pass


def save_report():
    temporary = REPORT + ".tmp"
    write_text(temporary, json.dumps(report, indent=2, ensure_ascii=False), "utf-8")
    os.replace(temporary, REPORT)


def write_text(path, value, encoding):
    with open(path, "w", encoding=encoding) as handle:
        handle.write(value)


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def settings_hash(settings):
    value = json.dumps(settings, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def external_files():
    paths = sorted({os.path.abspath(os.path.normpath(path)) for path in lux.getExternalFiles() if path},
                   key=os.path.normcase)
    return [{"path": path, "sha256": file_hash(path) if os.path.isfile(path) else None} for path in paths]


def remember_assets(entries, manifest):
    for asset in entries:
        path, digest = asset["path"], asset["sha256"]
        if not digest:
            raise RuntimeError("Missing KeyShot scene resource: " + path)
        if path in manifest and digest != manifest[path]:
            raise RuntimeError("KeyShot scene resource changed: " + path)
        manifest[path] = digest


def walk(node, visible=True, parents=()):
    visible = visible and not node.isHidden()
    children = [] if node.isObject() else node.getChildren()
    yield node, visible, parents, not children
    for child in children:
        yield from walk(child, visible, parents + (node.getID(),))


def scene():
    return {node.getID(): (node, shown, parents, leaf)
            for node, shown, parents, leaf in walk(lux.getSceneTree())}


def vector(value):
    if hasattr(value, "x"):
        value = (value.x, value.y, value.z)
    return [round(float(item), 5) for item in value]


def display_name(name):
    try:
        return name.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return name


def snapshot(nodes):
    parts = {}
    for key, (node, shown, parents, leaf) in nodes.items():
        if not shown or not leaf:
            continue
        bounds = node.getBoundingBox(world=True)
        if bounds is not None:
            parts[key] = {"name": display_name(node.getName()), "parent_ids": parents,
                          "material": node.getMaterial(),
                          "bounds": [vector(value) for value in bounds]}
    return parts


def hex_channels(shade):
    return [int(shade[start:start + 2], 16) for start in (1, 3, 5)]


def normalize_assignment_color(assignment):
    inputs = [key for key in ("material", "hex", "rgb") if key in assignment]
    if len(inputs) != 1:
        raise ValueError("Each assignment needs exactly one scene material, #RRGGBB or RGB triplet.")
    key = inputs[0]
    value = assignment[key]
    code = assignment.get("color_code")
    if "color_code" in assignment and (key == "material" or not isinstance(code, str) or not code.strip()):
        raise ValueError("A color code needs an approved digital HEX or RGB value.")
    if "color_source" in assignment and (not code or assignment["color_source"] not in ("request", "project")):
        raise ValueError("A color source must be request or project and belong to a color code.")
    if key == "material":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Provide a valid scene material name.")
    elif key == "hex":
        if not isinstance(value, str) or not HEX.fullmatch(value):
            raise ValueError("Use exactly #RRGGBB for an explicit HEX color.")
        assignment["hex"] = value.upper()
    else:
        if (not isinstance(value, list) or len(value) != 3
                or not all(type(channel) is int and 0 <= channel <= 255 for channel in value)):
            raise ValueError("RGB channels must be three integers from 0 to 255.")
        assignment["hex"] = "#{:02X}{:02X}{:02X}".format(*value)
        del assignment["rgb"]


def variant_files(variant, views):
    slug = variant["slug"]
    return [(view["slug"], slug + "--" + view["slug"] + ".png") for view in views
            if "views" not in variant or view["slug"] in variant["views"]]


def read_job():
    with open(os.path.join(ROOT, "job.json"), "r", encoding="utf-8-sig") as handle:
        job = json.load(handle)
    if job.get("mode", "render") == "inspect":
        return job
    if job.get("mode", "render") != "render":
        raise ValueError("mode must be inspect or render.")
    if type(job.get("transparent", False)) is not bool:
        raise ValueError("Set transparent to true or false.")
    if "cpu_threads" in job:
        threads = job["cpu_threads"]
        if type(threads) is not int or not 1 <= threads <= (os.cpu_count() or 1):
            raise ValueError("cpu_threads must be within the available logical CPU count.")
    if "targets" in job and ("target_id" in job or "expected_material" in job):
        raise ValueError("Use targets or the legacy single target, not both.")
    targets = job.get("targets", [{"id": job.get("target_id"),
                                   "expected_material": job.get("expected_material")}])
    if not isinstance(targets, list) or any(
            not isinstance(target, dict) or type(target.get("id")) is not int
            or not isinstance(target.get("expected_material"), str) or not target["expected_material"]
            or ("expected_name" in target and (not isinstance(target["expected_name"], str)
                                                or not target["expected_name"]))
            for target in targets):
        raise ValueError("Provide a part ID and original material for each target.")
    target_ids = {target["id"] for target in targets}
    if len(target_ids) != len(targets):
        raise ValueError("Duplicate target ID.")
    for key, minimum, maximum in (("width", 64, 8192), ("height", 64, 8192), ("samples", 1, 4096)):
        if type(job.get(key)) is not int or not minimum <= job[key] <= maximum:
            raise ValueError("Invalid value for " + key)
    for key in ("variants", "views"):
        items = job.get(key)
        if not isinstance(items, list) or not items:
            raise ValueError("Provide at least one " + key)
        slugs = [item.get("slug", "") if isinstance(item, dict) else None for item in items]
        if not all(isinstance(slug, str) and SLUG.fullmatch(slug) for slug in slugs):
            raise ValueError("Use lowercase ASCII slugs in " + key)
        if len(slugs) != len(set(slugs)):
            raise ValueError("Duplicate slugs in " + key)
    output_files = set()
    color_values = {}
    for variant in job["variants"]:
        if "views" in variant:
            views = variant["views"]
            if (not isinstance(views, list) or not views or any(not isinstance(view, str) for view in views)
                    or len(set(views)) != len(views) or not set(views).issubset(
                        {view["slug"] for view in job["views"]})):
                raise ValueError("Variant views must be unique slugs from the job.")
        for _, filename in variant_files(variant, job["views"]):
            if filename in output_files:
                raise ValueError("Two variant and view pairs would write {}. Change one of their slugs.".format(filename))
            output_files.add(filename)
        if "targets" in job:
            if any(key in variant for key in ("material", "hex", "rgb", "color_code", "color_source")):
                raise ValueError("Place material inputs in assignments when using targets.")
            assignments = variant.get("assignments")
        else:
            if "assignments" in variant:
                raise ValueError("Assignments require targets.")
            assignments = [dict(variant, target_id=targets[0]["id"])]
        if not isinstance(assignments, list):
            raise ValueError("Provide an assignments list for " + variant["slug"])
        seen = set()
        for assignment in assignments:
            if not isinstance(assignment, dict):
                raise ValueError("Material assignments must be objects.")
            part_id = assignment.get("target_id")
            if type(part_id) is not int or part_id not in target_ids or part_id in seen:
                raise ValueError("Use each declared target ID once per variant.")
            seen.add(part_id)
            normalize_assignment_color(assignment)
            if "color_code" in assignment:
                code, shade = assignment["color_code"], assignment["hex"]
                previous = color_values.setdefault(code.strip(), shade)
                if previous != shade:
                    raise ValueError("Color code {!r} has two values in this job: {} and {}.".format(code, previous, shade))
        variant["assignments"] = assignments
    for view in job["views"]:
        if "camera" in view:
            if not isinstance(view["camera"], str) or not view["camera"]:
                raise ValueError("Provide a saved camera name for " + view["slug"])
            continue
        for key in ("position", "target", "up"):
            coordinates = view.get(key, [])
            if (not isinstance(coordinates, list) or len(coordinates) != 3
                    or not all(type(value) in (int, float) and math.isfinite(value)
                               for value in coordinates)):
                raise ValueError("Provide three finite coordinates for " + view["slug"] + "." + key)
        if view["position"] == view["target"] or not any(view["up"]):
            raise ValueError("Invalid camera direction for " + view["slug"])
    job["targets"] = targets
    return job


def resolve_material(variant):
    if "material" in variant:
        return variant["material"], []

    shade = variant["hex"]
    color = " ".join("{:.9f}".format(channel / 255) for channel in hex_channels(shade))
    name = "KSReview_" + variant["slug"].replace("-", "_")
    if name in lux.getSceneMaterials():
        raise ValueError("Preview material name already exists: " + name)
    mtl_filename = name + ".mtl"
    obj_path = os.path.join(ROOT, name + ".obj")
    obj = ["mtllib " + mtl_filename, "o " + name, "v 0 0 0", "v 1 0 0", "v 0 1 0",
           "usemtl " + name, "f 1 2 3", ""]
    mtl = ["newmtl " + name, "Ka " + color, "Kd " + color,
           "Ks 0.07 0.07 0.07", "Ns 24", "d 1.0", "illum 2", ""]
    write_text(obj_path, "\n".join(obj), "ascii")
    write_text(os.path.join(ROOT, mtl_filename), "\n".join(mtl), "ascii")
    options = lux.getImportOptions(ext="obj", getDefaults=True)
    options.update(import_type=0, model_set_import_to=1, center_geometry=False,
                   snap_to_ground=False, adjust_camera_look_at=False, adjust_environment=False,
                   retain_materials=False)
    existing_nodes = scene()
    lux.importFile(obj_path, showOpts=False, dontAsk=True, opts=options)
    deadline = time.monotonic() + 10
    registered = False
    while time.monotonic() < deadline:
        lux.sync()
        registered = name in lux.getSceneMaterials()
        if registered:
            added = [node for key, (node, _, parents, _) in scene().items()
                     if key not in existing_nodes and parents and parents[-1] in existing_nodes]
            if added:
                return name, added
        time.sleep(0.1)
    detail = "its temporary object was not visible to scripting" if registered else "the material was not registered"
    raise MaterialRegistrationError("KeyShot could not prepare preview material {}: {}".format(name, detail))


def camera_state():
    return {"name": lux.getCamera(), "position": vector(lux.getCameraPosition()),
            "target": vector(lux.getCameraLookAt()), "direction": vector(lux.getCameraDirection()),
            "up": vector(lux.getCameraUp())}


def setup_cameras(views):
    states = {}
    for view in views:
        slug = view["slug"]
        if "camera" in view:
            if view["camera"] not in lux.getCameras():
                raise ValueError("Saved camera does not exist: " + view["camera"])
            name = view["camera"]
            lux.setCamera(name)
        else:
            name = "KSReview_" + slug
            if name in lux.getCameras() or not lux.newCamera(name):
                raise RuntimeError("Could not create camera " + name)
            lux.sync()
            lux.setCameraLookAt(pt=tuple(view["target"]))
            lux.sync()
            lux.setCameraPosition(tuple(view["position"]))
            lux.sync()
            # KeyShot 10 keeps the orbit pivot and lens direction independently.
            offset = [target - position for target, position in zip(view["target"], view["position"])]
            length = math.sqrt(sum(component * component for component in offset))
            direction = tuple(component / length for component in offset)
            lux.setCameraDirection(direction)
            lux.sync()
            lux.setCameraUp(tuple(view["up"]))
            lux.sync()
            lux.saveCamera()
        lux.sync()
        state = camera_state()
        if state["name"] != name:
            raise RuntimeError("KeyShot did not activate camera " + name)
        if "position" in view:
            for key in ("position", "target"):
                if math.dist(state[key], view[key]) > 0.05:
                    raise RuntimeError("KeyShot did not land at the requested {} {}: expected {}, got {}".format(
                        slug, key, view[key], state[key]))
            if math.dist(state["direction"], direction) > 0.0001:
                raise RuntimeError("The camera lens direction did not match the requested " + slug)
        if any((state["position"], state["direction"], state["up"]) ==
               (other["position"], other["direction"], other["up"]) for other in states.values()):
            raise ValueError("Two requested views resolve to the same camera pose.")
        states[slug] = state
    return states


def verify_png(path, width, height, transparent):
    with open(path, "rb") as handle:
        header = handle.read(33)
        if len(header) != 33 or header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR":
            raise RuntimeError("Invalid PNG header: " + os.path.basename(path))
        size = (int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big"))
        if size != (width, height):
            raise RuntimeError("PNG dimensions differ from the job: " + os.path.basename(path))
        if transparent and header[25] not in (4, 6):
            raise RuntimeError("Transparent PNG is missing its alpha channel: " + os.path.basename(path))
        handle.seek(-len(PNG_END), os.SEEK_END)
        if handle.tell() < len(header) or handle.read() != PNG_END:
            raise RuntimeError("Incomplete PNG output: " + os.path.basename(path))


def open_scene():
    if not lux.openFile(os.path.join(ROOT, "scene.bip"), dontAsk=True):
        raise RuntimeError("Could not open the staged KeyShot scene.")
    lux.sync()


def verify_material_colors(slug, assignments):
    requested = [row for row in assignments if row["hex"] is not None]
    if not requested:
        return
    # KeyShot 10 exposes material assignment in the scene tree. Its OBJ export
    # also exposes each material's actual diffuse color as an MTL Kd triplet.
    names = {row["active_material"] for row in requested}
    colors = {}
    active = None
    try:
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="color-check-" + slug + "-") as directory:
            lux.exportFile(path=os.path.join(directory, "materials.obj"), format=lux.EXPORT_OBJ)
            with open(os.path.join(directory, "materials.mtl"), "r", encoding="utf-8-sig", errors="replace") as stream:
                for line in stream:
                    fields = line.split(None, 1)
                    if len(fields) != 2:
                        continue
                    command, arguments = fields
                    if command == "newmtl":
                        active = arguments.strip()
                    elif command == "Kd" and active in names:
                        channels = [float(channel) for channel in arguments.split()]
                        if active in colors or len(channels) != 3 or not all(0 <= channel <= 1 for channel in channels):
                            raise ValueError("Invalid or duplicate KeyShot Kd for " + active)
                        colors[active] = [round(channel * 255) for channel in channels]
    except (OSError, ValueError) as error:
        raise RuntimeError("Cannot verify KeyShot diffuse colors: " + str(error))
    for row in requested:
        expected = hex_channels(row["hex"])
        observed = colors.get(row["active_material"])
        if observed != expected:
            raise RuntimeError("KeyShot color {} on part {} read back as {} instead of {}.".format(
                row["hex"], row["target_id"], observed, expected))
        row["rgb"] = expected
        row["color_verification"] = {"method": "keyshot_mtl_diffuse_rgb8", "readback_rgb": observed}


def apply_variant(variant, targets, before):
    planned = {assignment["target_id"]: assignment for assignment in variant["assignments"]}
    expected = dict(before)
    assignments = []
    for index, part_id in enumerate(targets):
        original = before[part_id]["material"]
        requested = planned.get(part_id, {"material": original})
        material_slug = variant["slug"] if len(targets) == 1 else variant["slug"] + "-" + str(index)
        material, helpers = resolve_material(dict(requested, slug=material_slug))
        target = scene()[part_id][0]
        if target.getMaterial() != material:
            target.setMaterial(mat=material)
        lux.sync()
        for helper in helpers:
            helper.hide()
        lux.sync()
        expected[part_id] = dict(before[part_id], material=material)
        assignments.append({"target_id": part_id, "active_material": material, "hex": requested.get("hex"),
                            "mode": ("original" if material == original
                                     else "preview_color" if "hex" in requested else "scene_material")})
        assignments[-1].update({key: requested[key] for key in ("color_code", "color_source") if key in requested})
    if snapshot(scene()) != expected:
        raise RuntimeError("Unexpected change in visible parts, bounds or materials for " + variant["slug"])
    verify_material_colors(variant["slug"], assignments)
    return assignments


def read_checkpoint(signature):
    directory = os.path.join(ROOT, "checkpoint")
    path = os.path.join(directory, "report.json")
    if not os.path.isfile(path):
        return {}
    with open(path, "r", encoding="utf-8-sig") as handle:
        checkpoint = json.load(handle)
    if checkpoint.get("render_signature") != signature:
        report["checkpoint_ignored"] = "render_settings_changed"
        return {}
    return {entry["file"]: entry for entry in checkpoint["renders"]}


def read_original_candidates(inputs):
    path = os.path.join(ROOT, "original-candidates", "report.json")
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            previous = json.load(handle)
        compared = ("keyshot_version", "render_engine", "lighting_preset", "model_sets", "resolution", "samples",
                    "transparent", "external_files", "unit", "visible_parts_checked", "cpu_render")
        if (previous["status"] == "complete"
                and previous.get("source_scene_sha256") == inputs["scene"]
                and previous.get("input_assets", []) == inputs["assets"]):
            differences = [key for key in compared if previous.get(key) != report.get(key)]
            if not differences:
                return previous
            report["original_reuse_differences"] = differences
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {}


def reuse_original_image(previous, view, filename, assets, destination):
    cameras = previous.get("cameras")
    if not isinstance(cameras, dict) or cameras.get(view) != report["cameras"][view]:
        return False
    matching = [image for image in previous.get("renders", []) if image.get("file") == filename
                and image.get("variant") == "original" and image.get("view") == view]
    if len(matching) != 1:
        return False
    image = matching[0]
    if (image.get("external_files") != assets or not isinstance(image.get("target_assignments"), list)
            or any(not isinstance(part, dict) or part.get("mode") != "original" for part in image["target_assignments"])):
        return False
    source = os.path.join(ROOT, "original-candidates", filename)
    pending = destination + ".copy"
    try:
        shutil.copyfile(source, pending)
        if file_hash(pending) != image.get("sha256"):
            return False
        os.replace(pending, destination)
        return True
    except OSError:
        return False
    finally:
        if os.path.isfile(pending):
            os.unlink(pending)


def run():
    started = time.monotonic()
    job = read_job()
    report["keyshot_version"] = list(lux.getKeyShotVersion())
    report["status"] = "opening-scene"
    save_report()
    open_scene()
    nodes = scene()
    before = snapshot(nodes)
    report["unit"] = lux.getSceneInfo()["unit"]
    report["external_files"] = external_files()
    if job.get("mode") == "inspect":
        report["visible_parts"] = before
        report["cameras"] = lux.getCameras()
        report["materials"] = sorted(lux.getSceneMaterials())
        return
    used_assets = {}
    remember_assets(report["external_files"], used_assets)
    targets = []
    for target in job["targets"]:
        part_id = target["id"]
        actual = before.get(part_id)
        if (actual is None or actual["material"] != target["expected_material"]
                or actual["name"] != target.get("expected_name", actual["name"])):
            raise ValueError("Target {} did not match the visible part, name or original material.".format(part_id))
        targets.append(part_id)
    scene_materials = set(lux.getSceneMaterials())
    requested_materials = {assignment["material"] for variant in job["variants"]
                           for assignment in variant["assignments"] if "material" in assignment}
    missing_materials = requested_materials - scene_materials
    if missing_materials:
        raise ValueError("Scene materials do not exist: " + ", ".join(sorted(missing_materials)))
    report["targets"] = [{"id": part_id, **before[part_id]} for part_id in targets]
    if len(targets) == 1:
        report["target"] = report["targets"][0]
    report["visible_parts_checked"] = len(before)
    report["resolution"] = [job["width"], job["height"]]
    report["samples"] = job["samples"]
    report["transparent"] = job.get("transparent", False)
    report["status"] = "preparing-variants"
    save_report()
    if os.path.isfile(os.path.join(ROOT, "initialize-renderer")):
        _, markers = resolve_material({"slug": "temporary-renderer-swatch", "hex": "#808080"})
        for marker in markers:
            marker.hide()
        lux.sync()
        if snapshot(scene()) != before:
            raise RuntimeError("Renderer initialization changed visible object names, materials or bounds.")
        report["renderer_initialization"] = {"visible_parts_verified": len(before)}
    cameras = setup_cameras(job["views"])
    report["cameras"] = cameras
    if "cpu_threads" in job:
        interior_engines = (lux.RENDER_ENGINE_INTERIOR, lux.RENDER_ENGINE_INTERIOR_GPU)
        engine = (lux.RENDER_ENGINE_INTERIOR if lux.getRenderEngine() in interior_engines
                  else lux.RENDER_ENGINE_PRODUCT)
        lux.setRenderEngine(engine)
        if lux.isPaused():
            lux.unpause()
        lux.sync()
        if lux.getRenderEngine() != engine:
            raise RuntimeError("Could not confirm the CPU render engine.")
    options = lux.getRenderOptions(defaults=True)
    if "cpu_threads" in job:
        options.setThreads(job["cpu_threads"])
        options.setBackgroundRendering(False)
        report["cpu_render"] = {"engine": engine, "threads": job["cpu_threads"]}
    options.setMaxSamplesRendering(job["samples"])
    options.setOutputAlphaChannel(job.get("transparent", False))
    options.setAddToQueue(False)
    options.setOutputIndirectLightingPass(False)
    width, height = job["width"], job["height"]
    report["render_engine"] = lux.getRenderEngine()
    report["lighting_preset"] = lux.getLightingPreset()
    report["model_sets"] = list(lux.getModelSets())
    with open(os.path.join(ROOT, "inputs.json"), "r", encoding="utf-8-sig") as handle:
        inputs = json.load(handle)
    report["render_signature"] = settings_hash({
        "inputs": inputs, "job": job, "keyshot_version": report["keyshot_version"],
        "unit": report["unit"], "cameras": cameras, "parts": before,
        "engine": report["render_engine"], "lighting": report["lighting_preset"],
        "model_sets": report["model_sets"], "external_files": report["external_files"],
    })
    cached = read_checkpoint(report["render_signature"])
    original_candidates = read_original_candidates(inputs)
    report["status"] = "rendering"
    save_report()
    for variant in job["variants"]:
        slug = variant["slug"]
        files = variant_files(variant, job["views"])
        reusable = {}
        for _, filename in files:
            previous = cached.get(filename)
            if previous:
                path = os.path.join(ROOT, "checkpoint", filename)
                assets = previous.get("external_files")
                if (assets is not None and os.path.isfile(path) and file_hash(path) == previous["sha256"]
                        and all(os.path.isfile(asset["path"]) and file_hash(asset["path"]) == asset["sha256"]
                                for asset in assets)):
                    reusable[filename] = previous
        if len(reusable) < len(files):
            report["active_step"] = {"action": "prepare_material", "variant": slug}
            save_report()
            assignments = apply_variant(variant, targets, before)
            variant_assets = external_files()
            remember_assets(variant_assets, used_assets)
        for view_slug, filename in files:
            path = os.path.join(ROOT, filename)
            if filename in reusable:
                shutil.copyfile(os.path.join(ROOT, "checkpoint", filename), path)
                remember_assets(reusable[filename]["external_files"], used_assets)
                report["renders"].append(dict(reusable[filename], reused=True))
                save_report()
                continue
            camera = cameras[view_slug]
            lux.setCamera(camera["name"])
            lux.sync()
            if camera_state() != camera:
                raise RuntimeError("Saved camera pose changed: " + view_slug)
            tick = time.monotonic()
            reused_original = (slug == "original" and not variant["assignments"]
                               and reuse_original_image(original_candidates, view_slug, filename, variant_assets, path))
            if not reused_original:
                report["active_step"] = {"action": "render_png", "file": filename}
                save_report()
                rendered = lux.renderImage(path=path, width=width, height=height, opts=options,
                                           format=lux.RENDER_OUTPUT_PNG)
                if not rendered:
                    report["image_failed"] = filename
                    raise RuntimeError("Image render failed: " + filename)
                try:
                    verify_png(path, width, height, job.get("transparent", False))
                except (OSError, RuntimeError):
                    report["image_failed"] = filename
                    raise
            entry = {"file": filename, "variant": slug, "target_assignments": assignments,
                     "view": view_slug, "camera": camera["name"], "sha256": file_hash(path),
                     "external_files": variant_assets,
                     "seconds": round(time.monotonic() - tick, 2), "reused": False,
                     "reused_original": reused_original}
            if len(assignments) == 1:
                entry.update({field: assignments[0][field] for field in ("hex", "active_material")})
            report["renders"].append(entry)
            save_report()
    for path, digest in used_assets.items():
        if not os.path.isfile(path) or file_hash(path) != digest:
            raise RuntimeError("KeyShot scene resource changed during rendering: " + path)
    report.pop("active_step", None)
    report["keyshot_seconds"] = round(time.monotonic() - started, 2)


try:
    save_report()
    run()
    report["status"] = "complete"
except Exception as error:
    report["status"] = "error"
    report["error"] = traceback.format_exc()
    if isinstance(error, MaterialRegistrationError):
        report["material_registration_failed"] = True
finally:
    save_report()
