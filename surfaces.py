"""Calibrate a native bitmap canvas against an exported material with asymmetric probe marks."""

from pathlib import Path
import io
import json
import math
import struct

import numpy as np
from PIL import Image

import native_file as nf
from native_file import require
from storage import current, check_entry, write_json, uid
import private_export
import render_vrm


def texture(blob, name):
    n = struct.unpack_from("<I", blob, 12)[0]
    g = json.loads(blob[20 : 20 + n])
    mats = [m for m in g.get("materials", []) if m.get("name") == name]
    require(len(mats) == 1, "MATERIAL_UNRESOLVED", name, "unsupported")
    settings = mats[0].get("pbrMetallicRoughness", {}).get("baseColorTexture")
    require(settings, "NO_BASE_COLOR_TEXTURE", name, "unsupported")
    image = g["images"][g["textures"][settings["index"]]["source"]]
    require("bufferView" in image, "EXTERNAL_TEXTURE", name, "unsupported")
    view = g["bufferViews"][image["bufferView"]]
    require(
        view.get("buffer", 0) == 0 and blob[24 + n : 28 + n] == b"BIN\x00",
        "NON_EMBEDDED_TEXTURE",
        name,
        "unsupported",
    )
    start = n + 28 + view.get("byteOffset", 0)
    with Image.open(io.BytesIO(blob[start : start + view["byteLength"]])) as im:
        return im.convert("RGBA")


def calibrate(s, frame, layer, material, stop):
    require(
        frame.get("project_id") == s["project_id"]
        and frame.get("revision") == s["revision"]
        and frame.get("project_native_sha256") == current(s)["sha256"],
        "UNBOUND_NATIVE_EXPORT",
        "Establish a fresh project view at the current revision",
        "conflict",
    )
    source = check_entry(current(s))
    path = Path(frame["model_path"])
    h = frame["model_sha256"]
    require(nf.file_sha(path) == h, "VRM_HASH_MISMATCH", str(path), "conflict")
    fingerprint = nf.sha(
        json.dumps([current(s)["sha256"], h, layer["part_id"], layer["layer_id"], material]).encode()
    )
    cache = Path(s["folder"]) / "evidence" / ("mapping-" + fingerprint + ".json")
    if cache.is_file():
        return json.loads(cache.read_text("utf8"))
    require(layer["bitmap"] and layer["visible"], "NATIVE_LAYER_UNAVAILABLE", layer["name"], "unsupported")
    orig = np.asarray(texture(path.read_bytes(), material))
    height, width = orig.shape[:2]
    w, h_native = layer["size"]
    candidates = [(0.17, 0.23), (0.71, 0.64), (0.31, 0.81), (0.82, 0.17), (0.59, 0.79), (0.25, 0.57)]
    probes = []
    data = nf.read_data(source, True)
    for nx, ny in candidates:
        x, y = int(nx * width), int(ny * height)
        if orig[y, x, 3] > 45:
            continue
        px, py = round(nx * (w - 1)), round(ny * (h_native - 1))
        spec = {
            "layer_id": layer["layer_id"],
            "part_id": layer["part_id"],
            "coordinate_space": "texture_px",
            "points": [[px, py]],
            "color": "#ff00ff",
            "width": max(9, math.ceil(12 * w / width)),
        }
        data, _ = nf.stroke(data, spec)
        probes.append((x, y))
        if len(probes) == 3:
            break
    require(
        len(probes) >= 2,
        "CANVAS_CALIBRATION_UNAVAILABLE",
        "Insufficient transparent landmarks on this material",
        "unsupported",
    )
    folder = Path(s["folder"]) / "evidence" / uid("uv-calibration")
    folder.mkdir()
    probe = folder / "probe.vroid"
    nf.write_archive(source, probe, data)
    stop()
    new, _, _ = private_export.run(probe, folder, "1.0", stop=stop)
    result = np.asarray(texture(new.read_bytes(), material))
    require(result.shape == orig.shape, "EXPORT_LAYOUT_CHANGED", material, "conflict")
    checks = []
    for x, y in probes:
        block = result[max(0, y - 1) : y + 2, max(0, x - 1) : x + 2, 3]
        checks.append(
            {"pixel": [x, y], "before_alpha": int(orig[y, x, 3]), "after_min_alpha": int(block.min())}
        )
    require(
        all(c["after_min_alpha"] >= 200 for c in checks),
        "NATIVE_UV_UNVERIFIED",
        "Probe marks did not land at the predicted native-to-export texture coordinates",
        "unsupported",
        checks=checks,
    )
    result = {
        "method": "asymmetric opaque probe marks in a separate Studio export",
        "source_sha256": current(s)["sha256"],
        "export_sha256": frame["model_sha256"],
        "probe_export_sha256": nf.file_sha(new),
        "material": material,
        "part_id": layer["part_id"],
        "canvas_id": layer["canvas_id"],
        "layer_id": layer["layer_id"],
        "texture_size": [width, height],
        "native_size": [w, h_native],
        "checks": checks,
        "origin": "top_left",
        "path": str(cache),
    }
    write_json(cache, result)
    return result


def project_line(s, ev, frame, layer, a, stop):
    from media import xy

    require(frame["source"] == "independent_vrm", "RENDER_FRAME_REQUIRED", "Use a fixed project-export frame")
    material = a.get("material")
    require(
        isinstance(material, str) and material,
        "MATERIAL_REQUIRED",
        "Supply a material name returned by surface_pick",
    )
    mapping = calibrate(s, frame, layer, material, stop)
    screen = [xy(p, frame["size"]) for p in a["points"]]
    require(screen, "EMPTY_PATH", "At least one screen point is required")
    points = [screen[0]]
    for p, q in zip(screen, screen[1:]):
        steps = max(1, math.ceil(math.dist(p, q)))
        require(len(points) + steps <= 4096, "PATH_TOO_LONG", "Split screen paths over 4096 samples")
        points.extend(
            [p[0] + (q[0] - p[0]) * i / steps, p[1] + (q[1] - p[1]) * i / steps] for i in range(1, steps + 1)
        )
    report = render_vrm.run(
        ev,
        frame["model_path"],
        {
            "expected_sha256": frame["model_sha256"],
            "camera": frame["camera"],
            "poses": [frame["pose"]],
            "pick_points": points,
            "mirror": a.get("mirror", False),
        },
        s,
        stop,
    )
    width, height = layer["size"]
    segments = []
    hit_frame = report["frames"][0]
    for side in ("point_hits", "mirror_hits"):
        previous = None
        for stack in hit_frame.get(side, []):
            hit = next((h for h in stack if h["material"] == material and h["texture_uv"] is not None), None)
            if not hit:
                previous = None
                continue
            u, v = hit["texture_uv"]
            continuous = (
                previous
                and previous["mesh"] == hit["mesh"]
                and bool(set(previous["vertices"]) & set(hit["vertices"]))
            )
            if not continuous:
                segments.append([])
            segments[-1].append(
                [min(width - 1, max(0, u * width - 0.5)), min(height - 1, max(0, v * height - 0.5))]
            )
            previous = hit
    require(segments, "NO_TARGET_SURFACE", "No path sample hit the calibrated material")
    return segments, {
        "mapping": mapping,
        "source_frame": frame["frame_id"],
        "screen_samples": len(points),
        "uv_segments": len(segments),
        "mirror_space": "normalized head sagittal plane" if a.get("mirror") else None,
    }
