"""The twelve AI-facing operations share one live subject, portrait camera and reference."""

import base64
import io
import math
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter
from bridge import BridgeError, SECTION_ALIASES, CATEGORY_ALIASES
from tools import LiteTools, _find_param, _parse_view, _apply_quality
from imaging import _font
import facial
import portraits
import branches
import vroid_zip as wire

SECTION_ALIASES.update(facial.SECTIONS)
for zh, group in facial.CATEGORIES.items():
    key = group.casefold()
    if key in CATEGORY_ALIASES:
        CATEGORY_ALIASES[key] += (zh,)
CATEGORY_ALIASES["eye highlights"] += ("瞳のハイライト",)
CATEGORY_ALIASES["eyebrows"] += ("まゆげ",)
CATEGORY_ALIASES["lips"] += ("口紅",)

SURFACES = {
    "liner": ("Eyeline",),
    "lash": ("Eyelash",),
    "iris": ("IrisPosition", "IrisTexture"),
    "white": ("EyeWhiteTexture",),
    "highlight": ("EyeHighlightTexture",),
    "mouth": ("MouthTexture",),
    "brow": ("EyebrowTexture",),
    "skin": (
        "FaceSkin",
        "Skin",
        "SkinTexture",
        "Eyelid",
        "Cheek",
        "Lip",
        "NoseLighting",
        "FacePaint",
        "MouthLine",
    ),
}
CHANNELS = {
    "yaw": 90,
    "pitch": 60,
    "tilt": 55,
    "gaze_x": 40,
    "gaze_y": 35,
    "blink": 1,
    "blink_l": 1,
    "blink_r": 1,
    "smile": 1,
    **dict.fromkeys("aiueo", 1),
}


def pose_values(raw):
    values = {}
    for key, value in (raw or {}).items():
        name = key.lower()
        if name not in CHANNELS:
            raise BridgeError(f"Unknown pose channel {key}. Choose from {list(CHANNELS)}")
        v = float(value)
        lo = 0 if CHANNELS[name] == 1 else -CHANNELS[name]
        if not lo <= v <= CHANNELS[name]:
            raise BridgeError(f"{name} expects {lo}..{CHANNELS[name]}")
        values[name] = v
    return values


def _decode(data):
    return Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")


def _save(im, path):
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "PNG")
    return str(path)


def _changes(before, after):
    return {
        k: {"before": before.get(k), "after": after.get(k)}
        for k in sorted(before.keys() | after.keys())
        if before.get(k) != after.get(k)
    }


