"""Parse VRM 0/1 and render exactly those bytes through a local Three.js scene."""

import base64
import io
import json
import math
import os
import struct
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

from native_file import require, number, sha
from storage import as_file

VIEWER = Path(__file__).with_name("viewer").resolve()
LEGACY = {
    "blink_l": "blinkLeft",
    "blink_r": "blinkRight",
    "a": "aa",
    "i": "ih",
    "u": "ou",
    "e": "ee",
    "o": "oh",
    "joy": "happy",
    "fun": "relaxed",
    "sorrow": "sad",
    "lookleft": "lookLeft",
    "lookright": "lookRight",
    "lookup": "lookUp",
    "lookdown": "lookDown",
}
ANGLES = ("head_yaw", "head_pitch", "head_roll", "gaze_yaw", "gaze_pitch")


def inspect(blob):
    magic, v, size = struct.unpack_from("<4sII", blob)
    require((magic, v, size) == (b"glTF", 2, len(blob)), "INVALID_GLB", "Incomplete or invalid GLB header")
    offset, chunks = 12, []
    while offset < size:
        n, tag = struct.unpack_from("<I4s", blob, offset)
        offset += 8
        require(n % 4 == 0 and offset + n <= size, "INVALID_GLB_CHUNK", str(offset))
        chunks.append((tag, offset, n))
        offset += n
    require(chunks and chunks[0][0] == b"JSON", "INVALID_GLB_JSON", "First chunk must be JSON")
    _, i, n = chunks[0]
    gltf = json.loads(blob[i : i + n])
    ext = gltf.get("extensions", {})
    modern = ext.get("VRMC_vrm")
    if modern:
        version = modern["specVersion"]
        meta = modern.get("meta", {})
        bones = modern["humanoid"]["humanBones"]
        look = modern.get("lookAt", {})
        bindings = {}
        for group, entries in modern.get("expressions", {}).items():
            for k, e in entries.items():
                bindings[k] = {
                    "morph": len(e.get("morphTargetBinds", [])),
                    "material": len(e.get("materialColorBinds", [])),
                    "texture": len(e.get("textureTransformBinds", [])),
                    "binary": e.get("isBinary", False),
                    "group": group,
                    "overrides": {k: v for k, v in e.items() if k.startswith("override")},
                }
    else:
        old = ext.get("VRM")
        require(old is not None, "NOT_VRM", "No supported VRM extension")
        version = "0.0"
        meta = old.get("meta", {})
        bones = {b["bone"]: {"node": b["node"]} for b in old["humanoid"]["humanBones"]}
        fp = old.get("firstPerson", {})
        look = {"type": fp.get("lookAtTypeName"), **{k: v for k, v in fp.items() if "lookAt" in k}}
        bindings = {}
        for e in old.get("blendShapeMaster", {}).get("blendShapeGroups", []):
            name = e.get("presetName", "unknown")
            k = LEGACY.get(name, name) if name != "unknown" else e.get("name", "unknown")
            bindings[k] = {
                "morph": len(e.get("binds", [])),
                "material": len(e.get("materialValues", [])),
                "binary": e.get("isBinary", False),
                "native_name": name,
            }
    meshes = gltf.get("meshes", [])
    nodes = gltf.get("nodes", [])

    def valid_index(index, array):
        return type(index) is int and 0 <= index < len(array)

    def valid_morph(mesh_id, index):
        return valid_index(mesh_id, meshes) and any(
            valid_index(index, p.get("targets", [])) for p in meshes[mesh_id]["primitives"]
        )

    invalid = []
    if modern:
        for entries in modern.get("expressions", {}).values():
            for name, e in entries.items():
                for bind in e.get("morphTargetBinds", []):
                    node = bind.get("node")
                    if not valid_index(node, nodes) or not valid_morph(
                        nodes[node].get("mesh"), bind.get("index")
                    ):
                        invalid.append(name)
                for bind in e.get("materialColorBinds", []) + e.get("textureTransformBinds", []):
                    if not valid_index(bind.get("material"), gltf.get("materials", [])):
                        invalid.append(name)
    else:
        for e in old.get("blendShapeMaster", {}).get("blendShapeGroups", []):
            if any(not valid_morph(bind.get("mesh"), bind.get("index")) for bind in e.get("binds", [])):
                invalid.append(LEGACY.get(e.get("presetName"), e.get("presetName")))
    required = ("blink", "blinkLeft", "blinkRight", "aa", "ih", "ou", "ee", "oh")
    channels = {
        k: (
            "invalid_reference"
            if k in invalid
            else (
                "bound"
                if any(bindings.get(k, {}).get(t, 0) for t in ("morph", "material", "texture"))
                else "missing"
            )
        )
        for k in required
    }
    head_ok = valid_index(bones.get("head", {}).get("node"), nodes)
    look_type = str(look.get("type", "")).lower()
    gaze_ok = (
        look_type == "bone"
        and all(valid_index(bones.get(k, {}).get("node"), nodes) for k in ("leftEye", "rightEye"))
        or look_type in ("blendshape", "expression")
        and all(bindings.get(k, {}).get("morph", 0) for k in ("lookLeft", "lookRight", "lookUp", "lookDown"))
    )
    checks = {
        "head": "pass" if head_ok else "missing",
        "gaze_rig": "pass" if gaze_ok else "missing",
        "required_expressions": channels,
        "invalid_binding_references": sorted(set(invalid)),
    }
    checks["status"] = (
        "pass"
        if head_ok and gaze_ok and not invalid and all(v == "bound" for v in channels.values())
        else "partial"
    )
    triangles = 0
    for mesh in gltf.get("meshes", []):
        for p in mesh["primitives"]:
            count = gltf["accessors"][p["indices"] if "indices" in p else p["attributes"]["POSITION"]][
                "count"
            ]
            mode = p.get("mode", 4)
            triangles += count // 3 if mode == 4 else max(count - 2, 0) if mode in (5, 6) else 0
    return {
        "sha256": sha(blob),
        "version": version,
        "generator": gltf.get("asset", {}).get("generator"),
        "metadata": meta,
        "look_at": look,
        "expressions": bindings,
        "human_bones": len(bones),
        "head_eyes": {k: bones.get(k) for k in ("head", "leftEye", "rightEye")},
        "meshes": len(gltf.get("meshes", [])),
        "materials": len(gltf.get("materials", [])),
        "textures": len(gltf.get("textures", [])),
        "triangles": triangles,
        "checks": checks,
        "skin_joints": len({j for s in gltf.get("skins", []) for j in s["joints"]}),
    }


