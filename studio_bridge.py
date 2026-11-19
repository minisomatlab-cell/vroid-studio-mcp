"""Drive a private Studio worker through the third-party editor plugin's public MCP tools."""

from __future__ import annotations

import base64
import contextlib
from functools import lru_cache
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import urllib.request
import uuid

from PIL import Image

from native_file import Fault, file_sha, require
from storage import ADAPTER_VERSION, uid, verified_copy, write_json
from recent_history import RecentFiles

RUNTIME = Path(__file__).resolve().parent / ".runtime"
INSTALL = RUNTIME / "Studio-2.16.0"
EXE = INSTALL / "VRoidStudio.exe"
PLUGIN = INSTALL / "BepInEx/plugins/VroidStudioMcp.dll"
CONFIG = INSTALL / "BepInEx/config/com.kokokoshka.vroidstudiomcp.servers.json"
PROOF = RUNTIME / "bridge-verified.json"
ENGINE = INSTALL / "GameAssembly.dll"
METADATA = INSTALL / "VRoidStudio_Data/il2cpp_data/Metadata/global-metadata.dat"
ENGINE_216 = "c8daa116938b40896e3a09208bbde71604a92d5ca6d86f9ff8b89fea3c1a5ad2"
EYE_KEYS = {
    "outer_eye_height": "Level2EyeSurrounding_EyeOutsideDown|Level2EyeSurrounding_EyeOutsideUp",
    "eye_height": "Level2Eye_EyeSizeYShrink|Level2Eye_EyeSizeY",
    "eye_spacing": "Level2Eye_EyePosIn|Level2Eye_EyePosOut",
}


YIELD_FILE = RUNTIME / "yield-worker"


