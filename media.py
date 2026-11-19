"""Original-pixel evidence, locked two-pupil alignment and repeatable landmark measurements."""

from pathlib import Path
import io
import json
import math
import re
import subprocess

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps

from native_file import file_sha, number, require
from storage import as_file, now, uid, write_json


class Evidence:
    def __init__(self, root):
        self.root = Path(root)
        self.index = self.root / "evidence"
        self.index.mkdir(exist_ok=True)

    def record(self, prefix, obj):
        key = uid(prefix)
        write_json(self.index / (key + ".json"), obj)
        return key

    def get(self, key, prefix):
        require(
            isinstance(key, str) and re.fullmatch(prefix + r"-[0-9a-f]{16}", key),
            "INVALID_ID",
            f"Expected an existing {prefix} ID",
        )
        return json.loads((self.index / (key + ".json")).read_text("utf8"))

    def frame(self, im, source, state=None, animation=None, **details):
        folder = Path(state["folder"]) / "evidence" if state else self.index
        key = uid("frame")
        path = folder / (key + ".png")
        if animation:
            im.save(
                path, "PNG", save_all=True, append_images=animation, duration=700, loop=0, disposal=0, blend=0
            )
        else:
            im.save(path, "PNG")
        info = {
            "frame_id": key,
            "uri": "vroid://evidence/" + key,
            "path": str(path),
            "sha256": file_sha(path),
            "size": list(im.size),
            "origin": "top_left",
            "source": source,
            "created": now(),
            "project_id": state["project_id"] if state else None,
            "revision": state["revision"] if state else None,
            **details,
        }
        write_json(self.index / (key + ".json"), info)
        if state:
            write_json(folder / (key + ".json"), {**info, "path": path.name})
        return info

    def read(self, key):
        info = self.get(key, "frame")
        require(file_sha(info["path"]) == info["sha256"], "FRAME_CHANGED", key, "conflict")
        with Image.open(info["path"]) as im:
            return info, im.convert("RGB")

    def import_frame(self, args, state):
        path = as_file(args["path"])
        meta = {"input_path": str(path), "input_sha256": file_sha(path)}
        if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
            with Image.open(path) as img:
                im = ImageOps.exif_transpose(img).convert("RGB")
            source = "reference_image"
        else:
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_frames",
                    "-show_entries",
                    "frame=best_effort_timestamp_time",
                    "-of",
                    "json",
                    str(path),
                ],
                capture_output=True,
                check=True,
                timeout=90,
            )
            frames = json.loads(probe.stdout)["frames"]
            require(frames, "VIDEO_HAS_NO_FRAMES", str(path))
            if "time_s" in args:
                t = number(args["time_s"], 0)
                times = [
                    (i, float(f["best_effort_timestamp_time"]))
                    for i, f in enumerate(frames)
                    if "best_effort_timestamp_time" in f
                ]
                require(times, "VIDEO_PTS_UNAVAILABLE", str(path))
                i = min(times, key=lambda it: abs(it[1] - t))[0]
            else:
                i = args.get("frame_number", 0)
            require(type(i) is int and 0 <= i < len(frames), "FRAME_OUT_OF_RANGE", str(i))
            raw = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(path),
                    "-map",
                    "0:v:0",
                    "-vf",
                    f"select=eq(n\\,{i})",
                    "-fps_mode",
                    "vfr",
                    "-frames:v",
                    "1",
                    "-c:v",
                    "png",
                    "-f",
                    "image2pipe",
                    "-",
                ],
                capture_output=True,
                check=True,
                timeout=120,
            ).stdout
            im = Image.open(io.BytesIO(raw)).convert("RGB")
            meta.update(frame_number=i, pts_s=float(frames[i]["best_effort_timestamp_time"]))
            source = "video_frame"
        return self.frame(im, source, state, **meta)

    def compare(self, a, state):
        base, target = self.read(a["baseline_frame_id"])
        ref, image = self.read(a["frame_id"])
        if a.get("alignment_id"):
            alignment = self.get(a["alignment_id"], "align")
            require(
                alignment["target_size"] == list(target.size)
                and alignment["source_size"] == list(image.size)
                and alignment["baseline_frame_id"] == base["frame_id"],
                "ALIGNMENT_BASIS_CHANGED",
                "Use the same baseline frame and source pixel grid",
                "conflict",
            )
            mat, aid = np.array(alignment["matrix"]), a["alignment_id"]
        else:
            if a.get("reference_pupils") is not None:
                src = np.array([xy(x, image.size) for x in a["reference_pupils"]])
                dst = np.array([xy(x, target.size) for x in a["baseline_pupils"]])
                require(
                    src.shape == dst.shape == (2, 2), "PUPIL_PAIR_REQUIRED", "Use character left then right"
                )
                u, v = src[1] - src[0], dst[1] - dst[0]
                denom = np.dot(u, u)
                require(denom > 1 and np.dot(v, v) > 1, "COINCIDENT_PUPILS", "Pupils must be distinct")
                cos, sin = np.dot(u, v) / denom, (u[0] * v[1] - u[1] * v[0]) / denom
                rot = np.array([[cos, -sin], [sin, cos]])
                mat = np.column_stack((rot, dst[0] - rot @ src[0]))
            else:
                require(image.size == target.size, "ALIGNMENT_REQUIRED", "Supply two pairs of pupil anchors")
                mat = np.array([[1.0, 0, 0], [0, 1.0, 0]])
            alignment = {
                "baseline_frame_id": base["frame_id"],
                "reference_frame_id": ref["frame_id"],
                "source_size": list(image.size),
                "target_size": list(target.size),
                "matrix": mat.tolist(),
                "reference_pupils": a.get("reference_pupils"),
                "baseline_pupils": a.get("baseline_pupils"),
            }
            aid = self.record("align", alignment)
        aligned = Image.fromarray(cv2.warpAffine(np.asarray(image), mat, target.size, flags=cv2.INTER_LINEAR))
        alpha = number(a.get("alpha", 0.5), 0, 1)
        both = Image.new("RGB", (target.width * 2, target.height))
        both.paste(target)
        both.paste(aligned, (target.width, 0))
        result = {
            k: self.frame(im, k, state, alignment_id=aid)
            for k, im in (
                ("aligned", aligned),
                ("side_by_side", both),
                ("overlay", Image.blend(target, aligned, alpha)),
            )
        }
        result["original"] = base
        result["switch"] = self.frame(
            target,
            "original_aligned_switch",
            state,
            animation=[aligned],
            alignment_id=aid,
            frame_duration_ms=700,
            inputs=[base["frame_id"], ref["frame_id"]],
        )
        # The two original-size frames can also be switched at their exact pixel coordinates.
        if "crop" in a:
            x0, y0, x1, y1 = a["crop"]
            require(
                0 <= x0 < x1 <= target.width and 0 <= y0 < y1 <= target.height, "BAD_CROP", str(a["crop"])
            )
            result["crop"] = self.frame(
                aligned.crop((x0, y0, x1, y1)),
                "aligned_crop",
                state,
                to_baseline=[[1, 0, x0], [0, 1, y0]],
                alignment_id=aid,
            )
        basis = (
            "external or uncalibrated"
            if not base.get("camera") or not ref.get("camera")
            else ("same" if base["camera"] == ref["camera"] else "camera changed")
        )
        return {
            "alignment_id": aid,
            **alignment,
            "alpha": alpha,
            "camera_comparability": basis,
            "frames": result,
        }