def default_poses():
    result = [
        {"name": "open"},
        {"name": "half_closed", "weights": {"blink": 0.5}},
        {"name": "closed", "weights": {"blink": 1}},
    ]
    for name in ("blinkLeft", "blinkRight", "aa", "ih", "ou", "ee", "oh"):
        result.append({"name": name, "weights": {name: 1}})
    for label, key, value in (
        ("lookLeft", "gaze_yaw", 30),
        ("lookRight", "gaze_yaw", -30),
        ("lookUp", "gaze_pitch", 30),
        ("lookDown", "gaze_pitch", -30),
    ):
        result.append({"name": label, key: value})
    return result


def checked_pose(p):
    require(
        set(p) <= set(ANGLES) | {"name", "weights", "time_s"},
        "UNKNOWN_POSE_CHANNEL",
        str(set(p) - set(ANGLES) - {"name", "weights", "time_s"}),
    )
    return {
        **{key: number(p[key], -180, 180) for key in ANGLES if key in p},
        "weights": {k: number(v, 0, 1) for k, v in p.get("weights", {}).items()},
    }


def interpolate(keys, t):
    if t <= keys[0][0]:
        return keys[0][1]
    if t >= keys[-1][0]:
        return keys[-1][1]
    for (t0, a), (t1, b) in zip(keys, keys[1:]):
        if t <= t1:
            w = (t - t0) / (t1 - t0)
            mix = lambda x, y: x + (y - x) * w
            return {
                **{k: mix(a.get(k, 0), b.get(k, 0)) for k in ANGLES},
                "weights": {
                    k: mix(a["weights"].get(k, 0), b["weights"].get(k, 0))
                    for k in a["weights"] | b["weights"]
                },
            }


