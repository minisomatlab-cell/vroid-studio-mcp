"""Bounded local fit using actual Studio exports and the baseline's original pixel grid."""

import json

import numpy as np

import native_file as nf
import render_vrm
import private_export
import studio_bridge
from bridge_session import session
from app import semantic, subfolder
from media import measure
from native_file import require, number
from storage import check_entry, current, receipt


def solve(app, a, s, stop):
    if a.get("side", "both") != "both":
        return receipt("unsupported", reason="SIDE_UNSUPPORTED")
    base_frame, unused = app.ev.read(a["baseline_frame_id"])
    if base_frame.get("source") == "studio_bridge":
        require(
            a.get("backend", "auto") in ("auto", "bridge"),
            "VIEW_SOURCE_CHANGED",
            "A bridge baseline requires the bridge backend",
            "conflict",
        )
        with session(subfolder(s, "bridge-fit"), quality=base_frame.get("quality", {"render_scale": 1, "msaa_samples": 2})) as worker:
            return _solve(app, a, s, stop, base_frame, worker)
    require(
        a.get("backend") != "bridge",
        "BRIDGE_BASELINE_REQUIRED",
        "Establish and mark a view_capture(source=bridge) baseline",
        "conflict",
    )
    return _solve(app, a, s, stop, base_frame, None)


