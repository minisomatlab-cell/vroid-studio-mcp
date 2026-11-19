"""Task-oriented operations shared by the stdio server and acceptance tests."""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image
import numpy as np

import native_file as nf
from native_file import Fault, require, number
from storage import (
    ADAPTER_VERSION,
    Store,
    as_file,
    check_entry,
    current,
    advance,
    error_result,
    file_sha,
    now,
    public_state,
    receipt,
    uid,
    verified_copy,
    write_json,
)
from media import Evidence, measure
from jobs import Jobs
import render_vrm
import private_export
import studio_bridge
import bridge_session
from bridge_session import session
import studio_ui
import hair
import surfaces
from parts import plan


def inventory(path):
    return nf.catalog(nf.read_data(path))


def property_map(rows):
    return {(r["part_id"], r["key"]): r["value"] for r in rows["parameters"]}


def core_signature(c):
    return {
        "parameters": property_map(c),
        "layers": {
            (r["part_id"], r["canvas_id"], r["layer_id"]): (
                r["content_sha256"],
                r["visible"],
                r["opacity"],
                r["order"],
            )
            for r in c["layers"]
        },
        "colors": {(r["part_id"], r["color_id"]): r["rgba"] for r in c["colors"]},
        "parts": sorted(r["part_id"] for r in c["parts"]),
    }


def semantic(c):
    result = {}
    for key, (part, pos, neg, label) in nf.EYES.items():
        a = [r["value"] for r in c["parameters"] if r["key"] == pos and r["part"] == part]
        b = [r["value"] for r in c["parameters"] if r["key"] == neg and r["part"] == part]
        if len(a) == len(b) == 1:
            result[key] = {
                "label": label,
                "value": a[0] - b[0],
                "native_fields": [pos, neg],
                "side": "both",
                "unit": "signed_slider",
                "range": [-1, 1],
                "source": "saved native fields",
            }
    return result


def subfolder(s, name):
    p = Path(s["folder"]) / "evidence" / uid(name)
    p.mkdir(parents=True)
    return p


def prove_reopen(
    path, folder, ev, s, *, worker=None, allow_bridge=True, native_edits=None, native_preset=None
):
    if worker is None and allow_bridge and studio_bridge.available():
        with session(folder) as owned:
            return prove_reopen(
                path, folder, ev, s, worker=owned, native_edits=native_edits, native_preset=native_preset
            )
    before = inventory(path)
    native_readback = None
    selected = None
    if worker:
        opened = worker.open(path, force=worker.touched or worker.opened_sha != file_sha(path))
        panel = worker.eyes() if semantic(before) else {}
        if native_edits:
            native_readback = worker.verify_native(native_edits)
        if native_preset:
            selected = worker.verify_preset(native_preset)
        camera, pixels = worker.frame()
        shot = ev.frame(
            pixels,
            "studio_bridge_reopen",
            s,
            document=str(opened),
            input_sha256=file_sha(path),
            camera=camera,
            worker_pid=worker.pid,
        )
        saved = worker.save_as()
    else:
        require(
            not (native_edits or native_preset),
            "BRIDGE_UNAVAILABLE",
            "Native property verification requires the private bridge",
            "unsupported",
        )
        with studio_ui.Studio(folder) as ui:
            opened = ui.open(path)
            pixels = studio_ui.capture(ui.hwnd)
            panel = studio_ui.panel_numbers(pixels)
            shot = ev.frame(pixels, "studio_reopen", s, document=str(opened), input_sha256=file_sha(path))
            saved = ui.save_as()
    actual = inventory(saved)
    a, b = core_signature(before), core_signature(actual)
    reencoded = []
    if a["layers"].keys() == b["layers"].keys() and a["layers"] != b["layers"]:
        import io
        from PIL import ImageChops

        inputs = [nf.read_data(p) for p in (path, saved)]
        for key, old in a["layers"].items():
            new = b["layers"][key]
            if old[0] == new[0] or old[1:] != new[1:] or not old[0] or not new[0]:
                continue
            images = []
            for raw, rows in zip(inputs, (before, actual)):
                row = nf.one(rows["layers"], part_id=key[0], canvas_id=key[1], layer_id=key[2])
                with Image.open(io.BytesIO(nf.at(raw, *row["_path"], 7, 2))) as im:
                    images.append(im.convert("RGBA"))
            if (
                images[0].size == images[1].size
                and ImageChops.difference(*images).getbbox(alpha_only=False) is None
            ):
                reencoded.append(
                    {
                        "layer_id": key[2],
                        "candidate_png": old[0],
                        "native_png": new[0],
                        "rgba_pixels": "identical",
                    }
                )
                b["layers"][key] = old
    mismatched = [k for k in a if a[k] != b[k]]
    require(
        not mismatched,
        "NATIVE_ROUNDTRIP_MISMATCH",
        "Native save changed compared records",
        changed_groups=mismatched,
        save_as=str(saved),
        frame=shot,
    )
    return {
        "reopen": "pass",
        "native_save_as": "pass",
        "records": "pass",
        "visual_quality": "not_run",
        "studio_version": studio_ui.VERSION,
        "native_saved_path": str(saved),
        "native_saved_sha256": file_sha(saved),
        "reopen_frame": shot,
        "reopened_parameters": semantic(actual),
        "native_png_reencodings": reencoded,
        "ui_readback": panel,
        "backend": "private editor bridge" if worker else "Win32",
        "native_parameter_readback": native_readback,
        "native_preset_readback": selected,
    }


def create_candidate(s, path, label):
    key = uid("candidate")
    entry = {
        "id": key,
        "path": str(path),
        "sha256": file_sha(path),
        "time": now(),
        "name": label,
        "base_revision": s["revision"],
        "base_sha256": current(s)["sha256"],
    }
    s["candidates"][key] = entry
    return entry


def publish(s, entry):
    path = check_entry(entry)
    require(
        entry["base_revision"] == s["revision"] and entry["base_sha256"] == current(s)["sha256"],
        "CANDIDATE_BASE_CHANGED",
        "Candidate belongs to an older revision",
        "conflict",
    )
    check_entry(current(s))
    vid = uid("version")
    target = Path(s["folder"]) / "work" / (vid + ".vroid")
    verified_copy(path, target, entry["sha256"])
    advance(s, {**entry, "id": vid, "path": str(target), "time": now()})
    return public_state(s)


