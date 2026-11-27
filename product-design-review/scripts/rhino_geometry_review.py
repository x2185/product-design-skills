# -*- coding: utf-8 -*-
"""Run inside Rhino 7. Read-only review of one or two native 3DM files."""
from __future__ import division

import hashlib
import json
import math
import os
import traceback
from collections import Counter
from uuid import UUID

import Rhino
from Rhino.Geometry import Brep, BrepSolidOrientation, Curve, Extrusion, GeometryBase
from Rhino.Geometry import LineCurve, Mesh, MeshingParameters, Plane, Point3d, PointFaceRelation, Ray3d, SubD, Vector3d
from Rhino.Geometry.Intersect import Intersection

ROOT = os.path.dirname(__file__)
PART_TYPES = (Brep, Extrusion, Mesh, SubD)


def progress(step):
    with open(os.path.join(ROOT, "progress.log"), "a") as stream:
        stream.write(step + "\n")


def fingerprint(path):
    hasher = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def xyz(point):
    return [point.X, point.Y, point.Z]


def inspect(model, path, fingerprint_value):
    parts = {}
    objects = {}
    skipped = Counter()
    for obj in model.Objects:
        attributes = obj.Attributes
        geometry = obj.Geometry
        kind = geometry.GetType().Name
        if attributes.IsInstanceDefinitionObject or str(attributes.Space) == "PageSpace":
            skipped["definition_or_layout"] += 1
            continue
        if not isinstance(geometry, PART_TYPES):
            skipped[kind] += 1
            continue
        key = str(attributes.ObjectId)
        layer = model.AllLayers.FindIndex(attributes.LayerIndex)
        valid = geometry.IsValid
        bounds = geometry.GetBoundingBox(True) if valid else None
        parts[key] = {
            "name": attributes.Name,
            "layer": layer.FullPath if layer is not None else None,
            "type": kind,
            "mode": str(attributes.Mode),
            "valid": valid,
            "closed": geometry.IsClosed if isinstance(geometry, Mesh) else geometry.IsSolid,
            "bounds": [xyz(bounds.Min), xyz(bounds.Max)] if bounds and bounds.IsValid else None,
        }
        objects[key] = geometry
    return {
        "path": path,
        "sha256": fingerprint_value,
        "units": str(model.Settings.ModelUnitSystem),
        "model_absolute_tolerance": model.Settings.ModelAbsoluteTolerance,
        "parts": parts,
        "skipped": dict(skipped),
    }, objects


def measure_extent(part, axis, metric):
    lower, upper = part["bounds"]
    low, high = lower[axis], upper[axis]
    return {"span": high - low, "min": low, "max": high, "center": (low + high) / 2}[metric]


def finite_number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, long, float)):
        raise ValueError(field + " must be a number.")
    if math.isnan(value) or math.isinf(value):
        raise ValueError(field + " must be finite.")
    return value


def expectation(spec):
    fields = [field for field in ("expected_delta", "expected_after") if spec.get(field) is not None]
    if len(fields) > 1:
        raise ValueError("Provide only one of expected_delta or expected_after.")
    field = fields[0] if fields else None
    criteria = {field: finite_number(spec[field], field)} if field else {}
    if spec.get("tolerance") is not None:
        tolerance = finite_number(spec["tolerance"], "tolerance")
        if tolerance <= 0 or field is None:
            raise ValueError("A positive check tolerance needs expected_delta or expected_after.")
        criteria["tolerance"] = tolerance
    return field, criteria


def add_result(row, first, second, field):
    delta = second - first
    row.update(before=first, after=second, delta=delta, status="measured")
    if field is not None:
        deviation = (delta if field == "expected_delta" else second) - row[field]
        row["deviation"] = deviation
        if "tolerance" in row:
            row["status"] = "within_tolerance" if abs(deviation) <= row["tolerance"] else "outside_tolerance"


def check_extent(row, spec, before, after):
    part_id = str(UUID(spec["id"]))
    row["id"] = part_id
    axis = spec["axis"].upper()
    if axis not in ("X", "Y", "Z"):
        raise ValueError("Check axis must be X, Y or Z.")
    row["axis"] = axis
    index = "XYZ".index(axis)
    metric = spec.get("metric", "span")
    if metric not in ("span", "min", "max", "center"):
        raise ValueError("Check metric must be span, min, max or center.")
    row["metric"] = metric
    field, criteria = expectation(spec)
    row.update(criteria)
    old = before["parts"].get(part_id)
    new = after["parts"].get(part_id)
    if before["units"] != after["units"] or before["units"] in ("None", "CustomUnits"):
        row.update(status="not_measured", reason="units_not_comparable")
    elif not old or not new:
        row.update(status="not_measured", reason="part_missing")
    elif not old["bounds"] or not new["bounds"]:
        row.update(status="not_measured", reason="bounds_unavailable")
    else:
        first = measure_extent(old, index, metric)
        second = measure_extent(new, index, metric)
        add_result(row, first, second, field)


CHECK_INPUT_ERRORS = (KeyError, TypeError, ValueError, AttributeError, OverflowError)


