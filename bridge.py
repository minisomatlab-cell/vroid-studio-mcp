"""Resident private-desktop VRoid Studio bridge for vroid-mcp-lite v2.0.

Runs VRoid Studio inside a hidden Win32 private desktop (minimized, JobObject-owned),
so it never steals focus or disturbs the user's interactive desktop.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

from PIL import Image

DEFAULT_STUDIO_CANDIDATES = (
    Path(r"D:\youxi\zjs\vroid-studio-mcp\.runtime\Studio-2.16.0"),
    Path(__file__).resolve().parent / ".studio",
)

SECTION_ALIASES = {
    "face": "Face",
    "顔": "Face",
    "hair": "Hairstyle",
    "hairstyle": "Hairstyle",
    "髪": "Hairstyle",
    "髪型": "Hairstyle",
    "body": "Body",
    "体型": "Body",
    "outfit": "Outfit",
    "clothing": "Outfit",
    "clothes": "Outfit",
    "衣装": "Outfit",
}

CATEGORY_ALIASES = {
    "face sets": ("face sets", "face", "face outline", "faceoutline", "outline", "jaw", "chin", "顔セット"),
    "eye sets": ("eye sets", "eyes sets", "eye set", "eyes", "eye", "目セット"),
    "eyebrows": ("eyebrows", "brows", "eyebrow", "まゆげ", "まゆ", "眉"),
    "eyelids": ("eyelids", "eyelid", "まぶた"),
    "eyelashes": ("eyelashes", "eyelash", "lashes", "まつげ"),
    "eyeliner": ("eyeliner", "eyeline", "アイライン"),
    "irises": ("irises", "iris", "pupils", "瞳"),
    "eye highlights": ("eye highlights", "highlights", "瞳のハイライト", "ハイライト"),
    "scleras": ("scleras", "sclera", "whites", "白目"),
    "nose": ("nose", "鼻"),
    "mouth": ("mouth", "口"),
    "mouth inside": ("mouth inside", "口内"),
    "lips": ("lips", "lip", "lipstick", "口紅", "リップ"),
    "cheeks": ("cheeks", "cheek", "blush", "チーク"),
    "face paint": ("face paint", "makeup", "フェイスペイント"),
    "skin": ("skin", "肌"),
    "expressions": ("expressions", "expression", "表情編集"),
    "hairstyle sets": ("hairstyle sets", "髪型セット"),
    "front": ("front", "bangs", "前髪"),
    "back": ("back", "後髪", "後ろ髪"),
    "overall hair": ("overall hair", "overall", "全体髪"),
    "side": ("side", "横髪"),
    "extensions": ("extensions", "エクステ"),
    "ahoge": ("ahoge", "アホ毛"),
    "extra": ("extra", "付け髪"),
    "base hair": ("base hair", "ベースヘア"),
    "body": ("body", "体型"),
    "whole sets": ("whole sets", "full sets", "outfit sets", "衣装セット"),
    "tops": ("tops", "top", "トップス"),
    "bottoms": ("bottoms", "bottom", "ボトムス"),
    "dresses": ("dresses", "dress", "onepiece", "ワンピース"),
    "inner top": ("inner top", "インナートップス"),
    "inner bottom": ("inner bottom", "インナーボトムス"),
    "neck accessories": ("neck accessories", "neck", "首飾り"),
    "arm accessories": ("arm accessories", "arm", "腕飾り"),
    "socks": ("socks", "靴下"),
    "shoes": ("shoes", "靴"),
}


def resolve_studio_dir() -> Path:
    env = os.environ.get("VROID_LITE_STUDIO_DIR")
    if env:
        p = Path(env).expanduser().resolve()
        if (p / "VRoidStudio.exe").is_file():
            return p
        raise FileNotFoundError(f"VROID_LITE_STUDIO_DIR does not contain VRoidStudio.exe: {p}")
    for cand in DEFAULT_STUDIO_CANDIDATES:
        if (cand / "VRoidStudio.exe").is_file():
            return cand.resolve()
    raise FileNotFoundError(
        "No BepInEx-enabled VRoid Studio directory found. Set VROID_LITE_STUDIO_DIR or run setup.ps1."
    )


def _free_ports(count: int = 3) -> list[int]:
    socks = []
    ports = []
    try:
        for _ in range(count):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            socks.append(s)
            ports.append(s.getsockname()[1])
        return ports
    finally:
        for s in socks:
            s.close()


class BridgeError(RuntimeError):
    pass


class StudioBridge:
    """Single resident background VRoid Studio instance with session memory for views/baselines/anchors/branches."""

    def __init__(self, studio_dir: Path | None = None, idle_timeout_s: int | None = None):
        self.studio_dir = studio_dir or resolve_studio_dir()
        self.exe = self.studio_dir / "VRoidStudio.exe"
        self.plugin = self.studio_dir / "BepInEx/plugins/VroidStudioMcp.dll"
        self.companion = self.studio_dir / "BepInEx/plugins/VroidLiteCompanion.dll"
        self.servers_cfg = self.studio_dir / "BepInEx/config/com.kokokoshka.vroidstudiomcp.servers.json"
        self.branch_dir = Path(
            os.environ.get("VROID_LITE_BRANCH_DIR") or (Path(__file__).resolve().parent / ".branches")
        ).resolve()

        self.idle_timeout_s = int(
            idle_timeout_s if idle_timeout_s is not None else os.environ.get("VROID_LITE_IDLE_SEC", "300")
        )
        self.lock = threading.RLock()
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        self.desktop = None
        self.desktop_name: str | None = None
        self.job = None
        self.process = None
        self.pid: int = 0
        self.hwnd: int | None = None
        self.tcp_port = self.mcp_port = self.lite_port = 0
        self.mcp_url = self.lite_url = ""
        self.protocol_version = "2025-06-18"
        self.req_id = 0

        self.temp_dir: Path | None = None
        self.current_path: Path | None = None
        self.working_path: Path | None = None
        self.in_edit: bool = False
        self.dirty: bool = False
        self.quality = {"render_scale": 1.0, "msaa_samples": 2}
        self.cache: dict[tuple, object] = {}
        self.last_use = 0.0
        self._recent_owned: set[str] = set()

        # Lightweight in-memory UX state (survives edits, zero disk bloat)
        self.locked_view: dict | None = None
        self.baselines: dict[str, dict] = {}       # name -> {image: Image, meta: dict, pupils: ...}
        self.pose_baselines: dict[str, dict] = {}  # name -> {poses: [...], frames: [(label, Image), ...]}
        self.landmark_sets: dict[str, dict] = {}   # name -> {anchors: {...}, base_points: {...}, d0: float, ...}

    def _is_alive(self) -> bool:
        if not self.process:
            return False
        import win32event

        return win32event.WaitForSingleObject(self.process, 0) == 258

    def status_dict(self) -> dict:
        with self.lock:
            alive = self._is_alive()
            return {
                "running": alive,
                "pid": self.pid if alive else None,
                "studio_dir": str(self.studio_dir),
                "companion_installed": self.companion.is_file(),
                "current_path": str(self.current_path) if self.current_path else None,
                "in_edit": self.in_edit if alive else False,
                "dirty": self.dirty if alive else False,
                "quality": dict(self.quality),
                "idle_timeout_s": self.idle_timeout_s,
                "locked_view": self.locked_view,
                "saved_baselines": list(self.baselines.keys()),
                "saved_pose_baselines": list(self.pose_baselines.keys()),
                "saved_landmark_sets": list(self.landmark_sets.keys()),
            }

    def set_idle_timeout(self, seconds: int) -> None:
        with self.lock:
            if not (10 <= int(seconds) <= 86400):
                raise BridgeError("idle_timeout_s must be between 10 and 86400")
            self.idle_timeout_s = int(seconds)
            self.last_use = time.monotonic()

    def ensure_started(self) -> None:
        with self.lock:
            if self._is_alive():
                self.last_use = time.monotonic()
                return
            self.close()
            self._start()

    def _find_window(self) -> int | None:
        import win32gui, win32process

        if not self.desktop:
            return None
        wins = [
            hwnd
            for hwnd in self.desktop.EnumDesktopWindows()
            if win32process.GetWindowThreadProcessId(hwnd)[1] == self.pid
            and win32gui.GetClassName(hwnd) == "UnityWndClass"
        ]
        return wins[0] if wins else None

    def _size_hidden_window(self, width: int = 1600, height: int = 1000) -> None:
        """Keep the window at a clean desktop resolution inside our isolated private Win32 desktop.
        Because the private desktop is completely invisible on the user's interactive desktop,
        we do NOT minimize it (minimizing shrinks Unity's 3D preview RenderTexture to ~136px wide)."""
        import ctypes, win32con

        hwnd = self._find_window()
        if not hwnd:
            return
        self.hwnd = hwnd
        # Resize without activating (SWP_NOZORDER=0x0004 | SWP_NOACTIVATE=0x0010 | SWP_SHOWWINDOW=0x0040)
        ctypes.windll.user32.SetWindowPos(
            ctypes.c_void_p(int(hwnd)),
            ctypes.c_void_p(0),
            0,
            0,
            int(width),
            int(height),
            0x0004 | 0x0010 | 0x0040,
        )
        ctypes.windll.user32.ShowWindowAsync(ctypes.c_void_p(int(hwnd)), win32con.SW_SHOWNOACTIVATE)

    def _start(self) -> None:
        import psutil, win32con, win32event, win32job, win32process, win32service

        if not self.exe.is_file():
            raise BridgeError(f"VRoidStudio.exe not found at {self.exe}")
        if not self.plugin.is_file():
            raise BridgeError(f"VroidStudioMcp.dll not found at {self.plugin}")

        self.temp_dir = Path(tempfile.mkdtemp(prefix="vroid-lite-"))
        self.tcp_port, self.mcp_port, self.lite_port = _free_ports(3)
        self.mcp_url = f"http://127.0.0.1:{self.mcp_port}/mcp"
        self.lite_url = f"http://127.0.0.1:{self.lite_port}"

        self.servers_cfg.parent.mkdir(parents=True, exist_ok=True)
        self.servers_cfg.write_text(
            json.dumps(
                {
                    "enabled": True,
                    "tcp": f"127.0.0.1:{self.tcp_port}",
                    "mcp": f"127.0.0.1:{self.mcp_port}",
                    "dev_tools": False,
                    "debug_artifacts": False,
                    "dump_artifacts": False,
                    "dialog_trace": False,
                    "max_batch_ops": 200,
                    "render_scale": self.quality["render_scale"],
                    "msaa_samples": self.quality["msaa_samples"],
                    "aniso_filtering": True,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        self.desktop_name = "VRoidLite_" + uuid.uuid4().hex
        self.desktop = win32service.CreateDesktop(self.desktop_name, 0, win32con.GENERIC_ALL, None)
        self.job = win32job.CreateJobObject(None, "Local\\VRoidLiteJob_" + uuid.uuid4().hex)
        limits = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, limits)

        si = win32process.STARTUPINFO()
        si.lpDesktop = "winsta0\\" + self.desktop_name
        si.dwFlags = win32con.STARTF_USESHOWWINDOW
        si.wShowWindow = win32con.SW_SHOWNOACTIVATE

        args = [
            str(self.exe),
            "-logFile",
            str(self.temp_dir / "studio.log"),
            "-vroidLitePort",
            str(self.lite_port),
        ]
        cmd = subprocess.list2cmdline(args)
        try:
            self.process, thread, self.pid, _ = win32process.CreateProcess(
                str(self.exe),
                cmd,
                None,
                None,
                False,
                win32con.CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW,
                None,
                str(self.studio_dir),
                si,
            )
            try:
                win32job.AssignProcessToJobObject(self.job, self.process)
                win32process.ResumeThread(thread)
            finally:
                thread.Close()

            proc = psutil.Process(self.pid)
            deadline = time.monotonic() + 90.0
            last_err = ""
            while time.monotonic() < deadline:
                if win32event.WaitForSingleObject(self.process, 0) != 258:
                    raise BridgeError(f"VRoid Studio exited during startup (log: {self.temp_dir / 'studio.log'})")
                try:
                    listening = any(
                        c.status == psutil.CONN_LISTEN
                        and c.laddr.ip == "127.0.0.1"
                        and c.laddr.port == self.tcp_port
                        for c in proc.net_connections(kind="tcp")
                    )
                    if listening and self._find_window():
                        info = self._mcp_rpc(
                            "initialize",
                            {
                                "protocolVersion": "2025-06-18",
                                "capabilities": {},
                                "clientInfo": {"name": "vroid-mcp-lite", "version": "2.0.0"},
                            },
                            timeout=3.0,
                        )
                        self.protocol_version = info.get("protocolVersion", "2025-06-18")
                        self._mcp_rpc("notifications/initialized", {}, timeout=3.0, notification=True)
                        self._size_hidden_window(1600, 1000)
                        self.last_use = time.monotonic()
                        self.in_edit = False
                        self.dirty = False
                        self.current_path = None
                        self.working_path = None
                        self.cache.clear()
                        threading.Thread(
                            target=self._idle_reaper,
                            args=(self.pid,),
                            name="vroid-lite-reaper",
                            daemon=True,
                        ).start()
                        return
                except Exception as exc:
                    last_err = str(exc)[:200]
                time.sleep(0.35)
            raise BridgeError(f"Timed out waiting for VRoid Studio bridge: {last_err}")
        except BaseException:
            self.close()
            raise

    def _idle_reaper(self, pid: int) -> None:
        while True:
            time.sleep(2.0)
            with self.lock:
                if self.pid != pid or not self._is_alive():
                    return
                if time.monotonic() - self.last_use >= self.idle_timeout_s:
                    self.close()
                    return

    def close(self) -> None:
        with self.lock:
            import win32api, win32event

            try:
                if self.process and win32event.WaitForSingleObject(self.process, 0) == 258:
                    with contextlib.suppress(Exception):
                        win32api.TerminateProcess(self.process, 0)
                    win32event.WaitForSingleObject(self.process, 6000)
            finally:
                for attr in ("process", "job"):
                    h = getattr(self, attr, None)
                    if h:
                        with contextlib.suppress(Exception):
                            h.Close()
                        setattr(self, attr, None)
                if self.desktop:
                    with contextlib.suppress(Exception):
                        self.desktop.CloseDesktop()
                    self.desktop = None
                self._clean_recent_temp_entries()
                if self.temp_dir and self.temp_dir.exists():
                    shutil.rmtree(self.temp_dir, ignore_errors=True)
                self.temp_dir = None
                self.pid = 0
                self.hwnd = None
                self.in_edit = False
                self.dirty = False
                self.current_path = None
                self.working_path = None
                self.cache.clear()

    def _clean_recent_temp_entries(self) -> None:
        if not self._recent_owned:
            return
        owned = set(self._recent_owned)
        self._recent_owned.clear()
        hist = Path.home() / "AppData/LocalLow/pixiv/VRoid Studio/file_access_history.json"
        if not hist.is_file():
            return
        with contextlib.suppress(Exception):
            raw = hist.read_bytes()
            has_bom = raw.startswith(b"\xef\xbb\xbf")
            obj = json.loads(raw.decode("utf-8-sig"))
            paths = obj.get("Paths")
            if isinstance(paths, list):
                kept = [p for p in paths if os.path.normcase(os.path.normpath(p)) not in owned]
                if len(kept) != len(paths):
                    obj["Paths"] = kept
                    out = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
                    if has_bom:
                        out = b"\xef\xbb\xbf" + out
                    hist.write_bytes(out)

    # ---------- Upstream MCP HTTP RPC ----------

    def _mcp_rpc(self, method: str, params: dict, *, timeout: float = 90.0, notification: bool = False):
        self.req_id += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            payload["id"] = self.req_id
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol_version,
        }
        req = urllib.request.Request(
            self.mcp_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with self.http.open(req, timeout=timeout) as resp:
                if notification:
                    resp.read()
                    return None
                data = json.load(resp)
        except Exception as exc:
            raise BridgeError(f"Studio MCP transport error on {method}: {exc}") from exc
        if "error" in data:
            raise BridgeError(f"Studio MCP error on {method}: {data['error']}")
        return data.get("result")

    def mcp_blocks(self, tool_name: str, arguments: dict | None = None, *, timeout: float = 120.0) -> list[dict]:
        with self.lock:
            self.ensure_started()
            res = self._mcp_rpc(
                "tools/call",
                {"name": tool_name, "arguments": arguments or {}},
                timeout=timeout,
            )
            self.last_use = time.monotonic()
            blocks = res.get("content", [])
            if res.get("isError"):
                msg = next((b.get("text", "") for b in blocks if b.get("type") == "text"), "unknown error")
                raise BridgeError(f"{tool_name}: {msg}")
            return blocks

    def mcp_call(self, tool_name: str, arguments: dict | None = None, *, timeout: float = 120.0):
        blocks = self.mcp_blocks(tool_name, arguments, timeout=timeout)
        for b in blocks:
            if b.get("type") == "image":
                with Image.open(io.BytesIO(base64.b64decode(b["data"]))) as im:
                    return im.convert("RGB")
        txt = next((b.get("text", "") for b in blocks if b.get("type") == "text"), "")
        try:
            return json.loads(txt)
        except ValueError:
            return txt

    # ---------- Companion HTTP RPC ----------

    def companion_call(self, endpoint: str, payload: dict | None = None, *, timeout: float = 45.0):
        with self.lock:
            self.ensure_started()
            if not self.companion.is_file():
                raise BridgeError(
                    f"VroidLiteCompanion.dll not installed in {self.companion.parent}. Run `python build_companion.py` first."
                )
            url = f"{self.lite_url}/{endpoint.lstrip('/')}"
            body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with self.http.open(req, timeout=timeout) as resp:
                    data = json.load(resp)
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", errors="replace")
                try:
                    err = json.loads(raw).get("error", raw)
                except ValueError:
                    err = raw
                raise BridgeError(f"companion/{endpoint}: {err}") from exc
            except Exception as exc:
                raise BridgeError(f"companion/{endpoint} unreachable: {exc}") from exc
            self.last_use = time.monotonic()
            if not data.get("ok"):
                raise BridgeError(f"companion/{endpoint}: {data.get('error', 'failed')}")
            return data.get("result")

    # ---------- High-level helpers ----------

    def invalidate_cache(self, section: str | None = None) -> None:
        if section is None:
            self.cache.clear()
        else:
            for k in [k for k in self.cache if len(k) >= 2 and k[1] == section]:
                self.cache.pop(k, None)

    def require_model(self) -> None:
        if not self.in_edit:
            st = self.mcp_call("state")
            if st.get("in_edit"):
                self.in_edit = True
            else:
                raise BridgeError("No model is currently open. Call `project(action='open', path=...)` or `project(action='new', gender='female')` first.")

    def open_model(self, path: str | Path, *, track_as_current: bool = True, is_temp: bool = False) -> Path:
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise BridgeError(f"File not found: {p}")
        with self.lock:
            self.ensure_started()
            st = self.mcp_call("state")
            if st.get("in_edit"):
                self.mcp_call("main_menu")
            if is_temp:
                self._recent_owned.add(os.path.normcase(os.path.normpath(str(p))))
            self.mcp_call("open", {"path": str(p)}, timeout=90.0)
            self._size_hidden_window()
            self.in_edit = True
            self.dirty = False
            self.working_path = p
            if track_as_current:
                self.current_path = p
            self.cache.clear()
            return p

    def new_model(self, gender: str = "female") -> dict:
        g = gender.strip().lower()
        if g not in ("female", "male"):
            raise BridgeError("gender must be 'female' or 'male'")
        with self.lock:
            self.ensure_started()
            st = self.mcp_call("state")
            if st.get("in_edit"):
                self.mcp_call("main_menu")
            res = self.mcp_call("create", {"gender": g}, timeout=90.0)
            self._size_hidden_window()
            self.in_edit = True
            self.dirty = True
            self.current_path = None
            self.working_path = None
            self.cache.clear()
            return res

    def save_model(self, path: str | Path | None = None, *, is_temp: bool = False) -> Path:
        with self.lock:
            self.require_model()
            if path:
                target = Path(path).expanduser().resolve()
                target.parent.mkdir(parents=True, exist_ok=True)
                if is_temp:
                    self._recent_owned.add(os.path.normcase(os.path.normpath(str(target))))
                self.mcp_call("save", {"path": str(target)}, timeout=60.0)
                if not is_temp:
                    self.current_path = target
                    self.dirty = False
                self.working_path = target
                self._size_hidden_window()
                return target
            if not self.current_path:
                raise BridgeError("Model has no file path yet (created via `new`). Provide `path` to save.")
            self.mcp_call("save", {"path": str(self.current_path)}, timeout=60.0)
            self.working_path = self.current_path
            self.dirty = False
            self._size_hidden_window()
            return self.current_path

    def ensure_disk_snapshot(self) -> Path:
        with self.lock:
            self.require_model()
            if not self.dirty and self.working_path and self.working_path.is_file():
                return self.working_path
            assert self.temp_dir is not None
            snap = self.temp_dir / f"work-{uuid.uuid4().hex[:10]}.vroid"
            return self.save_model(snap, is_temp=True)

    def resolve_section(self, name: str) -> str:
        key = name.strip().casefold()
        if key in SECTION_ALIASES:
            return SECTION_ALIASES[key]
        raise BridgeError(f"Unknown section '{name}'. Use one of: Face, Hairstyle, Body, Outfit.")

    def get_categories(self, section: str, *, refresh: bool = False) -> list[dict]:
        sec = self.resolve_section(section)
        key = ("categories", sec)
        if refresh or key not in self.cache:
            self.require_model()
            res = self.mcp_call("categories", {"section": sec})
            self.cache[key] = res.get("categories", [])
        return self.cache[key]

    def resolve_category(self, section: str, category: str, *, refresh: bool = False) -> tuple[str, str]:
        sec = self.resolve_section(section)
        cats = self.get_categories(sec, refresh=refresh)
        names = [c["name"] for c in cats]
        raw = category.strip()
        low = raw.casefold()

        for n in names:
            if n.casefold() == low:
                return sec, n
        for alias_group in CATEGORY_ALIASES.values():
            if low in alias_group:
                for n in names:
                    if n.casefold() in alias_group:
                        return sec, n
        subs = [n for n in names if low in n.casefold()]
        if len(subs) == 1:
            return sec, subs[0]
        raise BridgeError(f"Category '{category}' not found in {sec}. Available: {names}")

    def get_tab(self, section: str, category: str, *, refresh: bool = False) -> tuple[str, str, dict]:
        sec, cat = self.resolve_category(section, category, refresh=refresh)
        key = ("tab", sec, cat)
        if refresh or key not in self.cache:
            self.require_model()
            self.cache[key] = self.mcp_call("enter", {"section": sec, "category": cat, "view": "keep"})
        return sec, cat, self.cache[key]

    def get_presets(self, section: str, category: str, *, source: str = "all", refresh: bool = False) -> tuple[str, str, list[dict]]:
        sec, cat = self.resolve_category(section, category, refresh=refresh)
        key = ("presets", sec, cat, source)
        if refresh or key not in self.cache:
            self.require_model()
            self.cache[key] = self.mcp_call("presets", {"section": sec, "category": cat, "source": source})
        return sec, cat, self.cache[key]

    def set_quality(self, render_scale: float | None = None, msaa_samples: int | None = None) -> dict:
        with self.lock:
            target = {
                "render_scale": float(render_scale if render_scale is not None else self.quality["render_scale"]),
                "msaa_samples": int(msaa_samples if msaa_samples is not None else self.quality["msaa_samples"]),
            }
            if target == self.quality:
                return dict(self.quality)
            if not self._is_alive():
                self.quality = target
                return dict(self.quality)
            self.companion_call("quality", target)
            self.quality = target
            if self.in_edit:
                snap = self.ensure_disk_snapshot()
                was_dirty = self.dirty
                orig_path = self.current_path
                self.open_model(snap, track_as_current=False, is_temp=True)
                self.current_path = orig_path
                self.dirty = was_dirty
            return dict(self.quality)

    def apply_camera_spec(self, spec: dict) -> dict:
        """Apply a deterministic camera/light/pose lock spec."""
        self.require_model()
        cam_state = None
        if spec.get("reset", True):
            cam_state = self.mcp_call("camera", {"action": "reset"})
        if spec.get("region"):
            cam_state = self.mcp_call(
                "camera", {"action": "frame", "region": spec["region"], "angle": spec.get("angle", "front")}
            )
        if spec.get("projection"):
            proj = spec["projection"]
            if proj == "toggle":
                cam_state = self.mcp_call("camera", {"action": "projection"})
            else:
                cur = cam_state or self.mcp_call("camera", {"action": "probe"})
                if cur.get("projection") != proj:
                    cam_state = self.mcp_call("camera", {"action": "projection"})
                else:
                    cam_state = cur
        if spec.get("angles"):
            cam_state = self.mcp_call("camera", {"action": "angles", "x": float(spec["angles"][0]), "y": float(spec["angles"][1])})
        if spec.get("zoom") is not None:
            cam_state = self.mcp_call("camera", {"action": "zoom", "value": float(spec["zoom"])})
        if spec.get("pan"):
            cam_state = self.mcp_call("camera", {"action": "pan", "x": float(spec["pan"][0]), "y": float(spec["pan"][1])})
        if spec.get("light"):
            self.companion_call("light", spec["light"])
        if cam_state is None:
            cam_state = self.mcp_call("camera", {"action": "probe"})
        return cam_state

    def screenshot(self) -> Image.Image:
        with self.lock:
            self.require_model()
            self._size_hidden_window()
            im = self.mcp_call("screenshot", {"mode": "inline"})
            if not isinstance(im, Image.Image):
                raise BridgeError("screenshot did not return an image")
            return im

    def preset_thumbnails(self, section: str, category: str, indexes: list[int]) -> dict[int, Image.Image]:
        images: dict[int, Image.Image] = {}
        for i in range(0, len(indexes), 12):
            chunk = indexes[i : i + 12]
            blocks = self.mcp_blocks(
                "preset_preview_list",
                {"section": section, "category": category, "indexes": chunk, "mode": "inline"},
                timeout=120.0,
            )
            cur_idx = None
            for b in blocks:
                if b.get("type") == "text":
                    m = re.match(r"^\[(\d+)\]\s+", b.get("text", ""))
                    cur_idx = int(m.group(1)) if m else None
                elif b.get("type") == "image" and cur_idx is not None:
                    with Image.open(io.BytesIO(base64.b64decode(b["data"]))) as im:
                        images[cur_idx] = im.convert("RGBA")
                    cur_idx = None
        return images
