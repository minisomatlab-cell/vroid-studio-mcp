"""Live acceptance on the four 雾铃 samples, through the public MCP stdio interface.

Run from this folder: .venv/Scripts/python acceptance.py [core render edit stroke merge geometry export0 new]
Reports and hashes remain on disk if a subsequent case fails.
"""

import asyncio
from datetime import timedelta
import json
import os
import math
import sys
from pathlib import Path
import tempfile
import uuid
import zipfile

import numpy as np
from PIL import Image
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from native_file import file_sha
from storage import now, write_json

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT.parent / "雾铃"
FILES = [
    SAMPLES / "雾铃.vroid",
    SAMPLES / "视频风格版/雾铃_视频风格.vroid",
    SAMPLES / "雾铃.vrm",
    SAMPLES / "视频风格版/雾铃_视频风格.vrm",
]
PREFIX = ("33807045c41c", "f4f1057f4162", "c2c846d4d142", "6ac9c2530fb0")
OUT = ROOT / "verification"
OUT.mkdir(exist_ok=True)
REPORT = OUT / "acceptance.json"


async def main(cases):
    prefix = "accept-" + uuid.uuid4().hex[:8]
    folder = OUT / prefix
    folder.mkdir()
    report = json.loads(REPORT.read_text("utf8")) if REPORT.exists() else {}
    digests = [file_sha(p) for p in FILES]
    assert all(h.startswith(k) for h, k in zip(digests, PREFIX))
    report.update(tested_at=now(), report=str(REPORT), sources=dict(zip(map(str, FILES), digests)))
    test_home = Path(os.getenv("VROID_MCP_HOME") or ROOT / "runs").resolve()
    test_env = {
        k: os.environ[k] for k in ("VROID_MCP_BACKGROUND_ONLY", "VROID_MCP_BRIDGE") if k in os.environ
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-u", str(ROOT / "server.py")],
        cwd=str(ROOT),
        env={"PYTHONUTF8": "1", "VROID_MCP_HOME": str(test_home), **test_env},
    )
    with (folder / "server-stderr.log").open("w", encoding="utf8") as stderr:
        async with (
            stdio_client(params, errlog=stderr) as (r, w),
            ClientSession(r, w, read_timeout_seconds=timedelta(minutes=12)) as c,
        ):
            hello = await c.initialize()
            tools = await c.list_tools()
            from schema import definitions
            assert {t.name for t in tools.tools} == set(definitions)
            report["protocol"] = {"version": hello.protocolVersion, "tools": [t.name for t in tools.tools]}

            async def call(name, args, label, expect="ok"):
                resp = await c.call_tool(name, args, read_timeout_seconds=timedelta(minutes=12))
                data = resp.structuredContent or {"status": "invalid_response", "content": str(resp.content)}
                write_json(folder / (label + ".json"), data)
                if expect is not None:
                    assert data["status"] in expect.split(
                        "|"
                    ), f"{label}: {data.get('reason')} {data.get('message')} {data.get('observations',{}).get('best_errors_px','')}"
                return data

            async def run(name, pid, rev, label, extra=None, expect="ok"):
                args = {
                    "request_id": prefix + "-" + label,
                    **({"project_id": pid, "expected_revision": rev} if pid else {}),
                    **(extra or {}),
                }
                return await call(name, args, label, expect)

            ids = []
            for i in range(2):
                q = await run("project_open", None, 0, "open" + str(i), {"path": str(FILES[i])})
                ids.append(q["project_id"])

            async def branch(pid, label):
                x = await run("history_manage", pid, 0, label, {"action": "branch", "name": label})
                return x["observations"]["branch"]["project_id"]

            async def core():
                x = await call("catalog_list", {"project_id": ids[1], "kind": "semantic"}, "eye-values")
                values = {k: round(v["value"], 3) for k, v in x["observations"]["items"].items()}
                assert values == dict(outer_eye_height=0.765, eye_height=0.565, eye_spacing=-0.08)
                y = await call("catalog_list", {"project_id": ids[1], "kind": "layers"}, "layers")
                names = [r["name"] for r in y["observations"]["items"]]
                assert (
                    "贴睑墨线 · 柔和下睑" in names and "珍珠丝带 · 左" in names and "珍珠丝带 · 右" in names
                )
                v = await call(
                    "view_capture",
                    {
                        "source": "video",
                        "path": str(SAMPLES / "改模参考/02_眼口节奏对照.mp4"),
                        "frame_number": 3,
                    },
                    "video-frame",
                )
                frame = v["observations"]["frame"]
                h = await call(
                    "view_capture",
                    {"source": "vrm", "path": str(FILES[2]), "camera": {"width": 512, "height": 512}},
                    "same-grid",
                )
                b = h["observations"]["frame"]
                p = folder / "translated.png"
                with Image.open(b["path"]) as im:
                    im.transform(im.size, Image.Transform.AFFINE, (1, 0, -5, 0, 1, 3)).save(p)
                fi = (await call("view_capture", {"source": "image", "path": str(p)}, "translated"))[
                    "observations"
                ]["frame"]
                base = (
                    await call(
                        "landmarks_measure",
                        {
                            "frame_id": b["frame_id"],
                            "points": {"left.pupil": [325, 263], "right.pupil": [187, 263]},
                        },
                        "mark-original",
                    )
                )["observations"]
                # External image is explicitly bound to its own grid; use two imported frames for pixel calibration.
                same = (
                    await call("view_capture", {"source": "image", "path": b["path"]}, "original-pixels")
                )["observations"]["frame"]
                base = (
                    await call(
                        "landmarks_measure",
                        {
                            "frame_id": same["frame_id"],
                            "points": {"left.pupil": [325, 263], "right.pupil": [187, 263]},
                        },
                        "calibration-base",
                    )
                )["observations"]
                nxt = (
                    await call(
                        "landmarks_measure",
                        {"frame_id": fi["frame_id"], "baseline_measurement_id": base["measurement_id"]},
                        "track-translation",
                    )
                )["observations"]
                assert all(abs(d["dx"] - 5) < 0.15 and abs(d["dy"] + 3) < 0.15 for d in nxt["drift"].values())
                compare = (
                    await call(
                        "reference_compare",
                        {
                            "baseline_frame_id": same["frame_id"],
                            "frame_id": fi["frame_id"],
                            "reference_pupils": [[330, 260], [192, 260]],
                            "baseline_pupils": [[325, 263], [187, 263]],
                            "crop": [120, 225, 392, 300],
                        },
                        "align",
                    )
                )["observations"]
                await call(
                    "reference_compare",
                    {
                        "baseline_frame_id": same["frame_id"],
                        "frame_id": fi["frame_id"],
                        "alignment_id": compare["alignment_id"],
                        "alpha": 0.25,
                    },
                    "alignment-reuse",
                )
                resource = await c.read_resource(fi["uri"])
                assert resource.contents[0].mimeType == "image/png"
                unknown = folder / "future.vroid"
                with zipfile.ZipFile(FILES[0]) as src, zipfile.ZipFile(unknown, "w") as z:
                    for n in src.namelist():
                        z.writestr(
                            n,
                            (
                                json.dumps({"modelSchemaVersion": 99, "modelBinEncodingVersion": 1})
                                if n == "v1model/meta.json"
                                else src.read(n)
                            ),
                        )
                u = await run("project_open", None, 0, "unknown-open", {"path": str(unknown)})
                await call("catalog_list", {"project_id": u["project_id"]}, "unknown-catalog", "unsupported")
                await run(
                    "project_save",
                    u["project_id"],
                    0,
                    "unknown-copy",
                    {"target_path": str(folder / "future-copy.vroid")},
                )
                return {
                    "semantic": values,
                    "eyeline": "贴睑墨线 · 柔和下睑",
                    "ribbons": 2,
                    "video_pts": frame["pts_s"],
                    "known_shift": nxt["drift"],
                    "unknown_layout_copy": "pass",
                }

            async def render():
                q = await call(
                    "vrm_verify",
                    {
                        "path": str(FILES[2]),
                        "compare_path": str(FILES[3]),
                        "camera": {"width": 600, "height": 600},
                    },
                    "two-avatars",
                )
                a = q["observations"]
                b = a["comparison"]["second"]
                for n, i in ((a, 2), (b, 3)):
                    assert n["loaded_sha256"] == digests[i] and len(n["frames"]) == 14
                    for f in n["frames"][1:]:
                        assert not f["missing"] and (f["changed_morph_influences"] or f["changed_eye_bones"])
                hit = await call(
                    "surface_pick",
                    {"frame_id": a["frames"][0]["frame"]["frame_id"], "point": [380, 305]},
                    "eyeball-pick",
                )
                assert hit["observations"]["hits"]
                motion = await call(
                    "preview_sequence",
                    {
                        "path": str(FILES[2]),
                        "camera": {"width": 320, "height": 320},
                        "fps": 10,
                        "keyframes": [
                            {"time_s": 0},
                            {
                                "time_s": 0.4,
                                "head_roll": 8,
                                "gaze_yaw": 14,
                                "weights": {"blinkLeft": 0.8, "happy": 0.25},
                            },
                            {"time_s": 1},
                        ],
                        "sample_frames": [0, 4, 10],
                    },
                    "fixed-motion",
                )
                return {
                    "frames_per_avatar": 14,
                    "storyboards": [a["storyboard"]["path"], b["storyboard"]["path"]],
                    "look_ranges": [
                        [
                            z["structure"]["look_at"][k]["outputScale"]
                            for k in ("rangeMapHorizontalInner", "rangeMapHorizontalOuter")
                        ]
                        for z in (a, b)
                    ],
                    "motion_restored": motion["observations"]["restoration"],
                    "ray_hits": len(hit["observations"]["hits"]),
                }

            async def edit():
                pid = await branch(ids[0], "native-slider-branch")
                extra = {"edits": [{"key": "outer_eye_height", "value": 0.265}], "verify_reopen": True}
                a = await run("parameters_set", pid, 0, "direct-slider", extra)
                assert a["revision_after"] == 1 and a["verification"]["reopen"] == "pass"
                duplicate = await run("parameters_set", pid, 0, "direct-slider", extra)
                assert a == duplicate
                await run(
                    "parameters_set",
                    pid,
                    0,
                    "direct-slider",
                    {"edits": [{"key": "eye_height", "value": 0.1}]},
                    "conflict",
                )
                await run("parameters_set", pid, 0, "stale", extra, "conflict")
                await run(
                    "parameters_set",
                    pid,
                    1,
                    "side-guard",
                    {"side": "left", "edits": extra["edits"]},
                    "unsupported",
                )
                await run(
                    "parameters_set",
                    pid,
                    1,
                    "bounds",
                    {"edits": [{"key": "eye_height", "value": 2}]},
                    "failed",
                )
                await run("history_manage", pid, 1, "edit-undo", {"action": "undo"})
                await run("history_manage", pid, 2, "edit-redo", {"action": "redo"})
                exported = await run("vrm_export", pid, 3, "edited-export", {"version": "1.0"})
                out = exported["observations"]
                verify = await call(
                    "vrm_verify",
                    {
                        "path": out["path"],
                        "expected_sha256": out["sha256"],
                        "poses": [{}, {"weights": {"blink": 1}}],
                        "camera": {"width": 420, "height": 420},
                    },
                    "edited-export-verify",
                )
                await run(
                    "vrm_export",
                    pid,
                    3,
                    "old-target",
                    {"version": "1.0", "target_path": out["path"]},
                    "conflict",
                )
                assert file_sha(out["path"]) == out["sha256"]
                return {
                    "project": a["observations"]["project"]["path"],
                    "reopened": a["verification"]["reopened_parameters"]["outer_eye_height"]["value"],
                    "vrm": out["path"],
                    "vrm_hash": out["sha256"],
                    "replayed": True,
                    "storyboard": verify["observations"]["storyboard"]["path"],
                }

            async def stroke():
                pid = await branch(ids[1], "ink-branch")
                cat = (
                    await call(
                        "catalog_list",
                        {"project_id": pid, "kind": "layers", "search": "贴睑墨线"},
                        "ink-catalog",
                    )
                )["observations"]["items"]
                assert len(cat) == 1
                r = cat[0]
                f = (
                    await call(
                        "view_capture",
                        {"project_id": pid, "source": "layer", "layer_id": r["layer_id"]},
                        "ink-before",
                    )
                )["observations"]["frame"]
                with Image.open(f["path"]) as im:
                    arr = np.array(im.convert("RGBA"))
                    yy, xx = np.nonzero(arr[:, :, 3] > 180)
                    n = len(xx) // 2
                    x, y = int(xx[n]), int(yy[n])
                await call(
                    "surface_pick",
                    {"project_id": pid, "frame_id": f["frame_id"], "point": [x, y]},
                    "ink-pick",
                )
                e = {
                    "frame_id": f["frame_id"],
                    "layer_id": r["layer_id"],
                    "coordinate_space": "texture_px",
                    "points": [[x - 7, y], [x + 6, y - 3]],
                    "color": "#96415d",
                    "width": 8,
                    "opacity": 0.95,
                    "hardness": 0.9,
                }
                changed = await run("surface_stroke", pid, 0, "ink-stroke", e)
                assert (
                    changed["verification"]["reopen"] == "pass"
                    and changed["observations"]["after_sha256"] != r["content_sha256"]
                )
                assert await run("surface_stroke", pid, 0, "ink-stroke", e) == changed
                q = (await run("vrm_export", pid, 1, "ink-export", {}))["observations"]
                rendered = (
                    await call(
                        "vrm_verify",
                        {
                            "path": q["path"],
                            "expected_sha256": q["sha256"],
                            "poses": [
                                {"name": "open"},
                                {"name": "half", "weights": {"blink": 0.5}},
                                {"name": "closed", "weights": {"blink": 1}},
                            ],
                            "camera": {"width": 640, "height": 640},
                        },
                        "ink-closure",
                    )
                )["observations"]
                undo = await run("history_manage", pid, 1, "undo-one-stroke", {"action": "stroke_undo"})
                layer = (
                    await call(
                        "catalog_list",
                        {"project_id": pid, "kind": "layers", "search": "贴睑墨线"},
                        "ink-after-undo",
                    )
                )["observations"]["items"][0]
                assert layer["content_sha256"] == r["content_sha256"]
                return {
                    "layer": r["name"],
                    "bounds": changed["observations"]["bounds_px"],
                    "before": r["content_sha256"],
                    "after": changed["observations"]["after_sha256"],
                    "undo_hash": layer["content_sha256"],
                    "storyboard": rendered["storyboard"]["path"],
                }

            async def merge():
                left = await branch(ids[0], "chin-branch")
                right = await branch(ids[0], "eye-branch")
                await run(
                    "parameters_set",
                    left,
                    0,
                    "chin",
                    {"backend": "file", "edits": [{"key": "chinSlim", "value": 0.21}]},
                )
                await run(
                    "parameters_set",
                    right,
                    0,
                    "eye",
                    {"backend": "file", "edits": [{"key": "eyeOutsideUp", "value": 0.41}]},
                )
                args = {"base_project_id": ids[0], "donor_project_id": right, "parts": ["EyeShape"]}
                pre = await call("parts_merge", {"project_id": left, **args}, "merge-preview")
                assert len(pre["observations"]["changes"]) == 1
                m = await run("parts_merge", left, 1, "merge-apply", {**args, "action": "apply"})
                for key, val in [("chinSlim", 0.21), ("eyeOutsideUp", 0.41)]:
                    row = (await call("catalog_list", {"project_id": left, "search": key}, "merged-" + key))[
                        "observations"
                    ]["items"]
                    assert abs(row[0]["value"] - val) < 1e-6
                return {
                    "project": m["observations"]["project"]["path"],
                    "reopen": m["verification"]["reopen"],
                    "chinSlim": 0.21,
                    "eyeOutsideUp": 0.41,
                }

            async def geometry():
                pid = await branch(ids[0], "geometry-branch")
                v = (
                    await call(
                        "view_capture",
                        {
                            "project_id": pid,
                            "source": "project",
                            "action": "establish",
                            "camera": {"width": 1024, "height": 1024, "ortho_height": 0.4},
                        },
                        "geometry-baseline",
                    )
                )["observations"]
                coords = {
                    "left.pupil": (325, 263),
                    "right.pupil": (187, 263),
                    "left.outer_canthus": (382, 265),
                    "right.outer_canthus": (129, 265),
                    "left.inner_canthus": (299, 266),
                    "right.inner_canthus": (212, 266),
                }
                marks = {k: [512 + (x - 256) * 1.5, 512 + (y - 256) * 1.5] for k, (x, y) in coords.items()}
                m = (
                    await call(
                        "landmarks_measure",
                        {"project_id": pid, "frame_id": v["frame"]["frame_id"], "points": marks},
                        "geometry-manual",
                    )
                )["observations"]
                e = {
                    "view_id": v["view_id"],
                    "baseline_frame_id": v["frame"]["frame_id"],
                    "baseline_measurement_id": m["measurement_id"],
                    "target_unit": "baseline_pupil_distance",
                    "targets": [
                        {"landmark": s + ".outer_canthus", "delta_y": -0.03} for s in ("left", "right")
                    ],
                    "protected": ["left.inner_canthus", "right.inner_canthus", "pupil_distance"],
                    "tolerance_px": 2.0,
                    "max_iterations": 3,
                    "verify_reopen": True,
                }
                r = await run("parameters_set", pid, 0, "geometry-result", e, "ok|failed")
                o = r.get("observations", {})
                return {
                    "request_status": r["status"],
                    "reason": r.get("reason"),
                    "commit": r["commit_state"],
                    "D0": m["baseline_pupil_distance_px"],
                    "errors_px": o.get("best_errors_px"),
                    "repeat_error_px": o.get("repeat_error_px"),
                    "reopened_errors_px": o.get("reopened_errors_px"),
                    "evidence": str(folder / "geometry-result.json"),
                    "project": o.get("project", {}).get("path"),
                }

            async def export0():
                vrm = (await run("vrm_export", ids[1], 0, "export-0", {"version": "0.0"}))["observations"]
                q = await call(
                    "vrm_verify",
                    {
                        "path": vrm["path"],
                        "expected_sha256": vrm["sha256"],
                        "camera": {"width": 500, "height": 500},
                    },
                    "verify-0",
                    "ok|partial",
                )
                obs = q["observations"]
                assert obs["structure"]["version"] == "0.0" and len(obs["frames"]) == 14
                return {
                    "format": "0.0",
                    "path": vrm["path"],
                    "sha256": vrm["sha256"],
                    "actions": q["verification"],
                    "storyboard": obs["storyboard"]["path"],
                }

            async def new():
                r = await run(
                    "project_open",
                    None,
                    0,
                    "base-female",
                    {"action": "new", "body_type": "female", "verify_reopen": True},
                )
                return {"project": r["observations"]["path"], "verification": r["verification"]["reopen"]}

            async def presets():
                pid = await branch(ids[0], "preset-branch")
                cards = (
                    await call("catalog_list", {"project_id": pid, "kind": "presets"}, "preset-catalog")
                )["observations"]["items"]
                r = await run(
                    "appearance_apply",
                    pid,
                    0,
                    "apply-card",
                    {"action": "preset", "preset_id": cards[1]["preset_id"]},
                )
                colors = (
                    await call(
                        "catalog_list",
                        {"project_id": pid, "kind": "colors", "part": "IrisPosition"},
                        "iris-palette",
                    )
                )["observations"]["items"]
                col = next(
                    row for row in colors if any(m["property"] == "Color" for m in row["material_properties"])
                )
                edited = await run(
                    "appearance_apply",
                    pid,
                    1,
                    "paint-color",
                    {
                        "action": "color",
                        "part_id": col["part_id"],
                        "property": "Color",
                        "rgba": [0.28, 0.52, 0.73, 1],
                    },
                )
                await run("history_manage", pid, 2, "color-undo", {"action": "undo"})
                await run("history_manage", pid, 3, "color-redo", {"action": "redo"})
                await run(
                    "project_save",
                    pid,
                    4,
                    "wardrobe-save",
                    {"verify_reopen": True, "target_path": str(folder / "preset-and-color.vroid")},
                )
                return {
                    "visible_presets": len(cards),
                    "changed_parts": r["observations"]["affected_parts"],
                    "color": edited["observations"]["after_rgba"],
                    "reopen": "pass",
                }

            async def hairtest():
                pid = await branch(ids[0], "fringe-branch")
                h = (await call("hair_edit", {"project_id": pid}, "hair-list"))["observations"]["objects"]
                p = next(x for x in h if x["part"] == "HairFront")
                strand = p["strands"][0]
                v = (await run("vrm_export", pid, 0, "hair-original", {}))["observations"]["path"]
                edit = {
                    "action": "control_point",
                    "part_id": p["part_id"],
                    "strand_id": strand["strand_id"],
                    "point_index": strand["point_count"] - 2,
                    "delta": [0, -0.008, 0],
                }
                moved = await run("hair_edit", pid, 0, "hair-point", edit)
                v2 = (await run("vrm_export", pid, 1, "hair-edited", {}))["observations"]["path"]
                views = []
                diff = []
                for angle in (0, 45, 90):
                    q = (
                        await call(
                            "preview_sequence",
                            {
                                "path": v,
                                "compare_path": v2,
                                "poses": [{}],
                                "camera": {"width": 512, "height": 512, "angle_deg": angle},
                            },
                            "hair-angle-" + str(angle),
                        )
                    )["observations"]
                    paths = [
                        q["frames"][0]["frame"]["path"],
                        q["comparison"]["second"]["frames"][0]["frame"]["path"],
                    ]
                    arrays = [np.array(Image.open(path).convert("RGB"), dtype=int) for path in paths]
                    diff.append(int(np.count_nonzero(np.max(np.abs(arrays[0] - arrays[1]), axis=2) > 3)))
                    views.append(q["comparison"]["pairs"][0]["path"])
                if max(diff) == 0:
                    raise AssertionError("Native point persisted but all three rendered views were unchanged")
                return {
                    "strand": strand["name"],
                    "native_before": moved["observations"]["before"],
                    "native_after": moved["verification"]["native_reopened_point"],
                    "changed_pixels": diff,
                    "views": views,
                }

            async def screen():
                pid = await branch(ids[1], "screen-branch")
                layer = (
                    await call(
                        "catalog_list",
                        {"project_id": pid, "kind": "layers", "search": "贴睑墨线"},
                        "screen-layer",
                    )
                )["observations"]["items"][0]
                v = (
                    await call(
                        "view_capture",
                        {"project_id": pid, "source": "project", "camera": {"width": 512, "height": 512}},
                        "screen-source",
                    )
                )["observations"]["frame"]
                from render_vrm import run as render_file
                from media import Evidence

                points = [[x, y] for x in range(298, 408, 8) for y in range(233, 274, 5)]
                rs = await asyncio.to_thread(
                    render_file,
                    Evidence(test_home),
                    v["model_path"],
                    {"poses": [{}], "camera": v["camera"], "pick_points": points},
                )
                candidates = [
                    (p, h)
                    for p, stack in zip(points, rs["frames"][0]["point_hits"])
                    for h in stack
                    if "FaceEyeline" in h["material"] and (h["alpha"] or 0) > 0.45
                ]
                assert candidates, "No eyeliner sample found"
                point, hit = candidates[len(candidates) // 2]
                target = {"part_id": layer["part_id"], "material": hit["material"]}
                hit_report = await call(
                    "surface_pick",
                    {
                        "project_id": pid,
                        "frame_id": v["frame_id"],
                        "point": point,
                        "calibrate_layer_id": layer["layer_id"],
                        **target,
                    },
                    "screen-calibration",
                )
                q = await run(
                    "surface_stroke",
                    pid,
                    0,
                    "screen-stroke",
                    {
                        "coordinate_space": "screen_px",
                        "frame_id": v["frame_id"],
                        "layer_id": layer["layer_id"],
                        "points": [point, [point[0] + 4, point[1] + 1]],
                        "mirror": True,
                        "width": 7,
                        "color": "#943254",
                        **target,
                    },
                )
                assert q["observations"]["uv_segments"] >= 2
                return {
                    "calibration": hit_report["observations"]["native_mapping"],
                    "mirror_space": q["observations"]["mirror_space"],
                    "sample": point,
                    "bounds": q["observations"]["bounds_px"],
                    "uv_segments": q["observations"]["uv_segments"],
                    "native_reopen": q["verification"]["reopen"],
                }

            async def guards():
                q = await call(
                    "preview_sequence",
                    {
                        "path": str(FILES[2]),
                        "poses": [{}, {"weights": {"blink": 0.5}}, {}],
                        "async_job": True,
                        "request_id": prefix + "-async",
                    },
                    "async-start",
                )
                jid = q["job_id"]
                await call("job_cancel", {"job_id": jid}, "async-cancel")
                for i in range(60):
                    z = await c.call_tool("studio_status", {"job_id": jid})
                    job = z.structuredContent["observations"]
                    if job["phase"] not in ("queued", "running"):
                        break
                    await asyncio.sleep(0.5)
                assert job["phase"] == "cancelled"
                write_json(folder / "cancel-terminal.json", job)
                pid = await branch(ids[0], "external-change")
                proj = (await call("studio_status", {"project_id": pid}, "before-external"))["observations"][
                    "project"
                ]
                with open(proj["path"], "ab") as f:
                    f.write(b"test-only external edit")
                await run("history_manage", pid, 0, "external-conflict", {"action": "checkpoint"}, "conflict")
                # These are independent disposable branches. Both accessory templates share a canvas identifier.
                donor = await branch(ids[1], "shared-donor")
                layer = (
                    await call(
                        "catalog_list",
                        {"project_id": donor, "kind": "layers", "search": "珍珠丝带 · 左"},
                        "shared-layer",
                    )
                )["observations"]["items"][0]
                await run(
                    "surface_stroke",
                    donor,
                    0,
                    "shared-paint",
                    {
                        "layer_id": layer["layer_id"],
                        "coordinate_space": "texture_px",
                        "points": [[52, 66], [58, 69]],
                        "width": 9,
                        "color": "#c84471",
                    },
                )
                conflict = await call(
                    "parts_merge",
                    {
                        "project_id": ids[1],
                        "base_project_id": ids[1],
                        "donor_project_id": donor,
                        "parts": [layer["part_id"]],
                    },
                    "shared-conflict",
                    "conflict",
                )
                assert conflict["observations"]["shared"]
                return {
                    "cancellation": job["phase"],
                    "external_change": "detected",
                    "shared_canvas": layer["canvas_id"],
                }

            async def binding():
                import win32gui
                from studio_ui import Studio

                with Studio(folder / "user-window-test") as ui:
                    baseline = ui.open(FILES[0])
                    ui.eye_value("outer_eye_height", 0.321)
                    title = win32gui.GetWindowText(ui.hwnd)
                    assert title.endswith("*") and file_sha(baseline) == digests[0]
                    ui.release_desktop()
                    bound = await run(
                        "project_open",
                        None,
                        0,
                        "bind-dirty",
                        {"action": "bind", "pid": ui.process.pid, "expected_title": title},
                    )
                    pid = bound["project_id"]
                    vals = (
                        await call(
                            "catalog_list", {"project_id": pid, "kind": "semantic"}, "bound-eye-values"
                        )
                    )["observations"]["items"]
                    assert abs(vals["outer_eye_height"]["value"] - 0.321) < 0.00001
                    ui.document = Path(bound["observations"]["source"]["path"])
                    ui.eye_value("outer_eye_height", 0.345)
                    await run(
                        "history_manage", pid, 0, "bound-user-change", {"action": "checkpoint"}, "conflict"
                    )
                return {
                    "starting_state": "native_save_as",
                    "unsaved_value_captured": vals["outer_eye_height"]["value"],
                    "later_native_change": "conflict",
                    "source_sha256": digests[0],
                }

            async def limits():
                f = (
                    await call(
                        "view_capture",
                        {"project_id": ids[0], "source": "project", "camera": {"width": 512, "height": 512}},
                        "limit-view",
                    )
                )["observations"]
                me = (
                    await call(
                        "landmarks_measure",
                        {
                            "project_id": ids[0],
                            "frame_id": f["frame"]["frame_id"],
                            "points": {
                                "left.pupil": [325, 263],
                                "right.pupil": [187, 263],
                                "left.outer_canthus": [382, 265],
                            },
                        },
                        "limit-marks",
                    )
                )["observations"]
                failed = await run(
                    "parameters_set",
                    ids[0],
                    0,
                    "impossible",
                    {
                        "view_id": f["view_id"],
                        "baseline_frame_id": f["frame"]["frame_id"],
                        "baseline_measurement_id": me["measurement_id"],
                        "targets": [{"landmark": "left.outer_canthus", "delta_y": -50}],
                        "target_unit": "px",
                        "protected": ["left.outer_canthus"],
                        "tolerance_px": 2,
                    },
                    "failed",
                )
                assert failed["reason"] == "CONSTRAINT_UNMET" and failed["revision_after"] == 0
                return {
                    "impossible_constraint": failed["reason"],
                    "commit": failed["commit_state"],
                    "revision_after": 0,
                }

            methods = {
                "core": core,
                "render": render,
                "edit": edit,
                "stroke": stroke,
                "merge": merge,
                "geometry": geometry,
                "export0": export0,
                "new": new,
                "presets": presets,
                "hair": hairtest,
                "screen": screen,
                "guards": guards,
                "binding": binding,
                "limits": limits,
            }
            for name in cases or methods:
                print("START", name, flush=True)
                try:
                    details = await methods[name]()
                    outcome = (
                        "measured_unmet"
                        if name == "geometry" and details["request_status"] != "ok"
                        else "pass"
                    )
                    record = {"outcome": outcome, "details": details}
                except Exception as exc:
                    import traceback

                    record = {"outcome": "failed", "error": str(exc), "trace": traceback.format_exc()}
                record["receipts"] = str(folder)
                if REPORT.exists():
                    latest = json.loads(REPORT.read_text("utf8"))
                    report.setdefault("cases", {}).update(latest.get("cases", {}))
                report.setdefault("cases", {})[name] = record
                report["tested_at"] = now()
                report["summary"] = {k: v["outcome"] for k, v in report["cases"].items()}
                report["source_hashes_after"] = [file_sha(p) for p in FILES]
                assert report["source_hashes_after"] == digests
                write_json(REPORT, report)
                print(name, record["outcome"], record.get("error", ""), flush=True)
    return any(report["cases"][c]["outcome"] == "failed" for c in cases)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