def compare_checks(specs, before, after):
    if not isinstance(specs, list):
        raise ValueError("checks must be a list.")
    checks = []
    for number, spec in enumerate(specs, 1):
        row = {}
        try:
            check_extent(row, spec, before, after)
        except CHECK_INPUT_ERRORS as error:
            row.update(check_index=number, status="not_measured",
                       reason="invalid_check_parameters", detail=str(error))
        checks.append(row)
    return checks


class Unmeasurable(Exception):
    pass


def coordinates(value, field):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(field + " needs three model coordinates.")
    return [finite_number(item, field) for item in value]


def section_curves(objects, key, plane, tolerance):
    part = objects.get(key)
    if part is None:
        raise Unmeasurable("part_missing")
    if not isinstance(part, (Brep, Extrusion)) or not part.IsValid:
        raise Unmeasurable("valid_brep_or_extrusion_required")
    temporary = part.ToBrep(True) if isinstance(part, Extrusion) else None
    try:
        ok, curves, _ = Intersection.BrepPlane(temporary if temporary is not None else part, plane, tolerance)
        if not ok or curves is None or len(curves) == 0:
            raise Unmeasurable("section_does_not_cross_part")
        return list(curves)
    finally:
        if temporary is not None:
            temporary.Dispose()


def curve_segments(curves):
    for curve in curves:
        segments = curve.DuplicateSegments()
        for segment in segments if segments is not None and len(segments) else [curve]:
            yield segment


def choose_near(candidates, limit, tolerance):
    ranked = sorted(((dist, index, feature) for index, (dist, feature) in enumerate(candidates)
                     if dist <= limit), key=lambda item: (item[0], item[1]))
    if not ranked:
        raise Unmeasurable("no_matching_feature_near_pick")
    if len(ranked) > 1 and ranked[1][0] - ranked[0][0] <= tolerance:
        raise Unmeasurable("multiple_features_near_pick")
    return ranked[0][1], ranked[0][2]


def probe_intersection(probe, curves, tolerance):
    points = []
    for curve in curves:
        events = Intersection.CurveCurve(probe, curve, tolerance, tolerance)
        if events is None:
            continue
        for event in events:
            if event.IsOverlap:
                raise Unmeasurable("probe_overlaps_section")
            if event.IsPoint and all(event.PointA.DistanceTo(point) > tolerance for point in points):
                points.append(event.PointA)
    if len(points) != 1:
        raise Unmeasurable("probe_requires_one_intersection_per_part")
    return points[0]


def section_polylines(curves, plane, tolerance):
    result = []
    for curve in curve_segments(curves):
        steps = 1 if curve.IsLinear(tolerance) else 64
        samples = []
        for index in range(steps + 1):
            point = curve.PointAt(curve.Domain.ParameterAt(index / float(steps)))
            d = point - plane.Origin
            samples.append([Vector3d.Multiply(d, plane.XAxis), Vector3d.Multiply(d, plane.YAxis)])
        result.append(samples)
    return result


def measure_feature(kind, curves, other, picks, probe, search, tolerance):
    if kind == "section_radius":
        candidates = []
        for segment in curve_segments(curves):
            ok, arc = segment.TryGetArc(tolerance)
            if not ok or arc.IsCircle:
                continue
            found, t = segment.ClosestPoint(picks[0])
            if found:
                candidates.append((segment.PointAt(t).DistanceTo(picks[0]), arc))
        _, arc = choose_near(candidates, search, tolerance)
        return arc.Radius, {"center": xyz(arc.Center), "start": xyz(arc.StartPoint), "end": xyz(arc.EndPoint)}
    if kind == "hole_spacing":
        circles = []
        for curve in Curve.JoinCurves(curves, tolerance):
            ok, circle = curve.TryGetCircle(tolerance)
            if ok and curve.IsClosed:
                circles.append(circle)
        found = [choose_near([(circle.Center.DistanceTo(pick), circle) for circle in circles], search, tolerance)
                 for pick in picks]
        if found[0][0] == found[1][0]:
            raise Unmeasurable("picked_same_hole_twice")
        centers = [entry[1].Center for entry in found]
        return centers[0].DistanceTo(centers[1]), {"centers": [xyz(center) for center in centers]}
    surface_hit = probe_intersection(probe, curves, tolerance)
    point = probe.PointAtStart if kind == "section_position" else probe_intersection(probe, other, tolerance)
    offset = (probe.PointAtStart.DistanceTo(surface_hit) if kind == "section_position"
              else probe.PointAtStart.DistanceTo(point) - probe.PointAtStart.DistanceTo(surface_hit))
    return offset, {"points": [xyz(surface_hit), xyz(point)]}


