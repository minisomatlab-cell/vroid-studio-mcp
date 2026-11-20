"""Implementation of the 11 AI-friendly tools for vroid-mcp-lite v2.0."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import io
import json
import math
from pathlib import Path
import re
import shutil
import uuid

from PIL import Image

from bridge import BridgeError, StudioBridge
from imaging import (
    align_by_pupils,
    annotate_hair_or_accessory,
    annotate_landmarks,
    decode_b64_png,
    load_reference_frame,
    make_compare_pack,
    make_contact_sheet,
    make_multiview_grid,
    make_pose_compare_grid,
)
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


def _capture_locked_or_current(bridge: StudioBridge) -> tuple[Image.Image, dict]:
    if bridge.locked_view:
        cam = bridge.apply_camera_spec(bridge.locked_view)
        if bridge.locked_view.get("pose"):
            res = bridge.companion_call("pose/apply", {**bridge.locked_view["pose"], "capture": True, "restore": True})
            return decode_b64_png(res["png_base64"]), {"camera": cam, "locked": True, "pose": bridge.locked_view["pose"]}
        return bridge.screenshot(), {"camera": cam, "locked": True}
    return bridge.screenshot(), {"mode": "current"}


def _snap_option(bridge: StudioBridge, snap_arg) -> tuple[Image.Image | None, dict | None]:
    if not snap_arg:
        return None, None
    if snap_arg is True or snap_arg == "current":
        if bridge.locked_view:
            return _capture_locked_or_current(bridge)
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
    for p in all_params:
        if str(p.get("path", "")).casefold() == low or str(p.get("key", "")).casefold() == low:
            return p
    for p in all_params:
        if str(p.get("label", "")).casefold() == low or str(p.get("index", "")) == q:
            return p
    subs = [
        p
        for p in all_params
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
    if param.get("kind") == "color":
        s = str(raw_value).strip()
        if re.fullmatch(r"[0-9a-fA-F]{6}", s):
            return "#" + s
        if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
            return s
        if re.fullmatch(r"\s*[0-9.]+\s*,\s*[0-9.]+\s*,\s*[0-9.]+\s*", s):
            return s
        raise BridgeError(f"Color parameter '{param.get('label')}' expects '#RRGGBB' or 'r,g,b', got '{raw_value}'")

    lo, hi = param.get("min"), param.get("max")
    if isinstance(raw_value, str) and re.fullmatch(r"[+-]\d+(?:\.\d+)?", raw_value.strip()):
        val = float(param.get("value", 0.0)) + float(raw_value.strip())
    else:
        val = float(raw_value)
    if lo is not None:
        val = max(float(lo), val)
    if hi is not None:
        val = min(float(hi), val)
    return f"{val:.4f}"


def _solve_damped_lstsq(J: list[list[float]], r: list[float], damping: float = 1e-2) -> list[float]:
    """Pure-Python solver for (J^T J + damping * I) * dp = -J^T r (zero numpy)."""
    m = len(r)
    k = len(J[0]) if m > 0 else 0
    if k == 0:
        return []
    # Build A = J^T J + damping * I, b = -J^T r
    A = [[0.0] * k for _ in range(k)]
    b = [0.0] * k
    for i in range(k):
        A[i][i] = damping
        for row in range(m):
            b[i] -= J[row][i] * r[row]
            for j in range(k):
                A[i][j] += J[row][i] * J[row][j]

    # Gaussian elimination with partial pivoting
    aug = [A[i] + [b[i]] for i in range(k)]
    for col in range(k):
        piv = max(range(col, k), key=lambda row: abs(aug[row][col]))
        aug[col], aug[piv] = aug[piv], aug[col]
        diag = aug[col][col]
        if abs(diag) < 1e-12:
            continue
        for j in range(col, k + 1):
            aug[col][j] /= diag
        for row in range(k):
            if row == col:
                continue
            factor = aug[row][col]
            for j in range(col, k + 1):
                aug[row][j] -= factor * aug[col][j]
    return [aug[i][k] for i in range(k)]


SKIP_PARAM_CATEGORIES = {"表情編集", "expressions", "expression", "expression editor"}


def _snapshot_section_params(
    bridge: StudioBridge,
    sections: set[str],
    touched_categories: set[tuple[str, str]] | None = None,
) -> dict[tuple[str, str], dict]:
    """Read numeric/color parameters in touched categories + master set tabs for fast linked-change diffing."""
    snap: dict[tuple[str, str], dict] = {}
    for sec in sorted(sections):
        cats = bridge.get_categories(sec)
        target_cats = []
        for idx, cat_info in enumerate(cats):
            cat = cat_info["name"]
            if cat.casefold() in SKIP_PARAM_CATEGORIES:
                continue
            if cat_info.get("kind") != "parametric" and sec != "Outfit":
                continue
            # Include touched categories plus the section's master set (index 0, e.g. 顔セット / 体型)
            if touched_categories is None or idx == 0 or (sec, cat) in touched_categories:
                target_cats.append(cat)
        for cat in target_cats:
            _, _, tab = bridge.get_tab(sec, cat, refresh=True)
            for p in list(tab.get("parameters") or []) + list(tab.get("globals") or []):
                addr = p.get("key") or p.get("path")
                if addr and (sec, addr) not in snap:
                    snap[(sec, addr)] = {
                        "section": sec,
                        "category": cat,
                        "path": p.get("path"),
                        "key": p.get("key"),
                        "label": p.get("label"),
                        "kind": p.get("kind"),
                        "value": p.get("value"),
                    }
    return snap


def _normalize_pose_spec(spec: dict) -> dict:
    """Allow concise top-level expression keys (blink=1, aa=0.8) alongside explicit weights={...}."""
    known_pose_keys = {"name", "time_s", "weights", "head_yaw", "head_pitch", "head_roll", "gaze_yaw", "gaze_pitch"}
    weights = dict(spec.get("weights") or {})
    for k, v in spec.items():
        if k not in known_pose_keys and isinstance(v, (int, float)):
            weights[k] = float(v)
    out = {k: spec[k] for k in ("name", "head_yaw", "head_pitch", "head_roll", "gaze_yaw", "gaze_pitch") if k in spec}
    out["weights"] = weights
    return out


def _interpolate_keyframes(keyframes: list[dict], fps: int, sample_frames: list[int] | None) -> list[dict]:
    keys = sorted([(float(k["time_s"]), _normalize_pose_spec(k)) for k in keyframes], key=lambda x: x[0])
    if not keys:
        raise BridgeError("keyframes cannot be empty")
    indices = sample_frames if sample_frames else sorted({round(t * fps) for t, _ in keys})
    out = []
    for idx in indices:
        t = idx / fps
        if t <= keys[0][0]:
            p = dict(keys[0][1])
        elif t >= keys[-1][0]:
            p = dict(keys[-1][1])
        else:
            p = {}
            for (t0, a), (t1, b) in zip(keys, keys[1:]):
                if t <= t1:
                    w = (t - t0) / max(1e-6, t1 - t0)
                    for ang in ("head_yaw", "head_pitch", "head_roll", "gaze_yaw", "gaze_pitch"):
                        va, vb = float(a.get(ang, 0.0)), float(b.get(ang, 0.0))
                        if va != 0.0 or vb != 0.0:
                            p[ang] = va + (vb - va) * w
                    all_w = set(a["weights"]) | set(b["weights"])
                    p["weights"] = {
                        k: float(a["weights"].get(k, 0.0)) + (float(b["weights"].get(k, 0.0)) - float(a["weights"].get(k, 0.0))) * w
                        for k in all_w
                    }
                    break
        p["name"] = f"f{idx} ({t:.2f}s)"
        out.append(p)
    return out


class LiteTools:
    def __init__(self, bridge: StudioBridge):
        self.bridge = bridge

    def call(self, name: str, args: dict) -> tuple[dict, Image.Image | None]:
        fn = getattr(self, f"tool_{name}", None)
        if fn is None:
            raise BridgeError(f"Unknown tool: {name}")
        return fn(args or {})

    # ------------------------------------------------------------------
    # 1. project  (+ rich status + lightweight branching & partial merge)
    # ------------------------------------------------------------------
    def _branch_file(self, name: str) -> Path:
        safe = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", name.strip())
        if not safe:
            raise BridgeError("Invalid branch name")
        self.bridge.branch_dir.mkdir(parents=True, exist_ok=True)
        return self.bridge.branch_dir / f"{safe}.json"

    def tool_project(self, a: dict) -> tuple[dict, Image.Image | None]:
        action = a.get("action", "status")
        if action == "status":
            if "idle_timeout_s" in a:
                self.bridge.set_idle_timeout(a["idle_timeout_s"])
            st = self.bridge.status_dict()
            if st["running"] and st["in_edit"]:
                try:
                    live = self.bridge.companion_call("status")
                    st["live"] = {
                        "edit_mode": live.get("edit_mode"),
                        "active_category": live.get("active_category"),
                        "is_unsaved": live.get("is_unsaved"),
                        "can_undo": live.get("can_undo"),
                        "can_redo": live.get("can_redo"),
                        "blendshape_count": live.get("blendshape_count"),
                        "blendshapes": live.get("blendshapes"),
                        "bones": live.get("bones"),
                        "bone_paths": live.get("bone_paths"),
                        "face_root_bone": live.get("face_root_bone"),
                        "lights": live.get("lights"),
                        "camera": live.get("camera"),
                    }
                except BridgeError as exc:
                    st["live_status_error"] = str(exc)
            if self.bridge.branch_dir.is_dir():
                st["branches"] = sorted(p.stem for p in self.bridge.branch_dir.glob("*.json"))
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

        # ---------- Requirement 7: Lightweight KB-sized branches & partial merge ----------
        if action == "branch_save":
            self.bridge.require_model()
            bname = a.get("branch") or a.get("name")
            if not bname:
                raise BridgeError("branch_save requires `branch` name (e.g. 'eyes_v2')")
            raw_secs = a.get("sections") or list(SECTIONS)
            secs = [self.bridge.resolve_section(s) for s in raw_secs]
            only_cats_raw = a.get("categories")
            categories_data: dict[str, dict[str, dict]] = {}
            param_count = 0
            for sec in secs:
                categories_data[sec] = {}
                all_cats = self.bridge.get_categories(sec, refresh=True)
                allowed_cats = None
                if only_cats_raw:
                    allowed_cats = {self.bridge.resolve_category(sec, c)[1] for c in only_cats_raw}
                for cat_info in all_cats:
                    cat = cat_info["name"]
                    if cat.casefold() in SKIP_PARAM_CATEGORIES:
                        continue
                    if allowed_cats is not None and cat not in allowed_cats:
                        continue
                    sel = None
                    if cat_info.get("kind") != "parametric" or a.get("include_presets", True):
                        try:
                            _, _, presets = self.bridge.get_presets(sec, cat, refresh=True)
                            sel = next((p for p in presets if p.get("selected")), None)
                        except BridgeError:
                            sel = None
                    params = []
                    if cat_info.get("kind") == "parametric" or sec == "Outfit":
                        _, _, tab = self.bridge.get_tab(sec, cat, refresh=True)
                        for p in list(tab.get("parameters") or []) + list(tab.get("globals") or []):
                            if p.get("value") is not None:
                                params.append(
                                    {
                                        "path": p.get("path"),
                                        "key": p.get("key"),
                                        "label": p.get("label"),
                                        "kind": p.get("kind"),
                                        "value": p.get("value"),
                                    }
                                )
                        param_count += len(params)
                    categories_data[sec][cat] = {
                        "selected_preset": {"id": sel["id"], "name": sel["name"], "kind": sel["kind"]} if sel else None,
                        "parameters": params,
                    }

            bfile = self._branch_file(bname)
            vroid_copy = None
            if a.get("include_textures"):
                snap = self.bridge.ensure_disk_snapshot()
                vroid_copy = bfile.with_suffix(".vroid")
                shutil.copy2(snap, vroid_copy)

            payload = {
                "branch": bfile.stem,
                "saved_at": datetime.now(timezone.utc).isoformat(),
                "source_path": str(self.bridge.current_path) if self.bridge.current_path else None,
                "sections": secs,
                "data": categories_data,
                "texture_vroid": str(vroid_copy) if vroid_copy else None,
            }
            bfile.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return {
                "branch": bfile.stem,
                "file": str(bfile),
                "bytes": bfile.stat().st_size,
                "sections": secs,
                "parameter_count": param_count,
                "texture_vroid": str(vroid_copy) if vroid_copy else None,
            }, None

        if action == "branch_list":
            rows = []
            if self.bridge.branch_dir.is_dir():
                for bf in sorted(self.bridge.branch_dir.glob("*.json")):
                    try:
                        d = json.loads(bf.read_text("utf-8"))
                        rows.append(
                            {
                                "branch": d.get("branch", bf.stem),
                                "saved_at": d.get("saved_at"),
                                "sections": d.get("sections"),
                                "bytes": bf.stat().st_size,
                                "has_texture_snapshot": bool(d.get("texture_vroid") and Path(d["texture_vroid"]).is_file()),
                            }
                        )
                    except Exception:
                        continue
            return {"count": len(rows), "branches": rows}, None

        if action in ("branch_load", "branch_merge"):
            self.bridge.require_model()
            if action == "branch_load":
                bname = a.get("branch") or a.get("name")
                if not bname:
                    raise BridgeError("branch_load requires `branch`")
                bf = self._branch_file(bname)
                if not bf.is_file():
                    raise BridgeError(f"Branch '{bname}' not found")
                bdata = json.loads(bf.read_text("utf-8"))
                parts = [{"branch": bname, "section": s} for s in bdata.get("sections", [])]
            else:
                parts = a.get("parts") or a.get("sources") or []
                if not parts:
                    raise BridgeError("branch_merge requires `parts` list, e.g. [{'branch':'eyes_v2','section':'Face','categories':['Eye Sets','Irises']}]")

            preset_ops = []
            # Deduplicate params by path (later source in `parts` wins) & diff against live model so only changed params run!
            desired_params: dict[str, dict] = {}
            current_vals_cache: dict[tuple[str, str], dict[str, object]] = {}
            merged_summary = []
            touched_secs = set()
            texture_copies = []

            for spec in parts:
                bf = self._branch_file(spec["branch"])
                if not bf.is_file():
                    raise BridgeError(f"Branch '{spec['branch']}' not found")
                bdata = json.loads(bf.read_text("utf-8"))
                sec = self.bridge.resolve_section(spec.get("section") or (bdata.get("sections") or ["Face"])[0])
                sec_map = bdata.get("data", {}).get(sec, {})
                if not sec_map:
                    continue
                wanted_cats = spec.get("categories")
                if wanted_cats:
                    resolved_cats = [self.bridge.resolve_category(sec, c)[1] for c in wanted_cats]
                else:
                    resolved_cats = [c for c in sec_map.keys() if c.casefold() not in SKIP_PARAM_CATEGORIES]
                apply_presets = bool(spec.get("apply_presets", False))
                touched_secs.add(sec)
                applied_p = 0
                for cat in resolved_cats:
                    entry = sec_map.get(cat)
                    if not entry:
                        continue
                    if apply_presets and entry.get("selected_preset"):
                        preset_ops.append(
                            {
                                "method": "select_preset",
                                "arguments": {"section": sec, "category": cat, "index": entry["selected_preset"]["id"]},
                            }
                        )
                    if (sec, cat) not in current_vals_cache and not apply_presets:
                        _, _, live_tab = self.bridge.get_tab(sec, cat, refresh=True)
                        cur_map: dict[str, object] = {}
                        for lp in list(live_tab.get("parameters") or []) + list(live_tab.get("globals") or []):
                            if lp.get("path"):
                                cur_map[lp["path"]] = lp.get("value")
                            if lp.get("key"):
                                cur_map[lp["key"]] = lp.get("value")
                        current_vals_cache[(sec, cat)] = cur_map
                    cur_map = current_vals_cache.get((sec, cat), {})
                    for param in entry.get("parameters", []):
                        val = param.get("value")
                        if val is None:
                            continue
                        pkey = param.get("key") or param["path"]
                        # Skip no-op writes when the current avatar already has the exact same value
                        if not apply_presets:
                            cur_v = cur_map.get(param["path"], cur_map.get(param.get("key")))
                            if cur_v is not None:
                                try:
                                    if abs(float(val) - float(cur_v)) <= 1e-4:
                                        continue
                                except (TypeError, ValueError):
                                    if str(val) == str(cur_v):
                                        continue
                        desired_params[pkey] = {
                            "method": "set_param",
                            "arguments": {
                                "section": sec,
                                "category": cat,
                                "index": param["path"],
                                "value": str(val),
                            },
                        }
                        applied_p += 1
                merged_summary.append({"branch": spec["branch"], "section": sec, "categories": resolved_cats, "changed_params": applied_p})

                if spec.get("texture_parts") and bdata.get("texture_vroid") and Path(bdata["texture_vroid"]).is_file():
                    texture_copies.append((Path(bdata["texture_vroid"]), list(spec["texture_parts"])))

            param_ops = list(desired_params.values())
            if preset_ops:
                self.bridge.mcp_call("batch", {"operations": preset_ops}, timeout=180.0)
            if param_ops:
                # Chunk into batches of 40 so Studio never times out even on large cross-character merges
                for i in range(0, len(param_ops), 40):
                    self.bridge.mcp_call("batch", {"operations": param_ops[i : i + 40]}, timeout=180.0)
            if preset_ops or param_ops:
                self.bridge.dirty = True
                for s in touched_secs:
                    self.bridge.invalidate_cache(s)

            copied_layers = []
            if texture_copies:
                cur_snap = self.bridge.ensure_disk_snapshot()
                assert self.bridge.temp_dir is not None
                for donor_vroid, part_flts in texture_copies:
                    nxt = self.bridge.temp_dir / f"merge-{uuid.uuid4().hex[:10]}.vroid"
                    got = vroid_zip.copy_layers(donor_vroid, cur_snap, nxt, part_flts)
                    if got:
                        copied_layers.extend(got)
                        cur_snap = nxt
                if copied_layers:
                    orig_path = self.bridge.current_path
                    self.bridge.open_model(cur_snap, track_as_current=False, is_temp=True)
                    self.bridge.current_path = orig_path
                    self.bridge.dirty = True

            saved = str(self.bridge.save_model(a.get("save_path"))) if a.get("save") else None
            im, snap_meta = _snap_option(self.bridge, a.get("snap", True))
            return {"merged": merged_summary, "copied_layers": copied_layers, "saved": saved, "snap": snap_meta}, im

        raise BridgeError(f"Unknown project action '{action}'")

    # ------------------------------------------------------------------
    # 2. inspect
    # ------------------------------------------------------------------
    def tool_inspect(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        kind = a.get("kind")
        if kind in ("expressions", "scene"):
            st = self.bridge.companion_call("status")
            if kind == "expressions":
                return {"blendshape_count": st.get("blendshape_count"), "blendshapes": st.get("blendshapes")}, None
            return st, None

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

        items_out = [{"index": r["id"], "name": r["name"], "kind": r["kind"], "selected": r.get("selected")} for r in picked]
        if a.get("text_only"):
            return {"section": sec, "category": cat, "total": len(rows), "shown": len(items_out), "items": items_out}, None

        render_ids = [r["id"] for r in picked if r.get("kind") != "clear"]
        thumbs = self.bridge.preset_thumbnails(sec, cat, render_ids) if render_ids else {}
        tiles = [
            {"index": r["id"], "name": r["name"], "kind": r["kind"], "selected": r.get("selected"), "image": thumbs.get(r["id"])}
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
    # 4. edit  (Presets + batch params + linked-change diff + constrained fit + auto snap/compare)
    # ------------------------------------------------------------------
    def _run_constrained_fit(self, a: dict) -> tuple[dict, Image.Image | None]:
        """In-memory bounded Broyden/damped-LS solver using zero-drift Unity 3D mesh anchors (~3-6s!)."""
        lset_name = a.get("landmark_set", "default")
        lset = self.bridge.landmark_sets.get(lset_name)
        if not lset:
            raise BridgeError(f"Landmark set '{lset_name}' not found. Run `measure(action='mark', ...)` first.")

        # Ensure locked camera is active so pixel grid matches baseline!
        if self.bridge.locked_view:
            self.bridge.apply_camera_spec(self.bridge.locked_view)

        goals = a["targets"]
        protected = list(a.get("protected") or [])
        d0 = float(lset["d0"])
        unit = a.get("target_unit", "px")
        scale = d0 if unit == "baseline_pupil_distance" else 1.0
        tol = float(a.get("tolerance_px", max(2.0, 0.012 * d0)))
        max_iter = max(1, min(8, int(a.get("max_iterations", 4))))

        cand_specs = a.get("candidate_parameters") or []
        if not cand_specs:
            raise BridgeError(
                "Supply `candidate_parameters`, e.g. [{'section':'Face','category':'Eye Sets','param':'EyeOutsideUp'}, ...]"
            )

        # Resolve each candidate parameter to (sec, cat, path, min, max, initial_val)
        cands = []
        default_sec, default_cat = a.get("section", "Face"), a.get("category")
        for item in cand_specs:
            if isinstance(item, str):
                parts = item.split("/")
                if len(parts) >= 3:
                    s_raw, c_raw, pk = parts[0], parts[1], item
                else:
                    s_raw, c_raw, pk = default_sec, default_cat, item
            else:
                s_raw = item.get("section", default_sec)
                c_raw = item.get("category", default_cat)
                pk = item.get("param") or item.get("key") or item.get("path")
            sec, cat, tab = self.bridge.get_tab(s_raw, c_raw, refresh=True)
            pinfo = _find_param(tab, pk)
            cands.append(
                {
                    "section": sec,
                    "category": cat,
                    "path": pinfo["path"],
                    "label": pinfo.get("label"),
                    "min": float(pinfo.get("min", -1.0)),
                    "max": float(pinfo.get("max", 1.0)),
                    "start": float(pinfo.get("value", 0.0)),
                }
            )

        def eval_state(vals: list[float]) -> tuple[list[float], dict[str, float], dict]:
            ops = [
                {
                    "method": "set_param",
                    "arguments": {"section": c["section"], "category": c["category"], "index": c["path"], "value": f"{v:.4f}"},
                }
                for c, v in zip(cands, vals)
            ]
            self.bridge.mcp_call("batch", {"operations": ops}, timeout=60.0)
            meas = self._eval_landmarks_internal(lset)
            vec = []
            errs: dict[str, float] = {}
            for g in goals:
                lm = g["landmark"]
                dr = meas["drift"].get(lm)
                if not dr:
                    raise BridgeError(f"Target landmark '{lm}' not found in landmark set '{lset_name}'")
                ex = dr["dx"] - float(g.get("delta_x", 0.0)) * scale
                ey = dr["dy"] - float(g.get("delta_y", 0.0)) * scale
                vec.extend([ex, ey])
                errs[f"target.{lm}"] = round(math.hypot(ex, ey), 3)
            for p_name in protected:
                if p_name == "pupil_distance":
                    dpd = meas["pupil_distance_px"] - d0
                    vec.append(dpd)
                    errs["pupil_distance"] = round(abs(dpd), 3)
                else:
                    dr = meas["drift"].get(p_name)
                    if not dr:
                        raise BridgeError(f"Protected landmark '{p_name}' not found in landmark set '{lset_name}'")
                    vec.extend([dr["dx"], dr["dy"]])
                    errs[p_name] = round(dr["dist_px"], 3)
            return vec, errs, meas

        start_vals = [c["start"] for c in cands]
        cur_vec, cur_errs, cur_meas = eval_state(start_vals)
        best = {"vals": list(start_vals), "vec": cur_vec, "errs": cur_errs, "meas": cur_meas}
        trials = [{"step": "initial", "values": list(start_vals), "errors_px": cur_errs}]

        k = len(cands)
        if max(cur_errs.values(), default=0.0) > tol:
            # Finite-difference Jacobian probe in memory (super fast!)
            cols: list[list[float]] = []
            for i in range(k):
                probe = list(start_vals)
                span = cands[i]["max"] - cands[i]["min"]
                step = 0.12 * span if probe[i] + 0.12 * span <= cands[i]["max"] else -0.12 * span
                probe[i] += step
                pvec, perrs, pmeas = eval_state(probe)
                trials.append({"step": f"probe_{i}", "values": probe, "errors_px": perrs})
                if max(perrs.values()) < max(best["errs"].values()):
                    best = {"vals": probe, "vec": pvec, "errs": perrs, "meas": pmeas}
                cols.append([(pvec[r] - cur_vec[r]) / step for r in range(len(cur_vec))])
                if max(best["errs"].values()) <= tol:
                    break

            if max(best["errs"].values()) > tol:
                J = [[cols[c][r] for c in range(k)] for r in range(len(cur_vec))]
                for it in range(max_iter):
                    prev = best
                    dp = _solve_damped_lstsq(J, prev["vec"], damping=1e-2)
                    nxt = []
                    for i in range(k):
                        span = cands[i]["max"] - cands[i]["min"]
                        clamped_dp = max(-0.35 * span, min(0.35 * span, dp[i]))
                        nxt.append(max(cands[i]["min"], min(cands[i]["max"], prev["vals"][i] + clamped_dp)))
                    if math.sqrt(sum((nxt[i] - prev["vals"][i]) ** 2 for i in range(k))) < 1e-3:
                        break
                    nvec, nerrs, nmeas = eval_state(nxt)
                    trials.append({"step": f"iter_{it + 1}", "values": nxt, "errors_px": nerrs})
                    if max(nerrs.values()) < max(best["errs"].values()):
                        best = {"vals": nxt, "vec": nvec, "errs": nerrs, "meas": nmeas}
                    if max(best["errs"].values()) <= tol:
                        break
                    # Broyden rank-1 Jacobian update
                    u = [nxt[i] - prev["vals"][i] for i in range(k)]
                    uu = sum(x * x for x in u)
                    if uu > 1e-10:
                        for r_idx in range(len(nvec)):
                            pred_diff = sum(J[r_idx][j] * u[j] for j in range(k))
                            err_r = (nvec[r_idx] - prev["vec"][r_idx]) - pred_diff
                            for j in range(k):
                                J[r_idx][j] += (err_r * u[j]) / uu

        passed = max(best["errs"].values(), default=0.0) <= tol
        keep_vals = best["vals"] if (passed or a.get("keep_best", True)) else start_vals
        _, final_errs, final_meas = eval_state(keep_vals)
        self.bridge.dirty = True
        self.bridge.invalidate_cache()

        saved_path = str(self.bridge.save_model(a.get("save_path"))) if (a.get("save") and passed) else None
        im, _ = _capture_locked_or_current(self.bridge)
        annotated = annotate_landmarks(
            im,
            final_meas["points"],
            final_meas.get("lower_face_widths"),
            [f"Fit {'PASS' if passed else 'BEST'} (tol {tol:.2f}px)"] + [f"{k}: {v:.2f}px" for k, v in final_errs.items()],
        )
        return {
            "passed": passed,
            "tolerance_px": tol,
            "parameters": [
                {"path": c["path"], "label": c["label"], "before": round(c["start"], 4), "after": round(v, 4)}
                for c, v in zip(cands, keep_vals)
            ],
            "final_errors_px": final_errs,
            "trials_run": len(trials),
            "saved": saved_path,
        }, annotated

    def tool_edit(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        if a.get("targets"):
            return self._run_constrained_fit(a)

        default_section = a.get("section")
        default_category = a.get("category")

        preset_specs = []
        if a.get("preset") is not None:
            preset_specs.append(a["preset"])
        if a.get("presets"):
            preset_specs.extend(a["presets"])

        ops = []
        applied_presets = []
        touched_sections: set[str] = set()
        touched_categories: set[tuple[str, str]] = set()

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
            touched_categories.add((sec, cat))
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

            ops.append({"method": "select_preset", "arguments": {"section": sec, "category": cat, "index": chosen["id"]}})
            applied_presets.append({"section": sec, "category": cat, "index": chosen["id"], "name": chosen["name"], "kind": chosen["kind"]})

        # Optional before-snapshot for linked-parameter change detection (Requirement 2)
        diff_linked = bool(a.get("diff_linked", False))
        before_snapshot = None

        if ops:
            if diff_linked:
                before_snapshot = _snapshot_section_params(self.bridge, touched_sections, touched_categories)
            res = self.bridge.mcp_call("batch", {"operations": ops}, timeout=120.0)
            for item in res:
                if not item.get("ok"):
                    raise BridgeError(f"Preset failed: {item.get('error')}")
            self.bridge.dirty = True
            for sec in touched_sections:
                self.bridge.invalidate_cache(sec)

        param_ops = []
        applied_params = []
        raw_params = a.get("params")
        entries: list[dict] = []
        if isinstance(raw_params, dict):
            for k, v in raw_params.items():
                entries.append({"param": k, "value": v})
        elif isinstance(raw_params, list):
            entries = list(raw_params)

        resolved_entries = []
        for entry in entries:
            sec_raw = entry.get("section") or default_section
            cat_raw = entry.get("category") or default_category
            pkey = entry.get("param") or entry.get("key") or entry.get("path") or entry.get("label")
            if pkey is None:
                raise BridgeError("Each param edit needs `param` (or dict key)")
            if not (sec_raw and cat_raw) and "/" in str(pkey):
                parts = str(pkey).split("/")
                if len(parts) >= 3:
                    sec_raw, cat_raw = parts[0], parts[1]
                elif len(parts) == 2 and parts[0].casefold() in ("hairstyle", "skin"):
                    sec_raw = "Hairstyle" if parts[0].casefold() == "hairstyle" else "Face"
                    cat_raw = "Front" if sec_raw == "Hairstyle" else "Skin"
            if not (sec_raw and cat_raw):
                raise BridgeError(f"Parameter '{pkey}' needs `section` and `category` (or full path 'Section/Category/Name').")
            sec, cat, tab = self.bridge.get_tab(sec_raw, cat_raw)
            pinfo = _find_param(tab, pkey)
            touched_sections.add(sec)
            touched_categories.add((sec, cat))
            resolved_entries.append((sec, cat, pinfo, entry["value"]))

        if resolved_entries and diff_linked and before_snapshot is None:
            before_snapshot = _snapshot_section_params(self.bridge, touched_sections, touched_categories)

        requested_addrs = set()
        for sec, cat, pinfo, raw_val in resolved_entries:
            formatted = _format_param_value(pinfo, raw_val)
            requested_addrs.add((sec, pinfo.get("key") or pinfo.get("path")))
            param_ops.append(
                {
                    "method": "set_param",
                    "arguments": {"section": sec, "category": cat, "index": pinfo["path"], "value": formatted},
                }
            )
            applied_params.append(
                {
                    "section": sec,
                    "category": cat,
                    "label": pinfo.get("label"),
                    "path": pinfo.get("path"),
                    "key": pinfo.get("key"),
                    "before": pinfo.get("value"),
                    "requested": formatted,
                }
            )

        if param_ops:
            res = self.bridge.mcp_call("batch", {"operations": param_ops}, timeout=120.0)
            for item, rec in zip(res, applied_params):
                if not item.get("ok"):
                    raise BridgeError(f"set_param failed for {rec['path']}: {item.get('error')}")
                rec["after"] = item.get("result", {}).get("value", rec["requested"])
            self.bridge.dirty = True
            for sec in touched_sections:
                self.bridge.invalidate_cache(sec)

        linked_changes = None
        if diff_linked and before_snapshot is not None:
            after_snapshot = _snapshot_section_params(self.bridge, touched_sections, touched_categories)
            linked_changes = []
            for addr, prev in before_snapshot.items():
                if addr in requested_addrs:
                    continue
                nxt = after_snapshot.get(addr)
                if nxt and nxt["value"] != prev["value"]:
                    linked_changes.append(
                        {
                            "section": prev["section"],
                            "category": prev["category"],
                            "label": prev["label"],
                            "path": prev["path"],
                            "before": prev["value"],
                            "after": nxt["value"],
                        }
                    )

        saved_path = str(self.bridge.save_model(a.get("save_path"))) if a.get("save") else None

        # Instant compare-to-baseline right inside edit (Requirement 1!)
        compare_meta = None
        im = None
        snap_meta = None
        if a.get("compare_to"):
            cname = str(a["compare_to"])
            base = self.bridge.baselines.get(cname)
            if not base:
                raise BridgeError(f"Baseline '{cname}' not found. Available: {list(self.bridge.baselines.keys())}")
            cur_im, snap_meta = _capture_locked_or_current(self.bridge)
            tpath = (self.bridge.temp_dir / f"toggle-{uuid.uuid4().hex[:8]}.png") if self.bridge.temp_dir else None
            im, compare_meta = make_compare_pack(
                base["image"],
                cur_im,
                left_label=cname,
                right_label="Current",
                alpha=float(a.get("alpha", 0.5)),
                crop=a.get("crop"),
                toggle_path=tpath,
            )
        else:
            snap_arg = a.get("snap")
            if snap_arg is None and (applied_presets or applied_params):
                snap_arg = True
            im, snap_meta = _snap_option(self.bridge, snap_arg)

        out = {
            "presets": applied_presets,
            "params": applied_params,
            "saved": saved_path,
            "snap": snap_meta,
        }
        if linked_changes is not None:
            out["linked_changes"] = linked_changes
        if compare_meta is not None:
            out["compare"] = compare_meta
        return out, im

    # ------------------------------------------------------------------
    # 5. snap  (Camera + multi-view + view/light lock + reference video/image alignment + overlay/toggle compare)
    # ------------------------------------------------------------------
    def tool_snap(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        _apply_quality(self.bridge, a)

        if a.get("unlock"):
            self.bridge.locked_view = None

        # Reference image/video load + two-pupil alignment (Requirement 1)
        if a.get("ref_path"):
            ref_path = Path(a["ref_path"]).expanduser().resolve()
            if not ref_path.is_file():
                raise BridgeError(f"Reference file not found: {ref_path}")
            ref_im, ref_meta = load_reference_frame(ref_path, time_s=a.get("time_s"), frame_number=a.get("frame_number"))
            cur_im, cur_meta = _capture_locked_or_current(self.bridge)
            align_meta = None
            aligned = ref_im
            if a.get("ref_pupils"):
                base_pupils = a.get("base_pupils")
                if not base_pupils:
                    # Auto-project exact LeftEye / RightEye bone centers from Unity!
                    ev = self.bridge.companion_call("surface/eval_anchors", {"width": cur_im.width, "height": cur_im.height})
                    bones = ev.get("bones", {})
                    if "left.pupil" not in bones or "right.pupil" not in bones:
                        raise BridgeError("Could not auto-detect model eye bones; provide `base_pupils` [[xL,yL],[xR,yR]].")
                    base_pupils = [bones["left.pupil"], bones["right.pupil"]]
                aligned, align_meta = align_by_pupils(ref_im, a["ref_pupils"], cur_im.size, base_pupils)

            ref_name = str(a.get("save_baseline") or "ref")
            self.bridge.baselines[ref_name] = {"image": aligned, "meta": {**ref_meta, "alignment": align_meta}}
            tpath = (
                Path(a["toggle_path"]).expanduser().resolve()
                if a.get("toggle_path")
                else (self.bridge.temp_dir / f"toggle-{ref_name}-{uuid.uuid4().hex[:6]}.png" if self.bridge.temp_dir else None)
            )
            strip, cmp_meta = make_compare_pack(
                aligned,
                cur_im,
                left_label=ref_name,
                right_label="Current",
                alpha=float(a.get("alpha", 0.5)),
                crop=a.get("crop"),
                toggle_path=tpath,
            )
            if a.get("save_path"):
                sp = Path(a["save_path"]).expanduser().resolve()
                sp.parent.mkdir(parents=True, exist_ok=True)
                strip.save(sp, "PNG")
                cmp_meta["saved_path"] = str(sp)
            return {"reference": ref_meta, "saved_as": ref_name, "alignment": align_meta, "compare": cmp_meta, "view": cur_meta}, strip

        # Multi-view grid
        if a.get("views"):
            im, meta = _capture_views(self.bridge, [str(v) for v in a["views"]])
            out = {"views": meta, "quality": dict(self.bridge.quality)}
            if a.get("save_path"):
                sp = Path(a["save_path"]).expanduser().resolve()
                sp.parent.mkdir(parents=True, exist_ok=True)
                im.save(sp, "PNG")
                out["saved_path"] = str(sp)
            return out, im

        # Camera / Lighting / Locked View setup
        cam_spec = {k: a[k] for k in ("reset", "region", "angle", "angles", "zoom", "pan", "projection", "light") if k in a}
        if "angle" in cam_spec:
            cam_spec["angle"] = ANGLE_MAP.get(str(cam_spec["angle"]).lower(), cam_spec["angle"])

        if cam_spec:
            cam_state = self.bridge.apply_camera_spec(cam_spec)
            if a.get("lock"):
                self.bridge.locked_view = {**cam_spec, "reset": True}
                if a.get("pose"):
                    self.bridge.locked_view["pose"] = _normalize_pose_spec(a["pose"])
        elif self.bridge.locked_view and not a.get("unlock"):
            cam_state = self.bridge.apply_camera_spec(self.bridge.locked_view)
        else:
            cam_state = self.bridge.mcp_call("camera", {"action": "probe"})

        pose_spec = a.get("pose") or (self.bridge.locked_view.get("pose") if self.bridge.locked_view else None)
        if pose_spec:
            res = self.bridge.companion_call("pose/apply", {**_normalize_pose_spec(pose_spec), "capture": True, "restore": True})
            im = decode_b64_png(res["png_base64"])
        else:
            im = self.bridge.screenshot()

        out: dict = {"camera": cam_state, "size": list(im.size), "quality": dict(self.bridge.quality), "locked": bool(self.bridge.locked_view)}

        if a.get("save_baseline") or (a.get("lock") and not a.get("compare_to")):
            bname = str(a.get("save_baseline") or "baseline")
            self.bridge.baselines[bname] = {"image": im.copy(), "meta": out}
            out["saved_baseline"] = bname

        if a.get("compare_to"):
            cname = str(a["compare_to"])
            base = self.bridge.baselines.get(cname)
            if not base:
                raise BridgeError(f"Baseline '{cname}' not found. Available: {list(self.bridge.baselines.keys())}")
            tpath = (
                Path(a["toggle_path"]).expanduser().resolve()
                if a.get("toggle_path")
                else (self.bridge.temp_dir / f"toggle-{cname}-{uuid.uuid4().hex[:6]}.png" if self.bridge.temp_dir else None)
            )
            im, cmp_meta = make_compare_pack(
                base["image"],
                im,
                left_label=cname,
                right_label="Current",
                alpha=float(a.get("alpha", 0.5)),
                crop=a.get("crop"),
                toggle_path=tpath,
            )
            out["compare"] = cmp_meta

        if a.get("save_path"):
            sp = Path(a["save_path"]).expanduser().resolve()
            sp.parent.mkdir(parents=True, exist_ok=True)
            im.save(sp, "PNG")
            out["saved_path"] = str(sp)
        return out, im

    # ------------------------------------------------------------------
    # 6. pose  (Requirement 4: live expression/head/gaze sequence + baseline compare + 1-click reset)
    # ------------------------------------------------------------------
    def tool_pose(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        action = a.get("action", "run")

        if action == "reset":
            res = self.bridge.companion_call("pose/reset")
            im, snap_meta = _snap_option(self.bridge, a.get("snap"))
            return {**res, "snap": snap_meta}, im

        if self.bridge.locked_view:
            self.bridge.apply_camera_spec(self.bridge.locked_view)
        elif a.get("view"):
            reg, ang = _parse_view(a["view"])
            self.bridge.mcp_call("camera", {"action": "frame", "region": reg, "angle": ang})

        restore = bool(a.get("restore", action != "apply"))

        # Reuse exact pose script from baseline when comparing!
        if a.get("compare_to") and not a.get("poses") and not a.get("keyframes"):
            base_pb = self.bridge.pose_baselines.get(a["compare_to"])
            if not base_pb:
                raise BridgeError(f"Pose baseline '{a['compare_to']}' not found. Available: {list(self.bridge.pose_baselines.keys())}")
            pose_list = base_pb["poses"]
        elif a.get("keyframes"):
            pose_list = _interpolate_keyframes(a["keyframes"], int(a.get("fps", 30)), a.get("sample_frames"))
        elif a.get("poses"):
            pose_list = [_normalize_pose_spec(p) for p in a["poses"]]
        else:
            # Single pose directly from top-level args
            pose_list = [_normalize_pose_spec(a)]

        res = self.bridge.companion_call("pose/sequence", {"poses": pose_list, "restore": restore}, timeout=90.0)
        raw_frames = res.get("frames", [])
        panels: list[tuple[str, Image.Image]] = []
        meta_frames = []
        for idx, f in enumerate(raw_frames):
            lbl = f.get("name") or f"pose_{idx}"
            im_f = decode_b64_png(f["png_base64"])
            panels.append((lbl, im_f))
            meta_frames.append({k: v for k, v in f.items() if k != "png_base64"})

        if a.get("save_baseline"):
            self.bridge.pose_baselines[str(a["save_baseline"])] = {"poses": pose_list, "frames": panels}

        if a.get("compare_to"):
            cname = str(a["compare_to"])
            base_pb = self.bridge.pose_baselines.get(cname)
            if not base_pb:
                raise BridgeError(f"Pose baseline '{cname}' not found")
            out_img = make_pose_compare_grid(base_pb["frames"], panels)
        else:
            out_img = make_multiview_grid(panels, max_panel_side=460)

        if a.get("save_path"):
            sp = Path(a["save_path"]).expanduser().resolve()
            sp.parent.mkdir(parents=True, exist_ok=True)
            out_img.save(sp, "PNG")

        return {
            "count": len(meta_frames),
            "restored_to_zero": restore,
            "saved_baseline": a.get("save_baseline"),
            "compared_to": a.get("compare_to"),
            "frames": meta_frames,
        }, out_img

    # ------------------------------------------------------------------
    # 7. measure  (Requirement 5: zero-drift 3D mesh-anchored landmarks & multi-height lower-face widths)
    # ------------------------------------------------------------------
    def _eval_landmarks_internal(self, lset: dict, lower_ratios: list[float] | None = None) -> dict:
        w, h = lset["size"]
        payload: dict = {"width": w, "height": h, "anchors": lset["anchors"]}
        ev = self.bridge.companion_call("surface/eval_anchors", payload)
        pts: dict[str, list[float]] = {}
        for k, xy in (ev.get("bones") or {}).items():
            pts[k] = xy
        for k, info in (ev.get("anchors") or {}).items():
            pts[k] = info["xy"]

        # Compute mouth & chin Y for multi-height lower-face silhouette scan
        ratios = lower_ratios if lower_ratios is not None else lset.get("lower_face_ratios", [0.25, 0.5, 0.75])
        ml_pt = pts.get("mouth_left") or pts.get("mouth.left")
        mr_pt = pts.get("mouth_right") or pts.get("mouth.right")
        mc_pt = pts.get("mouth_center") or pts.get("mouth.center")
        chin_pt = pts.get("chin_bottom") or pts.get("chin.bottom")
        mouth_y = None
        if ml_pt and mr_pt:
            mouth_y = 0.5 * (ml_pt[1] + mr_pt[1])
        elif mc_pt:
            mouth_y = mc_pt[1]
        chin_y = chin_pt[1] if chin_pt else None

        # Fallback estimate from pupils if mouth/chin not marked yet
        d0_now = (
            math.hypot(pts["right.pupil"][0] - pts["left.pupil"][0], pts["right.pupil"][1] - pts["left.pupil"][1])
            if ("left.pupil" in pts and "right.pupil" in pts)
            else lset.get("d0", 0.0)
        )
        if mouth_y is None and "left.pupil" in pts and "right.pupil" in pts and d0_now > 1:
            eye_y = 0.5 * (pts["left.pupil"][1] + pts["right.pupil"][1])
            mouth_y = eye_y + 0.72 * d0_now
            chin_y = eye_y + 1.18 * d0_now

        lower_widths = []
        if mouth_y is not None and chin_y is not None and chin_y > mouth_y + 4:
            scan_ys = [round(mouth_y + r * (chin_y - mouth_y), 2) for r in ratios]
            ev2 = self.bridge.companion_call("surface/eval_anchors", {"width": w, "height": h, "scan_ys": scan_ys})
            d_ref = lset.get("d0") or d0_now
            for r, row in zip(ratios, ev2.get("silhouette_widths", [])):
                wpx = row.get("width_px")
                lower_widths.append(
                    {
                        "ratio_from_mouth_to_chin": r,
                        **row,
                        "ratio_d0": round(wpx / d_ref, 4) if (wpx is not None and d_ref > 1e-3) else None,
                    }
                )

        # Derived metrics (eye widths/heights, lip width, pupil distance)
        d_ref = lset.get("d0") or d0_now
        metrics: dict[str, dict] = {}

        def dist_metric(key: str, p1: str, p2: str):
            if p1 in pts and p2 in pts:
                px = math.hypot(pts[p2][0] - pts[p1][0], pts[p2][1] - pts[p1][1])
                metrics[key] = {"px": round(px, 2), "ratio_d0": round(px / d_ref, 4) if d_ref > 1e-3 else None}

        dist_metric("pupil_distance", "left.pupil", "right.pupil")
        dist_metric("left_eye_width", "left.inner_canthus", "left.outer_canthus")
        dist_metric("right_eye_width", "right.inner_canthus", "right.outer_canthus")
        dist_metric("left_eye_height", "left.eye_top", "left.eye_bottom")
        dist_metric("right_eye_height", "right.eye_top", "right.eye_bottom")
        if "mouth_left" in pts and "mouth_right" in pts:
            dist_metric("lip_width", "mouth_left", "mouth_right")
        else:
            dist_metric("lip_width", "mouth.left", "mouth.right")

        drift = {}
        for k, xy in pts.items():
            if k in lset.get("base_points", {}):
                bx, by = lset["base_points"][k]
                dx, dy = xy[0] - bx, xy[1] - by
                drift[k] = {"dx": round(dx, 2), "dy": round(dy, 2), "dist_px": round(math.hypot(dx, dy), 2)}

        return {
            "points": pts,
            "pupil_distance_px": round(d0_now, 2),
            "baseline_d0_px": round(d_ref, 2),
            "metrics": metrics,
            "lower_face_widths": lower_widths,
            "drift": drift,
        }

    def tool_measure(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        action = a.get("action", "measure")
        name = str(a.get("name") or a.get("set") or "default")
        ratios_arg = a.get("lower_face_ratios") if a.get("lower_face_ratios") is not None else a.get("lower_face_heights")

        if action == "clear":
            self.bridge.landmark_sets.pop(name, None)
            return {"cleared": name}, None

        if self.bridge.locked_view:
            self.bridge.apply_camera_spec(self.bridge.locked_view)
        im, _ = _capture_locked_or_current(self.bridge)
        w, h = im.size

        if action == "mark":
            raw_pts = a.get("points") or a.get("marks") or {}
            anchors = {}
            unanchored = {}
            if raw_pts:
                keys = list(raw_pts.keys())
                coords = [[float(raw_pts[k][0]), float(raw_pts[k][1])] for k in keys]
                picked = self.bridge.companion_call("surface/pick", {"points": coords, "width": w, "height": h})
                for k, xy, hits in zip(keys, coords, picked.get("results", [])):
                    if hits:
                        h0 = hits[0]
                        anchors[k] = {
                            "mesh": h0["mesh"],
                            "submesh": h0["submesh"],
                            "triangle": h0["triangle"],
                            "bary": h0["bary"],
                            "part_guess": h0["part_guess"],
                        }
                    else:
                        unanchored[k] = xy

            # Initial evaluation gets exact bone pupils + anchored points
            temp_lset = {
                "size": [w, h],
                "anchors": anchors,
                "base_points": {},
                "d0": 0.0,
                "lower_face_ratios": ratios_arg if ratios_arg is not None else [0.25, 0.5, 0.75],
            }
            ev = self._eval_landmarks_internal(temp_lset)
            base_points = {**unanchored, **ev["points"]}
            d0 = ev["pupil_distance_px"]
            temp_lset["base_points"] = base_points
            temp_lset["d0"] = d0
            self.bridge.landmark_sets[name] = temp_lset
            ev = self._eval_landmarks_internal(temp_lset)
            summary = [f"Set '{name}' | D0={d0:.1f}px | Anchored 3D: {len(anchors)}"]
            for mk, mv in ev["metrics"].items():
                summary.append(f"{mk}: {mv['px']}px ({mv['ratio_d0']}D)")
            ann = annotate_landmarks(im, ev["points"], ev["lower_face_widths"], summary)
            return {"name": name, "anchored_3d": list(anchors.keys()), "unanchored": list(unanchored.keys()), **ev}, ann

        # action == "measure"
        lset = self.bridge.landmark_sets.get(name)
        if not lset:
            # Even without manual marking, auto-measure bone pupils + lower-face widths!
            lset = {"size": [w, h], "anchors": {}, "base_points": {}, "d0": 0.0, "lower_face_ratios": ratios_arg if ratios_arg is not None else [0.25, 0.5, 0.75]}
        ev = self._eval_landmarks_internal(lset, ratios_arg)
        summary = [f"Measure '{name}' | D0={ev['pupil_distance_px']:.1f}px"]
        for mk, mv in ev["metrics"].items():
            summary.append(f"{mk}: {mv['px']}px ({mv['ratio_d0']}D)")
        ann = annotate_landmarks(im, ev["points"], ev["lower_face_widths"], summary)
        return {"name": name, **ev}, ann

    # ------------------------------------------------------------------
    # 8. texture  (Requirement 3: 3D pick + screen/UV stroke + instant blink check + whole-layer PNG ops)
    # ------------------------------------------------------------------
    def tool_texture(self, a: dict) -> tuple[dict, Image.Image | None]:
        action = a.get("action", "list")

        if action == "pick":
            self.bridge.require_model()
            if not a.get("point"):
                raise BridgeError("texture(action='pick') requires `point: [x, y]`")
            im, _ = _capture_locked_or_current(self.bridge)
            picked = self.bridge.companion_call(
                "surface/pick",
                {"point": [float(a["point"][0]), float(a["point"][1])], "width": im.width, "height": im.height},
            )
            hits = picked.get("hits", [])
            vroid_snap = self.bridge.ensure_disk_snapshot()
            for h in hits[:4]:
                h["matched_layers"] = vroid_zip.match_layers_for_part_guess(vroid_snap, h["part_guess"], h["material"])
            return {"point": a["point"], "image_size": picked["size"], "hits": hits}, None

        vroid_src = Path(a["vroid_path"]).expanduser().resolve() if a.get("vroid_path") else self.bridge.ensure_disk_snapshot()

        if action == "list":
            rows = vroid_zip.list_layers(vroid_src, query=a.get("query"), bitmap_only=bool(a.get("bitmap_only", True)))
            return {"count": len(rows), "layers": rows[:100]}, None

        if action == "export":
            out_path = (
                Path(a["output_path"]).expanduser().resolve()
                if a.get("output_path")
                else (self.bridge.temp_dir or Path.cwd()) / f"layer-{uuid.uuid4().hex[:8]}.png"
            )
            info, img = vroid_zip.export_layer(
                vroid_src, out_path, layer_id=a.get("layer_id"), part=a.get("part"), name=a.get("name")
            )
            return info, (img if a.get("include_image", True) else None)

        if action == "stroke":
            pts = a.get("points")
            if not pts or len(pts) < 1:
                raise BridgeError("texture(action='stroke') requires `points` [[x, y], ...]")
            coord_space = a.get("coordinate_space", "screen_px")
            target_layer_id = a.get("layer_id")
            target_part = a.get("part")
            target_name = a.get("name")
            segments_px: list[list[tuple[float, float]]] = []

            if coord_space == "screen_px":
                self.bridge.require_model()
                im, _ = _capture_locked_or_current(self.bridge)
                # Interpolate screen polyline densely (every ~2px)
                dense = [[float(pts[0][0]), float(pts[0][1])]]
                for p0, p1 in zip(pts, pts[1:]):
                    steps = max(1, math.ceil(math.hypot(p1[0] - p0[0], p1[1] - p0[1]) / 2.0))
                    for s in range(1, steps + 1):
                        t = s / steps
                        dense.append([p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t])

                pick_payload: dict = {"points": dense, "width": im.width, "height": im.height}
                if a.get("material"):
                    pick_payload["material"] = a["material"]
                picked = self.bridge.companion_call("surface/pick", pick_payload)
                results = picked.get("results", [])

                # Auto-pick target material & matching layer from first hit if not specified
                chosen_mat = a.get("material")
                first_hit = next((r[0] for r in results if r), None)
                if not first_hit:
                    raise BridgeError("No 3D surface was hit along the screen stroke path")
                if not chosen_mat:
                    chosen_mat = first_hit["material"]
                if not (target_layer_id or target_part or target_name):
                    suggested = vroid_zip.match_layers_for_part_guess(vroid_src, first_hit["part_guess"], chosen_mat)
                    if not suggested:
                        raise BridgeError(f"Hit material '{chosen_mat}' ({first_hit['part_guess']}), please specify `layer_id` or `part`")
                    target_layer_id = suggested[0]["layer_id"]
                    target_part = suggested[0]["part_id"]

                # Look up layer canvas dimensions
                layer_list = vroid_zip.list_layers(vroid_src, bitmap_only=True)
                layer_info = vroid_zip._resolve_layer(layer_list, layer_id=target_layer_id, part=target_part, name=target_name)
                tw, th = layer_info["size"]

                cur_seg: list[tuple[float, float]] = []
                prev_uv = None
                for hits in results:
                    hit = next((h for h in hits if h["material"] == chosen_mat and h.get("uv")), None)
                    if not hit:
                        if cur_seg:
                            segments_px.append(cur_seg)
                            cur_seg = []
                        prev_uv = None
                        continue
                    u, v = hit["uv"]
                    tx, ty = u * (tw - 1), v * (th - 1)
                    if prev_uv and math.hypot(u - prev_uv[0], v - prev_uv[1]) > 0.12:
                        if cur_seg:
                            segments_px.append(cur_seg)
                            cur_seg = []
                    cur_seg.append((tx, ty))
                    prev_uv = (u, v)
                if cur_seg:
                    segments_px.append(cur_seg)
            else:
                segments_px = [[(float(x), float(y)) for x, y in pts]]

            dest = (
                Path(a["vroid_path"]).expanduser().resolve()
                if a.get("vroid_path")
                else self.bridge.temp_dir / f"stroke-{uuid.uuid4().hex[:10]}.vroid"
            )
            info = vroid_zip.paint_stroke(
                vroid_src,
                segments_px,
                dest,
                layer_id=target_layer_id,
                part=target_part,
                name=target_name,
                color=a.get("color", "#1a1418"),
                width=float(a.get("width", 6.0)),
                hardness=float(a.get("hardness", 0.85)),
                opacity=float(a.get("opacity", 1.0)),
                mirror=bool(a.get("mirror", False)),
            )

            if not a.get("vroid_path"):
                orig_path = self.bridge.current_path
                self.bridge.open_model(dest, track_as_current=False, is_temp=True)
                self.bridge.current_path = orig_path
                self.bridge.dirty = True
                if a.get("save") and orig_path:
                    info["saved_project"] = str(self.bridge.save_model(orig_path))

            # Requirement 3 killer feature: immediate Open / Half-Closed / Closed blink check!
            if a.get("blink_check", True) and not a.get("vroid_path"):
                if self.bridge.locked_view:
                    self.bridge.apply_camera_spec(self.bridge.locked_view)
                else:
                    self.bridge.mcp_call("camera", {"action": "frame", "region": "face", "angle": "front"})
                seq = self.bridge.companion_call(
                    "pose/sequence",
                    {
                        "poses": [
                            {"name": "open", "weights": {}},
                            {"name": "half_closed", "weights": {"blink": 0.5}},
                            {"name": "closed", "weights": {"blink": 1.0}},
                        ],
                        "restore": True,
                    },
                    timeout=60.0,
                )
                panels = [(f["name"], decode_b64_png(f["png_base64"])) for f in seq["frames"]]
                collage = make_multiview_grid(panels, max_panel_side=460, cols=3)
                return {**info, "blink_check": "open / half_closed / closed"}, collage

            im, snap_meta = _snap_option(self.bridge, a.get("snap", True if not a.get("vroid_path") else False))
            return {**info, "snap": snap_meta}, im

        if action in ("replace", "set_layer"):
            dest = (
                Path(a["vroid_path"]).expanduser().resolve()
                if a.get("vroid_path")
                else self.bridge.temp_dir / f"tex-{uuid.uuid4().hex[:10]}.vroid"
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
    # 9. hair_accessory  (Requirement 6: single strand / accessory adjust + highlight & XYZ arrows)
    # ------------------------------------------------------------------
    def _render_highlighted_views(
        self,
        points_3d: list[list[float]],
        axis_origin: list[float],
        title: str,
        views: list[str],
        space: str = "head",
        strand_id: str | None = None,
    ) -> Image.Image:
        panels = []
        for vspec in views[:4]:
            reg, ang = _parse_view(vspec)
            self.bridge.mcp_call("camera", {"action": "frame", "region": reg, "angle": ang})
            im = self.bridge.screenshot()
            payload = {
                "width": im.width,
                "height": im.height,
                "space": space,
                "points": points_3d,
                "axis_origin": axis_origin,
                "axis_length": 0.08,
            }
            if strand_id:
                payload["strand_id"] = strand_id
            proj = self.bridge.companion_call("surface/project_world", payload)
            pts_2d = [p["xy"] for p in proj.get("points", []) if p.get("visible")]
            ann = annotate_hair_or_accessory(im, pts_2d, proj.get("axes"), f"{title} [{reg} {ang}]")
            panels.append((f"{reg} ({ang})", ann))
        return make_multiview_grid(panels, max_panel_side=520)

    def tool_hair_accessory(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        action = a.get("action", "list")
        vroid_src = self.bridge.ensure_disk_snapshot()

        if action == "list":
            res = vroid_zip.list_hair_and_accessories(
                vroid_src, query=a.get("query"), include_points=bool(a.get("include_points", False))
            )
            return res, None

        if action == "inspect":
            views = a.get("views") or ["head_front", "head_right"]
            if a.get("accessory_index") is not None or a.get("part_id"):
                all_info = vroid_zip.list_hair_and_accessories(vroid_src)
                accs = all_info["accessories"]
                if a.get("accessory_index") is not None:
                    acc = accs[int(a["accessory_index"])]
                else:
                    acc = next((x for x in accs if x["part_id"] == a["part_id"] or x["part"] == a["part_id"]), None)
                if not acc:
                    raise BridgeError("Accessory not found")
                origin = acc["translation"] or [0.0, 0.0, 0.0]
                im = self._render_highlighted_views([origin], origin, f"Accessory: {acc['part']}", views, space="accessory")
                return {"accessory": acc, "views": views}, im

            strand = vroid_zip.find_strand(vroid_src, strand_id=a.get("strand_id"), index=a.get("index"), name=a.get("name"))
            im = self._render_highlighted_views(
                strand["control_points"],
                strand["centroid"],
                f"Strand #{strand['index']} {strand['name'] or strand['group']}",
                views,
                space="hair",
                strand_id=strand["strand_id"],
            )
            return {"strand": strand, "views": views}, im

        if action == "move_strand":
            if not a.get("delta"):
                raise BridgeError("move_strand requires `delta: [dx, dy, dz]`")
            assert self.bridge.temp_dir is not None
            dest = self.bridge.temp_dir / f"hair-{uuid.uuid4().hex[:10]}.vroid"
            info = vroid_zip.move_hair_strand(
                vroid_src,
                dest,
                a["delta"],
                strand_id=a.get("strand_id"),
                index=a.get("index"),
                name=a.get("name"),
                point_index=a.get("point_index"),
                point_indices=a.get("point_indices"),
                falloff_radius=int(a.get("falloff_radius", 0)),
            )
            orig_path = self.bridge.current_path
            self.bridge.open_model(dest, track_as_current=False, is_temp=True)
            self.bridge.current_path = orig_path
            self.bridge.dirty = True
            if a.get("save") and orig_path:
                info["saved_project"] = str(self.bridge.save_model(orig_path))

            views = a.get("views") or ["head_front", "head_right"]
            im = self._render_highlighted_views(
                info["control_points"],
                info["centroid"],
                f"Moved Strand #{info['index']}",
                views,
                space="hair",
                strand_id=info["strand_id"],
            )
            return info, im

        if action == "move_accessory":
            if not a.get("delta"):
                raise BridgeError("move_accessory requires `delta: [dx, dy, dz]`")
            assert self.bridge.temp_dir is not None
            dest = self.bridge.temp_dir / f"acc-{uuid.uuid4().hex[:10]}.vroid"
            acc_idx = a.get("accessory_index") if a.get("accessory_index") is not None else a.get("index")
            info = vroid_zip.move_accessory(
                vroid_src, dest, a["delta"], part_id=a.get("part_id"), index=acc_idx
            )
            orig_path = self.bridge.current_path
            self.bridge.open_model(dest, track_as_current=False, is_temp=True)
            self.bridge.current_path = orig_path
            self.bridge.dirty = True
            if a.get("save") and orig_path:
                info["saved_project"] = str(self.bridge.save_model(orig_path))

            views = a.get("views") or ["head_front", "head_right"]
            im = self._render_highlighted_views(
                [info["after"]], info["after"], f"Moved {info['part']}", views, space="accessory"
            )
            return info, im

        raise BridgeError(f"Unknown hair_accessory action '{action}'")

    # ------------------------------------------------------------------
    # 10. export_vrm  (Requirement 8: direct IL2CPP VRM 1.0/0.0 export + real disk reload action test!)
    # ------------------------------------------------------------------
    def tool_export_vrm(self, a: dict) -> tuple[dict, Image.Image | None]:
        out_path = Path(a["path"]).expanduser().resolve()
        if out_path.suffix.lower() != ".vrm":
            out_path = out_path.with_suffix(".vrm")

        export_res = {}
        if not a.get("verify_only"):
            self.bridge.require_model()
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
            export_res = self.bridge.companion_call("export_vrm", payload, timeout=240.0)
        elif not out_path.is_file():
            raise BridgeError(f"VRM file not found: {out_path}")

        header = vroid_zip.inspect_vrm_header(out_path)
        result: dict = {**export_res, "path": str(out_path), "header": header}
        storyboard = None

        if a.get("verify", True):
            vres = self.bridge.companion_call(
                "verify_vrm", {"path": str(out_path), "size": int(a.get("verify_size", 448))}, timeout=120.0
            )
            panels = []
            frame_summary = []
            for f in vres.get("frames", []):
                panels.append((f"{f['name']}{' [OK]' if f['passed'] else ' [FAIL]'}", decode_b64_png(f["png_base64"])))
                frame_summary.append({k: v for k, v in f.items() if k != "png_base64"})
            storyboard = make_multiview_grid(panels, max_panel_side=320, cols=5)
            failed = [f["name"] for f in frame_summary if not f["passed"]]
            result["verification"] = {
                "reloaded_from_disk": True,
                "passed": len(failed) == 0,
                "failed_poses": failed,
                "has_head_bone": vres.get("has_head_bone"),
                "has_eye_bones": vres.get("has_eye_bones"),
                "frames": frame_summary,
            }
        return result, storyboard

    # ------------------------------------------------------------------
    # 11. custom_item  (.vroidcustomitem create / import / export)
    # ------------------------------------------------------------------
    def tool_custom_item(self, a: dict) -> tuple[dict, Image.Image | None]:
        self.bridge.require_model()
        action = a["action"]
        sec, cat = self.bridge.resolve_category(a["section"], a["category"])

        if action == "create":
            name = str(a.get("name", "")).strip()
            if not name:
                raise BridgeError("custom_item(action='create') requires `name`")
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
                raise BridgeError(f"Custom item not found in {sec}/{cat}. Available: {[{'index': r['id'], 'name': r['name']} for r in rows]}")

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
