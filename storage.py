"""Immutable project revisions and a cross-process SQLite transaction for write ownership and receipts."""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import uuid
import zipfile

from native_file import Fault, file_sha, metadata, require, sha

ADAPTER_VERSION = "1.2.0"


def now():
    return datetime.now(timezone.utc).isoformat()


def uid(prefix):
    return prefix + "-" + uuid.uuid4().hex[:16]


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def write_json(path, obj):
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            json.dump(obj, f, ensure_ascii=False, allow_nan=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def as_file(s, suffix=None):
    path = Path(s).expanduser().resolve(strict=True)
    require(
        path.is_file() and (suffix is None or path.suffix.lower() == suffix), "WRONG_FILE_TYPE", str(path)
    )
    return path


def verified_copy(src, dst, digest):
    require(not dst.exists(), "TARGET_EXISTS", str(dst), "conflict")
    require(dst.parent.is_dir(), "DESTINATION_DIRECTORY_MISSING", str(dst.parent))
    fd, name = tempfile.mkstemp(suffix=".partial", dir=dst.parent)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
        require(file_sha(name) == digest, "SOURCE_CHANGED", str(src), "conflict")
        try:
            if os.name == "nt":
                os.rename(name, dst)  # Windows rename fails if the destination exists.
            else:
                os.link(name, dst)
        except FileExistsError:
            raise Fault("TARGET_EXISTS", str(dst), "conflict") from None
    finally:
        Path(name).unlink(missing_ok=True)


def receipt(status="ok", commit_state="unchanged", **items):
    return {
        "status": status,
        "commit_state": commit_state,
        "revision_before": None,
        "revision_after": None,
        "observations": {},
        "verification": {"reopen": "not_run", "visual_quality": "not_run"},
        "evidence": [],
        "checkpoint_id": None,
        **items,
    }


def public_state(state):
    entry = current(state)
    return {
        "project_id": state["project_id"],
        "revision": state["revision"],
        "path": entry["path"],
        "sha256": entry["sha256"],
        "source": state["source"],
        "format": state["format"],
        "last_saved_utc": entry["time"],
        "starting_state": state["starting_state"],
        "dirty": "unknown",
        "dirty_source": "disk adapter cannot observe unsaved Studio changes",
    }


def current(s):
    return s["versions"][s["timeline"][s["cursor"]]]


def check_entry(entry):
    p = Path(entry["path"])
    actual = file_sha(p) if p.is_file() else None
    require(
        actual == entry["sha256"],
        "EXTERNAL_CHANGE",
        str(p),
        "conflict",
        expected_sha256=entry["sha256"],
        actual_sha256=actual,
    )
    return p


def advance(s, entry):
    s["versions"][entry["id"]] = entry
    s["timeline"] = s["timeline"][: s["cursor"] + 1] + [entry["id"]]
    s["cursor"] += 1
    s["revision"] += 1


class Store:
    def __init__(self, root=None):
        self.root = Path(
            root or os.environ.get("VROID_MCP_HOME") or Path(__file__).with_name("runs")
        ).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "state.sqlite3"
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, state TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, digest TEXT NOT NULL,
                    project TEXT, tool TEXT NOT NULL, time TEXT NOT NULL, args TEXT NOT NULL, result TEXT NOT NULL
                );
            """)

    @contextlib.contextmanager
    def connect(self):
        conn = sqlite3.connect(self.db, timeout=180, isolation_level=None)
        try:
            yield conn
        finally:
            conn.close()

    def state(self, project_id, conn=None):
        if conn is None:
            with self.connect() as db:
                return self.state(project_id, db)
        row = conn.execute("SELECT state FROM projects WHERE id=?", (project_id,)).fetchone()
        require(row is not None, "PROJECT_NOT_FOUND", str(project_id))
        return json.loads(row[0])

    def preview_exports(self, state):
        """Find recorded VRM 1.0 outputs for this exact native file, including pre-upgrade receipts."""
        native_hash = current(state)["sha256"]
        cache = Path(state["folder"]) / "evidence" / ("preview-" + native_hash + ".json")
        if cache.is_file():
            try:
                record = json.loads(cache.read_text("utf8"))
                if record.get("project_sha256") == native_hash and record.get("format") == "1.0":
                    yield record
            except (OSError, ValueError, AttributeError):
                pass
        with self.connect() as db:
            rows = db.execute(
                "SELECT result FROM requests WHERE project=? AND tool='vrm_export' ORDER BY seq DESC",
                (state["project_id"],),
            ).fetchall()
        for (payload,) in rows:
            result = json.loads(payload)
            record = result.get("observations", {})
            if (
                result["status"] == "ok"
                and record.get("format") == "1.0"
                and record.get("project_sha256") == native_hash
                and state.get("exports", {}).get(record.get("sha256")) == native_hash
            ):
                yield record

    def start_copy(self, source, label, parent=None):
        source = as_file(source, ".vroid")
        digest = file_sha(source)
        pid = uid("project")
        folder = self.root / pid
        for sub in ("work", "evidence", "exports"):
            (folder / sub).mkdir(parents=True, exist_ok=True)
        file = folder / "work" / ("initial-" + pid + ".vroid")
        verified_copy(source, file, digest)
        with zipfile.ZipFile(file) as z:
            require(z.testzip() is None, "DAMAGED_ZIP", str(file))
        entry = {"id": uid("version"), "path": str(file), "sha256": digest, "time": now(), "name": label}
        return {
            "project_id": pid,
            "folder": str(folder),
            "format": metadata(file),
            "revision": 0,
            "source": {"path": str(source), "sha256": digest},
            "starting_state": "last_saved_disk",
            "parent": parent,
            "versions": {entry["id"]: entry},
            "timeline": [entry["id"]],
            "cursor": 0,
            "checkpoints": {"initial": entry["id"]},
            "candidates": {},
        }

    def sync(self, conn, state):
        folder = Path(state["folder"])
        rows = conn.execute(
            "SELECT id,tool,time,args,result FROM requests WHERE project=? ORDER BY seq",
            (state["project_id"],),
        ).fetchall()

        def rel(obj):
            if isinstance(obj, str):
                prefix = str(folder) + os.sep
                return obj[len(prefix) :].replace(os.sep, "/") if obj.startswith(prefix) else obj
            if isinstance(obj, dict):
                return {k: rel(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [rel(v) for v in obj]
            return obj

        manifest = rel(state)
        manifest.update(
            {
                "adapter_version": ADAPTER_VERSION,
                "updated_at": now(),
                "operations": "operations.jsonl",
                "frame_records": "evidence/frame-*.json",
                "last_request": rows[-1][0] if rows else None,
            }
        )
        write_json(folder / "manifest.json", manifest)
        fd, name = tempfile.mkstemp(prefix=".journal-", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf8") as f:
                for key, tool, at, args, result in rows:
                    f.write(
                        dump(
                            rel(
                                dict(
                                    request_id=key,
                                    tool=tool,
                                    time=at,
                                    arguments=json.loads(args),
                                    result=json.loads(result),
                                )
                            )
                        )
                        + "\n"
                    )
            os.replace(name, folder / "operations.jsonl")
        finally:
            Path(name).unlink(missing_ok=True)

    def mutate(self, tool, args, fn):
        rid = args.get("request_id")
        require(
            isinstance(rid, str) and 0 < len(rid) <= 200, "REQUEST_ID_REQUIRED", "Supply a unique request_id"
        )
        pid = args.get("project_id")
        digest = sha(json.dumps([tool, args], sort_keys=True, ensure_ascii=False, allow_nan=False).encode())
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT digest,result FROM requests WHERE id=?", (rid,)).fetchone()
            if existing:
                require(existing[0] == digest, "REQUEST_ID_REUSED", rid, "conflict")
                return json.loads(existing[1])
            state = self.state(pid, db) if pid else None
            before = state["revision"] if state else None
            try:
                if state:
                    require(
                        args.get("expected_revision") == before,
                        "STALE_REVISION",
                        "Refresh studio_status",
                        "conflict",
                        actual_revision=before,
                    )
                    check_entry(current(state))
                state, result = fn(state, db)
                if state:
                    pid = state["project_id"]
                    db.execute("INSERT OR REPLACE INTO projects VALUES (?,?)", (pid, dump(state)))
            except Exception as e:
                state = self.state(pid, db) if pid else None
                result = error_result(e)
            result.update(
                request_id=rid,
                project_id=pid,
                revision_before=before,
                revision_after=state["revision"] if state else before,
            )
            db.execute(
                "INSERT INTO requests(id,digest,project,tool,time,args,result) VALUES(?,?,?,?,?,?,?)",
                (rid, digest, pid, tool, now(), dump(args), dump(result)),
            )
            db.commit()
            if state:
                # Serialize report writers too. If interrupted the database remains authoritative.
                db.execute("BEGIN IMMEDIATE")
                self.sync(db, self.state(pid, db))
                db.commit()
            return result


def error_result(exc):
    if isinstance(exc, Fault):
        return receipt(exc.status, reason=exc.reason, message=str(exc), observations=exc.details)
    return receipt("failed", reason=type(exc).__name__, message=str(exc))