class App:
    def __init__(self, root=None):
        self.store = Store(root)
        self.ev = Evidence(self.store.root)
        self.jobs = Jobs(self.store.root)
        self.pool = bridge_session.SessionPool(self.store.root)

    def call(self, tool, args):
        try:
            a = dict(args)
            if a.pop("async_job", False):
                require(
                    tool in ("vrm_export", "vrm_verify", "preview_sequence", "parameters_set"),
                    "ASYNC_UNAVAILABLE",
                    tool,
                    "unsupported",
                )
                job = self.jobs.start(tool, a, lambda stop: self._call(tool, a, stop))
                return receipt(observations=job, job_id=job["job_id"])
            return self._call(tool, a, lambda: None)
        except Exception as exc:
            return error_result(exc)

    def _call(self, tool, a, stop):
        from runs_cleanup import activity_lock
        with (bridge_session.using(self.pool), studio_ui.desktop_policy(a.get("background_only", False)),
              activity_lock(self.store.root, exclusive=tool == "runs_cleanup")):
            return self._dispatch(tool, a, stop)

    def _dispatch(self, tool, a, stop):
        if tool == "runs_cleanup":
            from runs_cleanup import cleanup
            return receipt(observations=cleanup(self.store, a))
        if tool == "bridge_session":
            action = a.get("action", "status")
            if action == "close":
                self.pool.close()
            elif action in ("warm", "configure"):
                if "idle_timeout_s" in a:
                    self.pool.configure(a["idle_timeout_s"])
                q = {k: a[k] for k in bridge_session.DEFAULT_QUALITY if k in a}
                if action == "warm" or q:
                    with session(self.pool.root / "control", quality=q) as worker:
                        if a.get("project_id"):
                            worker.open(check_entry(current(self.store.state(a["project_id"]))))
            return receipt(observations=self.pool.status())
        if tool == "job_cancel":
            return receipt(observations=self.jobs.cancel(a["job_id"]))
        if tool == "studio_status":
            if a.get("job_id"):
                return receipt(observations=self.jobs.status(a["job_id"]))
            return self.status(a)
        if tool == "project_open":
            return self.store.mutate(tool, a, lambda s, db: self.open_project(a))
        writes = {"project_save", "parameters_set", "appearance_apply", "surface_stroke", "vrm_export",
                  "create_custom_preset", "import_custom_preset", "export_custom_preset"}
        is_write = (
            tool in writes
            or tool == "history_manage"
            and a.get("action", "list") != "list"
            or (tool == "parts_merge" and a.get("action") == "apply")
            or (tool == "hair_edit" and a.get("action") in ("translate", "control_point"))
        )
        if is_write:
            require(a.get("project_id"), "PROJECT_REQUIRED", tool)
            return self.store.mutate(tool, a, lambda s, db: (s, self.edit(tool, a, s, db, stop)))
        s = self.store.state(a["project_id"]) if a.get("project_id") else None
        if s:
            check_entry(current(s))
        result = self.read(tool, a, s, stop)
        if s:
            result.update(
                project_id=s["project_id"], revision_before=s["revision"], revision_after=s["revision"]
            )
        return result

    def status(self, a):
        windows = studio_ui.discover()
        root = self.store.root
        with self.store.connect() as db:
            ids = [r[0] for r in db.execute("SELECT id FROM projects ORDER BY rowid DESC LIMIT 30")]
        obs = {
            "adapter": ADAPTER_VERSION,
            "root": str(root),
            "windows": windows,
            "recent_projects": ids,
            "native_profile": "VRoid Studio 2.16.0 Windows N00, private editor bridge and Japanese Win32 profile",
            "capabilities": {
                "native_semantic_sliders": list(nf.EYES),
                "background_editor": {
                    "available": studio_bridge.available(),
                    "studio_version": "2.16.0",
                    "upstream_release": "1.1.0",
                    "desktop": "private Win32 desktop",
                    "verified_profile": str(studio_bridge.PROOF),
                    "session": self.pool.status(), "render_scale": [1, 1.5, 2, 3, 4], "msaa_samples": [0, 1, 2, 4, 8],
                },
                "project_preview_export_policies": ["prefer_verified", "verified_only", "fresh"],
                "native_save_as": True,
                "native_export": ["1.0", "0.0"],
                "background_native_export": private_export.available(),
                "background_only_guard": True,
                "renderer_installed": (
                    render_vrm.VIEWER / "node_modules/three/build/three.module.js"
                ).is_file(),
                "texture_stroke": "identified embedded bitmap layer; texture pixels or separately calibrated surface",
                "vrm_surface_pick": "pose-aware triangle, UV and alpha; native mapping checked by isolated probe export",
                "native_live_brush": "unverified",
                "hair_control_points": "identified N00 brush strand group-local positions",
                "constraints": "single private editor session for bridge frames; native trial exports for independent VRM frames",
                "new_base_model": "native template via bridge or Japanese home screen",
                "native_mode": "unknown",
                "native_selected_layer": "unknown",
            },
        }
        if a.get("observe_window"):
            wins = [w for w in windows if a.get("pid", w["pid"]) == w["pid"]]
            require(len(wins) == 1, "WINDOW_NOT_UNIQUE", "Select the intended Studio pid", "conflict")
            w = wins[0]
            if not w["minimized"] and w["version"] == studio_ui.VERSION:
                pixels = studio_ui.capture(w["hwnd"])
                regions = [
                    ("export_modal", (0.15, 0, 0.85, 0.45)),
                    ("eyes_page", (0, 0, 0.36, 0.26)),
                    ("face_set", (0, 0, 0.36, 0.26)),
                ]
                mode = next((k for k, reg in regions if studio_ui.matching(pixels, k, reg)), "unknown")
                obs["native_observation"] = {
                    "pid": w["pid"],
                    "mode": mode,
                    "values": studio_ui.panel_numbers(pixels),
                    "selected_layer": "unknown",
                }
        profile = Path(__file__).with_name("verification") / "acceptance.json"
        if profile.is_file():
            proof = json.loads(profile.read_text("utf8"))
            obs["last_verification"] = {k: proof.get(k) for k in ("tested_at", "summary", "report")}
        upgrade = profile.parent / "resident-bridge/release.json"
        if not upgrade.is_file():
            upgrade = profile.parent / "bridge-upgrade/release.json"
        if upgrade.is_file():
            verified = json.loads(upgrade.read_text("utf8"))
            obs["last_bridge_verification"] = {
                "tested_at": verified.get("tested_at"),
                "passed": verified.get("passed"),
                "report": str(upgrade),
            }
        if a.get("project_id"):
            s = self.store.state(a["project_id"])
            obs["project"] = public_state(s)
            try:
                check_entry(current(s))
                obs["disk_check"] = "pass"
            except Fault as exc:
                obs["disk_check"] = exc.details
                return receipt("conflict", observations=obs)
        return receipt(observations=obs)

    def open_project(self, a):
        mode = a.get("action", "open")
        backend = a.get("backend", "auto")
        require(
            not (mode == "bind" and backend == "bridge"),
            "BRIDGE_BIND_UNSUPPORTED",
            "The private worker cannot bind an unsaved document in a different Studio process",
            "unsupported",
        )
        if backend == "bridge" and (a.get("verify_reopen") or mode == "new"):
            require(
                studio_bridge.available(),
                "BRIDGE_UNAVAILABLE",
                "Commission the private editor bridge",
                "unsupported",
            )
        opening_proof = None
        opening_error = None
        if mode == "open":
            s = self.store.start_copy(a["path"], a.get("name", "initial"))
        elif mode == "bind":
            # Native Save As snapshots the visible document even when the user's edits are unsaved.
            folder = self.store.root / "bindings" / uid("binding")
            ui = studio_ui.attach(a["pid"], a["expected_title"], folder)
            try:
                saved = ui.save_as()
            finally:
                ui.release_desktop()
            s = self.store.start_copy(saved, a.get("name", "bound"))
            s.update(
                starting_state="native_save_as",
                bound_from_title=a["expected_title"],
                bound_pid=a["pid"],
                bound_path=str(saved),
            )
        elif mode == "new":
            folder = self.store.root / "new" / uid("base")
            engine = (
                session
                if backend == "bridge" or backend == "auto" and studio_bridge.available()
                else studio_ui.Studio
            )
            with engine(folder) as ui:
                saved = ui.new_model(a["body_type"])
                s = self.store.start_copy(saved, a.get("name", "new"))
                s["starting_state"] = "native_new"
                if engine is session and a.get("verify_reopen"):
                    try:
                        opening_proof = prove_reopen(
                            check_entry(current(s)), subfolder(s, "open"), self.ev, s, worker=ui
                        )
                    except Exception as exc:
                        opening_error = exc
        else:
            raise Fault("UNKNOWN_PROJECT_ACTION", mode)
        result = receipt(
            commit_state="saved",
            observations=public_state(s),
            checkpoint_id="initial",
            verification={
                "zip_crc": "pass",
                "source_copy": "pass",
                "reopen": "not_run",
                "visual_quality": "not_run",
            },
        )
        if a.get("verify_reopen"):
            try:
                if opening_error:
                    raise opening_error
                result["verification"] = opening_proof or prove_reopen(
                    check_entry(current(s)),
                    subfolder(s, "open"),
                    self.ev,
                    s,
                    allow_bridge=backend != "studio",
                )
            except Exception as exc:
                result.update(
                    status="partial", reason=getattr(exc, "reason", type(exc).__name__), message=str(exc)
                )
        return s, result

    def read(self, tool, a, s, stop):
        if tool in ("preset_preview_list", "preset_preview_range", "camera"):
            from editor_tools import read_editor
            return read_editor(self, tool, a, s)
        if tool in ("catalog_list", "history_manage", "hair_edit", "parts_merge"):
            require(s is not None, "PROJECT_REQUIRED", tool)
        if tool == "catalog_list":
            kind = a.get("kind", "parameters")
            if kind in ("editor_categories", "editor_parameters", "editor_presets"):
                section = a.get("section", "Face")
                category = a.get("category")
                if kind != "editor_categories":
                    require(category, "CATEGORY_REQUIRED", "Select a category from editor_categories")
                with session(Path(s["folder"]) / "evidence" / "bridge-catalog") as worker:
                    worker.open(check_entry(current(s)))
                    rows, cache_hit = worker.catalog(kind, section, category, current(s)["sha256"], refresh=a.get("refresh", False))
                search = a.get("search", "").casefold()
                matching = [r for r in rows if search in json.dumps(r, ensure_ascii=False).casefold()]
                offset = a.get("offset", 0)
                limit = a.get("limit", 50)
                require(offset >= 0 and 1 <= limit <= 500, "BAD_PAGINATION", "offset >= 0, limit 1–500")
                return receipt(
                    observations={
                        "backend": "private native editor bridge",
                        "section": section,
                        "worker_pid": worker.pid,
                        "cache_hit": cache_hit,
                        "category": category,
                        "total": len(matching),
                        "items": matching[offset : offset + limit],
                        "next_offset": offset + limit if offset + limit < len(matching) else None,
                    }
                )
            if kind == "metadata":
                return receipt(observations=s["format"])
            if kind == "presets":
                require(
                    a.get("part", "FaceSet") == "FaceSet",
                    "PRESET_CATEGORY_UNVERIFIED",
                    "Profiled category is FaceSet",
                    "unsupported",
                )
                with studio_ui.Studio(subfolder(s, "presets")) as ui:
                    ui.open(check_entry(current(s)))
                    im, items = ui.preset_cards()
                evidence = self.ev.frame(im, "studio_preset_catalog", s)
                return receipt(
                    observations={
                        "items": items,
                        "category": "FaceSet",
                        "scope": "visible native preset cards",
                        "frame": evidence,
                    },
                    evidence=[evidence],
                )
            path = check_entry(current(s))
            c = inventory(path)
            if kind == "semantic":
                return receipt(observations={"items": semantic(c)})
            require(kind in c, "UNKNOWN_CATALOG", kind)
            search = a.get("search", "").casefold()
            rows = [
                nf.public(r)
                for r in c[kind]
                if (not a.get("part") or a["part"] in (r["part"], r["part_id"]))
                and (not search or search in json.dumps(nf.public(r), ensure_ascii=False).casefold())
            ]
            start = a.get("offset", 0)
            limit = a.get("limit", 60)
            require(
                type(start) is int and start >= 0 and type(limit) is int and 1 <= limit <= 500,
                "BAD_PAGINATION",
                "offset >= 0, limit 1–500",
            )
            return receipt(
                observations={
                    "total": len(rows),
                    "items": rows[start : start + limit],
                    "next_offset": start + limit if len(rows) > start + limit else None,
                    "source": "v1model/data.bin",
                    "format": s["format"]["studio_version"],
                }
            )
        if tool == "history_manage":
            return receipt(
                observations={
                    k: s[k] for k in ("timeline", "cursor", "checkpoints", "versions", "candidates", "parent")
                }
            )
        if tool == "parts_merge":
            _, report = self.merge_data(a, s)
            return receipt("conflict" if report["conflicts"] else "ok", observations=report)
        if tool == "hair_edit":
            data = nf.read_data(check_entry(current(s)))
            c = nf.catalog(data)
            objects = []
            for p in c["parts"]:
                if "Hair" not in p["part"] and "Accessory" not in p["part"] and p["part"] != "BaseballCap":
                    continue
                if a.get("part_id") and p["part_id"] != a["part_id"]:
                    continue
                layers = [nf.public(r) for r in c["layers"] if r["part_id"] == p["part_id"]]
                objects.append(
                    {
                        **nf.public(p),
                        "layers": layers,
                        "type": "hair_part" if "Hair" in p["part"] else "accessory_or_template",
                        "strands": [
                            {
                                k: v
                                for k, v in nf.public(r).items()
                                if k != "control_points" or a.get("strand_id") == r["strand_id"]
                            }
                            | {"point_count": len(r["control_points"])}
                            for r in hair.strands(data, p)
                            if not a.get("strand_id") or a["strand_id"] == r["strand_id"]
                        ],
                        "candidate_translation": p["part"] in ("AdditionalAccessoryTemplate", "BaseballCap"),
                    }
                )
            return (
                receipt(observations={"objects": objects})
                if a.get("action", "list") == "list"
                else receipt(
                    "unsupported",
                    reason="UNVERIFIED_STRAND_CONTROL_OR_HIGHLIGHT",
                    observations={"objects": objects},
                )
            )
        if tool == "view_capture":
            return self.view(a, s, stop)
        if tool == "reference_compare":
            obs = self.ev.compare(a, s)
            return receipt(observations=obs, evidence=list(obs["frames"].values()))
        if tool == "landmarks_measure":
            obs = measure(self.ev, a, s)
            self.index_measure(obs)
            return receipt(observations=obs, evidence=[obs["annotated"]])
        if tool in ("preview_sequence", "vrm_verify"):
            require(
                a.get("source", "vrm") == "vrm",
                "EDITOR_PREVIEW_UNVERIFIED",
                "Use an exported VRM",
                "unsupported",
            )
            obs = render_vrm.run(self.ev, a["path"], a, s, stop)
            if a.get("compare_path") and not a.get("structure_only"):
                opts = {**a, "camera": obs["camera"]}
                opts.pop("expected_sha256", None)
                second = render_vrm.run(self.ev, a["compare_path"], opts, s, stop)
                pairs = []
                for x, y in zip(obs["frames"], second["frames"]):
                    _, left = self.ev.read(x["frame"]["frame_id"])
                    _, right = self.ev.read(y["frame"]["frame_id"])
                    canvas = Image.new("RGB", (left.width * 2, left.height))
                    canvas.paste(left)
                    canvas.paste(right, (left.width, 0))
                    pairs.append(
                        self.ev.frame(
                            canvas,
                            "same_frame_comparison",
                            s,
                            name=x["name"],
                            inputs=[x["frame"]["frame_id"], y["frame"]["frame_id"]],
                        )
                    )
                obs["comparison"] = {"second": second, "pairs": pairs}
            structure_status = obs["structure"]["checks"]["status"]
            if not obs.get("frames"):
                return receipt(
                    "ok" if structure_status == "pass" else "partial",
                    observations=obs,
                    verification={
                        "structure": structure_status,
                        "independent_load": "not_run",
                        "actions": "not_run",
                        "visual_quality": "not_run",
                    },
                )
            missing = []
            all_frames = [("", r) for r in obs["frames"]]
            if "comparison" in obs:
                second = obs["comparison"]["second"]
                if second["structure"]["checks"]["status"] != "pass":
                    structure_status = "partial"
                all_frames.extend(("comparison/", r) for r in second["frames"])
            for prefix, r in all_frames:
                pose = r["frame"]["pose"]
                activity = any(pose["weights"].values())
                gaze = pose.get("gaze_yaw") or pose.get("gaze_pitch")
                suppressed = [
                    key
                    for key, value in r["actual"].items()
                    if value["input"] > 0 and not value.get("applied_binding_weight")
                ]
                r["suppressed_or_unbound"] = suppressed
                if (
                    r["missing"]
                    or suppressed
                    or activity
                    and not r["changed_morph_influences"]
                    or gaze
                    and not (r["changed_eye_bones"] or r["changed_morph_influences"])
                ):
                    missing.append(prefix + r["name"])
            return receipt(
                "partial" if missing or structure_status != "pass" else "ok",
                observations=obs,
                evidence=[obs["storyboard"] or obs["frames"][0]["frame"]],
                verification={
                    "structure": structure_status,
                    "independent_load": "pass",
                    "actions": "partial" if missing else "pass",
                    "undemonstrated_frames": missing,
                    "visual_quality": "requires_review",
                },
            )
        if tool == "surface_pick":
            return self.pick(a, s, stop)
        raise Fault("UNKNOWN_TOOL", tool)

    def index_measure(self, obs):
        write_json(self.ev.index / (obs["frame_id"] + ".latest-measure.json"), {"id": obs["measurement_id"]})

    def view(self, a, s, stop):
        action = a.get("action", "capture")
        source = a.get("source", "image")
        if a.get("view_id"):
            vid = a["view_id"]
            view = self.ev.get(vid, "view")
            require(not view.get("released"), "VIEW_RELEASED", vid, "conflict")
            if action == "release":
                write_json(self.ev.index / (vid + ".json"), {**view, "released": True})
                return receipt(observations={"view_id": vid, "released": True})
            require(
                source in ("vrm", "project", "bridge") or "source" not in a,
                "VIEW_SOURCE_CHANGED",
                source,
                "conflict",
            )
            if view["source"] == "bridge" or source == "bridge":
                require(
                    a.get("source", "bridge") == view["source"]
                    and s
                    and view.get("project_id") == s["project_id"],
                    "VIEW_SOURCE_CHANGED",
                    "Re-establish the bridge view on the intended project",
                    "conflict",
                )
                require(
                    "framing" not in a or a["framing"] == view["framing"],
                    "VIEW_CHANGED",
                    "A locked native view keeps its original framing",
                    "conflict",
                )
            source = a.get("source", view["source"])
            a = {**a, "camera": view["camera"], "path": a.get("path", view.get("path"))}
        else:
            vid = uid("view") if source in ("vrm", "project", "bridge") else None
        require(source == "bridge" or not any(k in a for k in bridge_session.DEFAULT_QUALITY),
                "QUALITY_SOURCE_UNSUPPORTED", "Native render quality applies to source=bridge")
        if source in ("image", "video"):
            f = self.ev.import_frame(a, s)
        elif source == "studio":
            wins = [w for w in studio_ui.discover() if a.get("pid", w["pid"]) == w["pid"]]
            require(len(wins) == 1, "WINDOW_NOT_UNIQUE", "Select a Studio PID", "conflict")
            w = wins[0]
            if s:
                require(
                    w["title"].rstrip("*").endswith(" - " + Path(current(s)["path"]).name),
                    "DOCUMENT_NOT_BOUND",
                    w["title"],
                    "conflict",
                )
            f = self.ev.frame(
                studio_ui.capture(w["hwnd"]), "studio_window", s, window=w, camera="unknown", view_id=None
            )
        elif source == "bridge":
            require(s, "PROJECT_REQUIRED", "bridge")
            require(
                a.get("view_id") or not a.get("camera"),
                "BRIDGE_CAMERA_OPTIONS",
                "Use framing for a native bridge view",
            )
            framing = (
                view["framing"]
                if a.get("view_id")
                else a.get("framing", {"region": "face", "angle": "front"})
            )
            quality = {k: a[k] for k in bridge_session.DEFAULT_QUALITY if k in a}
            if a.get("view_id"):
                locked = view.get("quality", bridge_session.DEFAULT_QUALITY)
                require(all(locked[k] == v for k, v in quality.items()), "VIEW_CHANGED", "Locked render quality differs", "conflict")
                quality = locked
            with session(subfolder(s, "bridge-view"), quality=quality) as worker:
                native = check_entry(current(s))
                worker.open(native)
                cam, pixels = worker.frame(framing)
                target = worker.render_target() if worker.export_controls else None
                check_entry(current(s))
                if a.get("view_id"):
                    studio_bridge.check_camera(view, cam, pixels)
                else:
                    view = {
                        "view_id": vid,
                        "source": "bridge",
                        "project_id": s["project_id"],
                        "camera": cam,
                        "framing": framing,
                        "quality": dict(worker.quality),
                        "size": list(pixels.size),
                        "released": False,
                    }
                    write_json(self.ev.index / (vid + ".json"), view)
                f = self.ev.frame(
                    pixels,
                    "studio_bridge",
                    s,
                    project_native_sha256=current(s)["sha256"],
                    view_id=vid,
                    camera=cam,
                    quality=dict(worker.quality), render_target=target,
                    framing=framing,
                    worker_pid=worker.pid,
                )
        elif source in ("vrm", "project"):
            digest = None
            reuse = False
            if source == "project":
                require(s, "PROJECT_REQUIRED", source)
                source_path = check_entry(current(s))
                policy = a.get("export_policy", "prefer_verified")
                if policy != "fresh":
                    for rec in self.store.preview_exports(s):
                        candidate = Path(rec.get("path", ""))
                        if candidate.is_file() and file_sha(candidate) == rec.get("sha256"):
                            path, digest, reuse = candidate, rec["sha256"], True
                            break
                if not reuse:
                    require(
                        policy != "verified_only",
                        "VERIFIED_PREVIEW_MISSING",
                        "No intact VRM 1.0 export for the current native file",
                        "unsupported",
                    )
                    folder = subfolder(s, "view-export")
                    path, info, _ = private_export.run(source_path, folder, "1.0", stop=stop)
                    digest = info["sha256"]
            else:
                path = as_file(a["path"], ".vrm")
            result = render_vrm.run(
                self.ev,
                path,
                {"camera": a.get("camera", {}), "poses": [{}], "view_id": vid, "expected_sha256": digest},
                s,
                stop,
            )
            f = result["frames"][0]["frame"]
            if source == "project":
                check_entry(current(s))
                if not reuse:
                    native_hash = current(s)["sha256"]
                    write_json(
                        Path(s["folder"]) / "evidence" / ("preview-" + native_hash + ".json"),
                        {"project_sha256": native_hash, "sha256": digest, "format": "1.0", "path": str(path)},
                    )
                f["preview_export"] = "reused_verified" if reuse else "fresh"
            if (
                source == "project"
                or s
                and result["loaded_sha256"] in s.get("exports", {})
                and s["exports"][result["loaded_sha256"]] == current(s)["sha256"]
            ):
                f["project_native_sha256"] = current(s)["sha256"]
                write_json(self.ev.index / (f["frame_id"] + ".json"), f)
                write_json(Path(f["path"]).with_suffix(".json"), {**f, "path": Path(f["path"]).name})
            view = {
                "view_id": vid,
                "source": source,
                "project_id": s["project_id"] if s else None,
                "camera": result["camera"],
                "path": str(path),
                "released": False,
            }
            if not a.get("view_id"):
                write_json(self.ev.index / (vid + ".json"), view)
        elif source == "layer":
            require(s, "PROJECT_REQUIRED", "layer")
            data = nf.read_data(check_entry(current(s)))
            r = nf.one(nf.catalog(data)["layers"], layer_id=a["layer_id"], part_id=a.get("part_id"))
            require(r["bitmap"], "NO_BITMAP", r["name"], "unsupported")
            import io

            with Image.open(io.BytesIO(nf.at(data, *r["_path"], 7, 2))) as im:
                f = self.ev.frame(im.convert("RGBA"), "native_layer_texture", s, layer=nf.public(r))
        else:
            raise Fault("UNKNOWN_FRAME_SOURCE", source)
        return receipt(observations={"frame": f, "view_id": vid}, evidence=[f])

    def pick(self, a, s, stop):
        meta, im = self.ev.read(a["frame_id"])
        from media import xy

        point = xy(a["point"], im.size)
        if meta["source"] == "independent_vrm":
            result = render_vrm.run(
                self.ev,
                meta["model_path"],
                {
                    "poses": [meta["pose"]],
                    "camera": meta["camera"],
                    "expected_sha256": meta["model_sha256"],
                    "pick": point,
                },
                s,
                stop,
            )
            hits = result["frames"][0]["hits"]
            mapping = None
            if a.get("calibrate_layer_id"):
                require(
                    s and a.get("material"), "NATIVE_TARGET_REQUIRED", "Specify project, material and layer"
                )
                require(any(h["material"] == a["material"] for h in hits), "MATERIAL_NOT_HIT", a["material"])
                layers = inventory(check_entry(current(s)))["layers"]
                layer = nf.one(layers, layer_id=a["calibrate_layer_id"], part_id=a.get("part_id"))
                mapping = surfaces.calibrate(s, meta, layer, a["material"], stop)
            return receipt(
                observations={"hits": hits, "source_frame": a["frame_id"], "native_mapping": mapping}
            )
        require(
            s and meta["source"] == "native_layer_texture",
            "SOURCE_HAS_NO_SURFACE",
            "Use a VRM render or native layer frame",
            "unsupported",
        )
        require(
            meta["project_id"] == s["project_id"] and meta["revision"] == s["revision"],
            "FRAME_REVISION_CHANGED",
            "Refresh the layer frame",
            "conflict",
        )
        data = nf.read_data(check_entry(current(s)))
        hits = []
        import io

        for r in nf.catalog(data)["layers"]:
            if (r["part_id"], r["canvas_id"]) != (
                meta["layer"]["part_id"],
                meta["layer"]["canvas_id"],
            ) or not r["bitmap"]:
                continue
            with Image.open(io.BytesIO(nf.at(data, *r["_path"], 7, 2))) as image:
                alpha = image.convert("RGBA").getpixel(tuple(int(x) for x in point))[3] / 255
            hits.append({**nf.public(r), "sample_alpha": alpha, "transparent": alpha == 0})
        return receipt(
            observations={"layers_in_file_order": hits, "texture_px": point, "source_frame": a["frame_id"]}
        )

    def edit(self, tool, a, s, db, stop):
        stop()
        if s.get("bound_pid"):
            window = next((w for w in studio_ui.discover() if w["pid"] == s["bound_pid"]), None)
            unchanged = window and window["title"].endswith(" - " + Path(s["bound_path"]).name)
            require(
                unchanged
                and Path(s["bound_path"]).is_file()
                and file_sha(s["bound_path"]) == s["source"]["sha256"],
                "BOUND_EDITOR_CHANGED",
                "The bound document changed. Bind its current state into a fresh working copy.",
                "conflict",
                observed_window=window,
            )
        if tool == "history_manage":
            return self.history(a, s, db)
        if tool == "project_save":
            return self.save(a, s)
        if tool == "vrm_export":
            return self.export(a, s, stop)
        if tool in ("create_custom_preset", "import_custom_preset", "export_custom_preset") or (
                tool == "appearance_apply" and a.get("action") in ("import", "export")):
            from editor_tools import custom_preset
            method = a["action"] + "_custom_preset" if tool == "appearance_apply" else tool
            return custom_preset(self, method, a, s, stop)
        if tool == "parameters_set" and a.get("targets"):
            require(
                not a.get("native_edits") and not a.get("edits"),
                "MIXED_EDIT_MODES",
                "Send geometry targets separately",
            )
            from constraints import solve

            return solve(self, a, s, stop)
        if tool == "parts_merge":
            data, details = self.merge_data(a, s)
            require(not details["conflicts"], "MERGE_CONFLICT", "Review merge preview", "conflict", **details)
        else:
            source = check_entry(current(s))
            before = nf.read_data(source, True)
            if tool == "parameters_set":
                if "native_edits" in a:
                    require(
                        not a.get("edits") and a.get("backend", "auto") in ("auto", "bridge"),
                        "MIXED_EDIT_MODES",
                        "Use only native_edits with the bridge backend",
                    )
                    require(
                        a.get("side", "both") == "both",
                        "SIDE_UNSUPPORTED",
                        "Select the actual native property",
                        "unsupported",
                    )
                    changed = a["native_edits"]
                    folder = subfolder(s, "bridge-parameters")
                    with session(folder) as worker:
                        worker.open(source)
                        cam, pixels = worker.frame()
                        first = self.ev.frame(
                            pixels, "studio_bridge_before", s, camera=cam, worker_pid=worker.pid
                        )
                        before_rows, after_rows = worker.apply_native(changed, stop)
                        cam, pixels = worker.frame()
                        last = self.ev.frame(
                            pixels, "studio_bridge_after", s, camera=cam, worker_pid=worker.pid
                        )
                        actual = worker.save_as()
                        return self.finish(
                            a,
                            s,
                            actual,
                            {
                                "backend": "private native editor bridge",
                                "worker_pid": worker.pid,
                                "native_edits": changed,
                                "before": before_rows,
                                "applied": after_rows,
                                "frames": [first, last],
                            },
                            stop,
                            worker=worker,
                        )
                edits = a.get("edits", [])
                require(
                    a.get("side", "both") == "both",
                    "SIDE_UNSUPPORTED",
                    "Supported sides: both",
                    "unsupported",
                )
                data, details = nf.changes(before, edits)
                backend = a.get("backend", "auto")
                use_bridge = backend == "bridge" or (
                    backend == "auto"
                    and all(e["key"] in nf.EYES for e in edits)
                    and a.get("verify_reopen", True)
                    and studio_bridge.available()
                )
                if use_bridge:
                    require(
                        all(e["key"] in nf.EYES for e in edits),
                        "NATIVE_SLIDER_NOT_PROFILED",
                        "Use a profiled semantic slider",
                        "unsupported",
                    )
                    folder = subfolder(s, "bridge-edit")
                    with session(folder) as worker:
                        worker.open(source)
                        start = worker.eyes()
                        for key, r in semantic(nf.catalog(before)).items():
                            require(
                                abs(start[key]["value"] - r["value"]) <= 0.00051,
                                "BRIDGE_BASELINE_CHANGED",
                                key,
                                "conflict",
                            )
                        cam, image = worker.frame()
                        first = self.ev.frame(
                            image, "studio_bridge_before", s, camera=cam, worker_pid=worker.pid
                        )
                        desired = semantic(nf.catalog(data))
                        values = {e["key"]: desired[e["key"]]["value"] for e in edits}
                        panel = worker.set_eyes(values, stop)
                        cam, image = worker.frame()
                        last = self.ev.frame(
                            image, "studio_bridge_after", s, camera=cam, worker_pid=worker.pid
                        )
                        actual = worker.save_as()
                        observed = inventory(actual)
                        truth = semantic(observed)
                        for key, value in values.items():
                            require(
                                abs(truth[key]["value"] - value) <= 0.00051,
                                "SLIDER_READBACK_FAILED",
                                key,
                                requested=value,
                                native_save=truth[key],
                            )
                        before_map = property_map(nf.catalog(before))
                        after_map = property_map(observed)
                        requested = {u["key"] for u in details["fields"]}
                        details.update(
                            backend="private native editor bridge",
                            worker_pid=worker.pid,
                            native_observation=truth,
                            ui_value=panel,
                            frames=[first, last],
                            parameters_before=start,
                            unrequested_field_changes=[
                                {"part_id": p, "key": k, "before": v, "after": after_map.get((p, k))}
                                for (p, k), v in before_map.items()
                                if k not in requested and v != after_map.get((p, k))
                            ],
                        )
                        return self.finish(a, s, actual, details, stop, worker=worker)
                use_ui = (
                    backend == "studio"
                    or backend == "auto"
                    and all(e["key"] in nf.EYES for e in edits)
                    and a.get("verify_reopen", True)
                )
                if use_ui:
                    require(
                        all(e["key"] in nf.EYES for e in edits),
                        "NATIVE_SLIDER_NOT_PROFILED",
                        "Use candidate backend for identified fields",
                        "unsupported",
                    )
                    folder = subfolder(s, "native-edit")
                    with studio_ui.Studio(folder) as ui:
                        ui.open(source)
                        first = self.ev.frame(
                            studio_ui.capture(ui.hwnd),
                            "studio_before_edit",
                            s,
                            input_sha256=current(s)["sha256"],
                        )
                        desired = semantic(nf.catalog(data))
                        for e in edits:
                            stop()
                            ui.eye_value(e["key"], desired[e["key"]]["value"])
                        pixels = studio_ui.capture(ui.hwnd)
                        panel = studio_ui.panel_numbers(pixels)
                        last = self.ev.frame(
                            pixels, "studio_after_edit", s, input_sha256=current(s)["sha256"], stage="trial"
                        )
                        actual = ui.save_as()
                    nf.catalog(data)
                    observed = inventory(actual)
                    truth = semantic(observed)
                    for e in edits:
                        k = e["key"]
                        require(
                            abs(truth[k]["value"] - desired[k]["value"]) <= 0.00051,
                            "SLIDER_READBACK_FAILED",
                            k,
                            requested=desired[k],
                            native_save=truth[k],
                            evidence=[first, last],
                        )
                    before_map = property_map(nf.catalog(before))
                    after_map = property_map(observed)
                    requested = {u["key"] for u in details["fields"]}
                    details.update(
                        backend="native Studio numeric field",
                        native_observation=truth,
                        ui_value=panel,
                        frames=[first, last],
                        unrequested_field_changes=[
                            {"part_id": p, "key": k, "before": v, "after": after_map.get((p, k))}
                            for (p, k), v in before_map.items()
                            if k not in requested and v != after_map.get((p, k))
                        ],
                    )
                    return self.finish(a, s, actual, details, stop)
            elif tool == "surface_stroke":
                if a.get("coordinate_space") == "screen_px":
                    frame = self.ev.get(a["frame_id"], "frame")
                    layer = nf.one(
                        nf.catalog(before)["layers"], layer_id=a["layer_id"], part_id=a.get("part_id")
                    )
                    segments, projection = surfaces.project_line(s, self.ev, frame, layer, a, stop)
                    data, details = nf.stroke(
                        before, {**a, "coordinate_space": "texture_px", "mirror": False}, segments
                    )
                    details.update(projection)
                elif a.get("frame_id"):
                    frame = self.ev.get(a["frame_id"], "frame")
                    require(
                        frame.get("source") == "native_layer_texture"
                        and frame.get("revision") == s["revision"]
                        and frame.get("project_id") == s["project_id"]
                        and frame.get("layer", {}).get("layer_id") == a["layer_id"],
                        "FRAME_LAYER_CHANGED",
                        "Refresh the layer frame",
                        "conflict",
                    )
                    data, details = nf.stroke(before, a)
                else:
                    data, details = nf.stroke(before, a)
            elif tool == "appearance_apply":
                clear_slot = a.get("action") == "clear" or (a.get("action") == "preset" and a.get("preset_id") == "(clear)")
                if clear_slot or (a.get("action") == "preset" and a.get("preset_id", "").startswith("editor-")):
                    section = a.get("section", "Face")
                    category = a.get("category")
                    require(category, "CATEGORY_REQUIRED", "Use the category from editor_presets")
                    with session(subfolder(s, "bridge-preset")) as worker:
                        worker.open(source)
                        rows = studio_bridge.preset_rows(
                            worker.presets(section, category), section, category, current(s)["sha256"]
                        )
                        if clear_slot:
                            clear = [row for row in rows if row.get("kind") == "clear"]
                            require(len(clear) == 1, "NO_CLEAR_SLOT", category, "unsupported")
                            chosen = clear[0]
                        else:
                            chosen = nf.one(rows, preset_id=a["preset_id"])
                        if chosen.get("selected") is True:
                            return receipt(observations={"change": "none", "native_preset": chosen})
                        worker.touched = True
                        stop()
                        worker.call(
                            "select_preset", {"section": section, "category": category, "index": chosen["id"]}
                        )
                        applied = worker.verify_preset(chosen)
                        stop()
                        cam, image = worker.frame()
                        shot = self.ev.frame(
                            image, "studio_bridge_preset", s, camera=cam, worker_pid=worker.pid
                        )
                        actual = worker.save_as()

                        def part_hashes(raw):
                            return {
                                r["part_id"]: nf.sha(nf.at(raw, *r["_path"]))
                                for r in nf.catalog(raw)["parts"]
                            }

                        left = part_hashes(before)
                        right = part_hashes(nf.read_data(actual))
                        affected = sorted(
                            k for k in left.keys() | right.keys() if left.get(k) != right.get(k)
                        )
                        return self.finish(
                            a,
                            s,
                            actual,
                            {
                                "operation": tool,
                                "backend": "private native editor bridge",
                                "native_preset": chosen,
                                "applied": applied,
                                "affected_parts": affected,
                                "frames": [shot],
                            },
                            stop,
                            worker=worker,
                        )
                if a.get("action") == "preset":
                    with studio_ui.Studio(subfolder(s, "apply-preset")) as ui:
                        ui.open(source)
                        _, cards = ui.preset_cards()
                        card = nf.one(cards, preset_id=a["preset_id"])
                        x, y, x1, y1 = card["region"]
                        import time
                        import win32gui

                        point = ((x + x1) // 2, (y + y1) // 2)
                        for _ in range(4):
                            if win32gui.GetWindowText(ui.hwnd).endswith("*"):
                                break
                            ui.click_xy(point)
                            ui.click_xy(point)
                            time.sleep(0.9)
                        studio_ui.until(
                            lambda: win32gui.GetWindowText(ui.hwnd).endswith("*"),
                            6,
                            "PRESET_CHANGE_UNOBSERVED",
                        )
                        actual = ui.save_as()
                    oldrows = inventory(source)
                    newrows = inventory(actual)
                    disk = nf.read_data(actual)

                    def fingerprints(raw, rows):
                        return {p["part_id"]: nf.sha(nf.at(raw, *p["_path"])) for p in rows["parts"]}

                    left = fingerprints(before, oldrows)
                    right = fingerprints(disk, newrows)
                    changed = [p for p in left.keys() | right.keys() if left.get(p) != right.get(p)]
                    require(changed, "PRESET_CHANGE_UNOBSERVED", "No native part record changed")
                    return self.finish(
                        a,
                        s,
                        actual,
                        {"operation": tool, "preset": card, "affected_parts": sorted(changed)},
                        stop,
                    )
                require(
                    a.get("action", "color") in ("color", "look"),
                    "NATIVE_ASSET_IMPORT_UNVERIFIED",
                    "This adapter supports identified RGBA palette slots",
                    "unsupported",
                )
                data, details = nf.recolor(before, a)
            elif tool == "hair_edit" and a.get("action") == "control_point":
                data, details = hair.move_point(before, nf.catalog(before)["parts"], a)
            elif tool == "hair_edit":
                c = nf.catalog(before)
                r = nf.one(c["parts"], part_id=a["part_id"])
                require(
                    r["part"] in ("AdditionalAccessoryTemplate", "BaseballCap"),
                    "STRAND_CONTROL_UNVERIFIED",
                    "This adapter translates identified accessory templates",
                    "unsupported",
                )
                path = r["_path"] + [3, 4, 1, 2, 1, 2, 1]
                vec = nf.at(before, *path)
                require(
                    vec is not None
                    and set((f.key, f.wire) for f in nf.fields(vec)).issubset({(1, 5), (2, 5), (3, 5)}),
                    "UNSUPPORTED_TRANSFORM_LAYOUT",
                    r["part"],
                    "unsupported",
                )
                old = [nf.scalar(vec, k, 5, 0.0) for k in (1, 2, 3)]
                require(len(a["delta"]) == 3, "BAD_DELTA", "Expected native XYZ translation")
                new = [v + number(d, -1, 1) for v, d in zip(old, a["delta"])]
                for i, v in enumerate(new):
                    vec = nf.put_float(vec, i + 1, v)
                data = nf.replace(before, path, vec)
                details = {
                    "part": nf.public(r),
                    "before": old,
                    "after": new,
                    "unit": "native translation axes",
                    "affected_layers": [nf.public(l) for l in c["layers"] if l["part_id"] == r["part_id"]],
                }
            else:
                raise Fault("UNSUPPORTED_EDIT", tool, "unsupported")
            if data == before:
                return receipt(observations={**details, "change": "none"})
        folder = subfolder(s, "candidate")
        dest = folder / "candidate.vroid"
        nf.write_archive(check_entry(current(s)), dest, data)
        details["operation"] = tool
        return self.finish(a, s, dest, details, stop)

    def finish(self, a, s, path, details, stop, *, worker=None):
        check_entry(current(s))
        entry = create_candidate(s, path, a.get("name", "edit"))
        entry["operation"] = details.get("operation", "parameters_set")
        if details.get("native_edits"):
            entry["native_edits"] = details["native_edits"]
        if details.get("native_preset"):
            entry["native_preset"] = details["native_preset"]
        cp = uid("checkpoint")
        s["checkpoints"][cp] = current(s)["id"]
        details = {**details, "candidate": entry}
        if not a.get("verify_reopen", True):
            return receipt(
                "partial",
                "working",
                reason="AWAITING_NATIVE_REOPEN",
                checkpoint_id=cp,
                observations=details,
                verification={"disk_readback": "pass", "reopen": "not_run", "visual_quality": "not_run"},
            )
        try:
            stop()
            verified = prove_reopen(
                path,
                subfolder(s, "reopen"),
                self.ev,
                s,
                worker=worker,
                allow_bridge=a.get("backend") != "studio",
                native_edits=entry.get("native_edits"),
                native_preset=entry.get("native_preset"),
            )
            stop()
            if details.get("strand_id"):
                native = nf.read_data(verified["native_saved_path"])
                part = nf.one(nf.catalog(native)["parts"], part_id=details["part_id"])
                curve = nf.one(
                    hair.strands(native, part), strand_id=details["strand_id"], group_id=details["group_id"]
                )
                reopened = curve["control_points"][details["point_index"]]
                require(
                    np.allclose(reopened, details["after"], atol=1e-6),
                    "CONTROL_POINT_REVERTED",
                    str(reopened),
                )
                verified["native_reopened_point"] = reopened
            state = publish(s, entry)
        except Exception as exc:
            conflict = isinstance(exc, Fault) and exc.status == "conflict"
            return receipt(
                "conflict" if conflict else "failed",
                "unknown" if conflict else "rolled_back",
                reason=getattr(exc, "reason", type(exc).__name__),
                message=str(exc),
                observations={**details, "failure_evidence": getattr(exc, "details", {})},
                checkpoint_id=cp,
                verification={
                    "candidate_readback": "pass",
                    "publish": "not_run",
                    "reopen": "failed_or_interrupted",
                    "visual_quality": "not_run",
                },
            )
        return receipt(
            commit_state="saved",
            observations={**details, "project": state},
            verification=verified,
            checkpoint_id=cp,
            evidence=details.get("frames", []) + [verified["reopen_frame"]],
        )

    def save(self, a, s):
        verified = {"disk_readback": "pass", "reopen": "not_run", "visual_quality": "not_run"}
        ep = current(s)
        adopting = bool(a.get("candidate_id"))
        if adopting:
            require(a["candidate_id"] in s["candidates"], "CANDIDATE_NOT_FOUND", a["candidate_id"])
            ep = s["candidates"][a["candidate_id"]]
            require(
                ep["base_revision"] == s["revision"],
                "CANDIDATE_BASE_CHANGED",
                "Request a fresh edit",
                "conflict",
            )
        source = check_entry(ep)
        if adopting or a.get("verify_reopen"):
            if a.get("backend") == "bridge":
                require(
                    studio_bridge.available(),
                    "BRIDGE_UNAVAILABLE",
                    "The private editor has not been commissioned",
                    "unsupported",
                )
            verified = prove_reopen(
                source,
                subfolder(s, "verify-save"),
                self.ev,
                s,
                allow_bridge=a.get("backend") != "studio",
                native_edits=ep.get("native_edits"),
                native_preset=ep.get("native_preset"),
            )
        target = None
        if a.get("target_path"):
            target = Path(a["target_path"]).expanduser().resolve()
            require(target.suffix.lower() == ".vroid", "WRONG_FILE_TYPE", "Expected .vroid")
            verified_copy(source, target, ep["sha256"])
        if adopting:
            publish(s, ep)
        return receipt(
            commit_state="saved",
            observations={
                "project": public_state(s),
                "saved_as": str(target or current(s)["path"]),
                "sha256": ep["sha256"],
            },
            verification=verified,
        )

    def history(self, a, s, db):
        act = a["action"]
        if act == "branch":
            parent = {
                "project_id": s["project_id"],
                "revision": s["revision"],
                "version_id": current(s)["id"],
                "ancestors": self.ancestors(s),
            }
            child = self.store.start_copy(check_entry(current(s)), a.get("name", "branch"), parent)
            db.execute(
                "INSERT INTO projects VALUES(?,?)",
                (child["project_id"], json.dumps(child, ensure_ascii=False)),
            )
            self.store.sync(db, child)
            return receipt(
                commit_state="saved", observations={"branch": public_state(child), "parent": parent}
            )
        if act == "checkpoint":
            name = a.get("name") or uid("checkpoint")
            require(name not in s["checkpoints"], "CHECKPOINT_EXISTS", name, "conflict")
            s["checkpoints"][name] = current(s)["id"]
            return receipt(checkpoint_id=name, observations={"version": current(s)})
        if act in ("undo", "redo", "stroke_undo"):
            idx = s["cursor"] + (1 if act == "redo" else -1)
            require(0 <= idx < len(s["timeline"]), "HISTORY_BOUNDARY", act)
            if act == "stroke_undo":
                require(
                    current(s).get("operation") == "surface_stroke", "LAST_EDIT_NOT_STROKE", act, "conflict"
                )
            check_entry(s["versions"][s["timeline"][idx]])
            s.update(cursor=idx, revision=s["revision"] + 1)
        elif act == "restore":
            key = a["checkpoint_id"]
            require(key in s["checkpoints"], "CHECKPOINT_NOT_FOUND", key)
            ep = s["versions"][s["checkpoints"][key]]
            check_entry(ep)
            if ep["id"] != current(s)["id"]:
                advance(s, ep)
        else:
            raise Fault("UNKNOWN_HISTORY_ACTION", act)
        return receipt(
            commit_state="saved", observations={"scope": "whole_working_copy", "project": public_state(s)}
        )

    def ancestors(self, s):
        return list(
            dict.fromkeys(
                [s["source"]["sha256"]]
                + (s.get("parent") or {}).get("ancestors", [])
                + [s["versions"][k]["sha256"] for k in s["timeline"][: s["cursor"] + 1]]
            )
        )

    def merge_data(self, a, s):
        base = self.store.state(a["base_project_id"])
        donor = self.store.state(a["donor_project_id"])
        item = base["versions"][base["checkpoints"][a.get("base_checkpoint", "initial")]]
        require(
            all(item["sha256"] in self.ancestors(p) for p in (s, donor)),
            "NO_COMMON_BASE",
            "Use branches of the recorded baseline",
            "conflict",
        )
        return plan(
            nf.read_data(check_entry(item)),
            nf.read_data(check_entry(current(s)), True),
            nf.read_data(check_entry(current(donor))),
            a["parts"],
        )

    def export(self, a, s, stop):
        version = a.get("version", "1.0")
        meta = a.get("metadata", {})
        require(
            not a.get("optimization"),
            "OPTIMIZATION_OVERRIDE_UNVERIFIED",
            "This native profile exports with the current Studio optimization settings",
            "unsupported",
        )
        require(
            set(meta) <= {"name", "author"},
            "METADATA_OVERRIDE_UNSUPPORTED",
            "Supported metadata overrides are name and author",
            "unsupported",
        )
        folder = subfolder(s, "native-export")
        target = (
            Path(a["target_path"]).resolve()
            if a.get("target_path")
            else Path(s["folder"]) / "exports" / (uid("export") + ".vrm")
        )
        require(
            target.suffix.lower() == ".vrm" and target.parent.is_dir(), "INVALID_EXPORT_PATH", str(target)
        )
        require(not target.exists(), "TARGET_EXISTS", str(target), "conflict")
        source = check_entry(current(s))
        stop()
        fresh, info, origin = private_export.run(
            source, folder, version, meta, backend=a.get("backend", "auto"), stop=stop
        )
        check_entry(current(s))
        stop()
        verified_copy(fresh, target, info["sha256"])
        s.setdefault("exports", {})[info["sha256"]] = current(s)["sha256"]
        return receipt(
            commit_state="saved",
            observations={
                "path": str(target),
                "project_sha256": current(s)["sha256"],
                "sha256": info["sha256"],
                "format": version,
                "settings": "Studio retained values",
                "metadata": info["metadata"],
                **origin,
                "source": "fresh native export",
            },
            verification={
                "format": "pass",
                "sha256": "pass",
                "independent_load": "not_run",
                "visual_quality": "not_run",
            },
        )