def check_section(row, spec, before, after, first, second):
    kind = spec["kind"]
    if kind not in ("section_radius", "hole_spacing", "section_position", "section_clearance"):
        raise ValueError("Unknown section feature: " + kind)
    old_id = str(UUID(spec["id"]))
    new_id = str(UUID(spec.get("after_id", old_id)))
    other_old = str(UUID(spec["other_id"])) if kind == "section_clearance" else None
    other_new = str(UUID(spec.get("other_after_id", other_old))) if other_old else None
    field, criteria = expectation(spec)
    row.update(kind=kind, id=old_id, after_id=new_id, unit=before["units"])
    row.update(criteria)
    if before["units"] != after["units"] or before["units"] in ("None", "CustomUnits"):
        row.update(status="not_measured", reason="units_not_comparable")
        return
    tolerance = finite_number(spec.get("fit_tolerance", max(
        before["model_absolute_tolerance"], after["model_absolute_tolerance"])), "fit_tolerance")
    if tolerance <= 0:
        raise ValueError("fit_tolerance must be positive.")
    normal = Vector3d(*coordinates(spec["plane"]["normal"], "plane normal"))
    if not normal.Unitize():
        raise ValueError("Section plane needs a nonzero normal.")
    origin = Point3d(*coordinates(spec["plane"]["origin"], "plane origin"))
    plane = Plane(origin, normal)
    row["plane"] = {"origin": xyz(origin), "normal": xyz(normal),
                    "x_axis": xyz(plane.XAxis), "y_axis": xyz(plane.YAxis)}
    picks, probe, search = [], None, None
    if kind in ("section_radius", "hole_spacing"):
        picks = [Point3d(*coordinates(pick, "pick")) for pick in spec["picks"]]
        if len(picks) != (1 if kind == "section_radius" else 2):
            raise ValueError("Supply one radius pick or two hole center picks.")
        search = finite_number(spec["search_radius"], "search_radius")
        if search <= 0:
            raise ValueError("search_radius must be positive.")
    else:
        picks = [Point3d(*coordinates(pick, "probe endpoint")) for pick in spec["probe"]]
        if len(picks) != 2 or picks[0].DistanceTo(picks[1]) <= tolerance:
            raise ValueError("Probe needs two distinct endpoints in the section plane.")
        probe = LineCurve(picks[0], picks[1])
    if any(abs(plane.DistanceTo(pick)) > tolerance for pick in picks):
        raise Unmeasurable("picks_outside_section_plane")
    if other_old:
        if other_old == old_id or other_new == new_id:
            raise ValueError("Clearance requires two distinct parts.")
        row.update(other_id=other_old, other_after_id=other_new)

    evidence, values, profiles = {}, {}, {}
    for tag, objects, part_id, other_id in (("before", first, old_id, other_old),
                                            ("after", second, new_id, other_new)):
        try:
            curves = section_curves(objects, part_id, plane, tolerance)
            other = section_curves(objects, other_id, plane, tolerance) if other_id else []
            if spec.get("include_section", True):
                profiles[tag] = section_polylines(curves + other, plane, tolerance)
            values[tag], evidence[tag] = measure_feature(kind, curves, other, picks, probe, search, tolerance)
        except Unmeasurable as error:
            row.update(status="not_measured", at=tag, reason=str(error))
            break
    if profiles:
        row["section_profiles"] = profiles
    if len(values) == 2:
        row["evidence"] = evidence
        add_result(row, values["before"], values["after"], field)


def feature_checks(specs, before, after, first, second):
    if not isinstance(specs, list):
        raise ValueError("feature_checks must be a list.")
    rows = []
    names = set()
    for number, spec in enumerate(specs, 1):
        row = {}
        try:
            name = spec["name"]
            if not isinstance(name, basestring) or not name.strip():
                raise ValueError("Feature checks need nonempty names.")
            row["name"] = name
            if name in names:
                raise ValueError("Feature checks need unique names.")
            names.add(name)
            check_section(row, spec, before, after, first, second)
        except Unmeasurable as error:
            row.update(check_index=number, status="not_measured", reason=str(error))
        except CHECK_INPUT_ERRORS as error:
            row.update(check_index=number, status="not_measured",
                       reason="invalid_check_parameters", detail=str(error))
        rows.append(row)
    return rows


def bounded_integer(value, low, high, field):
    if isinstance(value, bool) or not isinstance(value, (int, long)) or not low <= value <= high:
        raise ValueError("{0} must be an integer in [{1}, {2}].".format(field, low, high))
    return value


def surface_target(brep, kind, spec, tolerance):
    field = kind + "_index"
    items = brep.Faces if kind == "face" else brep.Edges
    if (field in spec) == ("pick" in spec):
        raise ValueError("Specify exactly one of " + field + " or pick.")
    if field in spec:
        index = bounded_integer(spec[field], 0, items.Count - 1, field)
        if "verify_pick" in spec:
            located = surface_target(brep, kind, {"pick": spec["verify_pick"], "search_radius": spec["search_radius"]},
                                     tolerance)
            located_index = located.FaceIndex if kind == "face" else located.EdgeIndex
            if located_index != index:
                raise Unmeasurable("target_index_does_not_match_confirmed_pick")
        return items[index]

    pick = Point3d(*coordinates(spec["pick"], "pick"))
    radius = finite_number(spec["search_radius"], "search_radius")
    if radius <= 0:
        raise ValueError("search_radius must be positive.")
    candidates = []
    for index in range(items.Count):
        item = items[index]
        if kind == "face":
            ok, u, v = item.ClosestPoint(pick)
            if not ok or item.IsPointOnFace(u, v, tolerance) == PointFaceRelation.Exterior:
                continue
            point = item.PointAt(u, v)
        else:
            ok, t = item.ClosestPoint(pick)
            if not ok:
                continue
            point = item.PointAt(t)
        if point.IsValid:
            candidates.append((point.DistanceTo(pick), index))
    _, index = choose_near(candidates, radius, tolerance)
    return items[index]