class Workbench(LiteTools):
    def __init__(self, bridge):
        super().__init__(bridge)
        self._clear()
        self.branch_folder = None

    def _clear(self):
        self.pid = 0
        self.camera = self.last_camera = self.reference = self.baseline = None
        self.anchors = {}
        self.pose = {}
        self.base_pose = {}
        self.last_pose = {}
        self.items = []
        self.selected = None
        self.last_layer = None
        self.last_hit = None
        self.edited_keys = set()
        self.mark_base = {}
        self.base_scale = None
        self.sequence = []
        self.sequence_compare = False
        self.sheet_map = None

    def native(self, endpoint, **args):
        return self.bridge.companion_call(endpoint, args, timeout=90 if endpoint == "vrm_check" else 30)

    def ready(self):
        self.bridge.require_model()
        if self.pid != self.bridge.pid:
            self._clear()
            self.pid = self.bridge.pid

    def lock(self, view="face", size=640):
        if view and view != "current":
            region, angle = _parse_view(view)
            self.bridge.mcp_call("camera", {"action": "frame", "region": region, "angle": angle})
        if not 256 <= int(size) <= 4096:
            raise BridgeError("Portrait size must be 256..4096")
        return self.native("lock", size=int(size))

    def frame(self, *, pixels=True, marks=False, baseline=False, pose=None, camera=None, **extra):
        self.ready()
        if self.camera is None:
            self.camera = self.lock()
        cam = camera or self.camera
        payload = {
            "camera": cam,
            "pose": self.pose if pose is None else pose,
            "baseline": baseline,
            "pixels": pixels,
            "marks": marks,
            **extra,
        }
        if marks and self.anchors:
            payload["anchors"] = self.anchors
        raw = self.native("frame", **payload)
        image = _decode(raw["png"]) if pixels else None
        if image is not None and max(hi - lo for lo, hi in image.getextrema()) < 4:
            # New mesh renderers can enter Unity's culling list on the following frame.
            raw = self.native("frame", **payload)
            image = _decode(raw["png"])
            if max(hi - lo for lo, hi in image.getextrema()) < 4:
                raise BridgeError(
                    "Portrait camera rendered only its background. Frame the model with snap(region='face')."
                )
        geometry = raw["geometry"]
        if raw.get("isolated"):
            isolated = _decode(raw["isolated"])
            background = Image.new("RGB", isolated.size, isolated.getpixel((0, 0)))
            geometry["item_mask"] = _different(isolated, background, 3)
            geometry["visible_mask"] = _different(image, _decode(raw["hidden"]), 3)
        return geometry, image

    def freeze(self):
        self.ready()
        if self.camera is None:
            self.camera = self.lock()
        self.base_pose = self.pose.copy()
        self.native("freeze")
        geom, im = self.frame(pose=self.base_pose, marks=True)
        self.baseline = im
        self.mark_base = geom["marks"]
        self.base_scale = self.ipd(self.mark_base)
        return im

    @staticmethod
    def ipd(m):
        if "pupil_l" not in m or "pupil_r" not in m:
            raise BridgeError("Two visible pupils are required for this portrait measurement")
        distance = math.dist(m["pupil_l"], m["pupil_r"])
        if distance < 2:
            raise BridgeError("The projected pupils overlap. Use a frontal measurement camera.")
        return distance

    def comparison(self, folder=None):
        if self.baseline is None:
            self.freeze()
        marks, im = self.frame(marks=True, pose=self.base_pose)
        ref = None
        if self.reference:
            src, pts = self.reference
            ref = portraits.align(src, pts, [self.mark_base["pupil_l"], self.mark_base["pupil_r"]], im.size)
        folder = Path(folder or self.bridge.temp_dir / "comparison")
        out, sheet = portraits.compare_board(self.baseline, im, folder, ref, marks=self.mark_base)
        self.last_camera, self.last_pose = self.camera, self.base_pose.copy()
        self.sheet_map = out.get("current_panel")
        out.update(
            pose=self.base_pose,
            camera=self.camera,
            coordinates="Use space=sheet to pick pixels in the Current panel, or space=portrait for full-size coordinates.",
        )
        return out, sheet

    def tool_compare(self, a):
        self.ready()
        action = a.get("action", "reference" if a.get("path") else "compare")
        if action == "clear":
            self.native("forget")
            self.baseline = self.reference = self.camera = None
            self.anchors = {}
            self.mark_base = {}
            self.base_scale = None
            return {"cleared": True}, None
        reference = None
        points = None
        if a.get("path"):
            if "frame" in a and "seconds" in a:
                raise BridgeError("Choose a frame number or a time in seconds")
            reference = portraits.reference_frame(a["path"], a.get("frame"), a.get("seconds"), a.get("crop"))
            points = a.get("pupils") or portraits.find_pupils(reference)
        if a.get("view") or a.get("size"):
            self.camera = self.lock(a.get("view", "current"), a.get("size", 640))
            if self.baseline is not None and action != "baseline":
                geom, self.baseline = self.frame(baseline=True, marks=True, pose=self.base_pose)
                self.mark_base = geom["marks"]
                self.base_scale = self.ipd(self.mark_base)
        if action == "baseline" or self.baseline is None:
            self.freeze()
        if reference is not None:
            self.reference = reference, points
        out, im = self.comparison(a.get("output_dir"))
        if points:
            out.update(
                reference_pupils=points,
                pupil_source="supplied" if a.get("pupils") else "auto",
                reference_size=list(reference.size),
            )
        return out, im

    def tool_snap(self, a):
        self.ready()
        _apply_quality(self.bridge, a)
        quality = self.bridge.quality
        size = int(a.get("size", 640 * quality["render_scale"]))
        if a.get("views"):
            views = []
            panels = []
            for view in a["views"]:
                cam = self.lock(view, size)
                g, im = self.frame(camera=cam)
                views.append({"view": view, "camera": cam})
                panels.append((view, im))
            out = {"views": views, "quality": dict(quality)}
            sheet = portraits.grid(panels, min(3, len(panels)), 530)
            if a.get("save_path"):
                out["saved_path"] = _save(sheet, a["save_path"])
            return out, sheet
        controls = ("region", "angles", "zoom", "pan", "reset", "projection", "angle")
        if any(k in a for k in controls):

            def camera(action, **kwargs):
                return self.bridge.mcp_call("camera", {"action": action, **kwargs})

            if a.get("reset"):
                camera("reset")
            if a.get("region") or a.get("angle"):
                reg, ang = _parse_view(a.get("region", "face") + "_" + a.get("angle", "front"))
                camera("frame", region=reg, angle=ang)
            if a.get("projection") and (
                a["projection"] == "toggle" or camera("probe").get("projection") != a["projection"]
            ):
                camera("projection")
            if "angles" in a:
                camera("angles", x=a["angles"][0], y=a["angles"][1])
            if "zoom" in a:
                camera("zoom", value=a["zoom"])
            if "pan" in a:
                camera("pan", x=a["pan"][0], y=a["pan"][1])
            cam = self.lock("current", size)
        else:
            cam = dict(self.camera or self.lock("current", size))
            if "size" in a or any(k in a for k in ("quality", "render_scale", "msaa_samples")):
                cam["size"] = size
        if self.camera is None:
            self.camera = dict(cam, size=min(cam["size"], 1400))
        pose = pose_values(a["pose"]) if "pose" in a else self.pose
        _, im = self.frame(pose=pose, camera=cam)
        preview = min(1400, im.width)
        self.last_camera, self.last_pose = dict(cam, size=preview), pose
        out = {
            "camera": cam,
            "size": list(im.size),
            "preview_size": [preview, preview],
            "quality": dict(self.bridge.quality),
        }
        if "save_path" in a:
            out["saved_path"] = _save(im, a["save_path"])
        return out, im

    def tool_edit(self, a):
        self.ready()
        if self.baseline is None:
            self.freeze()
        args = facial.prepare(self.bridge, a)
        protect = a.get("protect", [])
        if protect:
            undo_depth = self.native("history")["depth"]
            was_dirty = self.bridge.dirty
            valid = set(facial.GUARDS) | set(facial.GUARD_ALIAS)
            start = self.frame(marks=True, pixels=False)[0]["marks"]
            if any(k not in valid and k not in start for k in protect):
                raise BridgeError("Unknown protected point or measurement")
        watched = {}
        for e in args.get("params", []):
            sec = e.get("section") or args.get("section")
            cat = e.get("category") or args.get("category")
            if not sec or not cat:
                continue
            sec, cat = self.bridge.resolve_category(sec, cat)
            watched[(sec, cat)] = None
            if sec == "Face":
                watched[self.bridge.resolve_category("Face", "Face Sets")] = None

        def watch(sec, cat):
            tab = self.native("tab", section=sec, category=cat, enter=False)
            return {
                r.get("key") or r.get("id") or r["path"]: r
                for r in list(tab.get("parameters", [])) + list(tab.get("globals", []))
            }

        for sec, cat in watched:
            watched[sec, cat] = watch(sec, cat)
        before = self.native("values")
        data, _ = super().tool_edit(dict(args, snap=False, save=False))
        if protect:
            protection = facial.constrain(self, protect, start, data["params"], float(a.get("tolerance_px", 0.75)))
            data["protection"] = protection
            if not protection["met"]:
                depth = self.native("history")["depth"]
                while depth > undo_depth:
                    self.native("undo")
                    next_depth = self.native("history")["depth"]
                    if next_depth >= depth:
                        break
                    depth = next_depth
                self.bridge.invalidate_cache()
                final = self.frame(marks=True, pixels=False)[0]["marks"]
                drift = max(math.dist(start[k], final[k]) for k in protection["points"])
                protection.update(rolled_back=drift <= protection["tolerance_px"], final_drift_px=round(drift, 4))
                if protection["rolled_back"]:
                    self.bridge.dirty = was_dirty
        after = self.native("values")
        changes = _changes(before, after)
        self.edited_keys.update(changes)
        data["native_changes"] = changes
        tabs = {}
        for rec in data["params"]:
            sk = (rec["section"], rec["category"])
            if sk not in tabs:
                tabs[sk] = self.bridge.get_tab(*sk, refresh=True)[2]
            rec["after"] = _find_param(tabs[sk], rec["path"])["value"]
        linked = {}
        wanted = {r["key"] for r in data["params"]}
        for (sec, cat), prior in watched.items():
            updated = watch(sec, cat)
            for k, row in updated.items():
                if k not in wanted and k in prior and row.get("value") != prior[k].get("value"):
                    linked[k] = {
                        "label": row.get("label"),
                        "path": row["path"],
                        "before": prior[k].get("value"),
                        "after": row.get("value"),
                    }
        data["linked_sliders"] = list(linked.values())
        direct = set()
        for rec in data["params"]:
            if rec["key"] and not str(rec["requested"]).startswith("#"):
                keys = {v.split("_")[-1].casefold() for v in rec["key"].split("|")}
                rec["native_fields"] = [k for k in after if k.rsplit("/", 1)[-1].casefold() in keys]
                self.edited_keys.update(rec["native_fields"])
                direct.update(rec["native_fields"])
        data["other_changed_fields"] = [k for k in changes if k not in direct]
        if a.get("save") and (not protect or data["protection"]["met"]):
            path = self.bridge.save_model(a.get("save_path"))
            saved = self.disk_readback(path)
            data.update(saved=str(path), saved_values=saved)
            for rec in data["params"]:
                rec["saved_native"] = {k: saved[k] for k in rec.get("native_fields", []) if k in saved}
        snap = a.get("snap", True)
        if not snap:
            return data, None
        if isinstance(snap, list) or isinstance(snap, str) and snap != "current":
            from tools import _snap_option

            img, meta = _snap_option(self.bridge, snap)
            return {**data, "snap": meta}, img
        meta, img = self.comparison(a.get("output_dir"))
        return {**data, "comparison": meta}, img

    def disk_readback(self, path):
        if not self.edited_keys:
            return {}
        disk = facial.native_disk(path)
        return {k: disk.get(k) for k in sorted(self.edited_keys)}

    def tool_measure(self, a):
        self.ready()
        if self.baseline is None:
            self.freeze()
        if "points" in a:
            labels = list(a["points"])
            data, _ = self.frame(
                pixels=False, pose=self.last_pose, camera=self.last_camera, points=list(a["points"].values())
            )
            if any(x is None for x in data["picks"]):
                raise BridgeError("A marker missed the model. Use coordinates from a single portrait.")
            self.anchors.update({name: h["anchor"] for name, h in zip(labels, data["picks"])})
            bm, _ = self.frame(pixels=False, marks=True, baseline=True, pose=self.base_pose)
            self.mark_base = bm["marks"]
            self.base_scale = self.ipd(self.mark_base)
        g, im = self.frame(marks=True, pose=self.base_pose)
        pts = g["marks"]
        values = portraits.measures(pts, self.base_scale)
        old = portraits.measures(self.mark_base, self.base_scale)
        for k, pair in a.get("distances", {}).items():
            v = math.dist(pts[pair[0]], pts[pair[1]])
            values[k] = {"px": round(v, 3), "ipd": round(v / self.base_scale, 5)}
            if all(q in self.mark_base for q in pair):
                old[k] = {"px": math.dist(*(self.mark_base[q] for q in pair))}
        for k, v in values.items():
            if k in old:
                v["delta_px"] = round(v["px"] - old[k]["px"], 3)
        self.last_camera, self.last_pose = self.camera, self.base_pose.copy()
        marked = portraits.annotate(im, pts)
        out = {
            "marks": pts,
            "measurements": values,
            "baseline_ipd_px": self.base_scale,
            "marker_side": "image left/right",
            "missing_markers": sorted(set(self.anchors) - set(g.get("resolved_anchors", []))),
        }
        if a.get("save_path"):
            out["saved_path"] = _save(marked, a["save_path"])
        return out, marked

    def tool_motion(self, a):
        self.ready()
        if a.get("reset"):
            self.pose = {}
            self.last_pose = {}
            self.last_camera = self.camera
            _, im = self.frame(pose={})
            return {"pose": {}, "reset": True}, im
        if "frame_index" in a:
            seq = a.get("frames", self.sequence)
            i = a["frame_index"]
            if not 0 <= i < len(seq):
                raise BridgeError("frame_index is zero-based and must select a remembered frame")
            frames = [pose_values(seq[i])]
            a = dict(a, compare=a.get("compare", self.sequence_compare), hold=a.get("hold", False))
        else:
            frames = [pose_values(p) for p in a.get("frames", [a.get("pose", {})])]
            self.sequence, self.sequence_compare = frames, bool(a.get("compare"))
        if not 1 <= len(frames) <= 32:
            raise BridgeError("Supply 1..32 frames")
        if a.get("compare") and self.baseline is None:
            self.freeze()
        panels = []
        paths = []
        source = a.get("output_dir")
        for i, pose in enumerate(frames):
            if a.get("compare"):
                _, base = self.frame(baseline=True, pose=pose)
                panels.append((f"{i+1}  Baseline", base))
                if source:
                    paths.append(_save(base, Path(source) / f"{i+1:02}-baseline.png"))
            _, im = self.frame(pose=pose)
            panels.append((f"{i+1}  Current", im))
            if source:
                paths.append(_save(im, Path(source) / f"{i+1:02}-current.png"))
        self.pose = frames[-1] if a.get("hold", len(frames) == 1) else {}
        self.last_camera, self.last_pose = self.camera, frames[-1]
        return {"frames": frames, "active_pose": self.pose, "files": paths}, (
            panels[0][1]
            if len(panels) == 1
            else portraits.grid(
                panels,
                2 if a.get("compare") else min(4, len(frames)),
                limit=self.camera["size"] if len(frames) == 1 else 400,
            )
        )

    def _layers_for(self, hit, layers):
        parts = SURFACES.get(hit["slot"], ())
        if parts:
            return [r for r in layers if r["part"] in parts]
        if "body" in hit["material"].lower() and "skin" in hit["material"].lower():
            return [r for r in layers if r["part"] == "BodySkin"]
        # For native accessory meshes match their actual bone-owned instance.
        for item in self.items:
            if hit["renderer"] in item.get("renderers", []):
                return [r for r in layers if r["transferable"] == item["id"]]
        return []

    def _suggest_layer(self, hit):
        layers = hit["layers"]
        visible = [
            r
            for r in layers
            if r["visible"] and r.get("sample_alpha", 1) * r["opacity"] > 0.025 and not r.get("embedded")
        ]
        if len(visible) == 1:
            return visible[0]
        if self.last_layer:
            remembered = next((r for r in layers if r["layer_id"] == self.last_layer["layer_id"]), None)
            if remembered:
                return remembered
        if hit["slot"] == "skin":
            skin = [r for r in layers if r["part"] == "FaceSkin"]
            if len(skin) == 1:
                return skin[0]
        paint = [r for r in layers if not r.get("embedded")]
        return paint[0] if len(paint) == 1 else layers[0] if len(layers) == 1 else None

    def _whole_layer(self, a, layers):
        action = a["action"]
        for r in layers:
            r["part_id"] = r["part"] + "/" + r["transferable"]
            r["bitmap"] = True
        if action == "list":
            q = a.get("query", "").casefold()
            rows = [
                r
                for r in layers
                if any(q in str(r.get(k, "")).casefold() for k in ("part_id", "name", "layer_id"))
            ]
            return {"count": len(rows), "layers": rows}, None
        layer = wire._resolve_layer(layers, a.get("layer_id"), a.get("part"), a.get("name"))
        identity = {k: layer[k] for k in ("layer_id", "transferable", "canvas_id")}
        if action == "export":
            raw = base64.b64decode(self.native("layer_png", **identity)["png"])
            path = Path(
                a.get("output_path") or self.bridge.temp_dir / ("layer-" + layer["layer_id"] + ".png")
            ).resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            return {**layer, "exported_path": str(path), "bytes": len(raw)}, (
                Image.open(io.BytesIO(raw)).convert("RGBA") if a.get("include_image", True) else None
            )
        if action == "replace":
            if not a.get("image_path"):
                raise BridgeError("Provide image_path for a replacement")
            with Image.open(a["image_path"]) as source:
                im = source.convert("RGBA")
            size = layer.get("size")
            if not size:
                buf = base64.b64decode(self.native("layer_png", **identity)["png"])
                size = Image.open(io.BytesIO(buf)).size
            if tuple(size) != im.size:
                if not a.get("auto_resize", True):
                    raise BridgeError(f"Replacement must be {size[0]}x{size[1]}")
                im = im.resize(tuple(size), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "PNG")
            change = {"png": base64.b64encode(buf.getvalue()).decode("ascii")}
        else:
            change = {k: a[k] for k in ("visible", "opacity", "blend_code") if k in a}
            if not change:
                raise BridgeError("Choose visibility, opacity or blend_code to change")
        if self.baseline is None:
            self.freeze()
        result = self.native("layer_change", **identity, **change)
        self.bridge.dirty = True
        self.bridge.invalidate_cache()
        if a.get("save"):
            result["saved_project"] = str(self.bridge.save_model())
        if a.get("snap", True) is False:
            return result, None
        if isinstance(a.get("snap"), (str, list)):
            from tools import _snap_option

            img, meta = _snap_option(self.bridge, a["snap"])
            return {**result, "snap": meta}, img
        return result, self.frame()[1]

    def tool_texture(self, a):
        action = a.get("action", "list")
        if a.get("vroid_path") and action not in ("pick", "stroke"):
            return super().tool_texture(a)
        self.ready()
        if action not in ("pick", "stroke"):
            return self._whole_layer(dict(a, action=action), self.native("layers"))
        raw = a.get("points") or ([a["xy"]] if a.get("xy") else [])
        if a.get("space") == "sheet":
            if not self.sheet_map:
                raise BridgeError("Create a comparison sheet first")
            panel, crop = self.sheet_map["rect"], self.sheet_map["portrait_rect"]
            if any(not (panel[0] <= x < panel[2] and panel[1] <= y < panel[3]) for x, y in raw):
                raise BridgeError(f"Click inside the Current panel at {panel}")
            raw = [
                [
                    crop[0] + (x - panel[0] + 0.5) * (crop[2] - crop[0]) / (panel[2] - panel[0]) - 0.5,
                    crop[1] + (y - panel[1] + 0.5) * (crop[3] - crop[1]) / (panel[3] - panel[1]) - 0.5,
                ]
                for x, y in raw
            ]
        layers = self.native("layers")
        picks = []
        if raw:
            if action == "stroke" and len(raw) > 1:
                sampled = [raw[0]]
                for p, q in zip(raw, raw[1:]):
                    count = max(1, math.ceil(math.dist(p, q) / 3))
                    sampled.extend(
                        [
                            [x + (u - x) * i / count, y + (v - y) * i / count]
                            for i in range(1, count + 1)
                            for (x, y), (u, v) in [(p, q)]
                        ]
                    )
                raw = sampled
            geom, im = self.frame(
                points=raw, camera=self.last_camera, pose=self.last_pose, pixels=action == "pick"
            )
            picks = geom["picks"]
            if any(h is None for h in picks):
                raise BridgeError("The stroke or pick missed the rendered model")
            for h in picks:
                h["layers"] = self._layers_for(h, layers)
            if action == "pick":
                for h in picks:
                    if len(h["layers"]) > 1:
                        samples = self.native("layer_alpha", uv=h["uv"], layers=h["layers"])
                        h["layers"] = [dict(r, sample_alpha=samples.get(r["layer_id"], 1)) for r in h["layers"]]
                self.last_hit = picks[-1]
                self.last_layer = self._suggest_layer(picks[-1])
                draw = ImageDraw.Draw(im)
                for h in picks:
                    x, y = h["xy"]
                    draw.ellipse((x - 5, y - 5, x + 5, y + 5), outline="#00ffee", width=2)
                return {"hits": picks, "selected_layer": self.last_layer}, im
        if action == "pick":
            raise BridgeError("Pass xy=[x,y] or points=[[x,y],...] from a single portrait")
        if self.baseline is None:
            self.freeze()
        candidates = picks[0]["layers"] if picks else layers
        if picks and any(
            (h["renderer"], h["submesh"]) != (picks[0]["renderer"], picks[0]["submesh"]) for h in picks
        ):
            raise BridgeError(
                "Stroke crosses material boundaries. Split it at the boundary or paint directly in UV."
            )
        selected = [
            r
            for r in candidates
            if (not a.get("layer_id") or r["layer_id"] == a["layer_id"])
            and (not a.get("name") or a["name"].casefold() in r["name"].casefold())
            and (not a.get("part") or a["part"].casefold() in r["part"].casefold())
        ]
        if len(selected) != 1 and not any(a.get(k) for k in ("layer_id", "name", "part")):
            choice = self._suggest_layer(picks[0]) if picks else self.last_layer
            if choice:
                selected = [r for r in selected if r["layer_id"] == choice["layer_id"]]
        if len(selected) != 1:
            raise BridgeError(f"Select one native layer: {[(r['name'],r['layer_id']) for r in selected]}")
        layer = selected[0]
        uv = a.get("uv") or [h["uv"] for h in picks] or ([self.last_hit["uv"]] if self.last_hit else [])
        if uv and isinstance(uv[0], (int, float)):
            uv = [uv]
        if not uv or any(len(p) != 2 or not all(0 <= c <= 1 for c in p) for p in uv):
            raise BridgeError("Provide screen points or UV coordinates in [0,1]")
        if picks and any(math.dist(p, q) > 0.35 for p, q in zip(uv, uv[1:])):
            raise BridgeError("Stroke crosses a UV seam. Use separate strokes.")
        info = self.native("paint", **layer, uv=uv, width=a.get("width", 3), color=a.get("color", "#24172d"))
        self.bridge.dirty = True
        self.bridge.invalidate_cache()
        self.last_layer = layer
        if a.get("save"):
            info["saved"] = str(self.bridge.save_model())
        pose = pose_values(a.get("pose", {"blink": 1}))
        _, im = self.frame(pose=pose, camera=self.last_camera)
        self.last_pose = pose
        out = {**info, "layer": layer, "uv_endpoints": [uv[0], uv[-1]], "pose": pose}
        if a.get("compare"):
            _, old = self.frame(baseline=True, pose=pose, camera=self.last_camera)
            meta, im = portraits.compare_board(
                old, im, Path(a.get("output_dir") or self.bridge.temp_dir / "paint-compare")
            )
            out["comparison"] = meta
        return out, im

    def tool_strand(self, a):
        self.ready()
        if self.camera is None:
            self.camera = self.lock()
        if not self.items or a.get("refresh"):
            self.native("accessories")
            self.items = self.native("items")
            layers = self.native("layers")
            for item in self.items:
                if item["kind"] != "accessory":
                    continue
                labels = [l["name"] for l in layers if l["transferable"] == item["id"] and not l.get("embedded")]
                if labels:
                    item["name"] += " · " + " / ".join(dict.fromkeys(labels))
        query = str(a.get("query", "")).lower()
        query = {
            "刘海": "hairfront",
            "前发": "hairfront",
            "鬓发": "hairside",
            "发饰": "accessory",
            "帽子": "hat",
        }.get(query, query)
        matches = [
            (i, r)
            for i, r in enumerate(self.items, 1)
            if query in " ".join(str(r.get(k, "")) for k in ("id", "name", "part", "kind")).lower()
            and (not a.get("kind") or a["kind"] == r["kind"])
        ]

        def row(i, r):
            return {"index": i, **{k: r[k] for k in ("id", "name", "kind", "part", "points") if k in r}}

        if a.get("action", "list") == "list":
            start = a.get("start", 0)
            return {
                "total": len(matches),
                "items": [row(i, r) for i, r in matches[start : start + a.get("count", 24)]],
            }, None
        selector = a.get("item", self.selected)
        if selector is None and len(matches) == 1:
            selector = matches[0][1]["id"]
        targets = [(i, r) for i, r in matches if selector in (i, r["id"], r["name"])]
        if not targets and isinstance(selector, str):
            targets = [(i, r) for i, r in matches if selector.casefold() in r["name"].casefold()]
        if len(targets) != 1:
            raise BridgeError(
                f"Choose a unique strand/accessory index. Matches: {[(i,r['name']) for i,r in targets[:12]]}"
            )
        i, r = targets[0]
        self.selected = r["id"]
        category = None
        if r["kind"] == "strand":
            category = {
                "HairFront": "Front",
                "HairBack": "Back",
                "HairSideburns": "Side",
                "HairSide": "Side",
                "HairExtension": "Extensions",
                "HairAhoge": "Ahoge",
            }.get(r["part"])
            if category:
                try:
                    _, category = self.bridge.resolve_category("Hairstyle", category)
                except BridgeError:
                    category = None
        self.native("select_item", id=r["id"], category=category)
        cam = self.lock(a["view"], self.camera["size"]) if a.get("view") else self.camera

        def projected():
            ids = self.native("item_mesh", id=r["id"])["renderers"]
            if not ids:
                raise BridgeError("Studio could not match this native item to a visible mesh")
            g, im = self.frame(camera=cam, highlight=ids)
            return g, im

        geometry, im = projected()
        before = geometry["item_mask"]
        info = {"item": row(i, r), "camera": cam}
        if a.get("action") == "move":
            if self.baseline is None:
                self.freeze()
            info["native_move"] = self.native(
                "move", **{k: a[k] for k in ("delta", "rotation", "point") if k in a}, id=r["id"]
            )
            self.bridge.dirty = True
            self.bridge.invalidate_cache()
            geometry, im = projected()
        self.last_camera, self.last_pose = cam, self.pose.copy()
        im = highlight(im, geometry, before, info)
        if a.get("save_path"):
            info["saved_path"] = _save(im, a["save_path"])
        if a.get("compare") and self.baseline is not None:
            _, old = self.frame(baseline=True, camera=cam)
            meta, sheet = portraits.compare_board(
                old, im, Path(a.get("output_dir") or self.bridge.temp_dir / "strand-compare")
            )
            return {**info, "comparison": meta}, sheet
        return info, im

    def _branches(self, a):
        if "branch_dir" in a:
            self.branch_folder = Path(a["branch_dir"]).expanduser().resolve()
        if self.branch_folder is None:
            path = self.bridge.current_path
            if path:
                self.branch_folder = path.parent / ("." + path.stem + ".branches")
            else:
                from private_host import HOST
                import tempfile

                root = HOST.parent / "branches"
                root.mkdir(parents=True, exist_ok=True)
                self.branch_folder = Path(tempfile.mkdtemp(prefix="untitled-", dir=root))
        return branches.Branches(self.branch_folder)

    def tool_project(self, a):
        action = a.get("action", "status")
        if action in ("branch", "branches", "adopt", "restore"):
            self.ready()
            bank = self._branches(a)
            if action == "branches":
                return {"folder": str(bank.folder), "branches": bank.names()}, None
            src = self.bridge.ensure_disk_snapshot()
            if action == "branch":
                return bank.capture(a["name"], wire._read_data(src)), None
            data = wire._read_data(src)
            if action == "restore":
                data = bank.read(a["name"])
            else:
                for donor, parts in (a.get("from_branches") or {a.get("name"): a.get("parts", [])}).items():
                    if not donor or not parts:
                        raise BridgeError("Supply from_branches={branch:[parts]} or name and parts")
                    data = branches.adopt(data, bank.read(donor), parts)
            out = self.bridge.temp_dir / "combined.vroid"
            wire._write_data(src, out, data)
            self.bridge.open_model(out, track_as_current=False, is_temp=True)
            self.bridge.dirty = True
            self.items = []
            self.last_hit = self.last_layer = None
            saved = str(self.bridge.save_model(a["path"])) if a.get("path") else None
            _, im = self.frame()
            return {
                "action": action,
                "current_path": str(self.bridge.current_path or ""),
                "saved": saved,
                "editable": True,
            }, im
        result, image = super().tool_project(a)
        if action == "open" or action == "new":
            self.branch_folder = None
            self.items = []
            self.selected = self.last_hit = self.last_layer = None
            self.edited_keys = set()
            self.pose = {}
            self.last_pose = {}
            if action == "new" and self.pid == self.bridge.pid:
                self.native("forget")
                self._clear()
        if action == "status" and result["running"] and result["in_edit"]:
            result["native"] = self.native("selection")
            result.update(
                selected_item=self.selected, selected_layer=self.last_layer, baseline=self.baseline is not None
            )
        if action == "save":
            result["saved_values"] = self.disk_readback(Path(result["saved"]))
        if action == "close":
            self._clear()
            self.branch_folder = None
        return result, image

    def tool_custom_item(self, a):
        out, im = super().tool_custom_item(a)
        if a["action"] == "create" or a["action"] == "import" and out.get("imported", {}).get("applied"):
            if self.native("selection").get("unsaved"):
                self.bridge.dirty = True
        return out, im

    def tool_inspect(self, a):
        if (
            "query" in a
            and not a.get("category")
            and (not a.get("section") or self.bridge.resolve_section(a["section"]) == "Face")
        ):
            key = facial.semantic(a["query"])
            if key:
                self.ready()
                r = facial.prepare(self.bridge, {"params": {key: 0}})["params"][0]
                tab = self.bridge.get_tab(r["section"], r["category"])[2]
                return {"matches": [_find_param(tab, r["param"])], "semantic": key}, None
            low = a["query"].strip().casefold().replace(" ", "_")
            matches = list(dict.fromkeys(k for word, k in facial.ALIASES.items() if low and low in word))
            if matches:
                self.ready()
                out = []
                for k in matches:
                    row = facial.prepare(self.bridge, {"params": {k: 0}})["params"][0]
                    tab = self.bridge.get_tab(row["section"], row["category"])[2]
                    out.append(dict(_find_param(tab, row["param"]), semantic=k))
                return {"query": low, "count": len(out), "matches": out}, None
        return super().tool_inspect(a)

    def tool_export_vrm(self, a):
        data, _ = super().tool_export_vrm(a)
        try:
            tested = self.native("vrm_check", path=data["path"])
        except Exception as exc:
            return {**data, "tested": False, "verification_error": str(exc)}, None
        frames = tested.pop("frames")
        panels = []
        for f in frames:
            im = _decode(f.pop("png"))
            panels.append((f["name"], im))
            if len(panels) == 1:
                continue
            f["changed_pixels"] = portraits.change_pixels(panels[0][1], im)
            driven = bool(f["weights"]) or max(f["left_eye_deg"], f["right_eye_deg"]) > 0.01
            f["passed"] = driven and f["changed_pixels"] > 0
        for f, (_, im) in zip(frames[1:], panels[1:]):
            box = f["deformation_rect"]
            f["region"] = "eyes" if f["name"] in ("blink", "gaze") else "mouth"
            f["region_changed_pixels"] = (
                portraits.change_pixels(panels[0][1].crop(box), im.crop(box)) if box else 0
            )
            f["passed"] = f["passed"] and f["region_changed_pixels"] > 0
        sheet = portraits.grid(panels, 4, 270)
        if a.get("proof_path"):
            tested["proof_path"] = _save(sheet, a["proof_path"])
        return {
            **data,
            **tested,
            "tested": True,
            "passed": data["header"]["vrm_version"] == data["version"] and all(f["passed"] for f in frames[1:]),
            "tests": frames,
        }, sheet


