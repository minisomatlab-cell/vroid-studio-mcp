"""One leased editor per stdio host. Idle workers yield the installation to another host."""

import contextlib
import contextvars
import os
from pathlib import Path
import threading
import time

import studio_bridge as bridge
from native_file import require
from storage import uid, write_json


DEFAULT_QUALITY = {"render_scale": 1, "msaa_samples": 2}
current_pool = contextvars.ContextVar("vroid_bridge_pool", default=None)


@contextlib.contextmanager
def using(pool):
    token = current_pool.set(pool)
    try:
        yield
    finally:
        current_pool.reset(token)


def session(folder, *, export_controls=False, quality=None):
    pool = current_pool.get()
    if pool is None:
        return bridge.Bridge(folder, export_controls=export_controls, quality=quality)
    return pool.lease(folder, export_controls=export_controls, quality=quality)


class SessionPool:
    def __init__(self, root):
        self.root = Path(root) / "bridge-sessions"
        self.idle = int(os.environ.get("VROID_MCP_BRIDGE_IDLE_SECONDS", "300"))
        require(1 <= self.idle <= 86400, "BAD_IDLE_TIMEOUT", "idle timeout must be 1–86400 seconds")
        self.lock = threading.RLock()
        self.worker = None
        self.last_use = 0
        self.starts = self.leases = 0
        self.last_close = None
        self.quality = dict(DEFAULT_QUALITY)

    def status(self):
        with self.lock:
            return {
                "worker_pid": self.worker.pid if self.worker else None,
                "starts": self.starts,
                "leases": self.leases,
                "idle_timeout_s": self.idle,
                "last_close": self.last_close,
                "quality": dict(self.quality),
            }

    def configure(self, idle):
        with self.lock:
            require(type(idle) is int and 1 <= idle <= 86400, "BAD_IDLE_TIMEOUT", "Use 1–86400 seconds")
            self.idle = idle
            self.last_use = time.monotonic()

    def close(self, reason="closed"):
        with self.lock:
            if self.worker:
                worker, self.worker = self.worker, None
                try:
                    worker.close()
                finally:
                    (worker.process_folder / "active.json").unlink(missing_ok=True)
                    self.last_close = reason

    def _reap(self, worker):
        while True:
            with self.lock:
                if self.worker is not worker:
                    return
                remaining = self.idle - (time.monotonic() - self.last_use)
                if remaining <= 0 or bridge.YIELD_FILE.exists():
                    self.close("idle_timeout" if remaining <= 0 else "another_client")
                    return
            time.sleep(min(1, remaining))

    @contextlib.contextmanager
    def lease(self, folder, *, export_controls=False, quality=None):
        import win32event

        folder = Path(folder).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        with self.lock:
            target = {**self.quality, **(quality or {})}
            require(
                target["render_scale"] in (1, 1.5, 2, 3, 4) and target["msaa_samples"] in (0, 1, 2, 4, 8),
                "BAD_RENDER_QUALITY",
                "Use render_scale 1/1.5/2/3/4 and msaa_samples 0/1/2/4/8",
            )
            if self.worker and win32event.WaitForSingleObject(self.worker.process, 0) != 258:
                self.close("process_exited")
            if self.worker is None:
                controls = (bridge.INSTALL / "BepInEx/plugins/VroidMcpExportControls.dll").is_file()
                require(
                    controls or not export_controls, "EXPORT_CONTROLS_MISSING", "Build the private controls"
                )
                worker = bridge.Bridge(self.root / uid("session"), export_controls=controls, quality=target)
                worker.__enter__()
                import psutil

                worker.start_time = psutil.Process(worker.pid).create_time()
                self.worker = worker
                self.starts += 1
                threading.Thread(
                    target=self._reap, args=(worker,), name="Studio idle timeout", daemon=True
                ).start()
            worker = self.worker
            worker.folder = folder
            self.leases += 1
            try:
                if target != worker.quality:
                    worker.change_quality(target)
                self.quality = dict(target)
                yield worker
            except BaseException as error:
                worker.record_failure(error)
                # A mutating request can fail after the editor received it. Never replay it.
                worker.loaded_sha = None
                if getattr(error, "reason", "") in (
                    "BRIDGE_EXITED",
                    "BRIDGE_TRANSPORT_FAILED",
                    "BRIDGE_CONTROL_FAILED",
                ) or worker.last_tool in ("open", "main_menu"):
                    self.close("worker_error")
                raise
            finally:
                self.last_use = time.monotonic()
                if self.worker is worker:
                    marker = (worker.pid, str(worker.document) if worker.document else None)
                    if marker != getattr(worker, "last_marker", None):
                        write_json(
                            worker.process_folder / "active.json",
                            {"pid": worker.pid, "start_time": worker.start_time, "document": marker[1]},
                        )
                        worker.last_marker = marker
