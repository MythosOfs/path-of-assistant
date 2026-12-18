"""Path of Assistant — ToS-Safe Windows In-Game Overlay Runner (WebView2).

100% Terms-of-Service compliant:
- Never modifies Path of Exile 2 game files
- Never reads game process memory or injects DLLs
- Never automates gameplay or sends game inputs
- Uses standard Windows Borderless-Windowed always-on-top WebView2, standard
  RegisterHotKey desktop shortcuts, clipboard text parsing on Ctrl+C, and
  read-only tailing of PoE 2's logs/Client.txt.

Run directly:
    python backend/overlay_app.py

On Linux this entry point hands over to backend/overlay_linux.py (see docs/linux.md).
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

# Ensure `app.*` imports resolve when executed from repo root or backend/
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.item_parser import is_poe_item_text  # noqa: E402

LOG_PATH = BACKEND_DIR / "data" / "overlay.log"
POSITIONS_PATH = BACKEND_DIR / "data" / "overlay_positions.json"
SETTINGS_PATH = BACKEND_DIR / "data" / "overlay_settings.json"

logger = logging.getLogger("poe2.overlay")


def _configure_logging() -> None:
    """Set up file + stderr logging. Called from main() only, so importing this module never truncates the log."""
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [overlay] %(levelname)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stderr),
            logging.FileHandler(str(LOG_PATH), encoding="utf-8", mode="w"),
        ],
    )

IS_WINDOWS = sys.platform == "win32"

# Win32 constants
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
LWA_ALPHA = 0x00000002

HWND_TOPMOST = wt.HWND(-1)
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_FRAMECHANGED = 0x0020

SW_SHOWNOACTIVATE = 4

WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000

VK_OEM_3 = 0xC0  # " key on Turkish Q keyboard (` / ~ key on US keyboard, left of 1)

HOTKEY_TOGGLE_DRAWER = 1  # the drawer toggle — the overlay's only global hotkey

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
HOTKEY_MOD_MASK = MOD_ALT | MOD_CONTROL | MOD_SHIFT

# A hotkey is (virtual-key code, MOD_* flags, label shown in the UI). Default: the " key left of 1.
Hotkey = tuple[int, int, str]
DEFAULT_HOTKEY: Hotkey = (VK_OEM_3, 0, '"')

# Keys that can't be the toggle: mouse buttons, bare modifiers / Windows keys, and Esc (the HUD's "back to mini").
_FORBIDDEN_HOTKEY_VKS = frozenset({0x01, 0x02, 0x04, 0x05, 0x06, 0x10, 0x11, 0x12, 0x14, 0x1B, 0x5B, 0x5C, 0x5D,
                                   0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5})
VK_C = 0x43

CF_UNICODETEXT = 13

OVERLAY_TITLE = "Path of Assistant Overlay"

MODE_GEOMETRY: dict[str, tuple[int, int]] = {
    "mini": (340, 38),
    "compare": (430, 460),
    "drawer": (450, 660),
}

# The hotkey is only held while the game or the overlay itself is in front, so the key types normally elsewhere.
# The game is recognised by its program (PathOfExile.exe, PathOfExileSteam.exe, PathOfExile_x64*.exe, ...), not by
# window title: a browser tab or video called "Path of Exile 2 ..." must not count as the game.
GAME_EXE_PREFIX = "pathofexile"
GAME_WINDOW_TITLE = "path of exile 2"
OWN_PID = os.getpid()

# PoE can write the clipboard more than once for a single Ctrl+C; ignore the same text inside this window.
CLIP_DEBOUNCE_SECONDS = 1.5

MONITOR_DEFAULTTONULL = 0


Anchor = tuple[int, int, str]  # (edge x, top y, "left" | "right")


def _anchor_from_rect(rect: tuple[int, int, int, int], work: tuple[int, int, int, int] | None) -> Anchor:
    """One shared anchor for every mode: the window's top edge plus whichever side edge faces the screen edge.

    On the right half of the monitor the right edge is kept, so a wider drawer grows leftwards under the
    Mini HUD instead of jumping elsewhere; on the left half the left edge is kept.
    """
    left, top, right, _bottom = rect
    if work is not None:
        mid = (work[0] + work[2]) // 2
        if (left + right) // 2 > mid:
            return (right, top, "right")
    return (left, top, "left")


def _origin_from_anchor(anchor: Anchor, size: tuple[int, int]) -> tuple[int, int]:
    x, y, side = anchor
    return (x - size[0], y) if side == "right" else (x, y)


def _resolve_position(
    saved: tuple[int, int] | None,
    size: tuple[int, int],
    work_rect: tuple[int, int, int, int] | None,
    default: tuple[int, int],
) -> tuple[int, int]:
    """Place the window at the user's saved point, kept inside the work area of the monitor it was saved on."""
    if saved is None or work_rect is None:
        return default
    left, top, right, bottom = work_rect
    w, h = size
    x = max(left, min(saved[0], right - w))
    y = max(top, min(saved[1], bottom - h))
    return (x, y)


