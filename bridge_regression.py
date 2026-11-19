"""Exercise the upgraded public stdio tools without taking over the interactive desktop."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import json
from pathlib import Path
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image, ImageChops

from storage import file_sha, now, uid, write_json

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT.parent / "雾铃/雾铃.vroid"
EXAMPLE = ROOT / "示例交付/雾铃_固定眼距抬眼尾"


@asynccontextmanager
async def client(home, log):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-u", "-X", "utf8", str(ROOT / "server.py")],
        env={"VROID_MCP_HOME": str(home), "PYTHONUTF8": "1"},
    )
    with log.open("w", encoding="utf8") as stream:
        async with (
            stdio_client(params, errlog=stream) as (r, w),
            ClientSession(r, w, read_timeout_seconds=timedelta(minutes=9)) as c,
        ):
            await c.initialize()
            yield c


async def main(cases):
    output = ROOT / "verification/bridge-upgrade" / uid("stdio")
    output.mkdir(parents=True)
    print("OUTPUT", output, flush=True)
    sample_hash = file_sha(SAMPLE)

    async def call(c, name, args, label, expected="ok"):
        reply = await c.call_tool(name, args, read_timeout_seconds=timedelta(minutes=9))
        data = reply.structuredContent or {"status": "protocol_error", "content": str(reply.content)}
        write_json(output / (label + ".json"), data)
        assert data.get("status") == expected, (
            label,
            data.get("reason"),
            data.get("message"),
            str(data.get("observations", {}).get("best_errors_px", ""))[:350],
        )
        return data

    async def cache():
        demo = json.loads((EXAMPLE / "修改记录.json").read_text("utf8"))
        camera = {
            k: v
            for k, v in demo["camera"].items()
            if k in ("width", "height", "angle_deg", "ortho_height", "distance", "fov_deg", "center")
        }
        async with client(ROOT / "runs", output / "legacy-server.log") as c:
            q = await call(
                c,
                "view_capture",
                {
                    "source": "project",
                    "project_id": demo["project_id"],
                    "camera": camera,
                    "export_policy": "verified_only",
                },
                "legacy-cache",
            )
        frame = q["observations"]["frame"]
        with Image.open(EXAMPLE / "证据/02_成品正脸.png") as original, Image.open(frame["path"]) as shot:
            assert not ImageChops.difference(original.convert("RGB"), shot.convert("RGB")).getbbox()
        assert (
            frame["preview_export"] == "reused_verified"
            and frame["model_sha256"] == demo["independent_load_sha256"]
        )
        async with client(output / "state", output / "cache-server.log") as c:
            opened = await call(
                c, "project_open", {"path": str(SAMPLE), "request_id": "cache-open"}, "cache-open"
            )
            args = {"project_id": opened["project_id"], "source": "project", "export_policy": "verified_only"}
            missing = await call(c, "view_capture", args, "missing-cache", "unsupported")
            assert missing["reason"] == "VERIFIED_PREVIEW_MISSING"
            project = Path(opened["observations"]["path"]).parents[1]
            replaced = output / "replaced.vrm"
            replaced.write_bytes(b"changed output fixture")
            write_json(
                project / "evidence" / ("preview-" + sample_hash + ".json"),
                {
                    "format": "1.0",
                    "project_sha256": sample_hash,
                    "path": str(replaced),
                    "sha256": demo["independent_load_sha256"],
                },
            )
            corrupt = await call(c, "view_capture", args, "changed-cache", "unsupported")
            assert corrupt["reason"] == "VERIFIED_PREVIEW_MISSING"
        return {
            "matching_pixels": True,
            "reused_vrm_sha256": frame["model_sha256"],
            "missing_and_changed_refused": True,
        }

    async def direct():
        async with client(output / "state", output / "direct-server.log") as c:
            opened = await call(
                c, "project_open", {"path": str(SAMPLE), "request_id": "direct-open"}, "direct-open"
            )
            pid = opened["project_id"]
            status = (await call(c, "studio_status", {}, "status"))["observations"]
            assert status["capabilities"]["background_editor"]["available"]
            args = {
                "project_id": pid,
                "request_id": "edit",
                "expected_revision": 0,
                "backend": "bridge",
                "edits": [
                    {"key": "outer_eye_height", "value": 0.265},
                    {"key": "eye_spacing", "value": -0.101},
                ],
            }
            edit = await call(c, "parameters_set", args, "direct-edit")
            assert await call(c, "parameters_set", args, "direct-replay") == edit
            v = edit["verification"]
            o = edit["observations"]
            assert v["reopen"] == "pass" and v["backend"] == "private editor bridge"
            assert o["worker_pid"] == v["reopen_frame"]["worker_pid"]
            assert abs(v["reopened_parameters"]["outer_eye_height"]["value"] - 0.265) < 1e-6
            undo = await call(
                c,
                "history_manage",
                {"project_id": pid, "expected_revision": 1, "request_id": "undo", "action": "undo"},
                "direct-undo",
            )
            assert undo["observations"]["project"]["sha256"] == sample_hash
            return {
                "pid": o["worker_pid"],
                "eye": v["reopened_parameters"]["outer_eye_height"]["value"],
                "spacing": v["reopened_parameters"]["eye_spacing"]["value"],
                "undo_restored_source_hash": True,
            }

    async def geometry():
        async with client(output / "state", output / "geometry-server.log") as c:
            proj = await call(
                c, "project_open", {"path": str(SAMPLE), "request_id": "geometry-open"}, "geometry-open"
            )
            pid = proj["project_id"]
            view = (
                await call(
                    c,
                    "view_capture",
                    {"project_id": pid, "source": "bridge", "action": "establish"},
                    "baseline",
                )
            )["observations"]
            frame = view["frame"]
            # Manually located on the profiled Studio face frame. Scale if the grid changed proportionally.
            assert frame["size"] == [1111, 944], frame["size"]
            marks = {
                "left.pupil": [634, 578],
                "right.pupil": [476, 578],
                "left.outer_canthus": [699, 581],
                "right.outer_canthus": [410, 581],
                "left.inner_canthus": [605, 578],
                "right.inner_canthus": [504, 578],
            }
            measured = (
                await call(
                    c,
                    "landmarks_measure",
                    {"project_id": pid, "frame_id": frame["frame_id"], "points": marks},
                    "landmarks",
                )
            )["observations"]
            args = {
                "project_id": pid,
                "request_id": "fit",
                "expected_revision": 0,
                "backend": "bridge",
                "view_id": view["view_id"],
                "baseline_frame_id": frame["frame_id"],
                "baseline_measurement_id": measured["measurement_id"],
                "targets": [
                    {"landmark": side + ".outer_canthus", "delta_y": -0.03} for side in ("left", "right")
                ],
                "target_unit": "baseline_pupil_distance",
                "protected": ["left.inner_canthus", "right.inner_canthus", "pupil_distance"],
                "tolerance_px": 2,
                "max_iterations": 3,
            }
            q = await call(c, "parameters_set", args, "fit")
            obs = q["observations"]
            trials = obs["trials"]
            assert q["commit_state"] == "saved" and max(obs["reopened_errors_px"].values()) <= 2
            assert len({t["worker_pid"] for t in trials}) == 1 and not any(
                "export_sha256" in t for t in trials
            )
            assert not list((Path(obs["project"]["path"]).parents[1] / "evidence").rglob("*.vrm"))
            return {
                "D0": obs["D0"],
                "trials": len(trials),
                "trial_workers": 1,
                "trial_vrm_exports": 0,
                "repeat_error_px": obs["repeat_error_px"],
                "reopened_errors_px": obs["reopened_errors_px"],
                "project_path": obs["project"]["path"],
                "annotated": q["evidence"][-2]["path"],
            }

    async def native_catalog():
        async with client(output / "state", output / "catalog-server.log") as c:
            project = await call(
                c, "project_open", {"path": str(SAMPLE), "request_id": "catalog-open"}, "catalog-open"
            )
            pid = project["project_id"]
            cat = (
                await call(
                    c,
                    "catalog_list",
                    {"project_id": pid, "kind": "editor_categories", "section": "Face", "limit": 100},
                    "categories",
                )
            )["observations"]
            iris = next(r["name"] for r in cat["items"] if r["name"].casefold() in ("瞳", "irises"))
            lookup = {"project_id": pid, "section": "Face", "category": iris}
            parameters = (
                await call(c, "catalog_list", {**lookup, "kind": "editor_parameters"}, "iris-parameters")
            )["observations"]["items"]
            numeric = [p for p in parameters if p["kind"] in ("combined", "float")][:2]
            assert len(numeric) == 2
            edits = [
                {"section": "Face", "category": iris, "key": p["address"], "value": v}
                for p, v in zip(numeric, (0.2, 0.3))
            ]
            args = {
                "project_id": pid,
                "expected_revision": 0,
                "request_id": "iris-batch",
                "backend": "bridge",
                "native_edits": edits,
            }
            q = await call(c, "parameters_set", args, "iris-batch")
            assert [x["value"] for x in q["verification"]["native_parameter_readback"]] == [0.2, 0.3]
            assert await call(c, "parameters_set", args, "iris-replay") == q
            bad = [{**edits[0], "value": 0.4}, {**edits[1], "value": 899}]
            failed = await call(
                c,
                "parameters_set",
                {**args, "native_edits": bad, "expected_revision": 1, "request_id": "bad-batch"},
                "bad-batch",
                "failed",
            )
            assert failed["revision_after"] == 1 and failed["reason"] == "OUT_OF_RANGE"
            return {
                "category": iris,
                "enumerated": len(parameters),
                "reopened": [x["value"] for x in q["verification"]["native_parameter_readback"]],
                "bad_batch_reason": failed["reason"],
            }

    async def preset():
        async with client(output / "state", output / "preset-server.log") as c:
            opened = await call(
                c, "project_open", {"path": str(SAMPLE), "request_id": "preset-open"}, "preset-open"
            )
            pid = opened["project_id"]
            cat = (
                await call(
                    c,
                    "catalog_list",
                    {"project_id": pid, "kind": "editor_categories", "section": "Outfit", "limit": 100},
                    "outfit-categories",
                )
            )["observations"]["items"]
            clothing = next((r for r in cat if r["name"].casefold() in ("トップス", "tops")), None)
            if clothing is None:
                clothing = next(r for r in cat if r["presets"] >= 2)
            lookup = {"project_id": pid, "section": "Outfit", "category": clothing["name"]}
            rows = (
                await call(
                    c, "catalog_list", {**lookup, "kind": "editor_presets", "limit": 100}, "outfit-presets"
                )
            )["observations"]["items"]
            card = next(
                r for r in rows if r.get("kind") not in ("clear", "custom") and r.get("selected") is not True
            )
            applied = await call(
                c,
                "appearance_apply",
                {
                    **lookup,
                    "action": "preset",
                    "preset_id": card["preset_id"],
                    "expected_revision": 0,
                    "request_id": "outfit-apply",
                },
                "outfit-apply",
            )
            assert (
                applied["observations"]["affected_parts"]
                and applied["verification"]["native_preset_readback"]["selected"]
            )
            await call(
                c,
                "appearance_apply",
                {
                    **lookup,
                    "action": "preset",
                    "preset_id": card["preset_id"],
                    "expected_revision": 1,
                    "request_id": "outfit-stale-catalog",
                },
                "outfit-stale",
                "conflict",
            )
            return {
                "category": clothing["name"],
                "preset": card["name"],
                "reopened_selected": True,
                "changed_parts": len(applied["observations"]["affected_parts"]),
            }

    async def new():
        async with client(output / "state", output / "new-server.log") as c:
            r = await call(
                c,
                "project_open",
                {
                    "action": "new",
                    "body_type": "male",
                    "backend": "bridge",
                    "verify_reopen": True,
                    "request_id": "new-male",
                },
                "new-male",
            )
            v = r["verification"]
            assert v["reopen"] == "pass" and v["backend"] == "private editor bridge"
            return {"body_type": "male", "path": r["observations"]["path"], "native_reopen": v["reopen"]}

    async def guard():
        async with client(output / "state", output / "policy-server.log") as c:
            r = await call(
                c,
                "project_open",
                {
                    "action": "new",
                    "body_type": "female",
                    "backend": "studio",
                    "request_id": "no-focus",
                    "background_only": True,
                },
                "no-foreground",
                "unsupported",
            )
            assert r["reason"] == "FOREGROUND_DISABLED"
            model = await call(
                c, "project_open", {"path": str(SAMPLE), "request_id": "guards-open"}, "guard-project"
            )
            pid = model["project_id"]
            target = output / "old.vrm"
            target.write_bytes(b"existing destination for collision test")
            old = file_sha(target)
            ex = await call(
                c,
                "vrm_export",
                {
                    "project_id": pid,
                    "expected_revision": 0,
                    "request_id": "occupied",
                    "target_path": str(target),
                    "backend": "bridge",
                    "background_only": True,
                },
                "occupied",
                "conflict",
            )
            assert ex["reason"] == "TARGET_EXISTS" and file_sha(target) == old
            run = await call(
                c,
                "parameters_set",
                {
                    "project_id": pid,
                    "expected_revision": 0,
                    "request_id": "cancel-native",
                    "async_job": True,
                    "background_only": True,
                    "backend": "bridge",
                    "edits": [{"key": "outer_eye_height", "value": 0.48}],
                },
                "async",
            )
            jid = run["job_id"]
            await call(c, "job_cancel", {"job_id": jid}, "cancel")
            for _ in range(180):
                response = await c.call_tool("studio_status", {"job_id": jid})
                job = response.structuredContent["observations"]
                if job["phase"] not in ("queued", "running"):
                    break
                await asyncio.sleep(0.5)
            assert job["phase"] == "cancelled", job
            status = (await call(c, "studio_status", {"project_id": pid}, "guard-final"))["observations"][
                "project"
            ]
            assert status["revision"] == 0 and status["sha256"] == sample_hash
            return {
                "foreground_rejected": r["reason"],
                "existing_export_preserved": True,
                "native_cancel": job["phase"],
                "revision": 0,
            }

    async def fresh_exports():
        sample = ROOT / "示例交付/雾铃_后台眼角精修"
        delivery = json.loads((sample / "后台验收记录.json").read_text("utf8"))
        result = {}
        async with client(output / "state", output / "fresh-server.log") as c:
            opened = await call(
                c,
                "project_open",
                {
                    "path": str(sample / "雾铃_后台眼角精修.vroid"),
                    "background_only": True,
                    "request_id": "fresh-open",
                },
                "fresh-open",
            )
            pid = opened["project_id"]
            for version in ("1.0", "0.0"):
                args = {
                    "project_id": pid,
                    "expected_revision": 0,
                    "version": version,
                    "backend": "bridge",
                    "background_only": True,
                    "request_id": "fresh-" + version,
                }
                q = await call(c, "vrm_export", args, "new-export-" + version)
                exp = q["observations"]
                assert (
                    exp["source"] == "fresh native export" and exp["backend"] == "private Studio export form"
                )
                poses = {"background_only": True, "poses": [{}, {"weights": {"blinkLeft": 1}}, {"gaze_yaw": 20}],
                         "camera": {"width": 360, "height": 360}}
                check = await call(c, "vrm_verify", {**poses, "path": exp["path"], "expected_sha256": exp["sha256"]},
                                   "load-" + version)
                assert (
                    check["observations"]["loaded_sha256"] == exp["sha256"]
                    and check["verification"]["actions"] == "pass"
                )
                reference = delivery["exports"][version]
                reference_path = sample / reference["file"]
                assert file_sha(exp["path"]) == exp["sha256"] and file_sha(reference_path) == reference["sha256"]
                identical = exp["sha256"] == reference["sha256"]
                frame_deltas = []
                if not identical:
                    # Unity can re-bake different low float bits in a warm editor. Verify the
                    # pinned reference and the new file separately, then compare their actual outputs.
                    baseline = await call(c, "vrm_verify", {**poses, "path": str(reference_path),
                                          "expected_sha256": reference["sha256"]}, "reference-" + version)
                    actual, original = check["observations"], baseline["observations"]
                    assert baseline["verification"]["actions"] == "pass"
                    assert {k: v for k, v in actual["structure"].items() if k != "sha256"} == {
                        k: v for k, v in original["structure"].items() if k != "sha256"}
                    for a, b in zip(actual["frames"], original["frames"], strict=True):
                        with Image.open(a["frame"]["path"]) as left, Image.open(b["frame"]["path"]) as right:
                            extrema = ImageChops.difference(left.convert("RGB"), right.convert("RGB")).getextrema()
                            frame_deltas.append(max(high for low, high in extrema))
                    assert max(frame_deltas) <= 2, frame_deltas
                result[version] = {
                    "new_file": exp["path"],
                    "verified_sha256": exp["sha256"],
                    "matched_delivered_file": identical,
                    "reference_sha256": reference["sha256"],
                    "max_channel_deltas": frame_deltas,
                }
        return result

    report = {"tested_at": now(), "receipts": str(output), "cases": {}}
    for name in cases:
        try:
            result = await {
                "cache": cache,
                "direct": direct,
                "geometry": geometry,
                "native_catalog": native_catalog,
                "preset": preset,
                "new": new,
                "guard": guard,
                "fresh_exports": fresh_exports,
            }[name]()
            report["cases"][name] = {"passed": True, "details": result}
        except Exception as exc:
            import traceback

            report["cases"][name] = {"passed": False, "error": str(exc), "trace": traceback.format_exc()}
        print(name, report["cases"][name], flush=True)
        assert file_sha(SAMPLE) == sample_hash
        write_json(output / "report.json", report)
    return all(v["passed"] for v in report["cases"].values())


async def release():
    import base64
    import hashlib
    import tomllib
    from storage import ADAPTER_VERSION
    import studio_bridge, private_export

    vdir = ROOT / "verification/bridge-upgrade"
    records = {}
    for p in sorted(
        vdir.glob("stdio-*/report.json"), key=lambda f: json.loads(f.read_text("utf8"))["tested_at"]
    ):
        data = json.loads(p.read_text("utf8"))
        for key, record in data["cases"].items():
            records[key] = {**record, "report": str(p)}
    required = ("cache", "direct", "geometry", "native_catalog", "preset", "new", "guard", "fresh_exports")
    assert all(records[k]["passed"] for k in required), records
    legacy = json.loads((vdir / "original-suite/acceptance.json").read_text("utf8"))
    assert all(
        legacy["summary"].get(k) == "pass"
        for k in ("core", "render", "merge", "guards", "edit", "screen", "stroke", "limits")
    ), legacy["summary"]
    source_report = json.loads((ROOT / "verification/acceptance.json").read_text("utf8"))
    assert all(file_sha(p) == h for p, h in source_report["sources"].items())
    sample = ROOT / "示例交付/雾铃_后台眼角精修"
    delivery = json.loads((sample / "后台验收记录.json").read_text("utf8"))
    assert (
        delivery["recent_list_identical"]
        and file_sha(sample / "雾铃_后台眼角精修.vroid") == delivery["project_sha256"]
    )
    cfg = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf8"))["mcp_servers"]["vroid-studio"]
    assert cfg.get("enabled", True)
    params = StdioServerParameters(
        command=cfg["command"],
        args=cfg["args"],
        cwd=tempfile.gettempdir(),
        env={**cfg.get("env", {}), "PYTHONUTF8": "1"},
    )
    with (vdir / "registered-release.log").open("w", encoding="utf8") as log:
        async with (
            stdio_client(params, errlog=log) as (r, w),
            ClientSession(r, w, read_timeout_seconds=timedelta(minutes=3)) as c,
        ):
            h = await c.initialize()
            assert h.serverInfo.version == ADAPTER_VERSION
            tools = await c.list_tools()
            from schema import definitions
            assert {t.name for t in tools.tools} == set(definitions)
            caps = (await c.call_tool("studio_status", {})).structuredContent["observations"]["capabilities"]
            assert (
                caps["background_editor"]["available"]
                and caps["background_native_export"]
                and caps["background_only_guard"]
            )
            for v, rec in delivery["exports"].items():
                assert file_sha(sample / rec["file"]) == rec["loaded_sha256"] == rec["sha256"]
                reply = await c.call_tool(
                    "vrm_verify",
                    {
                        "path": str(sample / rec["file"]),
                        "expected_sha256": rec["sha256"],
                        "structure_only": True,
                        "background_only": True,
                    },
                )
                assert (
                    reply.structuredContent["status"] == "ok"
                    and reply.structuredContent["observations"]["structure"]["version"] == v
                )
            reply = await c.call_tool(
                "view_capture",
                {
                    "project_id": delivery["project_id"],
                    "source": "project",
                    "export_policy": "verified_only",
                    "background_only": True,
                    "camera": {"width": 640, "height": 640},
                    "include_image": True,
                },
            )
            assert reply.structuredContent["status"] == "ok" and any(i.type == "image" for i in reply.content)
            frame = reply.structuredContent["observations"]["frame"]
            assert (
                frame["model_sha256"] == delivery["exports"]["1.0"]["sha256"]
                and frame["preview_export"] == "reused_verified"
            )
            with Image.open(frame["path"]) as a, Image.open(sample / "证据/动作_open.png") as b:
                assert ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox() is None
            resource = await c.read_resource(frame["uri"])
            assert hashlib.sha256(base64.b64decode(resource.contents[0].blob)).hexdigest() == frame["sha256"]
    out = {
        "passed": True,
        "tested_at": now(),
        "adapter": ADAPTER_VERSION,
        "protocol": h.protocolVersion,
        "registration": "vroid-studio",
        "tool_count": len(tools.tools),
        "cases": records,
        "existing_suite_rerun": legacy["summary"],
        "source_hashes_after": source_report["sources"],
        "native_commissioning": json.loads(studio_bridge.PROOF.read_text("utf8"))["folder"],
        "export_commissioning": json.loads(private_export.PROOF.read_text("utf8"))["folder"],
        "example": str(sample / "精修报告.md"),
        "artifact_hashes": {k: v["sha256"] for k, v in delivery["exports"].items()},
        "cached_public_frame": "pixel-identical to delivered VRM open frame",
        "recent_list_identical_during_delivery": True,
    }
    recovery_path = vdir / "recent-recovery/evidence.json"
    if recovery_path.is_file():
        recovered = json.loads(recovery_path.read_text("utf8"))
        out["initial_recent_history_recovery"] = {
            k: recovered[k]
            for k in (
                "status",
                "count",
                "original_byte_order_prior_to_first_test",
                "full_20_record_live_worker_byte_exact",
            )
        }
    installed = json.loads((studio_bridge.RUNTIME / "installation.json").read_text("utf8"))
    original = Path(installed["source"])
    assert (
        file_sha(original / "VRoidStudio.exe")
        == file_sha(studio_bridge.EXE)
        == installed["source_exe_sha256"]
    )
    assert (
        file_sha(original / "GameAssembly.dll") == file_sha(studio_bridge.ENGINE) == studio_bridge.ENGINE_216
    )
    assert not (original / "BepInEx/plugins/VroidStudioMcp.dll").exists()
    out["original_installation"] = {
        "path": str(original),
        "exe_and_engine_hashes_match": True,
        "plugin_in_original": False,
    }
    out["private_runtime_gib"] = round(
        sum(p.stat().st_size for p in studio_bridge.RUNTIME.rglob("*") if p.is_file()) / 2**30, 2
    )
    write_json(vdir / "release.json", out)
    print("RELEASE", out["adapter"], out["tool_count"], ",".join(records), legacy["summary"], flush=True)
    return True


if __name__ == "__main__" and sys.argv[1:] == ["release"]:
    asyncio.run(release())
elif __name__ == "__main__":
    sys.exit(
        0
        if asyncio.run(
            main(sys.argv[1:] or ["cache", "direct", "geometry", "native_catalog", "preset", "new", "guard"])
        )
        else 1
    )