def edge_trims(brep, edge):
    return [brep.Trims[index] for index in edge.TrimIndices()]


def arc_parameter(edge, fraction):
    if fraction == 0:
        return edge.Domain.T0
    if fraction == 1:
        return edge.Domain.T1
    ok, parameter = edge.NormalizedLengthParameter(fraction)
    return parameter if ok else None


def trim_location(trim, parameter):
    if parameter is not None:
        ok, trim_parameter = trim.GetTrimParameter(parameter)
        if ok:
            uv = trim.PointAt(trim_parameter)
            if uv.IsValid:
                return uv.X, uv.Y
    return None


def face_normal(face, uv):
    # Reading the underlying surface keeps the orientation correction explicit.
    normal = face.UnderlyingSurface().NormalAt(*uv)
    if not normal.IsValid or not normal.Unitize():
        return None
    return -normal if face.OrientationIsReversed else normal


def clamped_dot(a, b):
    return min(1.0, max(-1.0, Vector3d.Multiply(a, b)))


def curvature_components(face, uv, normal, tangent):
    """Second fundamental form in a tangent frame aligned with the seam."""
    curvature = face.CurvatureAt(*uv)
    if curvature is None or not curvature.Normal.IsValid:
        return None
    sign = -1.0 if clamped_dot(curvature.Normal, normal) < 0 else 1.0
    values = [curvature.Kappa(i) for i in range(2)]
    if not all(Rhino.RhinoMath.IsValidDouble(value) for value in values):
        return None
    if not any(values):
        return 0.0, 0.0, 0.0
    along = tangent - normal * clamped_dot(tangent, normal)
    if not along.Unitize():
        return None
    across = Vector3d.CrossProduct(normal, along)
    xx, xy, yy = 0.0, 0.0, 0.0
    for index, value in enumerate(values):
        if value == 0:
            continue
        direction = curvature.Direction(index)
        if not direction.IsValid or not direction.Unitize():
            return None
        x, y = clamped_dot(direction, along), clamped_dot(direction, across)
        xx += sign * value * x * x
        xy += sign * value * x * y
        yy += sign * value * y * y
    return xx, xy, yy


def seam_sample(first, second, ta, tb, tangent, align_normals):
    ua, ub = trim_location(first, ta), trim_location(second, tb)
    if ua is None or ub is None:
        return None
    a, b = first.Face, second.Face
    pa, pb = a.PointAt(*ua), b.PointAt(*ub)
    if not pa.IsValid or not pb.IsValid:
        return None
    result = {"gap": pa.DistanceTo(pb), "locations": [xyz(pa), xyz(pb)]}
    na, nb = face_normal(a, ua), face_normal(b, ub)
    if na is None or nb is None:
        return result
    if align_normals and clamped_dot(na, nb) < 0:
        nb = -nb
    angle = math.degrees(math.atan2(Vector3d.CrossProduct(na, nb).Length, clamped_dot(na, nb)))
    result["tangent_degrees"] = angle
    if tangent.IsValid and tangent.Unitize():
        ca = curvature_components(a, ua, na, tangent)
        cb = curvature_components(b, ub, nb, tangent)
        if ca is not None and cb is not None:
            xx, xy, yy = [left - right for left, right in zip(ca, cb)]
            # Largest absolute eigenvalue gives the worst difference over tangent directions.
            delta = abs((xx + yy) / 2) + math.hypot((xx - yy) / 2, xy)
            if Rhino.RhinoMath.IsValidDouble(delta):
                result["curvature_delta"] = delta
    return result


SEAM_METRICS = ("gap", "tangent_degrees", "curvature_delta")


def check_status(outside, incomplete, limits):
    if outside:
        return "outside_limits"
    if incomplete:
        return "partial"
    return "within_limits" if limits else "measured"