def _solve(app, a, s, stop, base_frame, worker):
    require(
        base_frame.get("project_native_sha256") == current(s)["sha256"]
        and base_frame["project_id"] == s["project_id"]
        and base_frame["revision"] == s["revision"]
        and base_frame.get("view_id") == a["view_id"],
        "INVALID_CONSTRAINT_BASELINE",
        "Establish a source=project view on this revision",
        "conflict",
    )
    vid = a["view_id"]
    view = app.ev.get(vid, "view")
    require(not view.get("released"), "VIEW_RELEASED", vid, "conflict")
    mid = a.get("baseline_measurement_id")
    if not mid:
        loc = app.ev.index / (base_frame["frame_id"] + ".latest-measure.json")
        require(loc.exists(), "BASELINE_MARKS_REQUIRED", "Run landmarks_measure on the original frame")
        mid = json.loads(loc.read_text("utf8"))["id"]
    marks = app.ev.get(mid, "measure")
    D = marks["baseline_pupil_distance_px"]
    require(
        marks["frame_id"] == base_frame["frame_id"] and D and D > 0,
        "BASELINE_MARKS_CHANGED",
        str(mid),
        "conflict",
    )
    unit = a.get("target_unit", "baseline_pupil_distance")
    require(unit in ("px", "baseline_pupil_distance"), "INVALID_UNIT", unit)
    scale = D if unit == "baseline_pupil_distance" else 1.0
    goals = a["targets"]
    protected = a.get("protected", [])
    required = {k["landmark"] for k in goals} | (set(protected) - {"pupil_distance"})
    require(
        all(marks["points"].get(k, {}).get("visible") for k in required),
        "OCCLUDED_BASELINE",
        "Required point missing",
    )
    tol = number(a.get("tolerance_px", max(2.0, 0.01 * D)), 0.01)
    for target in goals:
        point = marks["points"][target["landmark"]]["xy"]
        delta = [number(target.get(k, 0)) * scale for k in ("delta_x", "delta_y")]
        end = np.add(point, delta)
        outside = float(np.linalg.norm(end - np.clip(end, [0, 0], np.array(base_frame["size"]) - 1)))
        contradicts = target["landmark"] in protected and np.linalg.norm(delta) > 2 * tol
        if outside > tol or contradicts:
            return receipt(
                "failed",
                "unchanged",
                reason="CONSTRAINT_UNMET",
                evidence=[base_frame],
                observations={
                    "landmark": target["landmark"],
                    "observed_baseline_px": point,
                    "requested_px": end.tolist(),
                    "outside_frame_px": outside,
                    "also_protected": bool(contradicts),
                    "tolerance_px": tol,
                },
                verification={"feasibility": "fail", "reopen": "not_run", "visual_quality": "not_run"},
            )

    def residual(m):
        vector = []
        errors = {}
        for g in goals:
            name = g["landmark"]
            require(name in m["drift"], "LOST_LANDMARK", name)
            r = m["drift"][name]
            dx = r["dx"] - number(g.get("delta_x", 0)) * scale
            dy = r["dy"] - number(g.get("delta_y", 0)) * scale
            vector.extend([dx, dy])
            errors["target." + name] = float(np.hypot(dx, dy))
        for k in protected:
            if k == "pupil_distance":
                require(k in m.get("delta_px", {}), "LOST_LANDMARK", k)
                d = m["delta_px"][k]
                vector.append(d)
                errors[k] = abs(d)
            else:
                require(k in m["drift"], "LOST_LANDMARK", k)
                r = m["drift"][k]
                vector.extend([r["dx"], r["dy"]])
                errors[k] = r["px"]
        return np.array(vector), errors

    def tracked(frame):
        result = measure(app.ev, {"frame_id": frame["frame_id"], "baseline_measurement_id": mid}, s)
        app.index_measure(result)
        return result

    source = check_entry(current(s))

    def live_frame(stage):
        stop()
        cam, image = worker.frame(view["framing"])
        studio_bridge.check_camera(view, cam, image)
        return app.ev.frame(
            image,
            "studio_bridge",
            s,
            camera=cam,
            framing=view["framing"],
            view_id=vid,
            worker_pid=worker.pid,
            stage=stage,
            baseline_sha256=current(s)["sha256"],
        )

    if worker:
        worker.open(source)
        worker.eyes()
        repeats_frames = [live_frame("baseline repeat") for _ in range(3)]
    else:
        check = render_vrm.run(
            app.ev,
            base_frame["model_path"],
            {
                "poses": [{}, {}, {}],
                "camera": view["camera"],
                "view_id": vid,
                "expected_sha256": base_frame["model_sha256"],
            },
            s,
            stop,
        )
        repeats_frames = [item["frame"] for item in check["frames"]]
    baseline = None
    repeat_error = 0.0
    repeats = []
    for frame in repeats_frames:
        m = tracked(frame)
        baseline = m
        residual(m)
        repeats.append(m["measurement_id"])
        repeat_error = max(repeat_error, max((p["px"] for p in m["drift"].values()), default=0.0))
    require(
        repeat_error <= tol / 2,
        "PRECISION_INSUFFICIENT",
        "Repeat localization exceeds half tolerance",
        repeat_error_px=repeat_error,
        tolerance_px=tol,
        measurements=repeats,
    )
    data = nf.read_data(source, True)
    original = semantic(nf.catalog(data))
    keys = a.get("candidate_parameters", ["outer_eye_height", "eye_spacing"])
    require(
        0 < len(keys) <= 3 and len(set(keys)) == len(keys) and all(k in original for k in keys),
        "INVALID_TRIAL_SLIDERS",
        str(keys),
    )
    start = np.array([original[k]["value"] for k in keys])
    before_vec, before_err = residual(baseline)
    trials = []
    best = {
        "values": start,
        "vec": before_vec,
        "errors": before_err,
        "frame": base_frame,
        "measure": baseline,
        "path": source,
    }

    def evaluate(values, label, reopen_path=None):
        nonlocal best
        stop()
        check_entry(current(s))
        requested = dict(zip(keys, values.tolist()))
        path = reopen_path
        if worker:
            if reopen_path:
                worker.open(reopen_path, force=True)
                panel = worker.eyes()
                for k, value in requested.items():
                    require(abs(panel[k]["value"] - value) <= 0.00051, "SLIDER_REOPEN_FAILED", k)
            else:
                panel = worker.set_eyes(requested, stop)
            f = live_frame(label)
            trace = {"worker_pid": worker.pid, "native_values": {k: panel[k]["value"] for k in keys}}
        else:
            folder = subfolder(s, "fit")
            if path is None:
                path = folder / "trial.vroid"
                edited, _ = nf.changes(data, [{"key": k, "value": v} for k, v in requested.items()])
                nf.write_archive(source, path, edited)
            vrm, _, _ = private_export.run(path, folder, "1.0", stop=stop)
            report = render_vrm.run(
                app.ev, vrm, {"poses": [{}], "camera": view["camera"], "view_id": vid}, s, stop
            )
            f = report["frames"][0]["frame"]
            trace = {"export_sha256": report["loaded_sha256"]}
        measured = tracked(f)
        vec, err = residual(measured)
        got = {"values": values, "vec": vec, "errors": err, "frame": f, "measure": measured, "path": path}
        trials.append(
            {
                "step": label,
                "parameters": dict(zip(keys, values.tolist())),
                "errors_px": err,
                "frame": f,
                "measurement_id": measured["measurement_id"],
                **trace,
            }
        )
        if reopen_path is None and max(err.values()) < max(best["errors"].values()):
            best = got
        return got

    if max(before_err.values()) > tol:
        slopes = []
        for i in range(len(keys)):
            p = start.copy()
            step = 0.15 if p[i] < 0.8 else -0.15
            p[i] += step
            trial = evaluate(p, "probe " + keys[i])
            slopes.append((trial["vec"] - before_vec) / step)
            if max(best["errors"].values()) <= tol:
                break
        if max(best["errors"].values()) > tol:
            J = np.array(slopes).T
            for _ in range(int(number(a.get("max_iterations", 3), 1, 6))):
                prev = best
                update = np.linalg.lstsq(J, -prev["vec"], rcond=1e-3)[0]
                p = np.clip(prev["values"] + np.clip(update, -0.45, 0.45), -1, 1)
                if np.linalg.norm(p - prev["values"]) < 0.002:
                    break
                got = evaluate(p, "bounded fit")
                if max(best["errors"].values()) <= tol:
                    break
                u = p - prev["values"]
                J += np.outer((got["vec"] - prev["vec"]) - J @ u, u) / (u @ u)
                if best is prev:
                    evaluate((p + prev["values"]) / 2, "half step")
                    if best is prev or max(best["errors"].values()) <= tol:
                        break
    details = {
        "baseline_frame": base_frame,
        "baseline_measurement_id": mid,
        "D0": D,
        "tolerance_px": tol,
        "repeat_error_px": repeat_error,
        "repeat_measurements": repeats,
        "trials": trials,
        "best_errors_px": best["errors"],
        "best_values": dict(zip(keys, best["values"].tolist())),
        "protected": protected,
        "best_measurement": best["measure"]["measurement_id"],
        "backend": "private native editor bridge" if worker else "independent VRM trial exports",
    }
    passed = max(best["errors"].values()) <= tol
    if not passed or a.get("commit_policy") == "trial_only" or best["path"] == source:
        return receipt(
            "ok" if passed else "failed",
            "unchanged" if best["path"] == source else "rolled_back",
            reason=(
                "TARGET_ALREADY_SATISFIED"
                if best["path"] == source and passed
                else "TRIAL_ONLY" if passed else "CONSTRAINT_UNMET"
            ),
            observations=details,
            evidence=[base_frame, best["measure"]["annotated"]],
            checkpoint_id=next((k for k, v in s["checkpoints"].items() if v == current(s)["id"]), None),
            verification={
                "geometry": "pass" if passed else "fail",
                "published": "not_run",
                "reopen": "not_run",
            },
        )
    winning_path = best["path"]
    if worker:
        desired = dict(zip(keys, best["values"].tolist()))
        worker.set_eyes(desired, stop)
        winning_path = worker.save_as()
        actual = semantic(nf.catalog(nf.read_data(winning_path)))
        for key, value in desired.items():
            require(abs(actual[key]["value"] - value) <= 0.00051, "SLIDER_READBACK_FAILED", key)
    # Re-open the exact winning bytes before publishing them.
    verification = evaluate(best["values"], "reopen and remeasure", winning_path)
    details["reopened_errors_px"] = verification["errors"]
    if max(verification["errors"].values()) > tol:
        return receipt(
            "failed",
            "rolled_back",
            reason="REOPEN_GEOMETRY_CHANGED",
            observations=details,
            evidence=[verification["measure"]["annotated"]],
        )
    details["frames"] = [base_frame, verification["measure"]["annotated"]]
    return app.finish(a, s, winning_path, details, stop, worker=worker)
