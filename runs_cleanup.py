"""Prune disposable editor copies or retire old projects from the authoritative runs store."""

import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import time

from native_file import Fault, require
from storage import Store

PROJECT = re.compile(r"project-[0-9a-f]{16}")
SCRATCH = re.compile(
    r"(?:(?:document|native-save|saved|edit)-[0-9a-f]{12,32}|trial|probe|candidate)\.vroid|export-[0-9a-f]{12,32}\.vrm"
)


@contextlib.contextmanager
def activity_lock(root, *, exclusive=False):
    # Shared by every tool call, including async jobs and other stdio hosts.
    import pywintypes, win32con, win32file

    handle = win32file.CreateFile(
        str(root / ".activity.lock"),
        win32con.GENERIC_READ | win32con.GENERIC_WRITE,
        win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
        None,
        win32con.OPEN_ALWAYS,
        win32con.FILE_ATTRIBUTE_NORMAL,
        None,
    )
    try:
        flags = win32con.LOCKFILE_FAIL_IMMEDIATELY | (win32con.LOCKFILE_EXCLUSIVE_LOCK if exclusive else 0)
        try:
            win32file.LockFileEx(handle, flags, 0, 1, pywintypes.OVERLAPPED())
        except pywintypes.error as error:
            if error.winerror != 33:
                raise
            raise Fault("RUNS_BUSY", "An active operation is using this runs store", "conflict") from error
        yield
    finally:
        handle.Close()


def inside(root, path):
    require(
        path.is_absolute() and path.resolve() == path and path != root and path.is_relative_to(root),
        "UNEXPECTED_RUN_PATH",
        str(path),
        "conflict",
    )
    return path


def files(folder):
    if folder.is_dir() and not folder.is_junction() and not folder.is_symlink():
        for base, dirs, names in os.walk(folder):
            base = Path(base)
            dirs[:] = [d for d in dirs if not (base / d).is_junction() and not (base / d).is_symlink()]
            for name in names:
                path = base / name
                if not path.is_symlink():
                    yield path


def checked_folder(store, state):
    pid = state["project_id"]
    folder = Path(state["folder"])
    require(PROJECT.fullmatch(pid) and folder == store.root / pid, "UNEXPECTED_PROJECT_PATH", str(folder))
    return inside(store.root, folder)


def read_records(folder, pattern):
    for p in folder.glob(pattern):
        yield p, json.loads(p.read_text("utf8"))


