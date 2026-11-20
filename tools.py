"""Implementation of the 8 AI-friendly tools for vroid-mcp-lite."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import re
import uuid

from PIL import Image

from bridge import BridgeError, StudioBridge
from imaging import make_contact_sheet, make_multiview_grid
import vroid_zip

SECTIONS = ("Face", "Hairstyle", "Body", "Outfit")

ANGLE_MAP = {
    "front": "front",
    "back": "back",
    "rear": "back",
    "left": "left",
    "right": "right",
    "side": "right",
    "34_left": "threequarter_left",
    "3/4_left": "threequarter_left",
    "threequarter_left": "threequarter_left",
    "34_right": "threequarter_right",
    "3/4_right": "threequarter_right",
    "threequarter_right": "threequarter_right",
    "34": "threequarter_right",
}
REGIONS = ("face", "head", "body", "upper", "legs", "feet")


def _parse_view(spec: str) -> tuple[str, str]:
    """Parse view shorthands like 'face', 'face_side', 'body_34_left', 'head:back'."""
    s = spec.strip().lower().replace(":", "_").replace("-", "_").replace(" ", "_")
    for reg in REGIONS:
        if s == reg:
            return reg, "front"
        if s.startswith(reg + "_"):
            rest = s[len(reg) + 1 :]
            if rest in ANGLE_MAP:
                return reg, ANGLE_MAP[rest]
    raise BridgeError(
        f"Unknown view '{spec}'. Examples: 'face', 'face_left', 'face_34_right', 'head_back', 'body', 'body_back', 'upper', 'legs', 'feet'."
    )


def _apply_quality(bridge: StudioBridge, args: dict) -> None:
    preset = args.get("quality")
    scale = args.get("render_scale")
    msaa = args.get("msaa_samples")
    if preset == "fast":
        scale = 1.0 if scale is None else scale
        msaa = 2 if msaa is None else msaa
    elif preset == "hd":
        scale = 2.0 if scale is None else scale
        msaa = 4 if msaa is None else msaa
    if scale is not None or msaa is not None:
        bridge.set_quality(scale, msaa)


def _capture_views(bridge: StudioBridge, views: list[str]) -> tuple[Image.Image, list[dict]]:
    """Capture 1..6 named views using a single upstream batch for maximum speed."""
    parsed = [_parse_view(v) for v in views[:6]]
    ops = []
    for reg, ang in parsed:
        ops.append({"method": "camera", "arguments": {"action": "frame", "region": reg, "angle": ang}})
        ops.append({"method": "screenshot", "arguments": {"mode": "inline"}})

    blocks = bridge.mcp_blocks("batch", {"operations": ops}, timeout=90.0)
    results = json.loads(blocks[0]["text"])
    images: list[Image.Image] = []
    for b in blocks[1:]:
        if b.get("type") == "image":
            with Image.open(io.BytesIO(base64.b64decode(b["data"]))) as im:
                images.append(im.convert("RGB"))
    if len(images) != len(parsed):
        raise BridgeError(f"Expected {len(parsed)} view images, got {len(images)}")

    panels = [(f"{reg} ({ang})", im) for (reg, ang), im in zip(parsed, images)]
    meta = [{"view": f"{reg}_{ang}", "camera": results[i * 2].get("result")} for i, (reg, ang) in enumerate(parsed)]
    return make_multiview_grid(panels), meta


def _snap_option(bridge: StudioBridge, snap_arg) -> tuple[Image.Image | None, dict | None]:
    if not snap_arg:
        return None, None
    if snap_arg is True or snap_arg == "current":
        return bridge.screenshot(), {"mode": "current"}
    if isinstance(snap_arg, str):
        im, meta = _capture_views(bridge, [snap_arg])
        return im, {"views": meta}
    if isinstance(snap_arg, list) and snap_arg:
        im, meta = _capture_views(bridge, [str(v) for v in snap_arg])
        return im, {"views": meta}
    raise BridgeError("snap must be true, a view string (e.g. 'face'), or a list of view strings")


def _find_param(tab: dict, query: str) -> dict:
    all_params = list(tab.get("parameters") or []) + list(tab.get("globals") or [])
    q = str(query).strip()
    low = q.casefold()
    # Exact path / key / label / index
    for p in all_params:
        if str(p.get("path", "")).casefold() == low or str(p.get("key", "")).casefold() == low:
            return p
    for p in all_params:
        if str(p.get("label", "")).casefold() == low or str(p.get("index", "")) == q:
            return p
    # Substring match on label or key or path
    subs = [
        p for p in all_params
        if low in str(p.get("label", "")).casefold()
        or low in str(p.get("key", "")).casefold()
        or low in str(p.get("path", "")).casefold()
    ]
    if len(subs) == 1:
        return subs[0]
    if not subs:
        sample = [f"{p.get('label')} ({p.get('key') or p.get('path')})" for p in all_params[:15]]
        raise BridgeError(f"Parameter '{query}' not found. Available: {sample}")
    sample = [f"{p.get('label')} [{p.get('path')}]" for p in subs[:10]]
    raise BridgeError(f"Parameter '{query}' matched multiple entries: {sample}")


def _format_param_value(param: dict, raw_value) -> str:
    kind = param.get("kind")
    if kind == "color":
        s = str(raw_value).strip()
        if re.fullmatch(r"[0-9a-fA-F]{6}", s):
            return "#" + s
        if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
            return s
        if re.fullmatch(r"\s*[0-9.]+\s*,\s*[0-9.]+\s*,\s*[0-9.]+\s*", s):
            return s
        raise BridgeError(f"Color parameter '{param.get('label')}' expects '#RRGGBB' or 'r,g,b', got '{raw_value}'")

    # Numeric float / combined (supports relative "+0.15" / "-0.1")
    lo = param.get("min")
    hi = param.get("max")
    if isinstance(raw_value, str) and re.fullmatch(r"[+-](?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", raw_value.strip()):
        cur = float(param.get("value", 0.0))
        val = cur + float(raw_value.strip())
    else:
        val = float(raw_value)
    if lo is not None:
        val = max(float(lo), val)
    if hi is not None:
        val = min(float(hi), val)
    return f"{val:.9g}"


class LiteTools:
    def __init__(self, bridge: StudioBridge):
        self.bridge = bridge

    def call(self, name: str, args: dict) -> tuple[dict, Image.Image | None]:
        fn = getattr(self, f"tool_{name}", None)
        if fn is None:
            raise BridgeError(f"Unknown tool: {name}")
        return fn(args or {})

    # ------------------------------------------------------------------
    # 1. project
    # ------------------------------------------------------------------
    def tool_project(self, a: dict) -> tuple[dict, Image.Image | None]:
        action = a.get("action", "status")
        if action == "status":
            if "idle_timeout_s" in a:
                self.bridge.set_idle_timeout(a["idle_timeout_s"])
            st = self.bridge.status_dict()
            if st["running"] and st["in_edit"]:
                try:
                    st["history"] = self.bridge.companion_call("history")
                except BridgeError:
                    pass
            return st, None

        if action == "close":
            self.bridge.close()
            return {"closed": True}, None

        if action == "open":
            if not a.get("path"):
                raise BridgeError("project(action='open') requires `path`")
            p = self.bridge.open_model(a["path"])
            im, snap_meta = _snap_option(self.bridge, a.get("snap"))
            return {"opened": str(p), "snap": snap_meta, **self.bridge.status_dict()}, im

        if action == "new":
            res = self.bridge.new_model(a.get("gender", "female"))
            im, snap_meta = _snap_option(self.bridge, a.get("snap"))
            return {"created": res, "snap": snap_meta, **self.bridge.status_dict()}, im

        if action == "save":
            saved = self.bridge.save_model(a.get("path"))
            return {"saved": str(saved), "bytes": saved.stat().st_size}, None

        if action in ("undo", "redo"):
            self.bridge.require_model()
            res = self.bridge.companion_call(action)
            if res.get("performed"):
                self.bridge.dirty = True
                self.bridge.invalidate_cache()
            im, snap_meta = _snap_option(self.bridge, a.get("snap"))
            return {action: res, "snap": snap_meta}, im

        raise BridgeError(f"Unknown project action '{action}'")

    # ------------------------------------------------------------------
    # 2. inspect
    # ------------------------------------------------------------------
    def tool_inspect(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        refresh = bool(a.get("refresh", False))
        section = a.get("section")
        category = a.get("category")
        query = a.get("query")

        if category:
            if not section:
                raise BridgeError("Provide `section` when specifying `category`")
            sec, cat, tab = self.bridge.get_tab(section, category, refresh=refresh)
            _, _, presets = self.bridge.get_presets(sec, cat, refresh=refresh)
            selected = next((p for p in presets if p.get("selected")), None)
            params = list(tab.get("parameters") or [])
            globs = list(tab.get("globals") or [])
            if query:
                q = query.casefold()
                params = [p for p in params if q in json.dumps(p, ensure_ascii=False).casefold()]
                globs = [p for p in globs if q in json.dumps(p, ensure_ascii=False).casefold()]
            return {
                "section": sec,
                "category": cat,
                "kind": tab.get("kind"),
                "item": tab.get("item"),
                "needs_preset": tab.get("needs_preset", False),
                "selected_preset": selected,
                "preset_count": len(presets),
                "parameters": params,
                "globals": globs,
            }, None

        if query:
            q = query.casefold()
            target_sections = [self.bridge.resolve_section(section)] if section else list(SECTIONS)
            matches = []
            for sec in target_sections:
                for cat_info in self.bridge.get_categories(sec, refresh=refresh):
                    cat_name = cat_info["name"]
                    # Check parametric tabs + Outfit (where active item holds sliders)
                    if cat_info.get("kind") == "parametric" or sec == "Outfit":
                        _, _, tab = self.bridge.get_tab(sec, cat_name, refresh=refresh)
                        for p in list(tab.get("parameters") or []) + list(tab.get("globals") or []):
                            hay = f"{cat_name} {p.get('label','')} {p.get('key','')} {p.get('path','')}".casefold()
                            if q in hay:
                                matches.append({"section": sec, "category": cat_name, **p})
                    elif q in cat_name.casefold():
                        matches.append({"section": sec, "category": cat_name, "kind": "category_match", **cat_info})
            return {"query": query, "count": len(matches), "matches": matches[:80]}, None

        if section:
            sec = self.bridge.resolve_section(section)
            cats = self.bridge.get_categories(sec, refresh=refresh)
            return {"section": sec, "categories": cats}, None

        # Top-level overview
        return {
            "sections": list(SECTIONS),
            "state": self.bridge.mcp_call("state"),
            "project": self.bridge.status_dict(),
        }, None

    # ------------------------------------------------------------------
    # 3. browse_presets
    # ------------------------------------------------------------------
    def tool_browse_presets(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        sec, cat, rows = self.bridge.get_presets(
            a["section"],
            a["category"],
            source=a.get("source", "all"),
            refresh=bool(a.get("refresh", False)),
        )
        by_id = {r["id"]: r for r in rows}

        if a.get("indexes") is not None:
            ids = list(dict.fromkeys(int(i) for i in a["indexes"]))[:16]
            missing = [i for i in ids if i not in by_id]
            if missing:
                raise BridgeError(f"Preset index(es) out of range: {missing} (total {len(rows)})")
            picked = [by_id[i] for i in ids]
        else:
            start = max(0, int(a.get("start", 0)))
            count = max(1, min(16, int(a.get("count", 12))))
            picked = rows[start : start + count]

        items_out = [
            {
                "index": r["id"],
                "name": r["name"],
                "kind": r["kind"],
                "selected": r.get("selected"),
            }
            for r in picked
        ]

        if a.get("text_only"):
            return {
                "section": sec,
                "category": cat,
                "total": len(rows),
                "shown": len(items_out),
                "items": items_out,
            }, None

        render_ids = [r["id"] for r in picked if r.get("kind") != "clear"]
        thumbs = self.bridge.preset_thumbnails(sec, cat, render_ids) if render_ids else {}
        tiles = [
            {
                "index": r["id"],
                "name": r["name"],
                "kind": r["kind"],
                "selected": r.get("selected"),
                "image": thumbs.get(r["id"]),
            }
            for r in picked
        ]
        sheet = make_contact_sheet(tiles)
        return {
            "section": sec,
            "category": cat,
            "total": len(rows),
            "shown": len(items_out),
            "next_start": (int(a.get("start", 0)) + len(picked)) if a.get("indexes") is None and int(a.get("start", 0)) + len(picked) < len(rows) else None,
            "items": items_out,
        }, sheet

    # ------------------------------------------------------------------
    # 4. edit  (All-in-one: preset(s)/clear + batch params/colors + snap)
    # ------------------------------------------------------------------
    def tool_edit(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        default_section = a.get("section")
        default_category = a.get("category")

        preset_specs = []
        if a.get("preset") is not None:
            preset_specs.append(a["preset"])
        if a.get("presets"):
            preset_specs.extend(a["presets"])

        ops = []
        applied_presets = []
        touched_sections = set()

        # 1. Resolve presets / clear operations
        for spec in preset_specs:
            if isinstance(spec, (int, str)):
                if not (default_section and default_category):
                    raise BridgeError("Provide top-level `section` and `category` when passing shorthand `preset`")
                spec = (
                    {"section": default_section, "category": default_category, "clear": True}
                    if str(spec).strip().lower() in ("clear", "(clear)", "none")
                    else (
                        {"section": default_section, "category": default_category, "index": int(spec)}
                        if isinstance(spec, int) or str(spec).isdigit()
                        else {"section": default_section, "category": default_category, "name": str(spec)}
                    )
                )
            sec, cat, rows = self.bridge.get_presets(
                spec.get("section", default_section),
                spec.get("category", default_category),
            )
            touched_sections.add(sec)
            if spec.get("clear") or str(spec.get("name", "")).strip().lower() in ("clear", "(clear)"):
                chosen = next((r for r in rows if r.get("kind") == "clear"), None)
                if not chosen:
                    raise BridgeError(f"{sec}/{cat} has no clear slot")
            elif "index" in spec and spec["index"] is not None:
                idx = int(spec["index"])
                chosen = next((r for r in rows if r["id"] == idx), None)
                if not chosen:
                    raise BridgeError(f"Preset index {idx} not found in {sec}/{cat}")
            elif spec.get("name"):
                q = str(spec["name"]).strip().casefold()
                chosen = next((r for r in rows if r["name"].casefold() == q), None) or next(
                    (r for r in rows if q in r["name"].casefold()), None
                )
                if not chosen:
                    raise BridgeError(f"Preset '{spec['name']}' not found in {sec}/{cat}")
            else:
                raise BridgeError("Preset spec needs `index`, `name`, or `clear: true`")

            ops.append(
                {
                    "method": "select_preset",
                    "arguments": {"section": sec, "category": cat, "index": chosen["id"]},
                }
            )
            applied_presets.append({"section": sec, "category": cat, "index": chosen["id"], "name": chosen["name"], "kind": chosen["kind"]})

        # If presets changed, execute them first so item-specific sliders (e.g. Outfit) refresh before set_param!
        preset_results = []
        if ops:
            res = self.bridge.mcp_call("batch", {"operations": ops}, timeout=120.0)
            self.bridge.dirty = True
            self.bridge.invalidate_cache()
            for item in res:
                if not item.get("ok"):
                    raise BridgeError(f"Preset failed: {item.get('error')}")
            preset_results = res
            self.bridge.dirty = True
            for sec in touched_sections:
                self.bridge.invalidate_cache(sec)

        # 2. Resolve batch parameter / color edits
        param_ops = []
        applied_params = []
        raw_params = a.get("params")
        entries: list[dict] = []
        if isinstance(raw_params, dict):
            for k, v in raw_params.items():
                entries.append({"param": k, "value": v})
        elif isinstance(raw_params, list):
            entries = list(raw_params)

        for entry in entries:
            sec_raw = entry.get("section") or default_section
            cat_raw = entry.get("category") or default_category
            pkey = entry.get("param") or entry.get("key") or entry.get("path") or entry.get("label")
            if pkey is None:
                raise BridgeError("Each param edit needs `param` (or dict key)")
            # Support full path shorthand like "Face/Irises/L Eye" or "Hairstyle/Main" without section/category!
            if not (sec_raw and cat_raw) and "/" in str(pkey):
                parts = str(pkey).split("/")
                if len(parts) >= 3:
                    sec_raw, cat_raw = parts[0], parts[1]
                elif len(parts) == 2 and parts[0].casefold() in ("hairstyle", "skin"):
                    sec_raw = "Hairstyle" if parts[0].casefold() == "hairstyle" else "Face"
                    cat_raw = "Front" if sec_raw == "Hairstyle" else "Skin"
            if not (sec_raw and cat_raw):
                raise BridgeError(
                    f"Parameter '{pkey}' needs `section` and `category` (either top-level, per-item, or full path 'Section/Category/Name')."
                )
            sec, cat, tab = self.bridge.get_tab(sec_raw, cat_raw)
            pinfo = _find_param(tab, pkey)
            formatted = _format_param_value(pinfo, entry["value"])
            param_ops.append(
                {
                    "method": "set_param",
                    "arguments": {
                        "section": sec,
                        "category": cat,
                        "index": pinfo["path"],
                        "value": formatted,
                    },
                }
            )
            touched_sections.add(sec)
            applied_params.append(
                {
                    "section": sec,
                    "category": cat,
                    "label": pinfo.get("label"),
                    "path": pinfo.get("path"),
                    "before": pinfo.get("value"),
                    "key": pinfo.get("key") or pinfo.get("id"),
                    "requested": formatted,
                }
            )

        if param_ops:
            self.bridge.dirty = True
            try:
                self.bridge.companion_call("set_sliders", {"ops": [op["arguments"] for op in param_ops]})
            finally:
                for sec in touched_sections:
                    self.bridge.invalidate_cache(sec, keep_categories=True)

        saved_path = None
        if a.get("save"):
            saved_path = str(self.bridge.save_model(a.get("save_path")))

        # Optional automatic screenshot / multi-view snap right in the same call!
        snap_arg = a.get("snap")
        if snap_arg is None and (applied_presets or applied_params):
            snap_arg = True  # Default to returning current viewport so AI sees its edit immediately
        im, snap_meta = _snap_option(self.bridge, snap_arg)

        return {
            "presets": applied_presets,
            "params": applied_params,
            "saved": saved_path,
            "snap": snap_meta,
        }, im

    # ------------------------------------------------------------------
    # 5. snap  (Free camera + multi-view collage + live quality)
    # ------------------------------------------------------------------
    def tool_snap(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        _apply_quality(self.bridge, a)

        cam_state = None
        if a.get("views"):
            im, meta = _capture_views(self.bridge, [str(v) for v in a["views"]])
            out = {"views": meta, "quality": dict(self.bridge.quality)}
        else:
            if a.get("reset"):
                cam_state = self.bridge.mcp_call("camera", {"action": "reset"})
            if a.get("region"):
                ang = ANGLE_MAP.get(str(a.get("angle", "front")).lower(), a.get("angle", "front"))
                cam_state = self.bridge.mcp_call("camera", {"action": "frame", "region": a["region"], "angle": ang})
            if a.get("projection"):
                proj = a["projection"]
                if proj == "toggle":
                    cam_state = self.bridge.mcp_call("camera", {"action": "projection"})
                else:
                    cur = cam_state or self.bridge.mcp_call("camera", {"action": "probe"})
                    if cur.get("projection") != proj:
                        cam_state = self.bridge.mcp_call("camera", {"action": "projection"})
                    else:
                        cam_state = cur
            if a.get("angles"):
                yaw, pitch = a["angles"]
                cam_state = self.bridge.mcp_call("camera", {"action": "angles", "x": float(yaw), "y": float(pitch)})
            if a.get("zoom") is not None:
                cam_state = self.bridge.mcp_call("camera", {"action": "zoom", "value": float(a["zoom"])})
            if a.get("pan"):
                px, py = a["pan"]
                cam_state = self.bridge.mcp_call("camera", {"action": "pan", "x": float(px), "y": float(py)})
            if cam_state is None:
                cam_state = self.bridge.mcp_call("camera", {"action": "probe"})
            im = self.bridge.screenshot()
            out = {"camera": cam_state, "size": list(im.size), "quality": dict(self.bridge.quality)}

        if a.get("save_path"):
            sp = Path(a["save_path"]).expanduser().resolve()
            sp.parent.mkdir(parents=True, exist_ok=True)
            im.save(sp, "PNG")
            out["saved_path"] = str(sp)
        return out, im

    # ------------------------------------------------------------------
    # 6. texture  (Whole-layer PNG export/replace & layer properties)
    # ------------------------------------------------------------------
    def tool_texture(self, a: dict) -> tuple[dict, Image.Image | None]:
        action = a.get("action", "list")
        vroid_src = Path(a["vroid_path"]).expanduser().resolve() if a.get("vroid_path") else self.bridge.ensure_disk_snapshot()

        if action == "list":
            rows = vroid_zip.list_layers(
                vroid_src,
                query=a.get("query"),
                bitmap_only=bool(a.get("bitmap_only", True)),
            )
            return {"count": len(rows), "layers": rows[:100]}, None

        if action == "export":
            out_path = (
                Path(a["output_path"]).expanduser().resolve()
                if a.get("output_path")
                else (self.bridge.temp_dir or Path.cwd()) / f"layer-{uuid.uuid4().hex[:8]}.png"
            )
            info, img = vroid_zip.export_layer(
                vroid_src,
                out_path,
                layer_id=a.get("layer_id"),
                part=a.get("part"),
                name=a.get("name"),
            )
            show = a.get("include_image", True)
            return info, (img if show else None)

        if action in ("replace", "set_layer"):
            # Write updated .vroid to a working file, then seamlessly reload into resident Studio
            assert self.bridge.temp_dir is not None or a.get("vroid_path")
            dest = (
                Path(a["vroid_path"]).expanduser().resolve()
                if a.get("vroid_path")
                else self.bridge.temp_dir / "texture.vroid"
            )
            if action == "replace":
                if not a.get("image_path"):
                    raise BridgeError("texture(action='replace') requires `image_path`")
                info = vroid_zip.replace_layer(
                    vroid_src,
                    Path(a["image_path"]).expanduser().resolve(),
                    dest,
                    layer_id=a.get("layer_id"),
                    part=a.get("part"),
                    name=a.get("name"),
                    auto_resize=bool(a.get("auto_resize", True)),
                )
            else:
                info = vroid_zip.update_layer(
                    vroid_src,
                    dest,
                    layer_id=a.get("layer_id"),
                    part=a.get("part"),
                    name=a.get("name"),
                    visible=a.get("visible"),
                    opacity=a.get("opacity"),
                    blend_code=a.get("blend_code"),
                )

            # Reload into resident Studio so 3D viewport & subsequent edits stay in sync!
            if not a.get("vroid_path"):
                orig_path = self.bridge.current_path
                self.bridge.open_model(dest, track_as_current=False, is_temp=True)
                self.bridge.current_path = orig_path
                self.bridge.dirty = True
                if a.get("save") and orig_path:
                    info["saved_project"] = str(self.bridge.save_model(orig_path))

            im, snap_meta = _snap_option(self.bridge, a.get("snap", True if not a.get("vroid_path") else False))
            return {**info, "snap": snap_meta}, im

        raise BridgeError(f"Unknown texture action '{action}'")

    # ------------------------------------------------------------------
    # 7. export_vrm  (Direct in-process C# IL2CPP native VRM 1.0 / 0.0)
    # ------------------------------------------------------------------
    def tool_export_vrm(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        out_path = Path(a["path"]).expanduser().resolve()
        if out_path.suffix.lower() != ".vrm":
            out_path = out_path.with_suffix(".vrm")
        out_path.parent.mkdir(parents=True, exist_ok=True)

        payload = {
            "path": str(out_path),
            "version": a.get("version", "1.0"),
            "combine_hair": bool(a.get("combine_hair", True)),
            "shrink_texture": bool(a.get("shrink_texture", False)),
            "material_reduction": a.get("material_reduction", "none"),
        }
        for k in ("name", "author", "model_version", "reduce_polygons"):
            if k in a and a[k] is not None:
                payload[k] = a[k]

        res = self.bridge.companion_call("export_vrm", payload, timeout=240.0)
        header = vroid_zip.inspect_vrm_header(out_path)
        return {**res, "header": header}, None

    # ------------------------------------------------------------------
    # 8. custom_item  (.vroidcustomitem create / import / export)
    # ------------------------------------------------------------------
    def tool_custom_item(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        action = a["action"]
        sec, cat = self.bridge.resolve_category(a["section"], a["category"])

        if action == "create":
            name = str(a.get("name", "")).strip()
            if not name:
                raise BridgeError("custom_item(action='create') requires `name`")
            # Studio restores the previous tab after VRM export. AddItem needs
            # the live destination category before it opens the template dialog.
            self.bridge.get_tab(sec, cat, refresh=True)
            template_choice = None
            if sec == "Outfit":
                self.bridge.companion_call("template/begin", {"index": int(a.get("template_index", 0))})
                try:
                    res = self.bridge.mcp_call("create_custom_preset", {"section": sec, "category": cat, "name": name})
                finally:
                    template_choice = self.bridge.companion_call("template/end")
            else:
                res = self.bridge.mcp_call("create_custom_preset", {"section": sec, "category": cat, "name": name})
            self.bridge.invalidate_cache(sec)
            return {"created": res, "base_template": template_choice}, None

        if action == "import":
            if sec not in ("Hairstyle", "Outfit"):
                raise BridgeError("custom_item import only supports Hairstyle and Outfit")
            src = Path(a["path"]).expanduser().resolve()
            if not src.is_file():
                raise BridgeError(f"Custom item file not found: {src}")
            wear = a.get("wear", "later")
            args = {"section": sec, "category": cat, "path": str(src), "wear": wear}
            if a.get("name"):
                args["name"] = a["name"]
            res = self.bridge.mcp_call("import_custom_preset", args)
            self.bridge.invalidate_cache(sec)
            if wear == "now":
                self.bridge.dirty = True
            im, snap_meta = _snap_option(self.bridge, a.get("snap", wear == "now"))
            return {"imported": res, "snap": snap_meta}, im

        if action == "export":
            if sec not in ("Hairstyle", "Outfit"):
                raise BridgeError("custom_item export only supports Hairstyle and Outfit")
            _, _, rows = self.bridge.get_presets(sec, cat, source="custom", refresh=True)
            if a.get("index") is not None:
                idx = int(a["index"])
                chosen = next((r for r in rows if r["id"] == idx), None)
            elif a.get("item_name") or a.get("name"):
                q = str(a.get("item_name") or a.get("name")).casefold()
                chosen = next((r for r in rows if r["name"].casefold() == q), None) or next(
                    (r for r in rows if q in r["name"].casefold()), None
                )
            else:
                raise BridgeError("custom_item(action='export') requires `index` or `name`")
            if not chosen:
                raise BridgeError(f"Custom item not found in {sec}/{cat}. Available custom items: {[{'index': r['id'], 'name': r['name']} for r in rows]}")

            out_path = Path(a["path"]).expanduser().resolve()
            if not out_path.suffix:
                out_path = out_path.with_suffix(".vroidcustomitem")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            res = self.bridge.mcp_call(
                "export_custom_preset",
                {
                    "section": sec,
                    "category": cat,
                    "index": chosen["id"],
                    "path": str(out_path),
                    "save": bool(a.get("save", True)),
                    "overwrite": bool(a.get("overwrite", True)),
                },
            )
            return {"exported": res, "path": str(out_path)}, None

        raise BridgeError(f"Unknown custom_item action '{action}'")