def _load_anchor(path: Path) -> Anchor | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        x, y, side = raw["anchor"]
        if side not in ("left", "right"):
            return None
        return (int(x), int(y), side)
    except Exception:
        return None


def _save_anchor(path: Path, anchor: Anchor) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"anchor": list(anchor)}), encoding="utf-8")
    except Exception as exc:
        logger.debug("Could not save overlay position: %s", exc)


def _validate_hotkey(vk: Any, mods: Any, label: Any) -> Hotkey:
    """Normalise a hotkey chosen in the overlay settings; raises ValueError with a message the UI can show."""
    try:
        vk_i, mods_i = int(vk), int(mods)
    except (TypeError, ValueError):
        raise ValueError("Unrecognised key.") from None
    if not 0x01 <= vk_i <= 0xFE or vk_i in _FORBIDDEN_HOTKEY_VKS:
        raise ValueError("That key can't be used. Pick another one.")
    if mods_i & ~HOTKEY_MOD_MASK:
        raise ValueError("Only Ctrl, Alt and Shift can be combined with the key.")
    if vk_i == VK_C and mods_i == MOD_CONTROL:
        raise ValueError("Ctrl+C is how PoE 2 copies items. Pick another key.")
    text = str(label or "").strip()[:24] or f"Key {vk_i}"
    return (vk_i, mods_i, text)


def _load_hotkey(path: Path) -> Hotkey:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))["hotkey"]
        return _validate_hotkey(raw["vk"], raw.get("mods", 0), raw.get("label"))
    except Exception:
        return DEFAULT_HOTKEY


def _save_hotkey(path: Path, hotkey: Hotkey) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        vk, mods, label = hotkey
        data["hotkey"] = {"vk": vk, "mods": mods, "label": label}
        path.write_text(json.dumps(data), encoding="utf-8")
    except Exception as exc:
        logger.debug("Could not save overlay hotkey: %s", exc)


def _hotkey_payload(hotkey: Hotkey) -> dict[str, Any]:
    vk, mods, label = hotkey
    return {"vk": vk, "mods": mods, "label": label}


def _hotkey_allowed(title: str, exe: str, pid: int, own_pid: int = OWN_PID) -> bool:
    """True when the foreground window is PoE 2 or this overlay (the only places the drawer key may be swallowed)."""
    if pid and pid == own_pid:
        return True
    if exe:
        return exe.lower().startswith(GAME_EXE_PREFIX)
    # Program name unavailable (rare): fall back to the game's exact window title, never a substring.
    return title.strip().lower() == GAME_WINDOW_TITLE


def _is_new_clip(text: str, now: float, last_text: str, last_at: float) -> bool:
    return text != last_text or (now - last_at) >= CLIP_DEBOUNCE_SECONDS

