"""Translate the upstream editor's visual catalog, camera and custom library into project receipts."""

import json
from pathlib import Path

from bridge_session import session
from native_file import require
from storage import as_file, check_entry, current, file_sha, receipt
from studio_bridge import preset_rows


def read_editor(app, method, a, state):
    from app import subfolder

    require(state, "PROJECT_REQUIRED", method)
    with session(subfolder(state, "bridge-camera" if method == "camera" else "bridge-previews")) as worker:
        entry = current(state)
        worker.open(check_entry(entry))
        if method == "camera":
            action = a["action"]
            fields = {"angles": ("x", "y"), "pan": ("x", "y"), "zoom": ("value",)}
            require(all(k in a for k in fields.get(action, ())), "CAMERA_ARGUMENT_REQUIRED", action)
            args = {k: a[k] for k in ("action", "region", "angle", "x", "y", "value") if k in a}
            if action == "projection" and "projection" in a:
                state_before = worker.call("camera", {"action": "probe"})
                cam = (
                    state_before
                    if state_before.get("projection") == a["projection"]
                    else worker.call("camera", args)
                )
                require(cam.get("projection") == a["projection"], "CAMERA_PROJECTION_FAILED", str(cam))
            else:
                cam = worker.call("camera", args)
            frames = []
            if a.get("include_image"):
                frames.append(
                    app.ev.frame(
                        worker.capture(),
                        "studio_bridge_camera",
                        state,
                        camera=cam,
                        quality=dict(worker.quality),
                        worker_pid=worker.pid,
                    )
                )
            return receipt(observations={"camera": cam, "worker_pid": worker.pid}, evidence=frames)

        slot = {k: a[k] for k in ("section", "category")}
        rows = preset_rows(worker.presets(**slot), **slot, source_hash=entry["sha256"])
        by_id = {r["id"]: r for r in rows}
        if method.endswith("_list"):
            ids = list(dict.fromkeys(a["indexes"]))
            args = {"indexes": ids}
        else:
            start, count = a.get("start", 0), a.get("count", 1)
            ids = list(range(start, start + count))
            args = {"start": start, "count": count}
        require(
            1 <= len(ids) <= 12 and all(i in by_id for i in ids),
            "PREVIEW_INDEX_OUT_OF_RANGE",
            "Use up to 12 indexes from this category",
        )
        wanted = [i for i in ids if by_id[i]["kind"] != "clear"]
        # Native clear has no image. Keep it in the results when a range crosses it.
        if len(wanted) == len(ids):
            images = worker.previews(method, {**slot, **args})
        else:
            images = worker.previews("preset_preview_list", {**slot, "indexes": wanted}) if wanted else {}
        require(
            set(images) == set(wanted),
            "PREVIEW_ID_MISMATCH",
            "Editor returned a different set of thumbnails",
            expected=wanted,
            returned=list(images),
        )
        evidence, items = [], []
        for i in ids:
            frame = None
            if i in images:
                frame = app.ev.frame(
                    images[i],
                    "native_preset_preview",
                    state,
                    index=i,
                    name=by_id[i]["name"],
                    preset_id=by_id[i]["preset_id"],
                    **slot,
                )
                evidence.append(frame)
            items.append({**by_id[i], "frame": frame})
        return receipt(observations={"items": items, "worker_pid": worker.pid}, evidence=evidence)


