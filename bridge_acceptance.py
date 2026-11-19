"""Commission the private background adapter against a disposable copy, then enable it."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import threading
import time

import numpy as np
import win32gui
import win32process

import studio_bridge as bridge
from app import inventory, semantic
from storage import file_sha, now, uid, write_json


def commission(source):
    root = Path(__file__).resolve().parent
    folder = root / "verification/bridge-upgrade" / uid("commission")
    before = file_sha(source)
    with bridge.Bridge(folder, commissioning=True) as worker:
        seen = []
        done = threading.Event()

        def observe():
            while not done.is_set():
                hwnd = win32gui.GetForegroundWindow()
                if hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == worker.pid:
                    seen.append(True)
                done.wait(0.08)

        monitor = threading.Thread(target=observe, daemon=True)
        monitor.start()
        try:
            worker.open(source)
            initial = worker.eyes()
            camera, image = worker.frame()
            image.save(folder / "before.png")
            native_title = win32gui.GetWindowText(worker.hwnd)
            assert file_sha(bridge.ENGINE) == bridge.ENGINE_216, "Unprofiled VRoid Studio engine build"
            requested = {
                "outer_eye_height": (
                    0.265 if abs(initial["outer_eye_height"]["value"] - 0.265) > 0.025 else 0.325
                ),
                "eye_spacing": -0.101 if initial["eye_spacing"]["value"] != -0.101 else -0.091,
            }
            applied = worker.set_eyes(requested, lambda: None)
            cam2, after = worker.frame()
            after.save(folder / "after.png")
            saved = worker.save_as()
            worker.open(saved)
            reloaded = worker.eyes()
            cam3, reopen = worker.frame()
            reopen.save(folder / "reopen.png")
            confirmed = worker.save_as()
            truth = semantic(inventory(confirmed))
            for key, value in requested.items():
                assert (
                    abs(truth[key]["value"] - value) < 0.00001
                    and abs(reloaded[key]["value"] - value) <= 0.00051
                )
            for cam, img in ((cam2, after), (cam3, reopen)):
                bridge.check_camera({"camera": camera, "size": list(image.size)}, cam, img)
            pixels0, pixels1, pixels2 = [np.asarray(im, dtype=np.int16) for im in (image, after, reopen)]
            changed = int((abs(pixels1 - pixels0).max(axis=2) > 3).sum())
            reopen_delta = int((abs(pixels2 - pixels1).max(axis=2) > 3).sum())
            assert (
                changed > 0
                and bool(win32gui.IsIconic(worker.hwnd))
                and not seen
                and file_sha(source) == before
            )
            report = {
                "passed": True,
                "tested_at": now(),
                "studio_version": "2.16.0",
                "release": "v1.1.0",
                "studio_sha256": file_sha(bridge.EXE),
                "plugin_sha256": file_sha(bridge.PLUGIN),
                "engine_sha256": file_sha(bridge.ENGINE),
                "metadata_sha256": file_sha(bridge.METADATA),
                "window_title": native_title,
                "source": str(source),
                "source_sha256": before,
                "source_unchanged": True,
                "worker_pid": worker.pid,
                "private_desktop": worker.desktop_name,
                "minimized": True,
                "worker_observed_in_foreground": bool(seen),
                "requested": requested,
                "initial": initial,
                "applied": applied,
                "reopened": reloaded,
                "disk": truth,
                "size": list(image.size),
                "camera": camera,
                "changed_pixels_gt3": changed,
                "reopen_delta_pixels_gt3": reopen_delta,
                "saved": str(saved),
                "confirmed": str(confirmed),
                "folder": str(folder),
            }
        finally:
            done.set()
            monitor.join()
    write_json(folder / "result.json", report)
    write_json(bridge.PROOF, report)
    return report


def commission_export(source):
    from private_export import CONTROLS, PROOF, run
    import render_vrm
    from media import Evidence

    root = Path(__file__).resolve().parent
    folder = root / "verification/bridge-upgrade" / uid("export-check")
    folder.mkdir()
    print("EXPORT CHECK", folder, flush=True)
    ev = Evidence(folder)
    digest = file_sha(source)
    results = {}
    for version, metadata in (("1.0", {"name": "雾铃_后台验收", "author": "Codex"}), ("0.0", {})):
        sub = folder / ("vrm-" + version)
        path, info, origin = run(source, sub, version, metadata, backend="bridge", commissioning=True)
        assert file_sha(source) == digest and origin["backend"] == "private Studio export form"
        verification = render_vrm.run(
            ev, path, {"expected_sha256": info["sha256"], "camera": {"width": 480, "height": 480}}
        )
        assert info["checks"]["status"] == "pass" and verification["loaded_sha256"] == info["sha256"]
        assert len(verification["frames"]) == 14
        for f in verification["frames"][1:]:
            assert not f["missing"] and (f["changed_eye_bones"] or f["changed_morph_influences"])
        results[version] = {
            "path": str(path),
            "sha256": info["sha256"],
            "metadata": info["metadata"],
            "frames": len(verification["frames"]),
            "storyboard": verification["storyboard"]["path"],
            "restoration": verification["restoration"],
            "origin": origin,
        }
        write_json(sub / "verified.json", results[version])
        print("PASS", version, info["sha256"], flush=True)
    report = {
        "passed": True,
        "tested_at": now(),
        "versions": results,
        "source_sha256": digest,
        "controls_sha256": file_sha(CONTROLS),
        "plugin_sha256": file_sha(bridge.PLUGIN),
        "folder": str(folder),
    }
    write_json(folder / "result.json", report)
    write_json(PROOF, report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sample", type=Path, default=Path(__file__).resolve().parent.parent / "雾铃/雾铃.vroid"
    )
    parser.add_argument(
        "--export", action="store_true", help="Verify both private export formats and independent replay"
    )
    args = parser.parse_args()
    result = (commission_export if args.export else commission)(args.sample.resolve(strict=True))
    print(
        json.dumps(
            {
                k: result[k]
                for k in ("passed", "folder", "changed_pixels_gt3", "reopen_delta_pixels_gt3")
                if k in result
            },
            ensure_ascii=False,
        )
    )