def samples(a):
    fps = a.get("fps", 30)
    require(type(fps) is int and 1 <= fps <= 120, "INVALID_FPS", str(fps))
    if "keyframes" in a:
        keys = [(number(k["time_s"], 0, 60), checked_pose(k)) for k in a["keyframes"]]
        require(
            keys and all(b[0] > a[0] for a, b in zip(keys, keys[1:])),
            "KEYFRAME_ORDER",
            "Times must strictly increase",
        )
        indices = a.get("sample_frames", [round(t * fps) for t, _ in keys])
        require(
            isinstance(indices, list)
            and indices
            and all(type(i) is int and 0 <= i <= math.ceil(keys[-1][0] * fps) for i in indices),
            "INVALID_SAMPLE_FRAMES",
            "Frame index outside script",
        )
        return [(i, f"frame {i}", interpolate(keys, i / fps)) for i in sorted(set(indices))], fps
    poses = a.get("poses", default_poses())
    require(0 < len(poses) <= 120, "POSE_COUNT", "Expected 1–120 poses")
    return [(i, p.get("name", f"frame {i}"), checked_pose(p)) for i, p in enumerate(poses)], fps


def camera_spec(c):
    allowed = {
        "width",
        "height",
        "ortho_height",
        "angle_deg",
        "center",
        "distance",
        "fov_deg",
        "matrix_world",
        "projection",
    }
    require(set(c) <= allowed, "UNKNOWN_CAMERA_SETTING", str(set(c) - allowed))
    out = {k: v for k, v in c.items() if k not in ("matrix_world", "projection")}
    for k in ("width", "height"):
        x = out.get(k, 768)
        require(type(x) is int and 64 <= x <= 4096, "INVALID_FRAME_SIZE", str(x))
    for k, limits in {
        "ortho_height": (0.005, 20),
        "distance": (0.02, 20),
        "angle_deg": (-360, 360),
        "fov_deg": (1, 160),
    }.items():
        if k in out:
            number(out[k], *limits)
    if "center" in out:
        require(len(out["center"]) == 3, "INVALID_CAMERA_CENTER", str(out["center"]))
        for v in out["center"]:
            number(v)
    return out


