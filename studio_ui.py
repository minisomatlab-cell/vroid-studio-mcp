"""Interactive VRoid Studio 2.16.0 adapter. All edit input is restricted to a disposable instance."""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from native_file import Fault, require

PROFILE = Path(__file__).with_name("ui_profile")
VERSION = "2.16.0"
_background_only = ContextVar("vroid_background_only", default=False)


@contextlib.contextmanager
def desktop_policy(background_only):
    token = _background_only.set(bool(background_only))
    try:
        yield
    finally:
        _background_only.reset(token)


def _windows():
    import win32gui as gui
    import win32process
    import psutil

    items = []

    def visit(hwnd, _):
        if gui.GetClassName(hwnd) != "UnityWndClass" or not gui.IsWindowVisible(hwnd):
            return
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        try:
            exe = psutil.Process(pid).exe()
        except psutil.Error:
            return
        if Path(exe).name.lower() == "vroidstudio.exe":
            title = gui.GetWindowText(hwnd)
            match = re.search(r"VRoid Studio ([\d.]+)", title)
            items.append(
                dict(
                    hwnd=hwnd,
                    pid=pid,
                    executable=exe,
                    title=title,
                    minimized=bool(gui.IsIconic(hwnd)),
                    version=match[1] if match else None,
                    dirty="dirty" if title.endswith("*") else "unknown",
                    source="Win32 window title",
                )
            )

    gui.EnumWindows(visit, None)
    return items


def discover():
    return _windows() if os.name == "nt" else []


def capture(hwnd):
    import ctypes
    import win32gui as gui
    import win32ui
    from PIL import Image

    require(not gui.IsIconic(hwnd), "WINDOW_MINIMIZED", "Restore Studio before capturing its client area")
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    _, _, w, h = gui.GetClientRect(hwnd)
    dc = gui.GetWindowDC(hwnd)
    src = win32ui.CreateDCFromHandle(dc)
    dest = src.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    try:
        bitmap.CreateCompatibleBitmap(src, w, h)
        old = dest.SelectObject(bitmap)
        ok = ctypes.windll.user32.PrintWindow(hwnd, dest.GetSafeHdc(), 3)
        im = Image.frombytes("RGB", (w, h), bitmap.GetBitmapBits(True), "raw", "BGRX")
        dest.SelectObject(old)
        require(
            ok and max(v[1] - v[0] for v in im.getextrema()) > 8,
            "NO_WINDOW_PIXELS",
            "Window capture is blank",
        )
        return im
    finally:
        dest.DeleteDC()
        src.DeleteDC()
        gui.ReleaseDC(hwnd, dc)
        gui.DeleteObject(bitmap.GetHandle())


def until(probe, timeout=18, reason="UI_TIMEOUT"):
    deadline = time.monotonic() + timeout
    while True:
        value = probe()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise Fault(reason, "Timed out waiting for the expected native UI state")
        time.sleep(0.2)