def xy(p, size):
    require(isinstance(p, (list, tuple)) and len(p) == 2, "BAD_POINT", "Expected [x,y]")
    return [number(p[0], 0, size[0] - 1), number(p[1], 0, size[1] - 1)]


def dist(p, q):
    return math.dist(p, q)


def locate_points(old, new, marks):
    old = cv2.cvtColor(np.asarray(old), cv2.COLOR_RGB2GRAY)
    new = cv2.cvtColor(np.asarray(new), cv2.COLOR_RGB2GRAY)
    mapped = {}
    for name, spec in marks.items():
        if not spec.get("xy"):
            mapped[name] = dict(spec)
            continue
        p0 = np.array([[spec["xy"]]], np.float32)
        opt = dict(winSize=(21, 21), maxLevel=3)
        p1, st, _ = cv2.calcOpticalFlowPyrLK(old, new, p0, None, **opt)
        back, st2, _ = cv2.calcOpticalFlowPyrLK(new, old, p1, None, **opt)
        error = float(np.linalg.norm(back - p0))
        point = p1.reshape(2).tolist()
        good = bool(
            st[0, 0]
            and st2[0, 0]
            and error <= 1.0
            and 0 <= point[0] < new.shape[1]
            and 0 <= point[1] < new.shape[0]
        )
        mapped[name] = {
            "xy": point if good else None,
            "visible": good,
            "method": "forward_backward_LK",
            "tracking_error_px": round(error, 4),
            "reason": None if good else "tracking_failed",
        }
    return mapped