def check_seam(row, spec, brep, other, tolerance):
    count = bounded_integer(spec.get("samples", 41), 3, 201, "samples")
    limits = spec.get("limits", {})
    if not isinstance(limits, dict) or set(limits) - set(SEAM_METRICS):
        raise ValueError("Seam limits are gap, tangent_degrees and curvature_delta.")
    for key, value in limits.items():
        if finite_number(value, key) < 0 or (key == "tangent_degrees" and value > 180):
            raise ValueError("Invalid seam limit: " + key)

    edge = surface_target(brep, "edge", spec, tolerance)
    row["edge_index"] = edge.EdgeIndex
    trims = edge_trims(brep, edge)
    reverse = False
    if other is None:
        if len(trims) != 2 or trims[0].Face.FaceIndex == trims[1].Face.FaceIndex:
            raise Unmeasurable("edge_must_join_two_distinct_faces")
        partner = edge
        row["correspondence"] = "shared_brep_edge"
    else:
        partner = surface_target(other, "edge", spec["other"], tolerance)
        row["other_edge_index"] = partner.EdgeIndex
        partner_trims = edge_trims(other, partner)
        if len(trims) != 1 or len(partner_trims) != 1 or (brep is other and edge.EdgeIndex == partner.EdgeIndex):
            raise Unmeasurable("choose_two_distinct_naked_edges")
        if edge.IsClosed or partner.IsClosed:
            raise Unmeasurable("separate_closed_edges_need_manual_correspondence")
        same = edge.PointAtStart.DistanceTo(partner.PointAtStart) + edge.PointAtEnd.DistanceTo(partner.PointAtEnd)
        opposite = edge.PointAtStart.DistanceTo(partner.PointAtEnd) + edge.PointAtEnd.DistanceTo(partner.PointAtStart)
        if abs(same - opposite) <= tolerance:
            raise Unmeasurable("ambiguous_edge_endpoints")
        reverse = opposite < same
        trims += partner_trims
        row["correspondence"] = "whole_edges_by_arc_length"

    row["face_indices"] = [trim.Face.FaceIndex for trim in trims]
    samples = []
    for index in range(count):
        fraction = index / float(count - 1)
        ta = arc_parameter(edge, fraction)
        if ta is None:
            continue
        tb = ta if other is None else arc_parameter(partner, 1 - fraction if reverse else fraction)
        sample = seam_sample(trims[0], trims[1], ta, tb, edge.TangentAt(ta), other is not None)
        if sample is not None:
            sample["edge_fraction"] = fraction
            samples.append(sample)
    if not samples:
        raise Unmeasurable("no_valid_seam_samples")

    metrics = {}
    for key in SEAM_METRICS:
        measured = [sample for sample in samples if key in sample]
        metric = {"sample_count": len(measured), "maximum": None}
        if measured:
            worst = max(measured, key=lambda sample: sample[key])
            metric.update(maximum=worst[key], locations=worst["locations"], edge_fraction=worst["edge_fraction"])
        if key in limits:
            metric["limit"] = limits[key]
            metric["samples_over_limit"] = sum(point[key] > limits[key] for point in measured)
        metrics[key] = metric
    outside = any(metric.get("samples_over_limit", 0) for metric in metrics.values())
    incomplete = any(metric["sample_count"] < count for metric in metrics.values())
    row.update(requested_samples=count, metrics=metrics, status=check_status(outside, incomplete, limits))


def trimmed_uv_bounds(face):
    u, v = face.Domain(0), face.Domain(1)
    outline = face.OuterLoop.To2dCurve() if face.OuterLoop is not None else None
    if outline is None:
        return u.T0, u.T1, v.T0, v.T1
    try:
        bounds = outline.GetBoundingBox(True)
        if bounds.IsValid:
            return max(u.T0, bounds.Min.X), min(u.T1, bounds.Max.X), max(v.T0, bounds.Min.Y), min(v.T1, bounds.Max.Y)
        return u.T0, u.T1, v.T0, v.T1
    finally:
        outline.Dispose()


def draft_samples(face, grid, include_boundary=True):
    u0, u1, v0, v1 = trimmed_uv_bounds(face)
    interior = set()
    for i in range(grid):
        u = u0 + (u1 - u0) * (i + 0.5) / grid
        for j in range(grid):
            v = v0 + (v1 - v0) * (j + 0.5) / grid
            if face.IsPointOnFace(u, v) == PointFaceRelation.Interior:
                interior.add((u, v))
    boundary = set()
    if include_boundary:
        for loop in face.Loops:
            for trim in loop.Trims:
                for index in range(grid):
                    uv = trim.PointAt(trim.Domain.ParameterAt(index / float(grid - 1)))
                    if uv.IsValid:
                        boundary.add((uv.X, uv.Y))
    return interior, boundary


def pull_vector(spec):
    if "pull_direction" not in spec:
        raise Unmeasurable("pull_direction_required")
    direction = Vector3d(*coordinates(spec["pull_direction"], "pull_direction"))
    if not direction.IsValid or not direction.Unitize():
        raise ValueError("pull_direction must be a nonzero vector.")
    return direction


