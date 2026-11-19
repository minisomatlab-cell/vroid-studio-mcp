"""Use the already-profiled Studio export form on the worker's private desktop."""

from __future__ import annotations

import ctypes
import json
import io
from pathlib import Path
import time
from types import SimpleNamespace
import uuid

from native_file import require
from storage import write_json
import studio_ui
import studio_bridge
from bridge_session import session

CONTROLS = studio_bridge.INSTALL / "BepInEx/plugins/VroidMcpExportControls.dll"
PROOF = studio_bridge.RUNTIME / "export-verified.json"


def available():
    if not studio_bridge.available() or not PROOF.is_file():
        return False
    try:
        data = json.loads(PROOF.read_text("utf8"))
        return (
            data["passed"] is True
            and set(data["versions"]) == {"1.0", "0.0"}
            and data["controls_sha256"] == studio_bridge.binary_digest(CONTROLS)
            and data["plugin_sha256"] == studio_bridge.binary_digest(studio_bridge.PLUGIN)
        )
    except (OSError, KeyError, ValueError):
        return False


class ExportForm(studio_ui.Studio):
    def __init__(self, worker, stop):
        super().__init__(worker.folder)
        self.worker = worker
        self.stop = stop
        self.desktop = worker.desktop
        self.hwnd = int(worker._window())
        self.process = SimpleNamespace(pid=worker.pid)
        self.document = worker.document
        self.channel = worker.process_folder / "export-form"
        self.steps = []
        self.ui_size = None
        require(
            worker.export_controls and self.channel.is_dir(),
            "EXPORT_CONTROLS_UNAVAILABLE",
            "The isolated worker did not load the typed export controls",
        )
        self.focus()

    def check_doc(self):
        import win32gui, win32process

        require(
            win32gui.IsWindow(self.hwnd)
            and win32process.GetWindowThreadProcessId(self.hwnd)[1] == self.worker.pid
            and self.worker.document == self.document,
            "PRIVATE_EXPORT_SESSION_CHANGED",
            "Private export document or window changed",
            "conflict",
        )

    def focus(self):
        import win32gui, win32con

        self.stop()
        self.check_doc()
        if win32gui.IsIconic(self.hwnd):
            ctypes.windll.user32.ShowWindowAsync(ctypes.c_void_p(self.hwnd), win32con.SW_SHOWNOACTIVATE)
            studio_ui.until(lambda: not win32gui.IsIconic(self.hwnd), 8, "PRIVATE_WINDOW_NOT_READY")
        # This desktop is never switched onto the user's screen.

    def _file_dialog(self):
        import win32gui, win32process

        return any(
            win32gui.GetClassName(h) == "#32770"
            and win32gui.IsWindowVisible(h)
            and win32process.GetWindowThreadProcessId(h)[1] == self.worker.pid
            for h in self.desktop.EnumDesktopWindows()
        )

    def pixels(self):
        from PIL import Image

        name = self.action("capture_form", (1, 1))
        import re

        require(bool(re.fullmatch(r"[a-f0-9]{32}\.png", name)), "PRIVATE_FRAME_INVALID", str(name))
        p = self.channel / name

        def read():
            try:
                with Image.open(io.BytesIO(p.read_bytes())) as im:
                    return im.convert("RGB")
            except (OSError, ValueError):
                return None

        try:
            pixels = studio_ui.until(read, 5, "PRIVATE_FRAME_MISSING")
            self.ui_size = pixels.size
            return pixels
        finally:
            p.unlink(missing_ok=True)

    def action(self, command, point, *, value=None, file_dialog=False):
        import win32gui

        self.focus()
        w, h = self.ui_size or win32gui.GetClientRect(self.hwnd)[2:]
        x, y = point
        req = {"id": uuid.uuid4().hex, "action": command, "x": (x + 0.5) / w, "y": (y + 0.5) / h}
        if value is not None:
            req["text"] = value
        write_json(self.channel / ("request-" + req["id"] + ".json"), req)
        response = self.channel / ("response-" + req["id"] + ".json")

        def answered():
            self.stop()
            if response.is_file():
                try:
                    r = json.loads(response.read_text("utf8"))
                except (OSError, ValueError):
                    return None
                if r.get("id") == req["id"]:
                    require(
                        r.get("ok"), "EXPORT_FORM_REJECTED", str(r.get("error")), point=point, action=command
                    )
                    return r
            if file_dialog and self._file_dialog():
                return {"hit": "native file dialog"}
            return None

        r = studio_ui.until(answered, 35 if file_dialog else 10, "PRIVATE_EXPORT_CONTROL_TIMEOUT")
        if r.get("id") == req["id"]:
            response.unlink(missing_ok=True)
        if command != "capture_form":
            self.steps.append({"action": command, "pixel": list(point), "hit": r["hit"]})
            time.sleep(0.22)
        return r["hit"]

    def click(self, key, region=None):
        if key == "export_menu":
            from native_file import Fault

            try:
                _, xy, _ = self.locate(key, region, timeout=1.5)
            except Fault as exc:
                if exc.reason != "CONTROL_NOT_IDENTIFIED_" + key:
                    raise
                self.action("export_menu", (1, 1))
                return
            self.click_xy(xy)
        else:
            super().click(key, region)

    def click_xy(self, xy):
        self.action("press", xy)

    def confirm_export(self, xy):
        self.action("press", xy, file_dialog=True)

    def text_field(self, point, text):
        self.action("edit_field", point, value=text)

    def scroll_modal(self, anchor, lines):
        self.action("scroll_bottom", anchor)


def run(source, folder, version, metadata=None, *, backend="auto", stop=lambda: None, commissioning=False):
    """Always export into a new file. The caller chooses when to publish the verified bytes."""
    import render_vrm

    stop()
    private = backend == "bridge" or backend == "auto" and available()
    if private:
        require(
            commissioning or available(),
            "BACKGROUND_EXPORT_UNAVAILABLE",
            "The private native exporter has not passed runtime verification",
            "unsupported",
        )
        with session(folder, export_controls=True) as worker:
            worker.open(source)
            form = ExportForm(worker, stop)
            try:
                path = form.export(version, metadata)
            except Exception:
                import contextlib

                with contextlib.suppress(Exception):
                    studio_ui.capture(form.hwnd).save(Path(folder) / "export-stopped.png")
                if not form._file_dialog():
                    with contextlib.suppress(Exception):
                        form.action("export_labels", (1, 1))
                raise
            finally:
                write_json(Path(folder) / "export-steps.json", form.steps)
                # Studio can stay on the export screen after writing the file.
                # Re-enter the model through the editor on the next lease.
                worker.touched = True
            label = "private Studio export form"
            pid = worker.pid
    else:
        with studio_ui.Studio(folder) as form:
            form.open(source)
            stop()
            path = form.export(version, metadata)
            pid = form.process.pid
            label = "foreground Studio export form"
    stop()
    info = render_vrm.inspect(path.read_bytes())
    require(
        info["version"] == version,
        "FORMAT_MISMATCH",
        "Studio exported a different format",
        actual=info["version"],
        candidate=str(path),
    )
    for key, want in form.export_expected.items():
        field = (
            {"author": "authors", "name": "name"}
            if version == "1.0"
            else {"name": "title", "author": "author"}
        )[key]
        actual = info["metadata"].get(field)
        require(
            want in actual if isinstance(actual, list) else actual == want,
            "METADATA_MISMATCH",
            key,
            actual=actual,
        )
    return (
        path,
        info,
        {"backend": label, "worker_pid": pid, "metadata_field_sources": form.export_field_sources},
    )