def custom_preset(app, method, a, state, stop):
    from app import subfolder

    slot = {k: a.get(k) for k in ("section", "category")}
    require(all(slot.values()), "CATEGORY_REQUIRED", "Supply section and category from editor_categories")
    require(
        method == "create_custom_preset" or slot["section"] in ("Hairstyle", "Outfit"),
        "CUSTOM_SECTION_UNSUPPORTED",
        "Studio imports and exports custom items in Hairstyle and Outfit",
        "unsupported",
    )
    args = dict(slot)
    if method == "create_custom_preset":
        require(a.get("name", "").strip(), "NAME_REQUIRED", "Supply a custom preset name")
        args["name"] = a["name"]
    elif method == "import_custom_preset":
        args.update(path=str(as_file(a["path"], ".vroidcustomitem")), wear=a.get("wear", "later"))
        if a.get("name"):
            args["name"] = a["name"]
    else:
        path = Path(a["path"]).expanduser().resolve()
        if not path.suffix:
            path = path.with_suffix(".vroidcustomitem")
        require(
            path.suffix.lower() == ".vroidcustomitem" and path.parent.is_dir(),
            "INVALID_EXPORT_PATH",
            str(path),
        )
        overwrite = a.get("overwrite", True)
        require(not path.exists() or overwrite, "TARGET_EXISTS", str(path), "conflict")
        args.update(path=str(path), overwrite=overwrite, save=a.get("save", True))
    entry = current(state)
    with session(subfolder(state, "bridge-library")) as worker:
        worker.open(check_entry(entry))
        worker.call("enter", {**slot, "view": "keep"})
        if method == "export_custom_preset":
            rows = preset_rows(worker.presets(**slot), **slot, source_hash=entry["sha256"])
            chosen = [
                r
                for r in rows
                if r["kind"] == "custom"
                and ("index" in a or a.get("preset_id"))
                and ("index" not in a or r["id"] == a["index"])
                and ("preset_id" not in a or r["preset_id"] == a["preset_id"])
            ]
            require(
                len(chosen) == 1, "CUSTOM_PRESET_NOT_FOUND", "Select a custom index or preset_id", "conflict"
            )
            args["index"] = chosen[0]["id"]
        stop()
        if method == "create_custom_preset" and slot["section"] == "Outfit":
            worker.preview_control("begin_clothing_template", index=a.get("template_index", 0))
            try:
                result = worker.call(method, args)
            finally:
                choice = json.loads(worker.preview_control("end_clothing_template"))
                require(
                    choice.get("selected", True),
                    "CLOTHING_TEMPLATE_UNAVAILABLE",
                    "Select an available clothing base template",
                    **choice,
                )
            if choice:
                result["base_template"] = choice
        else:
            require("template_index" not in a, "TEMPLATE_NOT_APPLICABLE", "Base templates apply to Outfit")
            result = worker.call(method, args)
        require(isinstance(result, dict), "CUSTOM_PRESET_FAILED", str(result))
        if method == "export_custom_preset":
            require(
                result.get("exported") and path.is_file() and result.get("bytes") == path.stat().st_size > 0,
                "CUSTOM_EXPORT_INCOMPLETE",
                str(result),
            )
            return receipt(
                commit_state="saved",
                observations={
                    **result,
                    "path": str(path),
                    "sha256": file_sha(path),
                    "worker_pid": worker.pid,
                },
            )
        actual_slot = {k: result[k] for k in slot}
        rows = preset_rows(worker.presets(**actual_slot), **actual_slot, source_hash=entry["sha256"])
        added = next((r for r in rows if r["kind"] == "custom" and r["id"] == result["id"]), None)
        require(added, "CUSTOM_LIBRARY_READBACK_FAILED", str(result))
        if args.get("wear") != "now" and added.get("selected"):
            # On 2.16 Create New can automatically dress the worker. Keep the new
            # library item and restore the project's actual bytes before reuse.
            worker.open(check_entry(entry), force=True)
            rows = preset_rows(worker.presets(**actual_slot), **actual_slot, source_hash=entry["sha256"])
            added = next(r for r in rows if r["kind"] == "custom" and r["id"] == result["id"])
            result["model_restored"] = True
        details = {
            "operation": method,
            "library_changed": True,
            "library": result,
            "item": added,
            "worker_pid": worker.pid,
        }
        if args.get("wear") == "now":
            worker.touched = True
            if not added.get("selected"):
                worker.call("select_preset", {**actual_slot, "index": added["id"]})
            details["applied"] = worker.verify_preset(added)
            details["native_preset"] = added
            return app.finish(a, state, worker.save_as(), details, stop, worker=worker)
        # Creating and library-only import do not publish a project revision.
        return receipt(commit_state="saved", observations=details)