def check_draft(row, spec, brep, tolerance):
    direction = pull_vector(spec)
    grid = bounded_integer(spec.get("grid", 21), 3, 81, "grid")
    minimum = None
    if "minimum_degrees" in spec:
        minimum = finite_number(spec["minimum_degrees"], "minimum_degrees")
        if not -90 <= minimum <= 90:
            raise ValueError("minimum_degrees must be between -90 and 90.")

    face = surface_target(brep, "face", spec, tolerance)
    row.update(face_index=face.FaceIndex, pull_direction=xyz(direction))
    orientation = brep.SolidOrientation
    if orientation in (BrepSolidOrientation.Outward, BrepSolidOrientation.Inward):
        flipped = orientation == BrepSolidOrientation.Inward
        row["normal_basis"] = "solid_outward"
    else:
        side = spec.get("normal_side")
        if side not in ("as_modeled", "reversed"):
            raise Unmeasurable("confirm_normal_side_for_open_or_unoriented_brep")
        flipped = side == "reversed"
        row["normal_basis"] = side
    interior, boundary = draft_samples(face, grid)
    parameters = interior | boundary
    angles = []
    interior_count = 0
    for uv in sorted(parameters):
        normal = face_normal(face, uv)
        point = face.PointAt(*uv)
        if normal is None or not point.IsValid:
            continue
        if flipped:
            normal = -normal
        angle = math.degrees(math.asin(clamped_dot(normal, direction)))
        angles.append((angle, xyz(point)))
        interior_count += uv in interior
    if not angles:
        raise Unmeasurable("no_valid_draft_samples")
    minimum_angle, minimum_location = min(angles, key=lambda sample: sample[0])
    maximum_angle, maximum_location = max(angles, key=lambda sample: sample[0])
    outside = sum(angle < minimum for angle, _ in angles) if minimum is not None else 0
    incomplete = not interior_count or len(angles) < len(parameters)
    row.update(grid=grid, sample_count=len(angles), interior_samples=interior_count,
               unavailable_samples=len(parameters) - len(angles),
               minimum_angle=minimum_angle, minimum_location=minimum_location,
               maximum_angle=maximum_angle, maximum_location=maximum_location,
               status=check_status(outside, incomplete, minimum is not None))
    if minimum is not None:
        row.update(minimum_degrees=minimum, samples_below_minimum=outside)


def obstruction_mesh(brep, tolerance):
    settings = MeshingParameters.QualityRenderMesh
    settings.Tolerance = tolerance
    settings.JaggedSeams = False
    pieces = Mesh.CreateFromBrep(brep, settings)
    if not pieces:
        raise Unmeasurable("part_could_not_be_meshed")
    combined = Mesh()
    try:
        for piece in pieces:
            combined.Append(piece)
        if not combined.IsValid:
            raise Unmeasurable("obstruction_mesh_is_invalid")
        return combined
    except Exception:
        combined.Dispose()
        raise
    finally:
        for piece in pieces:
            piece.Dispose()


def check_undercut(row, spec, brep, tolerance, meshes):
    direction = pull_vector(spec)
    sides = spec.get("sides", "one")
    if sides not in ("one", "both"):
        raise ValueError("Use sides=one for the specified mold side or both for the main axis.")
    orientation = brep.SolidOrientation
    if orientation not in (BrepSolidOrientation.Outward, BrepSolidOrientation.Inward):
        raise Unmeasurable("closed_oriented_brep_required_for_obstruction")
    face = surface_target(brep, "face", spec, tolerance)
    grid = bounded_integer(spec.get("grid", 7), 3, 31, "grid")
    interior, _ = draft_samples(face, grid, False)
    if not interior:
        raise Unmeasurable("no_interior_obstruction_samples")
    key = row["id"]
    if key not in meshes:
        meshes[key] = obstruction_mesh(brep, tolerance)
    mesh = meshes[key]
    directions = [direction, -direction] if sides == "both" else [direction]
    offset = 2 * tolerance
    tested, blocked = 0, 0
    witness = None
    for uv in sorted(interior):
        normal = face_normal(face, uv)
        point = face.PointAt(*uv)
        if normal is None or not point.IsValid:
            continue
        if orientation == BrepSolidOrientation.Inward:
            normal = -normal
        origin = point + normal * offset
        hits = [Intersection.MeshRay(mesh, Ray3d(origin, ray)) for ray in directions]
        if any(0 <= hit <= tolerance for hit in hits):
            continue
        tested += 1
        if all(hit > tolerance for hit in hits):
            blocked += 1
            if witness is None:
                witness = {"location": xyz(point),
                           "blockers": [xyz(origin + ray * hit) for ray, hit in zip(directions, hits)]}
    if not tested:
        raise Unmeasurable("no_valid_obstruction_rays")
    row.update(face_index=face.FaceIndex, pull_direction=xyz(direction), sides=sides,
               method="sampled_mesh_rays", mesh_tolerance=tolerance, ray_offset=offset, grid=grid,
               sample_count=tested, blocked_samples=blocked, unavailable_samples=len(interior) - tested,
               witness=witness, status="obstruction_found" if blocked else
               "partial" if tested < len(interior) else "clear_at_samples")


def outline_points(edges):
    return [[xyz(edge.PointAt(edge.Domain.ParameterAt(i / 24.0))) for i in range(25)] for edge in edges]


def check_brep(objects, key, temporary):
    part = objects.get(key)
    if part is None:
        raise Unmeasurable("part_missing")
    if not isinstance(part, (Brep, Extrusion)) or not part.IsValid:
        raise Unmeasurable("valid_brep_or_extrusion_required")
    if isinstance(part, Extrusion):
        if key not in temporary:
            result = part.ToBrep(True)
            if result is not None:
                temporary[key] = result
            if result is None or not result.IsValid:
                raise Unmeasurable("extrusion_to_brep_failed")
        part = temporary[key]
        if not part.IsValid:
            raise Unmeasurable("extrusion_to_brep_failed")
    return part


