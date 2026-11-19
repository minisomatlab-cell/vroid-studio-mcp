"""Exercise resident workflows through the public MCP transport on a disposable runs store."""

import asyncio
import base64
import hashlib
from pathlib import Path
import statistics
import shutil
import sys
import time
import traceback

import psutil
from bridge_regression import client, ROOT, SAMPLE
from storage import ADAPTER_VERSION, file_sha, now, uid, write_json


async def verify(cases):
    folder = ROOT / "verification/resident-bridge" / uid("run")
    folder.mkdir(parents=True)
    home = folder / "runs"
    print("OUTPUT", folder, flush=True)
    report = {"adapter": ADAPTER_VERSION, "cases": {}, "source_sha256": file_sha(SAMPLE)}
    custom_root = Path.home() / "AppData/LocalLow/pixiv/VRoid Studio/custom_items"
    prior_items = set(custom_root.rglob("*.vroidcustomitem"))
    tag = "MCP-QA-" + folder.name[4:12]
    async with client(home, folder / "server.log") as c:

        async def call(name, args, label, *, expected="ok"):
            t = time.perf_counter()
            reply = await c.call_tool(name, {**args, "background_only": True})
            dt = time.perf_counter() - t
            data = reply.structuredContent
            image_count = sum(b.type == "image" for b in reply.content)
            if name.startswith("preset_preview_") and image_count:
                actual = [
                    hashlib.sha256(base64.b64decode(b.data)).hexdigest()
                    for b in reply.content
                    if b.type == "image"
                ]
                assert actual == [f["sha256"] for f in data["evidence"]]
            write_json(folder / (label + ".json"), {"seconds": dt, "images": image_count, "result": data})
            print(label, round(dt, 3), data["status"], data.get("reason", ""), flush=True)
            assert data["status"] == expected, (
                data.get("reason"),
                data.get("message"),
                str(data.get("observations"))[:350],
            )
            return data, dt, image_count

        opened = (await call("project_open", {"path": str(SAMPLE), "request_id": "open"}, "open"))[0]
        p = {"project_id": opened["project_id"]}
        tools = await c.list_tools()
        report["public_tools"] = len(tools.tools)

        async def rows(section, category=None):
            opts = {"section": section, **({"category": category} if category else {})}
            kind = "editor_presets" if category else "editor_categories"
            result = (
                await call(
                    "catalog_list",
                    {**p, **opts, "kind": kind, "limit": 500},
                    "list-" + section + (category or ""),
                )
            )[0]
            return result["observations"]["items"]

        async def warm():
            a = {**p, "kind": "editor_categories", "section": "Face"}
            baseline, cold, _ = await call("catalog_list", a, "cold")
            timings = []
            pid = baseline["observations"]["worker_pid"]
            for i in range(4):
                repeat, secs, _ = await call("catalog_list", a, "warm-" + str(i))
                assert repeat["observations"]["items"] == baseline["observations"]["items"]
                assert repeat["observations"]["cache_hit"] and repeat["observations"]["worker_pid"] == pid
                timings.append(secs)
            parallel = await asyncio.gather(
                call("catalog_list", {**a, "section": "Body"}, "parallel-body"),
                call("catalog_list", {**a, "section": "Outfit"}, "parallel-outfit"),
            )
            assert all(row[0]["observations"]["worker_pid"] == pid for row in parallel)
            fresh, uncached, _ = await call("catalog_list", {**a, "refresh": True}, "warm-uncached")
            assert not fresh["observations"]["cache_hit"] and fresh["observations"]["worker_pid"] == pid
            return {
                "pid": pid,
                "cold_s": cold,
                "warm_s": timings,
                "uncached_warm_s": uncached,
                "speedup": cold / statistics.median(timings),
            }

        async def previews():
            section, cat = "Outfit", "トップス"
            catalog = await rows(section, cat)
            ids = [r["id"] for r in catalog if r["kind"] == "preset"][:3]
            b = {**p, "section": section, "category": cat}
            picked, _, n = await call(
                "preset_preview_list", {**b, "indexes": [ids[2], ids[0], ids[2]]}, "preview-list"
            )
            ranged, _, m = await call(
                "preset_preview_range", {**b, "start": ids[0], "count": 3}, "preview-range"
            )
            assert (n, m) == (2, 3)
            assert [r["id"] for r in picked["observations"]["items"]] == [ids[2], ids[0]]
            images = ranged["evidence"]
            assert len({img["sha256"] for img in images}) == 3
            assert picked["evidence"][0]["sha256"] == images[2]["sha256"]
            saved, _, inline = await call(
                "preset_preview_list", {**b, "indexes": [ids[0]], "mode": "file"}, "preview-file"
            )
            assert inline == 0 and file_sha(saved["evidence"][0]["path"]) == images[0]["sha256"]
            data = await c.read_resource(images[0]["uri"])
            assert data.contents[0].mimeType == "image/png"
            return {"images": [n, m], "first": images[0]["path"], "indexes": ids}

        async def camera():
            base = (await call("view_capture", {**p, "source": "bridge"}, "camera-base"))[0]["observations"][
                "frame"
            ]
            args = [
                {"action": "angles", "x": 164, "y": 8},
                {"action": "zoom", "value": 0.25},
                {"action": "pan", "x": 0.12, "y": -0.08},
                {"action": "projection"},
            ]
            prev = base["camera"]
            applied = []
            for opts in args:
                result = (
                    await call("camera", {**p, **opts, "include_image": True}, "camera-" + opts["action"])
                )[0]
                cam = result["observations"]["camera"]
                assert cam != prev, (opts, prev, cam)
                prev = cam
                applied.append(cam)
            framing = {
                "region": "face",
                "angles": [156, 5],
                "zoom": 0.2,
                "pan": [0.2, -0.1],
                "projection": prev["projection"],
            }
            view = (
                await call(
                    "view_capture",
                    {**p, "source": "bridge", "action": "establish", "framing": framing},
                    "free-view",
                )
            )[0]["observations"]["frame"]
            await call("camera", {**p, "action": "reset"}, "camera-reset")
            copy = (
                await call(
                    "view_capture", {**p, "view_id": view["view_id"], "action": "restore"}, "free-restore"
                )
            )[0]["observations"]["frame"]
            assert view["camera"] == copy["camera"] and view["sha256"] == copy["sha256"]
            return {
                "pid": base["worker_pid"],
                "observed_after_each": applied,
                "locked_replay_pixel_identical": True,
            }

        async def quality():
            b = {**p, "source": "bridge"}
            shots = []
            for label, scale, aa in (("fast", 1, 2), ("fine", 2, 4), ("fast-again", 1, 2)):
                d = (
                    await call(
                        "view_capture", {**b, "render_scale": scale, "msaa_samples": aa}, "quality-" + label
                    )
                )[0]
                shots.append(d["observations"]["frame"])
            fast, fine, again = shots
            assert all(s["worker_pid"] == fast["worker_pid"] for s in shots)
            assert all(s["render_target"]["aa"] == s["quality"]["msaa_samples"] for s in shots), [
                s["render_target"] for s in shots
            ]
            assert fine["size"] == [d * 2 for d in fast["size"]] and fast["size"] == again["size"]
            return {
                "pid": fast["worker_pid"],
                "settings": [{"requested": s["quality"], "actual": s["render_target"]} for s in shots],
            }

        async def clear():
            slot = {"section": "Outfit", "category": "トップス"}
            catalog = await rows(**slot)
            clear_row = next(r for r in catalog if r["kind"] == "clear")
            rev = (await call("studio_status", p, "before-clear"))[0]["observations"]["project"]["revision"]
            if not any(r.get("selected") for r in catalog):
                other = next(r for r in catalog if r["kind"] == "preset")
                d = (
                    await call(
                        "appearance_apply",
                        {
                            **p,
                            **slot,
                            "action": "preset",
                            "preset_id": other["preset_id"],
                            "request_id": "put-on",
                            "expected_revision": rev,
                        },
                        "put-on",
                    )
                )[0]
                rev = d["revision_after"]
            d = (
                await call(
                    "appearance_apply",
                    {
                        **p,
                        **slot,
                        "action": "preset",
                        "preset_id": "(clear)",
                        "request_id": "clear",
                        "expected_revision": rev,
                    },
                    "clear-slot",
                )
            )[0]
            assert d["verification"]["native_preset_readback"]["empty"] and d["revision_after"] == rev + 1
            return {
                "clear_index": clear_row["id"],
                "reopened_empty": True,
                "changed_parts": d["observations"]["affected_parts"],
            }

        async def library_flow(section, names):
            cats = await rows(section)
            cat = next(r["name"] for r in cats if r["name"] in names)
            b = {**p, "section": section, "category": cat}
            rev = (await call("studio_status", p, "before-library"))[0]["observations"]["project"]["revision"]
            b["expected_revision"] = rev
            made = (
                await call(
                    "create_custom_preset",
                    {**b, "name": tag + section + "-A", "request_id": section + "-create"},
                    section + "-create",
                )
            )[0]
            item = made["observations"]["item"]
            assert not item["selected"] and made["revision_after"] == rev
            path = folder / (section + "-roundtrip.vroidcustomitem")
            export = (
                await call(
                    "export_custom_preset",
                    {
                        **b,
                        "preset_id": item["preset_id"],
                        "path": str(path),
                        "save": False,
                        "request_id": section + "-export",
                    },
                    section + "-export",
                )
            )[0]
            assert export["observations"]["sha256"] == file_sha(path)
            assert not export["observations"]["worn"]
            args = {
                **b,
                "path": str(path),
                "name": tag + section + "-B",
                "wear": "later",
                "request_id": section + "-later",
            }
            later = (await call("import_custom_preset", args, section + "-later"))[0]
            assert later["revision_after"] == rev and not later["observations"]["library"]["applied"]
            assert (await call("import_custom_preset", args, section + "-replay"))[0] == later
            worn = (
                await call(
                    "import_custom_preset",
                    {**args, "name": tag + section + "-C", "wear": "now", "request_id": section + "-wear"},
                    section + "-wear",
                )
            )[0]
            assert (
                worn["revision_after"] == rev + 1
                and worn["verification"]["native_preset_readback"]["selected"]
            )
            worn_card = worn["verification"]["native_preset_readback"]
            out = {**b, "expected_revision": rev + 1, "index": worn_card["id"], "path": str(path)}
            digest = file_sha(path)
            await call(
                "export_custom_preset",
                {**out, "request_id": section + "-keep", "overwrite": False},
                section + "-no-overwrite",
                expected="conflict",
            )
            assert file_sha(path) == digest
            saved = (
                await call(
                    "export_custom_preset",
                    {**out, "request_id": section + "-worn-export"},
                    section + "-worn-export",
                )
            )[0]
            assert saved["observations"]["worn"] and saved["observations"]["saved"]
            assert file_sha(path) == saved["observations"]["sha256"]
            return {
                "category": cat,
                "bytes": path.stat().st_size,
                "sha256": file_sha(path),
                "stored_revision": rev,
                "worn_revision": worn["revision_after"],
                "worn_export_saved": saved["observations"]["saved"],
                "tag": tag,
            }

        async def library():
            return await library_flow("Hairstyle", ("後髪", "後ろ髪", "Back"))

        async def outfit_library():
            return await library_flow("Outfit", ("トップス", "Tops"))

        async def frame_speed():
            await call("bridge_session", {"action": "close"}, "frame-benchmark-start")
            times, pids = [], []
            for i in range(5):
                d, dt, images = await call(
                    "view_capture", {**p, "source": "bridge", "include_image": True}, "bench-frame-" + str(i)
                )
                assert images == 1
                times.append(dt)
                pids.append(d["observations"]["frame"]["worker_pid"])
            assert len(set(pids)) == 1
            return {
                "worker_pid": pids[0],
                "cold_s": times[0],
                "warm_s": times[1:],
                "speedup": times[0] / statistics.median(times[1:]),
            }

        async def quality_levels():
            results = []
            for scale, aa in ((1.5, 0), (3, 1), (4, 2), (1, 8)):
                args = {**p, "source": "bridge", "render_scale": scale, "msaa_samples": aa}
                d = (await call("view_capture", args, f"tier-{scale}-{aa}"))[0]["observations"]["frame"]
                target = d["render_target"]
                assert list(d["size"]) == [target["width"], target["height"]]
                assert 0 < target["width"] * target["height"] <= 8000000
                assert target["aa"] == max(1, aa), target
                results.append({"scale": scale, "msaa": aa, "actual": target, "pid": d["worker_pid"]})
            assert len({r["pid"] for r in results}) == 1
            return {"profiles": results}

        async def handoff():
            a = (await call("bridge_session", {"action": "warm"}, "owner-one"))[0]["observations"]
            async with client(home, folder / "second-client.log") as visitor:
                second = (await visitor.call_tool("bridge_session", {"action": "warm"})).structuredContent
                assert second["status"] == "ok" and second["observations"]["worker_pid"] != a["worker_pid"]
                assert not psutil.pid_exists(a["worker_pid"])
                old = (await call("bridge_session", {}, "owner-yielded"))[0]["observations"]
                assert old["worker_pid"] is None and old["last_close"] == "another_client"
            return {"owner_pid": a["worker_pid"], "visitor_pid": second["observations"]["worker_pid"]}

        async def exports():
            rev = (await call("studio_status", p, "before-exports"))[0]["observations"]["project"]["revision"]
            observations = []
            for version in ("1.0", "0.0"):
                d = (
                    await call(
                        "vrm_export",
                        {
                            **p,
                            "expected_revision": rev,
                            "request_id": "vrm-" + version,
                            "version": version,
                            "backend": "bridge",
                            "metadata": {"name": tag, "author": "MCP QA"},
                        },
                        "vrm-" + version,
                    )
                )[0]
                obs = d["observations"]
                assert obs["format"] == version and file_sha(obs["path"]) == obs["sha256"]
                view = (await call("view_capture", {**p, "source": "bridge"}, "after-vrm-" + version))[0]
                assert view["observations"]["frame"]["worker_pid"] == obs["worker_pid"]
                observations.append({k: obs[k] for k in ("format", "worker_pid", "sha256")})
            assert observations[0]["worker_pid"] == observations[1]["worker_pid"]
            return {"reentered_editor": True, "outputs": observations}

        async def reclaim():
            status = (
                await call("bridge_session", {**p, "action": "warm", "idle_timeout_s": 2}, "before-idle")
            )[0]["observations"]
            pid = status["worker_pid"]
            for _ in range(30):
                await asyncio.sleep(0.3)
                if not psutil.pid_exists(pid):
                    break
            obs = (await call("bridge_session", {}, "after-idle"))[0]["observations"]
            assert (
                not psutil.pid_exists(pid)
                and obs["worker_pid"] is None
                and obs["last_close"] == "idle_timeout"
            )
            new = (await call("bridge_session", {**p, "action": "warm", "idle_timeout_s": 300}, "restart"))[
                0
            ]["observations"]
            assert new["worker_pid"] != pid
            return {"expired_pid": pid, "new_pid": new["worker_pid"]}

        async def clean():
            q = {"scope": "scratch"}
            before = (await call("runs_cleanup", q, "scratch-preview"))[0]["observations"]
            apply = (await call("runs_cleanup", {**q, "dry_run": False}, "scratch-apply"))[0]["observations"]
            assert before["bytes"] == apply["bytes_reclaimed"] > 0
            assert (await call("runs_cleanup", q, "scratch-empty"))[0]["observations"]["bytes"] == 0
            other = (
                await call("project_open", {"path": str(SAMPLE), "request_id": "disposable"}, "disposable")
            )[0]
            q = {"scope": "projects", "project_ids": [other["project_id"]]}
            before = (await call("runs_cleanup", q, "projects-preview"))[0]["observations"]
            after = (await call("runs_cleanup", {**q, "dry_run": False}, "projects-apply"))[0]["observations"]
            assert before["bytes"] == after["bytes_reclaimed"] and not (home / other["project_id"]).exists()
            assert (await call("studio_status", p, "survivor"))[0]["observations"]["disk_check"] == "pass"
            return {"scratch_bytes": apply["bytes_reclaimed"], "project_bytes": after["bytes_reclaimed"]}

        for test in (
            warm,
            previews,
            camera,
            quality,
            clear,
            library,
            outfit_library,
            exports,
            frame_speed,
            reclaim,
            clean,
            quality_levels,
            handoff,
        ):
            if cases and test.__name__ not in cases:
                continue
            try:
                report["cases"][test.__name__] = {"passed": True, **await test()}
            except Exception as error:
                report["cases"][test.__name__] = {
                    "passed": False,
                    "error": str(error),
                    "trace": traceback.format_exc(),
                }
                print("FAIL", test.__name__, str(error)[:650], flush=True)
            write_json(folder / "summary.json", report)
        last = (await call("bridge_session", {}, "last-session"))[0]["observations"]
    for _ in range(30):
        if not last["worker_pid"] or not psutil.pid_exists(last["worker_pid"]):
            break
        await asyncio.sleep(0.2)
    report["stdio_worker_closed"] = not last["worker_pid"] or not psutil.pid_exists(last["worker_pid"])
    # Archive only files created by this test whose native metadata contains its unique test name.
    import zipfile

    for path in set(custom_root.rglob("*.vroidcustomitem")) - prior_items:
        with zipfile.ZipFile(path) as archive:
            if tag.encode() not in archive.read("v1customitem/meta.json"):
                continue
        dest = folder / "qa-library" / path.relative_to(custom_root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        if file_sha(path) == file_sha(dest):
            path.unlink()
    report["passed"] = (
        report["stdio_worker_closed"]
        and file_sha(SAMPLE) == report["source_sha256"]
        and all(r["passed"] for r in report["cases"].values())
    )
    from private_export import CONTROLS

    report.update(tested_at=now(), controls_sha256=file_sha(CONTROLS), report=str(folder / "summary.json"))
    write_json(folder / "summary.json", report)
    if not cases and report["passed"]:
        write_json(folder.parent / "release.json", report)
    return report["passed"]


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(verify(sys.argv[1:])) else 1)
