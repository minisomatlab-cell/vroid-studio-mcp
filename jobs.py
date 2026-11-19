import json
import os
from pathlib import Path
import threading

import psutil

from native_file import Fault, require, sha
from storage import dump, error_result, now, receipt, write_json


class Jobs:
    def __init__(self, root):
        self.base = Path(root) / "jobs"
        self.base.mkdir(exist_ok=True)

    def path(self, jid):
        import re

        require(isinstance(jid, str) and re.fullmatch(r"job-[0-9a-f]{24}", jid), "INVALID_JOB_ID", str(jid))
        return self.base / jid

    def status(self, jid):
        folder = self.path(jid)
        p = folder / "status.json"
        require(p.is_file(), "JOB_NOT_FOUND", jid)
        s = json.loads(p.read_text("utf8"))
        if s["phase"] in ("queued", "running"):
            try:
                alive = psutil.Process(s["pid"]).create_time() == s["process_start"]
            except psutil.Error:
                alive = False
            if not alive:
                s.update(phase="interrupted", result=receipt("failed", "unknown", reason="SERVER_RESTARTED"))
        return s

    def cancel(self, jid):
        s = self.status(jid)
        if s["phase"] in ("queued", "running"):
            (self.path(jid) / "cancel").touch()
            s["cancel_requested"] = True
        return s

    def start(self, tool, args, run):
        rid = args.get("request_id")
        require(isinstance(rid, str) and rid, "REQUEST_ID_REQUIRED", "Async jobs require request_id")
        jid = "job-" + sha(rid.encode())[:24]
        folder = self.path(jid)
        digest = sha(json.dumps([tool, args], sort_keys=True, ensure_ascii=False).encode())
        try:
            folder.mkdir()
        except FileExistsError:
            import time

            for _ in range(20):
                if (folder / "status.json").exists():
                    break
                time.sleep(0.05)
            s = self.status(jid)
            require(s["digest"] == digest, "REQUEST_ID_REUSED", rid, "conflict")
            return s
        s = {
            "job_id": jid,
            "request_id": rid,
            "tool": tool,
            "digest": digest,
            "phase": "queued",
            "time": now(),
            "pid": os.getpid(),
            "process_start": psutil.Process().create_time(),
        }
        path = folder / "status.json"
        write_json(path, s)
        initial = dict(s)

        def stop():
            if (folder / "cancel").exists():
                raise Fault("CANCELLED", "Cancelled at a safe boundary")

        def worker():
            s["phase"] = "running"
            write_json(path, s)
            try:
                stop()
                r = run(stop)
            except Exception as exc:
                r = error_result(exc)
            s.update(
                phase="cancelled" if r.get("reason") == "CANCELLED" else "completed", result=r, finished=now()
            )
            write_json(path, s)

        threading.Thread(target=worker, daemon=True, name=jid).start()
        return initial