def grid(images):
    n = len(images)
    cols = min(4, n)
    w, h = 220, 225
    board = Image.new("RGB", (w * cols, h * math.ceil(n / cols)), "#e9e8ec")
    d = ImageDraw.Draw(board)
    for i, (label, im) in enumerate(images):
        thumb = im.copy()
        thumb.thumbnail((w - 6, h - 25))
        x = (i % cols) * w
        y = (i // cols) * h
        board.paste(thumb, (x + (w - thumb.width) // 2, y + 2))
        d.text((x + 7, y + h - 20), label[:42], fill="#302d35")
    return board


def run(ev, path, args, state=None, stop=None):
    path = as_file(path, ".vrm")
    blob = path.read_bytes()
    info = inspect(blob)
    require(
        not args.get("expected_sha256") or info["sha256"] == args["expected_sha256"].lower(),
        "VRM_HASH_MISMATCH",
        str(path),
        "conflict",
        actual_sha256=info["sha256"],
    )
    if args.get("structure_only"):
        return {
            "path": str(path),
            "structure": info,
            "independent_load": "not_run",
            "visual_quality": "not_run",
        }
    sequence, fps = samples(args)
    spec = camera_spec(args.get("camera", {}))
    edge = os.environ.get("VROID_BROWSER") or next(
        (
            p
            for p in (
                "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
                "C:/Program Files/Google/Chrome/Application/chrome.exe",
            )
            if Path(p).is_file()
        ),
        None,
    )
    origin = "http://127.0.0.1:43219"

    def serve(route):
        url = urlsplit(route.request.url)
        if url.scheme == "blob":
            return route.continue_()
        if url.scheme != "http" or url.netloc != "127.0.0.1:43219":
            return route.abort()
        p = unquote(url.path)
        if p == "/avatar.vrm":
            return route.fulfill(body=blob, content_type="model/gltf-binary")
        file = (VIEWER / (p.lstrip("/") or "index.html")).resolve()
        valid = file.is_relative_to(VIEWER) and (
            file in [VIEWER / "index.html", VIEWER / "scene.js"]
            or file.is_relative_to(VIEWER / "node_modules")
            and file.suffix == ".js"
        )
        if not valid or not file.is_file():
            return route.abort()
        return route.fulfill(
            path=file, content_type="text/html" if file.suffix == ".html" else "text/javascript"
        )

    frames = []
    thumbs = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=edge,
            headless=True,
            args=[
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                "--disable-background-networking",
                "--no-first-run",
                "--no-proxy-server",
            ],
        )
        try:
            page = browser.new_page()
            page.route("**/*", serve)
            page.goto(origin + "/")
            page.wait_for_function("window.avatar || window.problem", timeout=70000)
            require(
                not page.evaluate("window.problem"), "VRM_LOAD_FAILED", str(page.evaluate("window.problem"))
            )
            loaded = page.evaluate("window.avatar.digest")
            require(loaded == info["sha256"], "RENDER_INPUT_MISMATCH", loaded)
            camera = page.evaluate("c=>avatar.prepare(c)", spec)
            page.evaluate("()=>{avatar.pose({},0,true)}")
            keys = [(k["time_s"], checked_pose(k)) for k in args.get("keyframes", [])]
            prev = -1
            for index, label, pose in sequence:
                if stop:
                    stop()
                if keys:
                    for j in range(prev + 1, index):
                        page.evaluate(
                            "([p,t])=>avatar.pose(p,t,false)", [interpolate(keys, j / fps), 1 / fps]
                        )
                result = page.evaluate("([p,t])=>avatar.pose(p,t,true)", [pose, 1 / fps])
                prev = index
                with Image.open(io.BytesIO(base64.b64decode(result.pop("png")))) as raw:
                    im = raw.convert("RGB")
                extra = {
                    "model_path": str(path),
                    "model_sha256": loaded,
                    "camera": camera,
                    "pose": pose,
                    "frame_number": index,
                    "time_s": index / fps,
                    "fps": fps,
                    "view_id": args.get("view_id"),
                }
                frame = ev.frame(im, "independent_vrm", state, **extra)
                frames.append({"name": label, "frame": frame, **result})
                if args.get("pick") is not None:
                    from media import xy

                    point = xy(args["pick"], im.size)
                    frames[-1]["hits"] = page.evaluate("p=>avatar.pick(...p)", point)
                if args.get("pick_points"):
                    frames[-1]["point_hits"] = page.evaluate(
                        "pts=>pts.map(p=>avatar.pick(...p))", args["pick_points"]
                    )
                    if args.get("mirror"):
                        frames[-1]["mirror_hits"] = page.evaluate(
                            "pts=>pts.map(p=>avatar.pick(...p,true))", args["pick_points"]
                        )
                im.thumbnail((220, 200))
                thumbs.append((f"{index} {label}", im))
            restored = page.evaluate("()=>avatar.restore()")
        finally:
            browser.close()
    return {
        "path": str(path),
        "structure": info,
        "independent_load": "pass",
        "loaded_sha256": loaded,
        "camera": camera,
        "source": "three 0.187.0 / three-vrm 3.5.5",
        "physics": "disabled for reproducible measurement",
        "light": {
            "directional": [-0.7, 2.2, 2.5],
            "intensity": 1.32,
            "ambient": 1.47,
            "background": "#c3c1c8",
        },
        "frames": frames,
        "storyboard": ev.frame(grid(thumbs), "storyboard", state) if len(thumbs) > 1 else None,
        "restoration": restored,
        "visual_quality": "requires_review",
    }