def installation_lock(timeout):
    # A file handle can be released by the idle reaper on another thread. Windows
    # also releases it if the stdio host dies and its job object kills the editor.
    import win32con, win32file, pywintypes

    RUNTIME.mkdir(exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            return win32file.CreateFile(
                str(RUNTIME / "worker.lock"),
                win32con.GENERIC_WRITE,
                0,
                None,
                win32con.OPEN_ALWAYS,
                win32con.FILE_ATTRIBUTE_NORMAL,
                None,
            )
        except pywintypes.error as exc:
            if exc.winerror not in (32, 33):
                raise
            YIELD_FILE.touch()
            require(time.monotonic() < deadline, "BRIDGE_BUSY", "Private Studio is in use", "conflict")
            time.sleep(0.18)


@contextlib.contextmanager
def maintenance_lock():
    handle = installation_lock(10)
    try:
        yield
    finally:
        handle.Close()


@lru_cache(maxsize=12)
def _checked_hash(path, size, mtime_ns):
    return file_sha(path)


def binary_digest(path):
    st = path.stat()
    return _checked_hash(path, st.st_size, st.st_mtime_ns)


def available():
    if os.name != "nt" or os.environ.get("VROID_MCP_BRIDGE", "").lower() == "off" or not PROOF.is_file():
        return False
    try:
        proof = json.loads(PROOF.read_text("utf8"))
        return (
            proof["passed"] is True
            and binary_digest(EXE) == proof["studio_sha256"]
            and binary_digest(PLUGIN) == proof["plugin_sha256"]
            and binary_digest(ENGINE) == ENGINE_216
            and binary_digest(METADATA) == proof["metadata_sha256"]
        )
    except (KeyError, OSError, ValueError):
        return False


def ports():
    with socket.socket() as tcp, socket.socket() as http:
        tcp.bind(("127.0.0.1", 0))
        http.bind(("127.0.0.1", 0))
        return tcp.getsockname()[1], http.getsockname()[1]


def check_camera(view, camera, image):
    require(
        list(image.size) == view["size"] and camera == view["camera"],
        "VIEW_CHANGED",
        "Native camera or render resolution differs from the locked baseline",
        "conflict",
        expected_camera=view["camera"],
        actual_camera=camera,
        actual_size=list(image.size),
    )


def preset_rows(rows, section, category, source_hash):
    """Bind position-based preset IDs to this file and the observed native catalog."""
    identity = [(r["id"], r.get("kind"), r.get("name")) for r in rows]
    material = json.dumps([source_hash, section, category, identity], ensure_ascii=False).encode()
    catalog_hash = hashlib.sha256(material).hexdigest()[:24]
    return [
        {**r, "section": section, "category": category, "preset_id": f"editor-{catalog_hash}-{r['id']}"}
        for r in rows
    ]


class Bridge:
    """One transaction owns the editor throughout its changes, captures, saves and reopens."""

    def __init__(self, folder, *, commissioning=False, export_controls=False, quality=None):
        self.folder = Path(folder).resolve()
        self.process_folder = self.folder
        self.quality = dict(quality or {"render_scale": 1, "msaa_samples": 2})
        self.commissioning = commissioning
        self.export_controls = export_controls
        self.desktop = self.process = self.job = self.mutex = None
        self.pid = self.req = 0
        self.document = None
        self.loaded_sha = None
        self.opened_sha = None
        self.touched = False
        self.eye_category = None
        self.section = None
        self.catalog_cache = {}
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.desktop_name = "VRoidMCP_" + uuid.uuid4().hex
        self.hwnd = None
        self.recent = None
        self.last_tool = None

    def rpc(self, method, params, timeout=75, *, notification=False):
        import win32event

        require(
            self.process is not None and win32event.WaitForSingleObject(self.process, 0) == 258,
            "BRIDGE_EXITED",
            "Dedicated editor exited",
            log=str(self.process_folder / "studio.log"),
        )
        self.req += 1
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            message["id"] = self.req
        body = json.dumps(message, ensure_ascii=False).encode("utf8")
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if hasattr(self, "server_info"):
            headers["MCP-Protocol-Version"] = self.server_info["protocolVersion"]
        req = urllib.request.Request(
            self.url,
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with self.http.open(req, timeout=timeout) as response:
                if notification:
                    response.read()
                    return None
                data = json.load(response)
        except (OSError, ValueError) as exc:
            raise Fault(
                "BRIDGE_TRANSPORT_FAILED",
                str(exc)[:320],
                folder=str(self.folder),
                method=method,
                tool=self.last_tool,
                request_number=self.req,
            ) from exc
        require(
            data.get("id") == self.req and "result" in data,
            "BRIDGE_PROTOCOL_ERROR",
            str(data.get("error", "Missing result or request ID mismatch"))[:400],
        )
        return data["result"]

    def blocks(self, name, args=None):
        self.last_tool = name
        answer = self.rpc(
            "tools/call",
            {"name": name, "arguments": args or {}},
            timeout=240 if name.startswith("preset_preview_") else 75,
        )
        blocks = answer.get("content", [])
        txt = next((b["text"] for b in blocks if b["type"] == "text"), "")
        require(not answer.get("isError"), "BRIDGE_COMMAND_FAILED", name + ": " + txt[:520])
        if args and "section" in args:
            self.section = args["section"]
        if name in (
            "batch",
            "set_param",
            "select_preset",
            "create_custom_preset",
            "import_custom_preset",
            "export_custom_preset",
        ):
            self.catalog_cache.clear()
        return blocks

    def call(self, name, args=None):
        blocks = self.blocks(name, args)
        txt = next((b["text"] for b in blocks if b["type"] == "text"), "")
        for b in blocks:
            if b["type"] == "image":
                require(b.get("mimeType") == "image/png", "BRIDGE_IMAGE_FORMAT", name)
                with Image.open(io.BytesIO(base64.b64decode(b["data"], validate=True))) as im:
                    return im.convert("RGB")
        try:
            return json.loads(txt)
        except ValueError:
            return txt

    def _window(self):
        import win32gui, win32process

        wins = [
            hwnd
            for hwnd in self.desktop.EnumDesktopWindows()
            if win32process.GetWindowThreadProcessId(hwnd)[1] == self.pid
            and win32gui.GetClassName(hwnd) == "UnityWndClass"
        ]
        return wins[0] if len(wins) == 1 else None

    def minimize(self):
        import ctypes
        import win32con, win32gui

        hwnd = self._window()
        require(hwnd, "BRIDGE_WINDOW_UNKNOWN", "Cannot identify private Studio window")
        if not win32gui.IsIconic(hwnd):
            ctypes.windll.user32.ShowWindowAsync(ctypes.c_void_p(int(hwnd)), win32con.SW_SHOWMINNOACTIVE)
        deadline = time.monotonic() + 5
        while not win32gui.IsIconic(hwnd) and time.monotonic() < deadline:
            time.sleep(0.05)
        require(
            bool(win32gui.IsIconic(hwnd)), "BRIDGE_MINIMIZE_FAILED", "Private Studio window did not minimize"
        )
        self.hwnd = hwnd

    def __enter__(self):
        import psutil, win32con, win32event, win32job, win32process, win32service

        require(
            self.commissioning or available(),
            "BRIDGE_UNAVAILABLE",
            "The private editor bridge has not passed local verification",
            "unsupported",
        )
        require(
            EXE.is_file() and PLUGIN.is_file(),
            "BRIDGE_NOT_INSTALLED",
            "Install the private Studio runtime",
            "unsupported",
        )
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            self.mutex = installation_lock(120)
            YIELD_FILE.unlink(missing_ok=True)
            for proc in psutil.process_iter(["name", "exe"]):
                if (proc.info["name"] or "").lower() == "vroidstudio.exe" and proc.info["exe"]:
                    require(
                        Path(proc.info["exe"]).resolve() != EXE,
                        "BRIDGE_OCCUPIED",
                        "Private Studio installation is already open",
                        "conflict",
                    )
            journals = RUNTIME / "pending-recents"
            RecentFiles.recover(journals)
            self.recent = RecentFiles(journal_dir=journals)
            self.tcp_port, self.http_port = ports()
            self.url = f"http://127.0.0.1:{self.http_port}/mcp"
            CONFIG.parent.mkdir(exist_ok=True, parents=True)
            write_json(
                CONFIG,
                {
                    "enabled": True,
                    "tcp": f"127.0.0.1:{self.tcp_port}",
                    "mcp": f"127.0.0.1:{self.http_port}",
                    "dev_tools": False,
                    "debug_artifacts": False,
                    "dump_artifacts": False,
                    "dialog_trace": False,
                    **self.quality,
                },
            )
            self.desktop = win32service.CreateDesktop(self.desktop_name, 0, win32con.GENERIC_ALL, None)
            self.job = win32job.CreateJobObject(None, "Local\\VRoidMCPBridgeJob_" + uuid.uuid4().hex)
            limits = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, limits)
            si = win32process.STARTUPINFO()
            si.lpDesktop = "winsta0\\" + self.desktop_name
            si.dwFlags = win32con.STARTF_USESHOWWINDOW
            si.wShowWindow = win32con.SW_SHOWNOACTIVATE
            args = [str(EXE), "-logFile", str(self.folder / "studio.log")]
            if self.export_controls:
                require(
                    (INSTALL / "BepInEx/plugins/VroidMcpExportControls.dll").is_file(),
                    "EXPORT_CONTROLS_MISSING",
                    "Build the private export controls",
                    "unsupported",
                )
                args.extend(["-vroidMcpJob", str(self.folder)])
            command = subprocess.list2cmdline(args)
            self.process, thread, self.pid, _ = win32process.CreateProcess(
                str(EXE),
                command,
                None,
                None,
                False,
                win32con.CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW,
                None,
                str(INSTALL),
                si,
            )
            try:
                win32job.AssignProcessToJobObject(self.job, self.process)
                win32process.ResumeThread(thread)
            finally:
                thread.Close()
            process = psutil.Process(self.pid)
            deadline = time.monotonic() + (300 if self.commissioning else 75)
            last = ""
            while time.monotonic() < deadline:
                require(
                    win32event.WaitForSingleObject(self.process, 0) == 258,
                    "BRIDGE_EXITED",
                    "Private editor exited during startup",
                )
                try:
                    # The companion TCP listener must belong to our child (Windows HTTP.sys owns the HTTP listener).
                    if (
                        any(
                            c.status == psutil.CONN_LISTEN
                            and c.laddr.ip == "127.0.0.1"
                            and c.laddr.port == self.tcp_port
                            for c in process.net_connections(kind="tcp")
                        )
                        and self._window()
                    ):
                        self.server_info = self.rpc(
                            "initialize",
                            {
                                "protocolVersion": "2025-11-25",
                                "capabilities": {},
                                "clientInfo": {"name": "vroid-studio", "version": ADAPTER_VERSION},
                            },
                            timeout=3,
                        )
                        require(
                            self.server_info.get("serverInfo", {}).get("name") == "vroid-studio-mcp",
                            "BRIDGE_IDENTITY_MISMATCH",
                            "Unexpected private server identity",
                            "conflict",
                        )
                        self.rpc("notifications/initialized", {}, timeout=3, notification=True)
                        self.minimize()
                        return self
                except (OSError, ValueError, Fault) as e:
                    if isinstance(e, Fault) and e.reason != "BRIDGE_TRANSPORT_FAILED":
                        raise
                    last = str(e)[:200]
                time.sleep(0.4)
            raise Fault(
                "BRIDGE_START_TIMEOUT",
                "Private editor did not expose its bridge. " + last,
                log=str(self.folder / "studio.log"),
            )
        except BaseException:
            self.close()
            raise

    def reset_document(self):
        if self.document is not None:
            self.call("main_menu")
            self.document = None
        self.loaded_sha = self.opened_sha = self.eye_category = None
        self.section = None
        self.catalog_cache.clear()
        self.touched = False

    def open(self, path, *, force=False):
        digest = file_sha(path)
        if (
            not force
            and self.document
            and self.loaded_sha == digest
            and not self.touched
            and self.document.is_file()
        ):
            return self.document
        self.reset_document()
        shadow = self.process_folder / (uid("document") + ".vroid")
        verified_copy(path, shadow, digest)
        self.recent.add(shadow)
        resolved = self.call("open", {"path": str(shadow)})
        require(
            isinstance(resolved, str) and Path(resolved).resolve() == shadow,
            "BRIDGE_OPEN_MISMATCH",
            str(resolved),
        )
        self.document = shadow
        self.loaded_sha = digest
        self.opened_sha = digest
        self.touched = False
        self.eye_category = None
        st = self.call("state")
        self.section = st.get("section")
        require(
            st.get("ready") and st.get("in_edit") and not st.get("updating"),
            "BRIDGE_DOCUMENT_NOT_READY",
            str(st),
        )
        # Unity can replace or restore the splash window when the first document becomes ready.
        self.minimize()
        return shadow

    def save_as(self):
        target = self.folder / (uid("native-save") + ".vroid")
        require(not target.exists(), "TARGET_EXISTS", str(target), "conflict")
        self.recent.add(target)
        saved = self.call("save", {"path": str(target)})
        require(
            isinstance(saved, str) and Path(saved).resolve() == target and target.is_file(),
            "BRIDGE_SAVE_MISMATCH",
            "Native save did not return the new destination",
        )
        self.document = target
        self.loaded_sha = file_sha(target)
        self.opened_sha = None
        self.touched = False
        self.minimize()
        return target

    def new_model(self, body_type):
        require(body_type in ("female", "male"), "UNSUPPORTED_BODY_TYPE", str(body_type), "unsupported")
        self.reset_document()
        result = self.call("create", {"gender": body_type})
        require(
            result.get("gender") == body_type and self.call("state").get("ready"),
            "BRIDGE_CREATE_FAILED",
            str(result),
        )
        self.touched = True
        return self.save_as()

    def capture(self):
        import win32gui

        self.minimize()
        img = self.call("screenshot", {"mode": "inline"})
        require(
            isinstance(img, Image.Image) and img.width > 0 and img.height > 0,
            "BRIDGE_NO_PIXELS",
            "Missing native image",
        )
        require(
            win32gui.IsIconic(self.hwnd), "BRIDGE_WINDOW_RESTORED", "Private worker restored during capture"
        )
        return img

    def preview_control(self, action, **values):
        channel = self.process_folder / "export-form"
        require(
            self.export_controls and channel.is_dir(),
            "BRIDGE_CONTROL_UNAVAILABLE",
            "Build the private Studio companion for this operation",
            "unsupported",
        )
        rid = uuid.uuid4().hex
        write_json(channel / ("request-" + rid + ".json"), {"id": rid, "action": action, **values})
        response = channel / ("response-" + rid + ".json")
        deadline = time.monotonic() + 10
        while not response.is_file() and time.monotonic() < deadline:
            time.sleep(0.035)
        require(response.is_file(), "BRIDGE_CONTROL_FAILED", f"Studio control timed out: {action}")
        result = json.loads(response.read_text("utf8"))
        response.unlink()
        require(result.get("ok") and result.get("id") == rid, "BRIDGE_CONTROL_FAILED", str(result))
        return result["hit"]

    def change_quality(self, target):
        self.preview_control("set_quality", **target)
        # A sample count belongs to the RenderTexture descriptor. The native editor
        # recreates its preview targets when a document is next opened in this process.
        self.reset_document()
        self.quality = dict(target)

    def render_target(self):
        if getattr(self, "_legacy_controls", False):
            return None
        try:
            return json.loads(self.preview_control("preview_target"))
        except Fault as exc:
            if "Unknown export form action" not in str(exc):
                raise
            self._legacy_controls = True
            return None

    def eyes(self):
        if not self.eye_category:
            rows = self.call("categories", {"section": "Face"})["categories"]
            candidates = [
                r["name"]
                for r in rows
                if r["name"].casefold() in ("目セット", "eye sets", "eye set", "eyes sets")
            ]
            require(
                len(candidates) == 1,
                "BRIDGE_EYE_CATEGORY_UNAVAILABLE",
                "Cannot uniquely identify the native eye category",
                "unsupported",
            )
            self.eye_category = candidates[0]
        tab = self.call("enter", {"section": "Face", "category": self.eye_category, "view": "keep"})
        found = {}
        for name, native in EYE_KEYS.items():
            matches = [r for r in tab["parameters"] if r.get("key") == native and r.get("kind") == "combined"]
            require(len(matches) == 1, "BRIDGE_PARAMETER_UNAVAILABLE", native, "unsupported")
            row = matches[0]
            found[name] = {
                "value": float(row["value"]),
                "text": f"{row['value']:.3f}",
                "key": native,
                "path": row["path"],
                "label": row["label"],
                "min": row["min"],
                "max": row["max"],
                "source": "native editor parameter",
            }
        return found

    def parameters(self, section, category):
        tab = self.call("enter", {"section": section, "category": category, "view": "keep"})
        return [
            {**r, "section": section, "category": category, "address": r.get("key") or r["path"]}
            for group in ("parameters", "globals")
            for r in (tab.get(group) or [])
        ]

    def native_values(self, edits):
        tabs = {}
        result = []
        for e in edits:
            tab = e["section"], e["category"]
            if tab not in tabs:
                tabs[tab] = self.parameters(*tab)
            rows = [r for r in tabs[tab] if r["address"] == e["key"]]
            require(
                len(rows) == 1,
                "NATIVE_PARAMETER_CHANGED",
                "Query the native parameter catalog again",
                "conflict",
                section=tab[0],
                category=tab[1],
                key=e["key"],
            )
            result.append(rows[0])
        return result

    def verify_native(self, edits):
        result = self.native_values(edits)
        for e, r in zip(edits, result):
            expected = e["value"]
            matches = (
                isinstance(r["value"], str) and r["value"].lower() == expected.lower()
                if isinstance(expected, str)
                else abs(float(r["value"]) - expected) <= 0.00051
            )
            require(matches, "NATIVE_PARAMETER_READBACK_FAILED", e["key"], expected=expected, observed=r)
        return result

    def apply_native(self, edits, stop):
        require(1 <= len(edits) <= 32, "BAD_EDIT_COUNT", "Supply 1–32 native edits")
        before = self.native_values(edits)
        operations = []
        seen = set()
        for e, row in zip(edits, before):
            identity = (e["section"], row["address"])
            require(identity not in seen, "OVERLAPPING_EDIT", str(identity), "conflict")
            seen.add(identity)
            value = e["value"]
            if row["kind"] == "color":
                require(
                    isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value),
                    "BAD_COLOR",
                    "Supply a six-digit RGB hex color",
                )
            else:
                require(
                    row["kind"] in ("float", "combined")
                    and type(value) in (int, float)
                    and math.isfinite(value)
                    and row.get("min", -math.inf) <= value <= row.get("max", math.inf),
                    "OUT_OF_RANGE",
                    row["label"],
                )
            operations.append(
                {
                    "method": "set_param",
                    "arguments": {
                        "section": e["section"],
                        "category": e["category"],
                        "index": row["path"],
                        "value": str(value),
                    },
                }
            )
        self.touched = True
        stop()
        if len(operations) == 1:
            self.call("set_param", operations[0]["arguments"])
        else:
            result = self.call("batch", {"operations": operations})
            require(
                isinstance(result, list)
                and len(result) == len(operations)
                and all(r.get("ok") for r in result),
                "BRIDGE_BATCH_INCOMPLETE",
                str(result)[:500],
            )
        stop()
        return before, self.verify_native(edits)

    def presets(self, section, category):
        return self.call("presets", {"section": section, "category": category})

    def catalog(self, kind, section, category, digest, *, refresh=False):
        key = (kind, section, category, digest)
        hit = key in self.catalog_cache and not refresh
        if not hit:
            if kind == "editor_categories":
                rows = self.call("categories", {"section": section})["categories"]
            elif kind == "editor_parameters":
                rows = self.parameters(section, category)
            else:
                rows = preset_rows(self.presets(section, category), section, category, digest)
            self.catalog_cache[key] = rows
        return self.catalog_cache[key], hit

    def previews(self, method, args):
        blocks = self.blocks(method, {**args, "mode": "inline"})
        images = {}
        index = None
        for block in blocks:
            if block["type"] == "text":
                match = re.match(r"^\[(\d+)\] ", block["text"])
                index = int(match[1]) if match else None
            elif block["type"] == "image":
                require(
                    index is not None and index not in images and block["mimeType"] == "image/png",
                    "PREVIEW_ID_MISMATCH",
                    "Thumbnail is missing its native index",
                )
                with Image.open(io.BytesIO(base64.b64decode(block["data"], validate=True))) as im:
                    images[index] = im.convert("RGBA")
                index = None
        return images

    def verify_preset(self, expected):
        rows = self.presets(expected["section"], expected["category"])
        matched = [r for r in rows if all(r.get(k) == expected.get(k) for k in ("id", "kind", "name"))]
        if expected.get("kind") == "clear":
            tab = self.call(
                "enter", {"section": expected["section"], "category": expected["category"], "view": "keep"}
            )
            require(
                len(matched) == 1
                and not any(r.get("selected") for r in rows)
                and not tab.get("item")
                and not tab.get("parameters"),
                "NATIVE_CLEAR_READBACK_FAILED",
                expected["category"],
                observed=tab,
            )
            return {**matched[0], "empty": True, "needs_preset": tab.get("needs_preset")}
        require(
            len(matched) == 1 and matched[0].get("selected") is True,
            "NATIVE_PRESET_READBACK_FAILED",
            expected["name"],
            observed=matched,
        )
        return matched[0]

    def set_eyes(self, values, stop):
        current = self.eyes()
        ops = []
        for key, value in values.items():
            row = current[key]
            require(row["min"] <= value <= row["max"], "OUT_OF_RANGE", key)
            ops.append(
                {
                    "method": "set_param",
                    "arguments": {
                        "section": "Face",
                        "category": self.eye_category,
                        "index": row["key"],
                        "value": str(float(value)),
                    },
                }
            )
        stop()
        if ops:
            self.touched = True
        if len(ops) > 1:
            results = self.call("batch", {"operations": ops})
            require(
                isinstance(results, list) and len(results) == len(ops) and all(r.get("ok") for r in results),
                "BRIDGE_BATCH_INCOMPLETE",
                str(results)[:450],
            )
        elif ops:
            self.call("set_param", ops[0]["arguments"])
        stop()
        panel = self.eyes()
        for k, value in values.items():
            require(
                abs(panel[k]["value"] - value) <= 0.00051,
                "BRIDGE_PARAMETER_READBACK_FAILED",
                k,
                requested=value,
                observed=panel[k],
            )
        return panel

    def frame(self, framing=None):
        framing = framing or {}
        # Studio allocates different viewport sizes for the clothing and face
        # panels. Select the same panel before a locked or repeatable capture.
        if self.section != "Face":
            self.call("categories", {"section": "Face"})
        # Pan and zoom are incremental upstream. Start every replayable view at
        # the same native baseline, including its projection.
        self.call("camera", {"action": "reset"})
        camera = self.call(
            "camera",
            {
                "action": "frame",
                "region": framing.get("region", "face"),
                "angle": framing.get("angle", "front"),
            },
        )
        if "projection" in framing and camera.get("projection") != framing["projection"]:
            camera = self.call("camera", {"action": "projection"})
            require(
                camera.get("projection") == framing["projection"], "CAMERA_PROJECTION_FAILED", str(camera)
            )
        for action in ("angles", "zoom", "pan"):
            if action in framing:
                v = framing[action]
                args = {"value": v} if action == "zoom" else {"x": v[0], "y": v[1]}
                camera = self.call("camera", {"action": action, **args})
        return camera, self.capture()

    def close(self):
        import win32api, win32event

        try:
            if self.process and win32event.WaitForSingleObject(self.process, 0) == 258:
                with contextlib.suppress(Exception):
                    win32api.TerminateProcess(self.process, 0)
                win32event.WaitForSingleObject(self.process, 8000)
        finally:
            for attr in ("process", "job"):
                handle = getattr(self, attr)
                if handle:
                    handle.Close()
                    setattr(self, attr, None)
            if self.desktop:
                self.desktop.CloseDesktop()
                self.desktop = None
            if self.recent is not None:
                with contextlib.suppress(Exception):
                    write_json(self.process_folder / "recent-cleanup.json", self.recent.restore())
                self.recent = None
            if self.mutex:
                self.mutex.Close()
                self.mutex = None

    def record_failure(self, error):
        if error is not None:
            with contextlib.suppress(Exception):
                write_json(
                    self.folder / "failure.json",
                    {
                        "reason": getattr(error, "reason", type(error).__name__),
                        "message": str(error)[:600],
                        "tool": self.last_tool,
                        "process_log": str(self.process_folder / "studio.log"),
                        "worker_pid": self.pid,
                    },
                )
                if isinstance(error, Fault):
                    error.details.setdefault("bridge_evidence", str(self.folder))

    def __exit__(self, *exc):
        self.record_failure(exc[1])
        self.close()