def measure(ev, a, state):
    frame, image = ev.read(a["frame_id"])
    base = ev.get(a["baseline_measurement_id"], "measure") if a.get("baseline_measurement_id") else None
    if base:
        bf, old = ev.read(base["frame_id"])
        require(
            old.size == image.size and bf.get("view_id") == frame.get("view_id"),
            "VIEW_CHANGED",
            "Source size or view_id differs",
            "conflict",
        )
    marks = locate_points(old, image, base["points"]) if base and a.get("track", True) else {}
    for k, v in a.get("points", {}).items():
        p = v.get("xy") if isinstance(v, dict) else v
        visible = p is not None and (not isinstance(v, dict) or v.get("visible", True))
        marks[k] = {
            "xy": xy(p, image.size) if visible else None,
            "visible": visible,
            "method": "manual",
            "reason": None if visible else v.get("reason", "occluded") if isinstance(v, dict) else "occluded",
        }
    pos = {k: s["xy"] for k, s in marks.items() if s.get("visible")}

    def distance(a, b):
        return dist(pos[a], pos[b]) if a in pos and b in pos else None

    metrics = {
        "pupil_distance": distance("left.pupil", "right.pupil"),
        "inner_canthus_distance": distance("left.inner_canthus", "right.inner_canthus"),
        "lip_width": distance("left.mouth_corner", "right.mouth_corner"),
    }
    D = base["baseline_pupil_distance_px"] if base else metrics["pupil_distance"]
    if D is not None:
        require(D > 0, "COINCIDENT_PUPILS", "Baseline pupil distance must be positive")
    for side in ("left", "right"):
        names = [side + "." + k for k in ("inner_canthus", "outer_canthus", "upper_lid", "lower_lid")]
        width = distance(*names[:2])
        height = None
        if width and all(n in pos for n in names):
            i, o, u, l = [np.array(pos[n]) for n in names]
            axis = (o - i) / width
            if max(abs((p - (i + o) / 2) @ axis) for p in (u, l)) <= max(2.0, 0.05 * width):
                height = abs((l - u) @ np.array([-axis[1], axis[0]]))
        metrics.update({side + ".eye_width": width, side + ".eye_height": height})
    contour = a.get("skin_contour")
    if contour and all(k in pos for k in ("left.mouth_corner", "right.mouth_corner", "chin")):
        ring = [xy(p, image.size) for p in contour]
        y0 = (pos["left.mouth_corner"][1] + pos["right.mouth_corner"][1]) / 2
        prev = None
        for n, f in enumerate((0, 0.25, 0.5, 0.75)):
            y = y0 + (pos["chin"][1] - y0) * f
            xs = [
                p[0] + (q[0] - p[0]) * (y - p[1]) / (q[1] - p[1])
                for p, q in zip(ring, ring[1:] + ring[:1])
                if min(p[1], q[1]) <= y < max(p[1], q[1])
            ]
            width = max(xs) - min(xs) if len(xs) == 2 else None
            metrics[f"face_width_{n*25}"] = width
            if n:
                metrics[f"narrowing_{n*25}"] = (
                    prev - width if prev is not None and width is not None else None
                )
            prev = width
    drift = {}
    if base:
        for k, p in pos.items():
            q = base["points"].get(k, {}).get("xy")
            if q:
                d = dist(p, q)
                drift[k] = {
                    "dx": p[0] - q[0],
                    "dy": p[1] - q[1],
                    "px": d,
                    "relative_to_D0": d / D if D else None,
                }
    annotated = image.copy()
    draw = ImageDraw.Draw(annotated)
    for k, (x, y) in pos.items():
        draw.ellipse((x - 3, y - 3, x + 3, y + 3), outline="cyan", width=2)
        draw.text((x + 4, y + 2), k, fill="white", stroke_fill="black", stroke_width=1)
    result = {
        "frame_id": frame["frame_id"],
        "points": marks,
        "skin_contour": contour,
        "baseline_pupil_distance_px": D,
        "metrics": {
            k: {"px": v, "relative_to_D0": v / D if D and v is not None else None} for k, v in metrics.items()
        },
        "eye_aspect_ratio": {
            s: metrics[s + ".eye_width"] / metrics[s + ".eye_height"] if metrics[s + ".eye_height"] else None
            for s in ("left", "right")
        },
        "drift": drift,
        "baseline_measurement_id": a.get("baseline_measurement_id"),
        "annotated": ev.frame(annotated, "landmarks", state, original=frame["frame_id"]),
    }
    if base:
        result["delta_px"] = {
            k: v - base["metrics"][k]["px"]
            for k, v in metrics.items()
            if v is not None and base["metrics"].get(k, {}).get("px") is not None
        }
    result["measurement_id"] = ev.record("measure", result)
    return result