def cleanup(store, args):
    scope = args.get("scope", "scratch")
    dry = args.get("dry_run", True)
    subset = set(args.get("project_ids", ()))
    require("project_ids" not in args or subset, "EMPTY_PROJECT_SELECTION", "Supply at least one project ID")
    days = args.get("min_age_days", 0 if subset or scope == "scratch" else 30)
    cutoff = time.time() - days * 86400
    keep = args.get("keep_latest", 0 if subset else 5)
    require(scope in ("scratch", "projects") and days >= 0 and keep >= 0, "BAD_CLEANUP_OPTIONS", scope)
    with store.connect() as db:
        states = {pid: json.loads(payload) for pid, payload in db.execute("SELECT id,state FROM projects")}
        require(not subset.difference(states), "PROJECT_NOT_FOUND", str(subset.difference(states)))
        root = store.root
        if not dry:
            # A host may have exited between the filesystem rename and SQLite commit.
            for stage in root.glob(".cleanup-project-*"):
                pid = stage.name.removeprefix(".cleanup-")
                require(PROJECT.fullmatch(pid), "UNEXPECTED_RUN_PATH", str(stage))
                inside(root, stage)
                if pid in states:
                    dest = checked_folder(store, states[pid])
                    require(not dest.exists(), "CLEANUP_RECOVERY_CONFLICT", str(dest))
                    stage.rename(dest)
                else:
                    shutil.rmtree(stage)
        folders = {pid: checked_folder(store, s) for pid, s in states.items()}
        chosen = sorted(subset or states)
        evidence = root / "evidence"
        records = list(read_records(evidence, "frame-*.json"))
        result = {
            "scope": scope,
            "dry_run": dry,
            "min_age_days": days,
            "bytes": 0,
            "files": 0,
            "projects": [],
            "bytes_reclaimed": 0,
        }
        if scope == "scratch":
            import psutil

            protected = {
                Path(r["path"])
                for s in states.values()
                for r in [s["source"], *s["versions"].values(), *s["candidates"].values()]
            }
            for _, marker in read_records(root / "bridge-sessions", "session-*/active.json"):
                try:
                    if (
                        marker.get("document")
                        and psutil.Process(marker["pid"]).create_time() == marker["start_time"]
                    ):
                        protected.add(Path(marker["document"]))
                except psutil.NoSuchProcess:
                    pass
            protected.update(Path(s["bound_path"]) for s in states.values() if s.get("bound_path"))
            protected.update(Path(f["model_path"]) for _, f in records if f.get("model_path"))
            for f in folders.values():
                protected.update(
                    Path(r["path"])
                    for _, r in read_records(f / "evidence", "preview-*.json")
                    if r.get("path")
                )
            for (raw,) in db.execute(
                "SELECT result FROM requests WHERE tool IN ('vrm_export','project_save')"
            ):
                result_path = json.loads(raw).get("observations", {}).get("path")
                if result_path:
                    protected.add(Path(result_path))
            areas = [folders[pid] / "evidence" for pid in chosen]
            if not subset:
                areas += [root / name for name in ("bindings", "new", "bridge-sessions")]
            for area in areas:
                if not area.exists():
                    continue
                inside(root, area)
                for path in files(area):
                    if (
                        SCRATCH.fullmatch(path.name)
                        and path not in protected
                        and path.stat().st_mtime <= cutoff
                    ):
                        size = path.stat().st_size
                        if not dry:
                            inside(root, path).unlink()
                            result["bytes_reclaimed"] += size
                        result["files"] += 1
                        result["bytes"] += size
            return result

        def updated(pid):
            folder = folders[pid]
            return max(
                (
                    p.stat().st_mtime
                    for p in (folder, folder / "manifest.json", folder / "evidence")
                    if p.exists()
                ),
                default=0,
            )

        ordered = sorted(chosen, key=lambda pid: (updated(pid), pid), reverse=True)
        retired = {pid for pid in ordered[keep:] if updated(pid) <= cutoff}

        # Retained branches and projects opened from another project's files must keep their sources.
        def dependency(path):
            try:
                return Path(path).relative_to(root).parts[0]
            except (ValueError, IndexError):
                return None

        while True:
            needed = set()
            for pid in states.keys() - retired:
                s = states[pid]
                needed.add((s.get("parent") or {}).get("project_id"))
                needed.add(dependency(s["source"]["path"]))
            for _, frame in records:
                if frame.get("project_id") not in retired and frame.get("model_path"):
                    needed.add(dependency(frame["model_path"]))
            if not retired.intersection(needed):
                break
            retired.difference_update(needed)
        for pid in sorted(retired):
            group = list(files(folders[pid]))
            size = sum(p.stat().st_size for p in group)
            result["projects"].append({"project_id": pid, "bytes": size})
            result["bytes"] += size
            result["files"] += len(group)
        if not dry:
            db.execute("BEGIN IMMEDIATE")
            moved = []
            try:
                for pid in sorted(retired):
                    folder = folders[pid]
                    stage = inside(root, root / (".cleanup-" + pid))
                    folder.rename(stage)
                    moved.append((folder, stage))
                    db.execute("DELETE FROM requests WHERE project=?", (pid,))
                    db.execute("DELETE FROM projects WHERE id=?", (pid,))
                db.commit()
            except BaseException:
                db.rollback()
                for folder, stage in reversed(moved):
                    stage.rename(folder)
                raise
            for _, stage in moved:
                shutil.rmtree(inside(root, stage))
            # View/frame/measurement indices can point into a retired project.
            retained = states.keys() - retired
            stale_frames = {
                r["frame_id"] for _, r in records if r.get("project_id") and r["project_id"] not in retained
            }
            for p, record in list(read_records(evidence, "*.json")):
                owner = record.get("project_id")
                linked = any(
                    record.get(field) in stale_frames
                    for field in ("frame_id", "reference_frame_id", "baseline_frame_id")
                )
                lost_view = (
                    p.name.startswith("view-")
                    and record.get("path")
                    and dependency(record["path"]) in retired
                )
                if (owner and owner not in retained) or linked or lost_view:
                    inside(root, p).unlink()
                    if record.get("frame_id") and p.stem == record["frame_id"]:
                        p.with_suffix(".latest-measure.json").unlink(missing_ok=True)
            result["bytes_reclaimed"] = result["bytes"]
        return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--scope", choices=("scratch", "projects"), default="scratch")
    cli.add_argument("--apply", action="store_true", help="Perform the cleanup (default is a preview)")
    cli.add_argument("--min-age-days", type=float)
    cli.add_argument("--keep-latest", type=int)
    cli.add_argument("--project-id", dest="project_ids", action="append")
    cli.add_argument("--root", help="Defaults to VROID_MCP_HOME or runs")
    options = vars(cli.parse_args())
    store = Store(options.pop("root"))
    options["dry_run"] = not options.pop("apply")
    try:
        with activity_lock(store.root, exclusive=True):
            result = cleanup(store, {k: v for k, v in options.items() if v is not None})
    except Fault as error:
        print(
            json.dumps(
                {"status": error.status, "reason": error.reason, "message": str(error)}, ensure_ascii=False
            )
        )
        raise SystemExit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