def matching(im, key, region=None):
    import cv2
    import numpy as np

    region = region or (0, 0, 1, 1)
    x0, y0, x1, y1 = (int(v * s) for v, s in zip(region, (im.width, im.height) * 2))
    bg = cv2.cvtColor(np.asarray(im.crop((x0, y0, x1, y1))), cv2.COLOR_RGB2GRAY)
    path = PROFILE / (key + ".png")
    require(path.is_file(), "UNVERIFIED_UI_CONTROL", key, "unsupported")
    small = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    best = None
    for scale in (1.0, 0.8, 1.25, 2 / 3, 1.5, 0.5, 2.0):
        mark = cv2.resize(small, None, fx=scale, fy=scale)
        h, w = mark.shape
        if h > bg.shape[0] or w > bg.shape[1]:
            continue
        scores = cv2.matchTemplate(bg, mark, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < 0.91:
            continue
        # Distinct occurrences in the same search region make the target ambiguous.
        scores[max(0, y - h // 2) : y + h // 2 + 1, max(0, x - w // 2) : x + w // 2 + 1] = -1
        if cv2.minMaxLoc(scores)[1] >= score - 0.035:
            continue
        if best is None or score > best[0]:
            best = (score, (x0 + x + w // 2, y0 + y + h // 2), scale)
    return best


def panel_numbers(im):
    """Read only profiled labels, require unambiguous glyphs and a complete signed decimal."""
    import cv2
    import numpy as np

    result = {}
    with np.load(PROFILE / "numeric-font.npz") as font:
        labels, glyphs = font["labels"], font["glyphs"]
    for key in ("outer_eye_height", "eye_height", "eye_spacing"):
        hit = matching(im, key, (0.67, 0.03, 1, 0.98))
        if not hit:
            continue
        score, (_, y), k = hit
        rect = (im.width - round(142 * k), y - round(17 * k), im.width - round(39 * k), y + round(17 * k))
        a = np.asarray(im.crop(rect).convert("L"))
        ink = (a < 155).astype("uint8")
        _, _, stats, _ = cv2.connectedComponentsWithStats(ink)
        chars = []
        for x, y, w, h, area in sorted(stats[1:].tolist()):
            if area < max(2, k * k):
                continue
            if h < 6 * k:
                chars.append("-" if w > 1.5 * h else ".")
                continue
            if h > 18 * k:
                break
            g = cv2.resize(ink[y : y + h, x : x + w].astype("float32"), (12, 18))
            errors = np.mean((glyphs - g) ** 2, axis=(1, 2))
            ranks = sorted((float(errors[labels == ch].min()), ch) for ch in set(labels.tolist()))
            if ranks[0][0] > 0.19 or ranks[1][0] - ranks[0][0] < 0.014:
                break
            chars.append(ranks[0][1])
        value = "".join(chars)
        if re.fullmatch(r"-?[01]\.\d{3}", value):
            result[key] = {
                "value": float(value),
                "text": value,
                "box": rect,
                "label_score": round(score, 4),
                "source": "Japanese Studio numeric control pixels",
            }
    return result


class Studio:
    def __init__(self, folder):
        self.folder = Path(folder).resolve()
        self.process = None
        self.hwnd = None
        self.document = None
        self.folder.mkdir(parents=True, exist_ok=True)

    def acquire_desktop(self):
        import win32event, win32api

        require(
            not _background_only.get()
            and os.getenv("VROID_MCP_BACKGROUND_ONLY", "").lower() not in ("1", "true", "yes"),
            "FOREGROUND_DISABLED",
            "This operation requires the interactive desktop; background-only execution was requested",
            "unsupported",
        )

        self.mutex = win32event.CreateMutex(None, False, "Local\\VRoidStudioMCP_DesktopAdapter")
        wait = win32event.WaitForSingleObject(self.mutex, 150000)
        if wait not in (0, 128):
            win32api.CloseHandle(self.mutex)
            self.mutex = None
            raise Fault("NATIVE_ADAPTER_BUSY", "Another Studio operation owns the desktop", "conflict")

    def release_desktop(self):
        if getattr(self, "mutex", None):
            import win32event, win32api

            win32event.ReleaseMutex(self.mutex)
            win32api.CloseHandle(self.mutex)
            self.mutex = None

    def start(self):
        import win32gui as gui
        import win32api

        self.acquire_desktop()
        active = discover()
        self.previous = gui.GetForegroundWindow()
        exe = Path(
            os.getenv("VROID_STUDIO_EXE")
            or (active[0]["executable"] if active else "D:/gongju/setup/VRoidStudio.exe")
        )
        require(exe.is_file(), "STUDIO_NOT_FOUND", str(exe), "unsupported")
        self.process = subprocess.Popen(
            [str(exe), "-logFile", str(self.folder / "studio.log")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # Tie only this disposable child to the MCP process lifetime on abrupt stdio disconnects.
        import win32job

        self.job = win32job.CreateJobObject(None, "Local\\VRoidMCP_" + uuid.uuid4().hex)
        limits = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, limits)
        process_handle = win32api.OpenProcess(0x0101, False, self.process.pid)
        try:
            win32job.AssignProcessToJobObject(self.job, process_handle)
        finally:
            process_handle.Close()

        def window():
            require(self.process.poll() is None, "STUDIO_EXITED", "Dedicated Studio process exited")
            return next((w for w in discover() if w["pid"] == self.process.pid and w["version"]), None)

        info = until(window, 50)
        require(info["version"] == VERSION, "STUDIO_VERSION_UNVERIFIED", info["title"], "unsupported")
        self.hwnd = info["hwnd"]
        self.focus()
        return self

    def focus(self):
        import ctypes
        import win32gui as gui
        import win32process

        require(
            self.process
            and self.process.poll() is None
            and gui.IsWindow(self.hwnd)
            and win32process.GetWindowThreadProcessId(self.hwnd)[1] == self.process.pid,
            "NATIVE_SESSION_LOST",
            "Studio window or process identity changed",
            "conflict",
        )
        if gui.IsIconic(self.hwnd):
            gui.ShowWindow(self.hwnd, 9)
        if gui.GetForegroundWindow() != self.hwnd:
            me = ctypes.windll.kernel32.GetCurrentThreadId()
            owner = win32process.GetWindowThreadProcessId(self.hwnd)[0]
            for _ in range(12):
                fg = gui.GetForegroundWindow()
                fg_thread = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
                links = [
                    t
                    for t in {owner, fg_thread}
                    if t and t != me and ctypes.windll.user32.AttachThreadInput(me, t, True)
                ]
                try:
                    ctypes.windll.user32.BringWindowToTop(self.hwnd)
                    ctypes.windll.user32.SetForegroundWindow(self.hwnd)
                    ctypes.windll.user32.SetActiveWindow(self.hwnd)
                finally:
                    for tid in links:
                        ctypes.windll.user32.AttachThreadInput(me, tid, False)
                if gui.GetForegroundWindow() == self.hwnd:
                    break
                time.sleep(0.15)
        require(
            gui.GetForegroundWindow() == self.hwnd,
            "FOCUS_LOST",
            "Studio did not obtain foreground focus",
            "conflict",
        )

    def check_doc(self):
        import win32gui as gui

        if self.document:
            require(
                gui.GetWindowText(self.hwnd).rstrip("*").endswith(" - " + self.document.name),
                "NATIVE_DOCUMENT_CHANGED",
                gui.GetWindowText(self.hwnd),
                "conflict",
            )

    def click_xy(self, xy):
        import win32api as api
        import win32gui as gui

        self.focus()
        self.check_doc()
        screen = gui.ClientToScreen(self.hwnd, xy)
        require(
            gui.GetAncestor(gui.WindowFromPoint(screen), 2) == self.hwnd,
            "WINDOW_OCCLUDED",
            "Another window covers the required Studio control",
            "conflict",
        )
        api.SetCursorPos(screen)
        time.sleep(0.06)
        api.mouse_event(2, 0, 0)
        time.sleep(0.065)
        api.mouse_event(4, 0, 0)
        time.sleep(0.25)

    def locate(self, key, region=None, timeout=15):
        self.focus()
        self.check_doc()

        def probe():
            try:
                return matching(self.pixels(), key, region)
            except Fault as exc:
                if exc.reason == "NO_WINDOW_PIXELS":
                    return None
                raise

        return until(probe, timeout, "CONTROL_NOT_IDENTIFIED_" + key)

    def pixels(self):
        return capture(self.hwnd)

    def click(self, key, region=None):
        _, xy, _ = self.locate(key, region)
        self.click_xy(xy)

    def keys(self, *keys):
        import win32api as api

        self.focus()
        self.check_doc()
        for key in keys:
            api.keybd_event(key, 0, 0, 0)
            time.sleep(0.045)
        for key in reversed(keys):
            api.keybd_event(key, 0, 2, 0)
        time.sleep(0.22)

    def scroll_modal(self, anchor, lines):
        import win32api as api
        import win32gui as gui

        self.focus()
        self.check_doc()
        pos = gui.ClientToScreen(self.hwnd, anchor)
        require(
            gui.GetAncestor(gui.WindowFromPoint(pos), 2) == self.hwnd,
            "WINDOW_OCCLUDED",
            "Export panel covered",
        )
        api.SetCursorPos(pos)
        time.sleep(0.2)
        for _ in range(abs(lines)):
            api.mouse_event(0x0800, 0, 0, -120 if lines < 0 else 120, 0)
            time.sleep(0.025)
        time.sleep(0.5)

    def text_field(self, point, text):
        import ctypes
        from ctypes import wintypes as wt

        self.click_xy(point)
        self.keys(0x11, ord("A"))

        class Keyboard(ctypes.Structure):
            _fields_ = [
                ("vk", wt.WORD),
                ("scan", wt.WORD),
                ("flags", wt.DWORD),
                ("time", wt.DWORD),
                ("extra", ctypes.c_size_t),
            ]

        class Mouse(ctypes.Structure):
            _fields_ = [
                ("x", wt.LONG),
                ("y", wt.LONG),
                ("data", wt.DWORD),
                ("flags", wt.DWORD),
                ("time", wt.DWORD),
                ("extra", ctypes.c_size_t),
            ]

        class Payload(ctypes.Union):
            _fields_ = [("key", Keyboard), ("mouse", Mouse)]

        class Input(ctypes.Structure):
            _fields_ = [("type", wt.DWORD), ("payload", Payload)]

        import struct

        for (unit,) in struct.iter_unpack("<H", text.encode("utf-16-le")):
            for flags in (4, 6):
                event = Input(1, Payload(key=Keyboard(0, unit, flags, 0, 0)))
                require(
                    ctypes.windll.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) == 1,
                    "TEXT_INPUT_FAILED",
                    "Studio field rejected input",
                )
        self.keys(0x0D)

    def eye_value(self, key, value):
        require(
            key in ("outer_eye_height", "eye_height", "eye_spacing"), "UNSUPPORTED_SLIDER", key, "unsupported"
        )
        _, (_, y), scale = self.locate(key, (0.67, 0.03, 1, 0.98))
        im = capture(self.hwnd)
        x = im.width - round(85 * scale)
        # Number boxes have a light grey fill, distinct from the surrounding white panel.
        sample = im.crop((x - 40, y - 8, x + 26, y + 7)).convert("L").histogram()
        require(sum(sample[235:251]) > 80, "NUMERIC_FIELD_NOT_IDENTIFIED", key)
        self.text_field((x, y), f"{value:.3f}")

    def preset_cards(self):
        import cv2
        import numpy as np
        import hashlib

        _, title, scale = self.locate("face_set", (0, 0, 0.36, 0.26))

        def detected():
            im = capture(self.hwnd)
            x0, x1 = round(88 * scale), min(im.width, round(433 * scale))
            y0, y1 = title[1] + round(26 * scale), im.height - round(60 * scale)
            roi = np.asarray(im.crop((x0, y0, x1, y1)).convert("L"))
            _, _, stats, _ = cv2.connectedComponentsWithStats((roi < 249).astype("uint8"))
            cards = []
            for x, y, w, h, area in stats[1:]:
                if not (
                    125 * scale <= w <= 160 * scale
                    and 180 * scale <= h <= 214 * scale
                    and area > 0.82 * w * h
                ):
                    continue
                r = tuple(map(int, (x0 + x, y0 + y, x0 + x + w, y0 + y + h)))
                thumb = im.crop(r).resize((40, 52)).convert("RGB")
                if max(b - a for a, b in thumb.getextrema()) < 35:
                    continue
                key = "FaceSet-" + hashlib.sha256((np.asarray(thumb) // 16).tobytes()).hexdigest()[:20]
                cards.append({"preset_id": key, "region": r, "category": "FaceSet"})
            return (
                (im, sorted(cards, key=lambda c: (round(c["region"][1] / 12), c["region"][0])))
                if cards
                else None
            )

        return until(detected, 12, "PRESET_CARDS_UNAVAILABLE")

    def export(self, version, meta=None):
        import struct
        from native_file import read_data, at, string

        meta = dict(meta or {})
        self.export_field_sources = {k: "caller" for k in meta}
        if version == "0.0":
            data = read_data(self.document)
            if not at(data, 6, 1):
                for k, n in (("name", 1), ("author", 3)):
                    inherited = string(at(data, 6, 2, n, 1))
                    if k not in meta and inherited:
                        meta[k] = inherited
                        self.export_field_sources[k] = "saved VRM 1 metadata in project"
        require(version in ("0.0", "1.0"), "FORMAT_UNSUPPORTED", str(version), "unsupported")
        self.click("export_icon", (0.78, 0, 1, 0.15))
        self.click("export_menu", (0.65, 0, 1, 0.22))
        self.click("export_settings", (0.70, 0.03, 1, 0.7))
        _, title, scale = self.locate("export_modal", (0.15, 0, 0.85, 0.45))
        _, xy, _ = self.locate("vrm1_label" if version == "1.0" else "vrm0_label", (0.15, 0.05, 0.85, 0.55))
        self.click_xy((xy[0] - round(64 * scale), xy[1]))
        for key, val in (meta or {}).items():
            require(key in ("name", "author"), "METADATA_OVERRIDE_UNSUPPORTED", key, "unsupported")
            _, xy, size = self.locate(
                ("avatar_" if version == "1.0" else "legacy_") + key, (0.18, 0.12, 0.8, 0.9)
            )
            self.text_field((xy[0] + round(35 * size), xy[1] + round(57 * size)), str(val))
        self.export_expected = meta
        im = self.pixels()
        anchor = (title[0] + round(185 * scale), im.height // 2 + round(85 * scale))
        for _ in range(6):
            hit = matching(self.pixels(), "export_confirm", (0.22, 0.45, 0.78, 0.99))
            if hit:
                break
            self.scroll_modal(anchor, -22)
        _, xy, scale = self.locate("export_confirm", (0.22, 0.45, 0.78, 0.99))
        red, green, blue = self.pixels().getpixel((xy[0] - round(82 * scale), xy[1]))[:3]
        require(
            blue - red > 75,
            "EXPORT_SETTINGS_INCOMPLETE",
            "Studio requires a title and author before exporting; supply metadata.name and metadata.author",
        )
        self.confirm_export(xy)
        out = self.folder / ("export-" + uuid.uuid4().hex[:12] + ".vrm")
        self.dialog_path(out)

        def complete():
            if not out.is_file():
                return False
            try:
                with out.open("rb") as f:
                    magic, v, total = struct.unpack("<4sII", f.read(12))
                return magic == b"glTF" and v == 2 and out.stat().st_size == total
            except (OSError, struct.error):
                return False

        until(complete, 120, "EXPORT_INCOMPLETE")
        return out

    def confirm_export(self, xy):
        self.click_xy(xy)

    def dialog_path(self, path):
        import win32gui as gui
        import win32process

        def dialogs():
            found = []

            def check(h, _):
                if (
                    gui.GetClassName(h) == "#32770"
                    and gui.IsWindowVisible(h)
                    and win32process.GetWindowThreadProcessId(h)[1] == self.process.pid
                ):
                    found.append(h)

            if getattr(self, "desktop", None):
                for h in self.desktop.EnumDesktopWindows():
                    check(int(h), None)
            else:
                gui.EnumWindows(check, None)
            return found[0] if len(found) == 1 else None

        dialog = until(dialogs)

        def edit_handle():
            controls = []
            modern = []

            def child(h, _):
                if gui.GetClassName(h) != "Edit" or not gui.IsWindowVisible(h):
                    return
                if gui.GetDlgCtrlID(h) == 1001 and gui.GetClassName(gui.GetParent(h)) == "ComboBox":
                    modern.append(h)
                ancestor = h
                while ancestor and ancestor != dialog:
                    if (
                        gui.GetDlgCtrlID(ancestor) in (1148, 1152)
                        or gui.GetClassName(ancestor) == "FileNameControlHost"
                    ):
                        controls.append(h)
                        break
                    ancestor = gui.GetParent(ancestor)

            gui.EnumChildWindows(dialog, child, None)
            if not controls:
                controls = modern
            return controls[0] if len(controls) == 1 else None

        edit = until(edit_handle, 6, "FILENAME_FIELD_NOT_IDENTIFIED")
        gui.SendMessage(edit, 0x000C, 0, str(path))
        import ctypes

        value = ctypes.create_unicode_buffer(32768)
        ctypes.windll.user32.SendMessageW(edit, 0x000D, len(value), value)
        require(value.value == str(path), "FILENAME_READBACK_FAILED", str(path))
        button = gui.GetDlgItem(dialog, 1)
        require(
            button and gui.IsWindowEnabled(button),
            "DIALOG_NOT_READY",
            "File dialog did not enable confirmation",
        )
        gui.PostMessage(button, 0x00F5, 0, 0)
        until(lambda: not gui.IsWindow(dialog) or not gui.IsWindowVisible(dialog), 12, "DIALOG_NOT_ACCEPTED")

    def open(self, source):
        import win32gui as gui

        input_path = self.folder / ("edit-" + uuid.uuid4().hex[:12] + ".vroid")
        shutil.copyfile(source, input_path)
        self.click("home_open", (0.62, 0, 1, 0.24))
        self.dialog_path(input_path)
        until(
            lambda: gui.GetWindowText(self.hwnd).endswith(" - " + input_path.name), 65, "NATIVE_OPEN_FAILED"
        )
        self.document = input_path
        self.locate("face_tab", (0, 0, 0.45, 0.12), 35)
        return input_path

    def save_as(self):
        import win32gui as gui

        result = self.folder / ("saved-" + uuid.uuid4().hex[:12] + ".vroid")
        self.click("file_menu", (0, 0, 0.12, 0.1))
        self.click("save_as", (0, 0, 0.35, 0.28))
        self.dialog_path(result)
        until(
            lambda: result.is_file()
            and result.stat().st_size > 1024
            and gui.GetWindowText(self.hwnd).endswith(" - " + result.name),
            45,
            "NATIVE_SAVE_FAILED",
        )
        self.document = result
        return result

    def close(self):
        import win32gui as gui

        if self.process and self.process.poll() is None:
            # Only this freshly spawned, disposable verifier owns the unsaved probe.
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        if getattr(self, "previous", None) and gui.IsWindow(self.previous):
            with contextlib.suppress(Exception):
                gui.SetForegroundWindow(self.previous)
        self.release_desktop()
        if getattr(self, "job", None):
            self.job.Close()
            self.job = None

    def __enter__(self):
        try:
            return self.start()
        except Exception:
            self.close()
            raise

    def __exit__(self, *exc):
        if exc[0] is not None and self.hwnd:
            with contextlib.suppress(Exception):
                capture(self.hwnd).save(self.folder / "interrupted-ui.png")
        self.close()

    def new_model(self, body_type):
        require(body_type in ("female", "male"), "UNSUPPORTED_BODY_TYPE", str(body_type), "unsupported")
        self.click("home_new", (0.60, 0, 1, 0.25))
        self.click("body_" + body_type, (0.12, 0.15, 0.88, 0.85))
        self.locate("face_tab", (0, 0, 0.45, 0.12), 65)
        return self.save_as()


def attach(pid, expected_title, folder):
    import psutil
    from types import SimpleNamespace

    candidates = [w for w in discover() if w["pid"] == pid and w["title"] == expected_title]
    require(
        len(candidates) == 1 and candidates[0]["version"] == VERSION,
        "BINDING_CHANGED",
        "Refresh the exact window title before binding",
        "conflict",
    )
    require(" - " in expected_title, "NO_OPEN_DOCUMENT", expected_title, "conflict")
    proc = psutil.Process(pid)
    ui = Studio(folder)
    ui.process = SimpleNamespace(pid=pid, poll=lambda: None if proc.is_running() else 1)
    ui.hwnd = candidates[0]["hwnd"]
    ui.document = Path(expected_title.rsplit(" - ", 1)[-1].rstrip("*"))
    ui.acquire_desktop()
    return ui