def review_surfaces(specs, reports, geometry_tables, include_outlines=False):
    if not isinstance(specs, list):
        raise ValueError("surface_checks must be a list.")
    default_model = "after" if len(reports) == 2 else "before"
    temporary = {"before": {}, "after": {}}
    meshes = {"before": {}, "after": {}}
    rows = []
    try:
        for number, spec in enumerate(specs, 1):
            progress("surface check {0} of {1}".format(number, len(specs)))
            row = {}
            rows.append(row)
            try:
                if not isinstance(spec, dict):
                    raise ValueError("Each surface check must be an object.")
                kind = spec["kind"]
                tag = spec.get("model", default_model)
                row.update(name=spec.get("name"), kind=kind, model=tag, id=str(UUID(spec["id"])))
                model_index = ("before", "after").index(tag)
                if model_index >= len(reports):
                    raise Unmeasurable("model_not_provided")
                report, objects = reports[model_index], geometry_tables[model_index]
                row["unit"] = report["units"]
                if "expected_name" in spec and report["parts"].get(row["id"], {}).get("name") != spec["expected_name"]:
                    raise Unmeasurable("part_name_does_not_match_confirmed_target")
                tolerance = report["model_absolute_tolerance"]
                brep = check_brep(objects, row["id"], temporary[tag])
                if kind == "seam":
                    other = None
                    if "other" in spec:
                        if not isinstance(spec["other"], dict):
                            raise ValueError("other must specify a second edge.")
                        row["other_id"] = str(UUID(spec["other"].get("id", row["id"])))
                        other = check_brep(objects, row["other_id"], temporary[tag])
                    check_seam(row, spec, brep, other, tolerance)
                    if include_outlines:
                        edges = [brep.Edges[row["edge_index"]]]
                        if other is not None:
                            edges.append(other.Edges[row["other_edge_index"]])
                        row["outline"] = outline_points(edges)
                elif kind == "draft":
                    check_draft(row, spec, brep, tolerance)
                elif kind == "undercut":
                    check_undercut(row, spec, brep, tolerance, meshes[tag])
                else:
                    raise ValueError("Unknown surface check: " + kind)
                if include_outlines and kind in ("draft", "undercut"):
                    row["outline"] = outline_points(brep.Edges[index]
                                                    for index in brep.Faces[row["face_index"]].AdjacentEdges())
            except Unmeasurable as error:
                row.update(status="not_measured", reason=str(error))
            except (KeyError, TypeError, ValueError) as error:
                row.update(status="not_measured", reason="invalid_check_parameters", detail=str(error))
    finally:
        for collection in meshes.values():
            for mesh in collection.values():
                mesh.Dispose()
        for conversions in temporary.values():
            for brep in conversions.values():
                brep.Dispose()
    return rows


def face_difference(first, second, tolerance):
    if GeometryBase.GeometryEquals(first, second):
        return False
    old_bounds = first.GetBoundingBox(True)
    new_bounds = second.GetBoundingBox(True)
    if not old_bounds.IsValid or not new_bounds.IsValid:
        return None
    extrema = ((old_bounds.Min, new_bounds.Min), (old_bounds.Max, new_bounds.Max))
    if any(abs(a - b) > tolerance for p, q in extrema for a, b in zip(xyz(p), xyz(q))):
        return True
    # Saved models can have new trims and parameterization for the same shape.
    # Compare active points in both directions, on the trimmed faces.
    complete = True
    for source, target in ((first, second), (second, first)):
        face = source.Faces[0]
        interior, boundary = draft_samples(face, 5)
        parameters = interior | boundary
        if not parameters:
            complete = False
        for uv in parameters:
            sample = face.PointAt(*uv)
            if not sample.IsValid:
                complete = False
                continue
            nearest = target.ClosestPoint(sample)
            if not nearest.IsValid:
                complete = False
                continue
            if sample.DistanceTo(nearest) > tolerance:
                return True
    return False if complete else None


def changed_faces(keys, first, second, tolerance):
    result = []
    temporary = [{}, {}]
    try:
        for key in keys:
            row = {"id": key}
            result.append(row)
            if key not in first or key not in second:
                row["status"] = "part_added" if key in second else "part_removed" if key in first else "part_missing"
                continue
            try:
                a = check_brep(first, key, temporary[0])
                b = check_brep(second, key, temporary[1])
            except Unmeasurable as error:
                row.update(status="not_measured", reason=str(error))
                continue
            row.update(before_face_count=a.Faces.Count, after_face_count=b.Faces.Count)
            if (a.Faces.Count != b.Faces.Count or a.Edges.Count != b.Edges.Count or
                    any(sorted(x.AdjacentFaces()) != sorted(y.AdjacentFaces()) for x, y in zip(a.Edges, b.Edges))):
                row.update(status="face_mapping_needs_review")
                continue
            changed, uncertain = set(), []
            for index in range(a.Faces.Count):
                old_face = a.Faces[index].DuplicateFace(False)
                new_face = b.Faces[index].DuplicateFace(False)
                try:
                    difference = face_difference(old_face, new_face, tolerance)
                    if difference is None:
                        uncertain.append(index)
                    elif difference:
                        changed.add(index)
                finally:
                    old_face.Dispose()
                    new_face.Dispose()
            neighbors = {adjacent for index in changed for edge in b.Faces[index].AdjacentEdges()
                         for adjacent in b.Edges[edge].AdjacentFaces()} - changed
            row.update(status="candidates" if changed else "partial" if uncertain else "no_sampled_face_difference",
                       correspondence="matching_adjacency_order", tolerance=tolerance, samples_per_axis=5,
                       changed_face_indices=sorted(changed), adjacent_face_indices=sorted(neighbors),
                       unverified_face_indices=uncertain)
    finally:
        for collection in temporary:
            for brep in collection.values():
                brep.Dispose()
    return result