# Properly typed 64-bit Win32 prototypes (critical: untyped ctypes truncates 64-bit HWND & HWND_TOPMOST!)
if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    _user32.FindWindowW.restype = wt.HWND

    _user32.IsWindow.argtypes = [wt.HWND]
    _user32.IsWindow.restype = wt.BOOL

    _user32.IsWindowVisible.argtypes = [wt.HWND]
    _user32.IsWindowVisible.restype = wt.BOOL

    _user32.IsIconic.argtypes = [wt.HWND]
    _user32.IsIconic.restype = wt.BOOL

    _user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = wt.LONG

    _user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    _user32.GetWindowRect.restype = wt.BOOL

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("rcMonitor", wt.RECT),
            ("rcWork", wt.RECT),
            ("dwFlags", wt.DWORD),
        ]

    _user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
    _user32.MonitorFromPoint.restype = wt.HMONITOR

    _user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
    _user32.GetMonitorInfoW.restype = wt.BOOL

    _user32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, wt.LONG]
    _user32.SetWindowLongW.restype = wt.LONG

    _user32.SetWindowPos.argtypes = [
        wt.HWND,
        wt.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wt.UINT,
    ]
    _user32.SetWindowPos.restype = wt.BOOL

    _user32.SetLayeredWindowAttributes.argtypes = [
        wt.HWND,
        wt.COLORREF,
        wt.BYTE,
        wt.DWORD,
    ]
    _user32.SetLayeredWindowAttributes.restype = wt.BOOL

    _user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wt.BOOL

    _user32.SetForegroundWindow.argtypes = [wt.HWND]
    _user32.SetForegroundWindow.restype = wt.BOOL

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wt.HWND

    _user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int

    _user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int

    _user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wt.DWORD

    _kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _kernel32.OpenProcess.restype = wt.HANDLE

    _kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wt.BOOL

    _kernel32.CloseHandle.argtypes = [wt.HANDLE]
    _kernel32.CloseHandle.restype = wt.BOOL

    _user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
    _user32.SystemParametersInfoW.restype = wt.BOOL

    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int

    if hasattr(_user32, "GetDpiForWindow"):
        _user32.GetDpiForWindow.argtypes = [wt.HWND]
        _user32.GetDpiForWindow.restype = wt.UINT

    _user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    _user32.RegisterHotKey.restype = wt.BOOL

    _user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    _user32.UnregisterHotKey.restype = wt.BOOL

    _user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wt.MSG),
        wt.HWND,
        wt.UINT,
        wt.UINT,
        wt.UINT,
    ]
    _user32.PeekMessageW.restype = wt.BOOL

    _user32.GetClipboardSequenceNumber.argtypes = []
    _user32.GetClipboardSequenceNumber.restype = wt.DWORD

    _user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
    _user32.IsClipboardFormatAvailable.restype = wt.BOOL

    _user32.OpenClipboard.argtypes = [wt.HWND]
    _user32.OpenClipboard.restype = wt.BOOL

    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wt.BOOL

    _user32.GetClipboardData.argtypes = [wt.UINT]
    _user32.GetClipboardData.restype = wt.HANDLE

    _kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p

    _kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wt.BOOL