def _different(a, b, threshold):
    rgb = ImageChops.difference(a, b).split()
    return ImageChops.lighter(ImageChops.lighter(rgb[0], rgb[1]), rgb[2]).point(
        lambda v: 255 if v >= threshold else 0
    )


def _center(mask):
    box = mask.getbbox()
    if not box:
        return None
    crop = mask.crop(box)
    points = [(i % crop.width, i // crop.width) for i, v in enumerate(crop.tobytes()) if v]
    return tuple(box[axis] + sum(p[axis] for p in points) / len(points) for axis in (0, 1))


def highlight(image, geometry, before, info):
    full = geometry["item_mask"]
    visible = geometry["visible_mask"]
    visible = ImageChops.darker(visible, full.filter(ImageFilter.MaxFilter(3)))
    info["visible_pixels"] = visible.histogram()[255]
    info["isolated_pixels"] = full.histogram()[255]
    # The isolated textured silhouette includes alpha cutouts. Solid outlines show
    # visible fragments; an occluded silhouette is marked with a thin violet edge.
    full_edge = ImageChops.subtract(full.filter(ImageFilter.MaxFilter(3)), full)
    visible_edge = ImageChops.subtract(visible.filter(ImageFilter.MaxFilter(5)), visible)
    image.paste("#af81f5", mask=full_edge)
    image.paste("#00e7cc", mask=visible_edge)
    image.paste("#37e4bc", mask=visible.point(lambda v: v // 6))
    old, now = _center(before), _center(full)
    draw = ImageDraw.Draw(image)
    if old and now:
        dx, dy = now[0] - old[0], now[1] - old[1]
        length = math.hypot(dx, dy)
        info["displacement_px"] = [round(dx, 3), round(dy, 3)]
        if length > 0.03:
            ux, uy = dx / length, dy / length
            x, y = now[0] + ux * 18, now[1] + uy * 18
            draw.line([old, (x, y)], fill="#ffb840", width=3)
            draw.polygon(
                [(x, y), (x - 7 * ux - 4 * uy, y - 7 * uy + 4 * ux), (x - 7 * ux + 4 * uy, y - 7 * uy - 4 * ux)],
                fill="#ffb840",
            )
    else:
        info["displacement_px"] = None
    draw.text(
        (8, 8),
        f"#{info['item']['index']}  {info['item']['name']}",
        font=_font(15),
        fill="white",
        stroke_width=2,
        stroke_fill="#22242b",
    )
    return image