def review(job, models):
    paths = [job["before"]]
    if "after" in job:
        paths.append(job["after"])
    elif job.get("checks") or job.get("feature_checks") or "changed_ids" in job or job.get("face_changes"):
        raise ValueError("Comparison options require an after model.")
    expected = job.get("expected_sha256", {})
    tags = ("before", "after")[:len(paths)]
    if not isinstance(expected, dict) or set(expected) - set(tags):
        raise ValueError("Expected SHA-256 requires a provided before or after model.")
    reports = []
    geometry_tables = []
    for tag, path in zip(tags, paths):
        progress("reading " + tag + " model")
        if not os.path.isabs(path) or not path.lower().endswith(".3dm"):
            raise ValueError("Supply an absolute 3DM path.")
        digest = fingerprint(path)
        if tag in expected and (not isinstance(expected[tag], basestring) or digest != expected[tag].lower()):
            raise ValueError("The {0} model differs from the confirmed version. Refresh the measurement targets.".format(tag))
        model = Rhino.FileIO.File3dm.Read(path)
        if model is None:
            raise ValueError("Could not read: " + path)
        models.append(model)
        report, geometries = inspect(model, path, digest)
        reports.append(report)
        geometry_tables.append(geometries)

    result = {"before": reports[0], "rhino_version": str(Rhino.RhinoApp.Version)}
    if len(reports) == 2:
        progress("comparing model geometry")
        before, after = reports
        first, second = geometry_tables
        targets = job.get("changed_ids")
        targets = set(str(UUID(key)) for key in targets) if targets is not None else None
        old_ids, new_ids = set(first), set(second)
        if targets is not None and targets - (old_ids | new_ids):
            raise ValueError("Unknown part IDs in changed_ids: " + ", ".join(sorted(targets - (old_ids | new_ids))))
        common = old_ids & new_ids
        differences = sorted(key for key in common
                             if not GeometryBase.GeometryEquals(first[key], second[key]))
        result["after"] = after
        result["comparison"] = {
            "units_match": before["units"] == after["units"],
            "model_absolute_tolerance_match": (
                before["model_absolute_tolerance"] == after["model_absolute_tolerance"]
            ),
            "added_ids": sorted(new_ids - old_ids),
            "removed_ids": sorted(old_ids - new_ids),
            "exact_match_count": len(common) - len(differences),
            "non_exact_ids": differences,
            "outside_target_ids_to_review": (
                sorted((set(differences) | (old_ids ^ new_ids)) - targets)
                if targets is not None else None
            ),
            "checks": compare_checks(job.get("checks", []), before, after),
        }
        if job.get("feature_checks"):
            progress("checking section dimensions")
            result["comparison"]["feature_checks"] = feature_checks(job["feature_checks"], before, after, first, second)
        face_request = job.get("face_changes")
        if face_request:
            progress("comparing face geometry")
            if face_request is True:
                keys = sorted(set(differences) | (old_ids ^ new_ids))
            elif isinstance(face_request, list):
                keys = sorted(set(str(UUID(key)) for key in face_request))
            else:
                raise ValueError("face_changes must be true or a list of part IDs.")
            if before["units"] == after["units"] and before["units"] not in ("None", "CustomUnits"):
                tolerance = max(before["model_absolute_tolerance"], after["model_absolute_tolerance"])
                result["comparison"]["face_changes"] = changed_faces(keys, first, second, tolerance)
            else:
                result["comparison"]["face_changes"] = [dict(id=key, status="not_measured", reason="units_not_comparable")
                                                         for key in keys]
    if "surface_checks" in job:
        result["surface_checks"] = review_surfaces(job["surface_checks"], reports, geometry_tables, job.get("include_outlines", False))
        result["surface_summary"] = dict(Counter(row["status"] for row in result["surface_checks"]))
    for entry in reports:
        if fingerprint(entry["path"]) != entry["sha256"]:
            raise RuntimeError("Input changed during review: " + entry["path"])
    return result


def main():
    models = []
    try:
        progress("loading review job")
        with open(os.path.join(ROOT, "job.json"), "rb") as stream:
            job = json.loads(stream.read().decode("utf-8-sig"))
        report = review(job, models)
        report["status"] = "complete"
    except Exception:
        report = {"status": "error", "traceback": traceback.format_exc()}
    finally:
        for model in models:
            model.Dispose()
    progress("writing review report")
    try:
        payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError):
        payload = json.dumps({"status": "error", "traceback": traceback.format_exc()},
                             ensure_ascii=False).encode("utf-8")
    temp = os.path.join(ROOT, "report.pending.json")
    with open(temp, "wb") as stream:
        stream.write(payload)
    os.rename(temp, os.path.join(ROOT, "report.json"))


if __name__ == "__main__":
    main()