def _http_get_json(url: str, timeout: float = 2.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _http_post_json(url: str, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any] | None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        logger.debug("POST %s failed: %s", url, exc)
        return None


def _ensure_backend_running(port: int) -> subprocess.Popen[bytes] | None:
    """Start local FastAPI server if not already listening on 127.0.0.1:<port> with overlay support."""
    overlay_state_url = f"http://127.0.0.1:{port}/api/overlay/state"
    if _http_get_json(overlay_state_url, timeout=1.5):
        logger.info("Reusing existing Path of Assistant server on port %d.", port)
        return None

    logger.info("Starting local Path of Assistant server on port %d...", port)
    creation_flags = 0x08000000 if IS_WINDOWS else 0  # CREATE_NO_WINDOW
    python_exe = sys.executable
    if IS_WINDOWS and python_exe.lower().endswith("pythonw.exe"):
        candidate = Path(python_exe).with_name("python.exe")
        if candidate.is_file():
            python_exe = str(candidate)

    proc = subprocess.Popen(
        [python_exe, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )

    for _ in range(40):
        time.sleep(0.35)
        if _http_get_json(overlay_state_url, timeout=1.0):
            logger.info("Backend server ready on http://127.0.0.1:%d", port)
            return proc
        if proc.poll() is not None:
            raise RuntimeError(f"Backend server exited early with code {proc.returncode}.")

    raise RuntimeError("Timed out waiting for local FastAPI server to start.")


def _get_screen_work_area() -> tuple[int, int, int, int]:
    """Return primary monitor work area (left, top, right, bottom) on Windows."""
    if not IS_WINDOWS:
        return (0, 0, 1920, 1080)
    rect = wt.RECT()
    SPI_GETWORKAREA = 0x0030
    if _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return (rect.left, rect.top, rect.right, rect.bottom)
    w = _user32.GetSystemMetrics(0)
    h = _user32.GetSystemMetrics(1)
    return (0, 0, w or 1920, h or 1080)


def _monitor_work_area_at(x: int, y: int) -> tuple[int, int, int, int] | None:
    """Work area of the monitor containing (x, y), or None if that point is on no monitor (e.g. unplugged)."""
    if not IS_WINDOWS:
        return None
    hmon = _user32.MonitorFromPoint(wt.POINT(x, y), MONITOR_DEFAULTTONULL)
    if not hmon:
        return None
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return None
    r = info.rcWork
    return (r.left, r.top, r.right, r.bottom)


def _find_window_hwnd(title: str) -> int:
    if not IS_WINDOWS:
        return 0
    return int(_user32.FindWindowW(None, title) or 0)


def _get_foreground_title() -> str:
    if not IS_WINDOWS:
        return ""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return ""
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _foreground_window_info() -> tuple[str, str, int]:
    """(title, program file name, pid) of the foreground window; empty values when unknown."""
    if not IS_WINDOWS:
        return ("", "", 0)
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return ("", "", 0)
    title = _get_foreground_title()
    pid = wt.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = ""
    if pid.value:
        handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wt.DWORD(len(buf))
                if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    exe = Path(buf.value).name
            finally:
                _kernel32.CloseHandle(handle)
    return (title, exe, int(pid.value))


def _foreground_is_game_or_overlay() -> bool:
    return _hotkey_allowed(*_foreground_window_info())


def _read_clipboard_text() -> str:
    """Safely read Unicode text from the Windows clipboard without extra dependencies."""
    if not IS_WINDOWS:
        return ""
    if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return ""

    for _ in range(3):
        if _user32.OpenClipboard(None):
            try:
                handle = _user32.GetClipboardData(CF_UNICODETEXT)
                if not handle:
                    return ""
                ptr = _kernel32.GlobalLock(handle)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    _kernel32.GlobalUnlock(handle)
            finally:
                _user32.CloseClipboard()
        time.sleep(0.02)
    return ""


def _get_clipboard_seq() -> int:
    if not IS_WINDOWS:
        return 0
    return int(_user32.GetClipboardSequenceNumber())


class OverlayController:
    """Coordinates the native WebView2 window, Win32 styles, global hotkeys, and clipboard watcher."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        self.window: Any = None
        self._hwnd: int = 0
        self._mode: str = "mini"
        self._visible: bool = True
        self._hidden_by_focus: bool = False
        self._click_through: bool = False
        self._opacity: float = 0.94
        self._auto_compare_clipboard: bool = True
        self._auto_hide_outside_poe2: bool = False
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._last_clip_seq = _get_clipboard_seq()
        self._last_clip_text = ""
        self._last_clip_at = 0.0
        # Geometry changes come from the JS bridge, hotkey and clipboard threads: serialise them.
        self._geom_lock = threading.RLock()
        # One remembered anchor shared by mini, compare and drawer, persisted so a restart reopens in the same spot.
        self._anchor: Anchor | None = _load_anchor(POSITIONS_PATH)
        # Where we last put the window; if it is somewhere else now, the user dragged it.
        self._last_applied: tuple[int, int] | None = None
        # The drawer toggle; the hotkey thread re-registers whenever this changes.
        self._hotkey: Hotkey = _load_hotkey(SETTINGS_PATH)
        # While the settings panel is listening for a new key, release the old one so it can be picked again.
        self._hotkey_paused = False

    def attach_window(self, window: Any) -> None:
        self.window = window

    def _ensure_hwnd(self) -> int:
        if not IS_WINDOWS:
            return 0
        if self._hwnd and _user32.IsWindow(self._hwnd):
            return self._hwnd
        self._hwnd = _find_window_hwnd(OVERLAY_TITLE)
        return self._hwnd

    def _apply_win32_styles(self, *, ensure_visible: bool = False) -> None:
        if not IS_WINDOWS:
            return
        hwnd = self._ensure_hwnd()
        if not hwnd:
            return
        ex_style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ex_style |= WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
        if self._click_through and self._mode == "mini":
            ex_style |= WS_EX_TRANSPARENT
        else:
            ex_style &= ~WS_EX_TRANSPARENT
        _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style)
        alpha = max(90, min(255, int(round(self._opacity * 255))))
        _user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)

        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED
        if ensure_visible:
            flags |= SWP_SHOWWINDOW
        ok = _user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
        if not ok:
            logger.warning("SetWindowPos(HWND_TOPMOST) returned False (err=%s)", ctypes.get_last_error())

    def _get_dpi_scale(self) -> float:
        if not IS_WINDOWS:
            return 1.0
        hwnd = self._ensure_hwnd()
        if hwnd and hasattr(_user32, "GetDpiForWindow"):
            try:
                dpi = int(_user32.GetDpiForWindow(hwnd))
                if 72 <= dpi <= 384:
                    return dpi / 96.0
            except Exception:
                pass
        return 1.0

    def _anchor_geometry(self, mode: str, *, physical: bool = False) -> tuple[int, int, int, int]:
        left, top, right, bottom = _get_screen_work_area()
        base_w, base_h = MODE_GEOMETRY.get(mode, MODE_GEOMETRY["mini"])
        scale = self._get_dpi_scale() if physical else 1.0
        w = int(round(base_w * scale))
        h = int(round(base_h * scale))
        margin = int(round(12 * scale))
        avail_w = max(320, right - left)
        avail_h = max(200, bottom - top)
        w = min(w, avail_w - margin * 2)
        h = min(h, avail_h - margin * 2)
        if mode == "mini":
            # Default Mini HUD spot is top-center so it never covers PoE 2's top-right minimap
            x = left + (avail_w - w) // 2
            y = top + int(round(8 * scale))
        else:
            x = right - w - margin
            y = top + margin
        return (x, y, w, h)

    def _dispatch_ui_command(self, command: str, payload: dict[str, Any] | None = None) -> None:
        """Push overlay mode/tab commands directly to WebView2 JS (0ms) + SSE fallback."""
        data = payload or {}
        if self.window is not None:
            try:
                js = (
                    "window.__poaOverlayCommand && "
                    f"window.__poaOverlayCommand({json.dumps(command)}, {json.dumps(data)})"
                )
                self.window.evaluate_js(js)
            except Exception as exc:
                logger.debug("evaluate_js command(%s) failed: %s", command, exc)
        _http_post_json(
            f"{self.base_url}/api/overlay/command",
            {"command": command, "payload": data},
        )

    def _get_current_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        if not IS_WINDOWS or not hwnd:
            return None
        r = wt.RECT()
        if _user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return (r.left, r.top, r.right, r.bottom)
        return None

    def _remember_user_position(self) -> None:
        """If the user dragged the window since we last placed it, make that spot the anchor for every mode."""
        with self._geom_lock:
            if self._last_applied is None or not self._visible or self._hidden_by_focus:
                return
            hwnd = self._ensure_hwnd()
            # A minimized window sits at (-32000, -32000): that is not a spot the user chose
            if not hwnd or _user32.IsIconic(hwnd) or not _user32.IsWindowVisible(hwnd):
                return
            cur = self._get_current_rect(hwnd)
            if cur is None or _monitor_work_area_at((cur[0] + cur[2]) // 2, cur[1] + 8) is None:
                return
            if abs(cur[0] - self._last_applied[0]) <= 2 and abs(cur[1] - self._last_applied[1]) <= 2:
                return
            work = _monitor_work_area_at((cur[0] + cur[2]) // 2, cur[1] + 8)
            self._anchor = _anchor_from_rect(cur, work)
            self._last_applied = (cur[0], cur[1])
            _save_anchor(POSITIONS_PATH, self._anchor)
            logger.info("Remembered overlay anchor %s (dragged in %s mode)", self._anchor, self._mode)

    def _apply_win32_geometry(self, mode: str, *, activate: bool = False) -> None:
        if not IS_WINDOWS:
            return
        hwnd = self._ensure_hwnd()
        if not hwnd:
            return
        with self._geom_lock:
            dx, dy, w, h = self._anchor_geometry(mode, physical=True)
            saved = _origin_from_anchor(self._anchor, (w, h)) if self._anchor else None
            work = _monitor_work_area_at(saved[0] + w // 2, saved[1] + 8) if saved else None
            x, y = _resolve_position(saved, (w, h), work, (dx, dy))
            flags = SWP_SHOWWINDOW | SWP_FRAMECHANGED
            if not activate:
                flags |= SWP_NOACTIVATE
            ok = _user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, flags)
            if not ok:
                logger.warning("SetWindowPos geometry failed (err=%s)", ctypes.get_last_error())
            self._last_applied = (x, y)
        if activate:
            _user32.SetForegroundWindow(hwnd)

    def set_mode(self, mode: str, *, activate: bool = False) -> dict[str, Any]:
        if mode not in MODE_GEOMETRY:
            mode = "mini"
        # Save where the user left the current mode before it is resized/moved for the next one
        self._remember_user_position()
        unlocked = False
        with self._lock:
            self._mode = mode
            # Automatically unlock click-through whenever expanding into compare or drawer
            if mode != "mini" and self._click_through:
                self._click_through = False
                unlocked = True
        if unlocked:
            # Otherwise the HUD keeps showing the lock badge after the drawer key unlocked the window
            self._publish_click_through(False)
        if self.window is not None:
            try:
                if not self._visible or self._hidden_by_focus:
                    self._visible = True
                    self._hidden_by_focus = False
                    self.window.show()
                if IS_WINDOWS and self._ensure_hwnd():
                    self._apply_win32_styles(ensure_visible=True)
                    self._apply_win32_geometry(mode, activate=activate)
                else:
                    x, y, w, h = self._anchor_geometry(mode, physical=False)
                    self.window.resize(w, h)
                    self.window.move(x, y)
            except Exception as exc:
                logger.warning("set_mode(%s) failed: %s", mode, exc)
        return {"mode": self._mode, "click_through": self._click_through}

    def set_opacity(self, opacity: float) -> dict[str, Any]:
        with self._lock:
            self._opacity = max(0.35, min(1.0, float(opacity)))
        # Only update layered alpha directly — never trigger SWP_FRAMECHANGED (prevents vertical jitter!)
        if IS_WINDOWS:
            hwnd = self._ensure_hwnd()
            if hwnd:
                alpha = max(90, min(255, int(round(self._opacity * 255))))
                _user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)
        return {"opacity": self._opacity}

    def set_click_through(self, enabled: bool) -> dict[str, Any]:
        self._remember_user_position()
        with self._lock:
            self._click_through = bool(enabled)
            if self._click_through and self._mode != "mini":
                self._mode = "mini"
        if self._click_through and self.window is not None:
            try:
                if IS_WINDOWS and self._ensure_hwnd():
                    self._apply_win32_geometry("mini", activate=False)
                else:
                    x, y, w, h = self._anchor_geometry("mini", physical=False)
                    self.window.resize(w, h)
                    self.window.move(x, y)
            except Exception:
                pass
        self._apply_win32_styles(ensure_visible=True)
        return {"click_through": self._click_through, "mode": self._mode}

    def set_auto_compare(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._auto_compare_clipboard = bool(enabled)
        return {"auto_compare_clipboard": self._auto_compare_clipboard}

    def set_auto_hide(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._auto_hide_outside_poe2 = bool(enabled)
            if not self._auto_hide_outside_poe2 and self._hidden_by_focus:
                self._hidden_by_focus = False
                if self.window is not None and self._visible:
                    self.window.show()
                    self._apply_win32_styles(ensure_visible=True)
        return {"auto_hide_outside_poe2": self._auto_hide_outside_poe2}

    def compare_clipboard_now(self, source: str = "hotkey") -> dict[str, Any]:
        text = _read_clipboard_text().strip()
        if not text or not is_poe_item_text(text):
            return {"ok": False, "reason": "Clipboard does not contain a PoE 2 Ctrl+C item."}
        resp = _http_post_json(
            f"{self.base_url}/api/overlay/compare-item",
            {"raw_text": text, "source": source},
            timeout=5.0,
        )
        if not resp:
            return {"ok": False, "reason": "Backend comparison request failed."}
        if self._mode == "mini":
            self.set_mode("compare", activate=False)
        return {"ok": True, "result": resp}

    def toggle_visible(self) -> dict[str, Any]:
        self._remember_user_position()
        with self._lock:
            self._visible = not self._visible
            self._hidden_by_focus = False
        if self.window is not None:
            try:
                if self._visible:
                    self.window.show()
                    self._apply_win32_styles(ensure_visible=True)
                else:
                    self.window.hide()
            except Exception as exc:
                logger.warning("toggle_visible failed: %s", exc)
        return {"visible": self._visible}

    def open_full_workspace(self) -> dict[str, Any]:
        webbrowser.open(self.base_url)
        return {"ok": True}

    def close_overlay(self) -> dict[str, Any]:
        self._remember_user_position()
        self._stop_event.set()
        if self.window is not None:
            def _destroy_later() -> None:
                try:
                    self.window.destroy()
                except Exception:
                    pass
            threading.Timer(0.05, _destroy_later).start()
        return {"ok": True}

    def get_hotkey(self) -> dict[str, Any]:
        return {"ok": True, "hotkey": _hotkey_payload(self._hotkey)}

    def set_hotkey(self, vk: Any, mods: Any, label: Any) -> dict[str, Any]:
        try:
            hotkey = _validate_hotkey(vk, mods, label)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc), "hotkey": _hotkey_payload(self._hotkey)}
        self._hotkey = hotkey
        self._hotkey_paused = False
        _save_hotkey(SETTINGS_PATH, hotkey)
        logger.info("Drawer hotkey set to %s (vk=0x%02X mods=%d)", hotkey[2], hotkey[0], hotkey[1])
        return {"ok": True, "hotkey": _hotkey_payload(hotkey)}

    def reset_hotkey(self) -> dict[str, Any]:
        return self.set_hotkey(*DEFAULT_HOTKEY)

    def pause_hotkey(self, paused: bool) -> dict[str, Any]:
        self._hotkey_paused = bool(paused)
        return {"ok": True}

    def _sync_preferences_from_server(self) -> None:
        """Adopt the saved HUD preferences so the native window matches what the settings panel shows.

        Click-through always starts unlocked: a fresh overlay must be clickable, so the server is told too.
        """
        state = _http_get_json(f"{self.base_url}/api/overlay/state", timeout=3.0) or {}
        prefs = state.get("preferences") or {}
        if not prefs:
            return
        if "auto_compare_clipboard" in prefs:
            self.set_auto_compare(bool(prefs["auto_compare_clipboard"]))
        if "auto_hide_outside_poe2" in prefs:
            self.set_auto_hide(bool(prefs["auto_hide_outside_poe2"]))
        if isinstance(prefs.get("opacity"), (int, float)):
            self.set_opacity(float(prefs["opacity"]))
        if prefs.get("click_through"):
            self._publish_click_through(False)
        logger.info("Applied saved overlay preferences: %s", {k: prefs.get(k) for k in sorted(prefs)})

    def _publish_click_through(self, enabled: bool) -> None:
        """Tell the server (and through it the HUD) about a click-through change made on the native side."""
        threading.Thread(
            target=_http_post_json,
            args=(f"{self.base_url}/api/overlay/config", {"click_through": bool(enabled)}),
            daemon=True,
        ).start()

    def start_background_services(self) -> None:
        threading.Thread(target=self._init_styles_delayed, daemon=True).start()
        if IS_WINDOWS:
            threading.Thread(target=self._hotkey_loop, daemon=True).start()
            threading.Thread(target=self._clipboard_and_focus_loop, daemon=True).start()

    def stop(self) -> None:
        self._stop_event.set()

    def _init_styles_delayed(self) -> None:
        for _ in range(30):
            if self._stop_event.is_set():
                return
            hwnd = self._ensure_hwnd()
            if hwnd:
                self._apply_win32_styles(ensure_visible=True)
                self._apply_win32_geometry(self._mode, activate=False)
                logger.info("Overlay HWND ready: %s (mode=%s, dpi_scale=%.2f)", hwnd, self._mode, self._get_dpi_scale())
                self._sync_preferences_from_server()
                return
            time.sleep(0.15)

    def _hotkey_loop(self) -> None:
        """Own the single drawer-toggle hotkey (default `"`, rebindable in the overlay settings).

        RegisterHotKey swallows the key system-wide, so it is held only while PoE 2 or the overlay is in front;
        in every other app (Discord, a browser, an editor) the key types normally. A new binding from the
        settings panel is picked up here within ~0.2 s.
        """
        registered: Hotkey | None = None
        warned: Hotkey | None = None

        def _release() -> None:
            nonlocal registered
            if registered is not None:
                _user32.UnregisterHotKey(None, HOTKEY_TOGGLE_DRAWER)
                registered = None

        def _sync_registration() -> None:
            nonlocal registered, warned
            hotkey = self._hotkey
            want = not self._hotkey_paused and _foreground_is_game_or_overlay()
            if registered is not None and (not want or registered != hotkey):
                _release()
            if want and registered is None:
                vk, mods, label = hotkey
                if _user32.RegisterHotKey(None, HOTKEY_TOGGLE_DRAWER, mods | MOD_NOREPEAT, vk):
                    registered = hotkey
                    warned = None
                    logger.info("Registered drawer hotkey %s while PoE 2 / overlay is focused", label)
                elif warned != hotkey:
                    warned = hotkey
                    logger.warning("Could not register drawer hotkey %s (already in use by another app).", label)

        msg = wt.MSG()
        PM_REMOVE = 0x0001
        tick = 0
        try:
            while not self._stop_event.is_set():
                if tick % 4 == 0:
                    _sync_registration()
                tick += 1
                if _user32.PeekMessageW(ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE):
                    hk_id = int(msg.wParam)
                    logger.info("Hotkey pressed: id=%d (current mode=%s)", hk_id, self._mode)
                    if hk_id == HOTKEY_TOGGLE_DRAWER:
                        next_mode = "mini" if self._mode == "drawer" else "drawer"
                        self.set_mode(next_mode, activate=(next_mode == "drawer"))
                        self._dispatch_ui_command("toggle_drawer", {"mode": next_mode})
                else:
                    time.sleep(0.05)
        finally:
            _release()

    def _clipboard_and_focus_loop(self) -> None:
        """Poll clipboard sequence number (250ms), keep topmost over borderless game, and handle optional auto-hide."""
        tick = 0
        while not self._stop_event.is_set():
            try:
                tick += 1
                # 1. Clipboard auto-compare on PoE 2 Ctrl+C
                seq = _get_clipboard_seq()
                if seq != self._last_clip_seq:
                    self._last_clip_seq = seq
                    if self._auto_compare_clipboard:
                        text = _read_clipboard_text().strip()
                        now = time.monotonic()
                        if (
                            text
                            and _is_new_clip(text, now, self._last_clip_text, self._last_clip_at)
                            and is_poe_item_text(text)
                        ):
                            self._last_clip_text = text
                            self._last_clip_at = now
                            logger.info("Detected PoE 2 Ctrl+C item in clipboard (%d chars)", len(text))
                            resp = _http_post_json(
                                f"{self.base_url}/api/overlay/compare-item",
                                {"raw_text": text, "source": "clipboard"},
                                timeout=5.0,
                            )
                            if resp and self._mode == "mini":
                                self.set_mode("compare", activate=False)

                # 2. Optional auto-hide when Path of Exile 2 is not focused
                if self._auto_hide_outside_poe2 and self._visible and self.window is not None:
                    is_poe_or_self = _foreground_is_game_or_overlay()
                    if is_poe_or_self and self._hidden_by_focus:
                        self._hidden_by_focus = False
                        self.window.show()
                        self._apply_win32_styles(ensure_visible=True)
                    elif not is_poe_or_self and not self._hidden_by_focus:
                        self._hidden_by_focus = True
                        self.window.hide()

                # 3. Periodically re-assert HWND_TOPMOST (every ~2s) so borderless PoE 2 focus doesn't cover HUD
                if tick % 8 == 0 and self._visible and not self._hidden_by_focus:
                    # Also catch drags that end without a mode change, so a restart reopens in the same spot
                    self._remember_user_position()
                    hwnd = self._ensure_hwnd()
                    if hwnd:
                        _user32.SetWindowPos(
                            hwnd,
                            HWND_TOPMOST,
                            0,
                            0,
                            0,
                            0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                        )
            except Exception as exc:
                logger.debug("Background poll error: %s", exc)

            time.sleep(0.25)


class OverlayBridge:
    """JS-accessible API injected into the WebView2 page via `window.pywebview.api`."""

    def __init__(self, controller: OverlayController) -> None:
        self._c = controller

    def set_mode(self, mode: str) -> dict[str, Any]:
        return self._c.set_mode(mode, activate=(mode == "drawer"))

    def set_opacity(self, opacity: float) -> dict[str, Any]:
        return self._c.set_opacity(opacity)

    def set_click_through(self, enabled: bool) -> dict[str, Any]:
        return self._c.set_click_through(enabled)

    def set_auto_compare(self, enabled: bool) -> dict[str, Any]:
        return self._c.set_auto_compare(enabled)

    def set_auto_hide(self, enabled: bool) -> dict[str, Any]:
        return self._c.set_auto_hide(enabled)

    def compare_clipboard_now(self) -> dict[str, Any]:
        return self._c.compare_clipboard_now(source="hotkey")

    def open_full_workspace(self) -> dict[str, Any]:
        return self._c.open_full_workspace()

    def get_hotkey(self) -> dict[str, Any]:
        return self._c.get_hotkey()

    def set_hotkey(self, vk: int, mods: int, label: str) -> dict[str, Any]:
        return self._c.set_hotkey(vk, mods, label)

    def reset_hotkey(self) -> dict[str, Any]:
        return self._c.reset_hotkey()

    def pause_hotkey(self, paused: bool) -> dict[str, Any]:
        return self._c.pause_hotkey(paused)

    def hide_overlay(self) -> dict[str, Any]:
        return self._c.toggle_visible()

    def close_overlay(self) -> dict[str, Any]:
        return self._c.close_overlay()


def main() -> None:
    if sys.platform.startswith("linux"):
        # Native Linux/Wayland overlay (GTK3 + WebKit2GTK + gtk-layer-shell); the Windows path below is untouched.
        from overlay_linux import main as linux_main

        sys.exit(linux_main())

    parser = argparse.ArgumentParser(description="Path of Assistant — ToS-Safe PoE 2 In-Game Overlay")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--mode", choices=tuple(MODE_GEOMETRY.keys()), default="mini")
    parser.add_argument("--debug", action="store_true", help="Enable WebView2 developer tools")
    args = parser.parse_args()
    _configure_logging()

    try:
        import webview  # type: ignore
    except ImportError:
        logger.error("pywebview is not installed. Run: pip install pywebview")
        sys.exit(1)

    server_proc = _ensure_backend_running(args.port)
    controller = OverlayController(port=args.port)
    bridge = OverlayBridge(controller)

    x, y, w, h = controller._anchor_geometry(args.mode)
    overlay_url = f"http://127.0.0.1:{args.port}/overlay?native=1"

    window = webview.create_window(
        title=OVERLAY_TITLE,
        url=overlay_url,
        js_api=bridge,
        x=x,
        y=y,
        width=w,
        height=h,
        min_size=(220, 34),
        frameless=True,
        on_top=True,
        easy_drag=False,
        background_color="#090607",
    )
    controller.attach_window(window)

    def _on_started() -> None:
        controller._mode = args.mode
        controller.start_background_services()

    try:
        gui_backend = "edgechromium" if IS_WINDOWS else None
        webview.start(_on_started, gui=gui_backend, debug=args.debug)
    finally:
        controller.stop()
        if server_proc is not None and server_proc.poll() is None:
            server_proc.terminate()


if __name__ == "__main__":
    main()
