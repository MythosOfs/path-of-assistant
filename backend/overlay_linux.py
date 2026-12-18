"""Path of Assistant — ToS-safe native Linux / Wayland In-Game Overlay.

GTK3 + WebKit2GTK (4.1) + gtk-layer-shell (Hyprland, Sway, other wlroots compositors). The window is a
`wlr-layer-shell` surface on the OVERLAY layer, so it sits above fullscreen and borderless PoE 2 without
taking keyboard focus.

100% Terms-of-Service compliant, read-only like the Windows overlay:
- never modifies game files, never reads game memory, never injects anything into the game process
- never sends keyboard/mouse input to the game (no wtype / ydotool / xdotool or similar — ever)
- only reads: the clipboard (`wl-paste`), the window state (`hyprctl`) and PoE's `logs/Client.txt` (in the backend)

Global hotkeys do not exist on Wayland. Bind keys in Hyprland to the backend's control endpoints instead
(`curl -X POST http://127.0.0.1:8765/api/overlay/toggle`, see docs/linux.md).

Run directly (see launch_overlay.sh, which sets the required LD_PRELOAD):
    LD_PRELOAD=/usr/lib/libgtk-layer-shell.so python backend/overlay_linux.py
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import warnings
from pathlib import Path
from typing import Any, Callable

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import overlay_app as oa  # noqa: E402  (shared, platform-neutral helpers of the Windows overlay)
from app.item_parser import is_poe_item_text  # noqa: E402
from app.overlay_runtime import remove_overlay_pid, running_overlay_pid, write_overlay_pid  # noqa: E402

logger = logging.getLogger("poe2.overlay.linux")

LAYER_SHELL_NAMESPACE = "path-of-assistant-overlay"
LAYER_SHELL_LIB_NAME = "libgtk-layer-shell.so"
LAYER_SHELL_LIB_CANDIDATES = (
    "/usr/lib/libgtk-layer-shell.so",
    "/usr/lib64/libgtk-layer-shell.so",
    "/usr/lib/x86_64-linux-gnu/libgtk-layer-shell.so",
    "/usr/lib/aarch64-linux-gnu/libgtk-layer-shell.so",
)
REEXEC_ENV = "POA_LAYER_SHELL_REEXEC"
MODE_ENV = "POA_OVERLAY_MODE"
DEFAULT_PORT = 8765
HEARTBEAT_SECONDS = 5.0
HUD_BACKGROUND_RGB = (0x0B / 255, 0x06 / 255, 0x07 / 255)  # the HUD's own #0b0607
OPACITY_MIN = 0.35

# Window recognition (class / initialClass / title). Match is case-insensitive.
GAME_CLASS_MARKERS = ("steam_app_2694490", "pathofexile")
GAME_TITLE = "path of exile 2"

# Methods reachable from the page as `window.pywebview.api.<name>(...)` (what OverlayHUD.tsx expects).
BRIDGE_METHODS = (
    "set_mode",
    "set_opacity",
    "set_click_through",
    "set_auto_compare",
    "set_auto_hide",
    "compare_clipboard_now",
    "open_full_workspace",
    "get_hotkey",
    "set_hotkey",
    "reset_hotkey",
    "pause_hotkey",
    "hide_overlay",
    "show_overlay",
    "toggle_overlay",
    "close_overlay",
    "get_status",
)

WAYLAND_HOTKEY_LABEL = "Bind"


# --------------------------------------------------------------------------------------------------------------
# LD_PRELOAD guard: libgtk-layer-shell must be loaded before libwayland-client
# --------------------------------------------------------------------------------------------------------------
def find_layer_shell_lib() -> str | None:
    override = os.environ.get("POA_GTK_LAYER_SHELL_LIB", "").strip()
    if override and Path(override).is_file():
        return override
    for candidate in LAYER_SHELL_LIB_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    found = ctypes.util.find_library("gtk-layer-shell")
    return found or None


def layer_shell_preloaded(environ: dict[str, str] | None = None, maps_path: str = "/proc/self/maps") -> bool:
    """True when libgtk-layer-shell is already mapped (or listed in LD_PRELOAD) in this process."""
    env = os.environ if environ is None else environ
    if "libgtk-layer-shell" in env.get("LD_PRELOAD", ""):
        return True
    try:
        return "libgtk-layer-shell" in Path(maps_path).read_text(errors="ignore")
    except OSError:
        return False


def build_reexec_env(environ: dict[str, str], lib: str) -> dict[str, str]:
    env = dict(environ)
    existing = env.get("LD_PRELOAD", "").strip()
    env["LD_PRELOAD"] = f"{lib}:{existing}" if existing else lib
    env[REEXEC_ENV] = "1"
    return env


def ensure_layer_shell_preload(
    argv: list[str] | None = None,
    environ: dict[str, str] | None = None,
    execve: Callable[..., Any] = os.execve,
) -> bool:
    """Re-exec this process with LD_PRELOAD set if layer-shell is not preloaded yet.

    Returns True when layer-shell can be used in this process (already preloaded), False when it cannot
    (library missing or the re-exec already happened without effect) — callers then fall back to a plain window.
    Does not return when it re-execs.
    """
    env = dict(os.environ) if environ is None else environ
    if layer_shell_preloaded(env):
        return True
    if env.get(REEXEC_ENV) == "1":
        logger.warning("libgtk-layer-shell is still not preloaded after re-exec; using the plain window fallback.")
        return False
    lib = find_layer_shell_lib()
    if lib is None:
        logger.warning("libgtk-layer-shell not found (install gtk-layer-shell); using the plain window fallback.")
        return False
    logger.warning(
        "Started without LD_PRELOAD=%s; re-executing (launch_overlay.sh sets this for you).", lib
    )
    args = list(argv if argv is not None else sys.argv)
    script = os.path.abspath(args[0])
    new_env = build_reexec_env(env, lib)
    logging.shutdown()
    execve(sys.executable, [sys.executable, script, *args[1:]], new_env)
    return True  # only reached with a mocked execve


# --------------------------------------------------------------------------------------------------------------
# Hyprland window detection (read-only: `hyprctl ... -j`)
# --------------------------------------------------------------------------------------------------------------
def is_game_window(window: dict[str, Any] | None) -> bool:
    """True for PoE 2: Steam/Proton class `steam_app_2694490`, a `pathofexile*` class, or the exact title."""
    if not isinstance(window, dict):
        return False
    for key in ("class", "initialClass"):
        value = str(window.get(key) or "").lower()
        if value and any(marker in value for marker in GAME_CLASS_MARKERS):
            return True
    for key in ("title", "initialTitle"):
        if str(window.get(key) or "").strip().lower() == GAME_TITLE:
            return True
    return False


def hyprctl_json(*args: str, timeout: float = 1.0) -> Any:
    """Run `hyprctl <args> -j` and return the parsed JSON, or None (hyprctl missing / failing / not Hyprland)."""
    exe = shutil.which("hyprctl")
    if exe is None:
        return None
    try:
        proc = subprocess.run([exe, *args, "-j"], capture_output=True, timeout=timeout, text=True, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return None


def active_window_is_game() -> bool | None:
    """Is the focused window PoE 2? None when it cannot be determined (no hyprctl / not Hyprland)."""
    data = hyprctl_json("activewindow")
    if data is None:
        return None
    return is_game_window(data)


def game_window_present() -> bool | None:
    data = hyprctl_json("clients")
    if not isinstance(data, list):
        return None
    return any(is_game_window(c) for c in data)


# --------------------------------------------------------------------------------------------------------------
# Clipboard (read-only): wl-paste on Wayland, xclip/xsel polling on X11
# --------------------------------------------------------------------------------------------------------------
def read_clipboard_text(timeout: float = 2.0) -> str:
    """Current clipboard text, empty string when unavailable."""
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
        cmd = ["wl-paste", "--no-newline", "--type", "text/plain"]
    elif shutil.which("xclip"):
        cmd = ["xclip", "-selection", "clipboard", "-o"]
    elif shutil.which("xsel"):
        cmd = ["xsel", "--clipboard", "--output"]
    else:
        return ""
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.decode("utf-8", errors="replace")


def _die_with_parent() -> None:  # pragma: no cover - runs in the forked child
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:
        pass


class ClipboardWatcher:
    """Calls `on_change()` whenever the clipboard changes. The first (initial) event is ignored."""

    def __init__(self, on_change: Callable[[], None], poll_interval: float = 0.4) -> None:
        self._on_change = on_change
        self._poll_interval = poll_interval
        self._stop = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self.backend = "none"

    def start(self) -> str:
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
            self.backend = "wl-paste"
            target = self._run_wl_paste
        elif shutil.which("xclip") or shutil.which("xsel"):
            self.backend = "x11-poll"
            target = self._run_x11_poll
        else:
            logger.warning("No clipboard reader (wl-paste / xclip / xsel) found; auto-compare is disabled.")
            return self.backend
        self._thread = threading.Thread(target=target, name="poa-clipboard", daemon=True)
        self._thread.start()
        logger.info("Clipboard watcher: %s", self.backend)
        return self.backend

    def _run_wl_paste(self) -> None:
        # `wl-paste --watch echo` prints one line per clipboard change; the text itself is read afterwards.
        try:
            self._proc = subprocess.Popen(
                ["wl-paste", "--type", "text", "--watch", "echo", "changed"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                preexec_fn=_die_with_parent,
            )
        except OSError as exc:
            logger.warning("Could not start wl-paste --watch: %s", exc)
            return
        first = True
        assert self._proc.stdout is not None
        for _line in self._proc.stdout:
            if self._stop.is_set():
                break
            if first:  # wl-paste announces the clipboard that was already there at start-up
                first = False
                continue
            self._safe_notify()

    def _run_x11_poll(self) -> None:
        last = read_clipboard_text()
        while not self._stop.wait(self._poll_interval):
            current = read_clipboard_text()
            if current != last:
                last = current
                self._safe_notify()

    def _safe_notify(self) -> None:
        try:
            self._on_change()
        except Exception as exc:  # never let a parse error kill the watcher thread
            logger.debug("Clipboard handler failed: %s", exc)

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


# --------------------------------------------------------------------------------------------------------------
# Geometry helpers (pure)
# --------------------------------------------------------------------------------------------------------------
Rect = tuple[int, int, int, int]  # left, top, right, bottom


def default_geometry(mode: str, work: Rect) -> tuple[int, int, int, int]:
    """(x, y, w, h) default spot per mode: Mini top-centre (never over PoE's minimap), others top-right."""
    left, top, right, bottom = work
    base_w, base_h = oa.MODE_GEOMETRY.get(mode, oa.MODE_GEOMETRY["mini"])
    margin = 12
    avail_w = max(320, right - left)
    avail_h = max(200, bottom - top)
    w = min(base_w, avail_w - margin * 2)
    h = min(base_h, avail_h - margin * 2)
    if mode == "mini":
        return (left + (avail_w - w) // 2, top + 8, w, h)
    return (right - w - margin, top + margin, w, h)


def clamp_opacity(value: Any) -> float:
    try:
        return max(OPACITY_MIN, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.94


def bridge_user_script(methods: tuple[str, ...] = BRIDGE_METHODS) -> str:
    """JS injected at document-start: Promise-based `window.pywebview.api` + HUD drag handling.

    Calls go to `webkit.messageHandlers.poa`; Python answers via `window.__poaBridgeResolve(id, ok, payload)`.
    """
    return (
        "(function(){\n"
        "if (window.pywebview && window.pywebview.api) return;\n"
        "var post = function(o){ try { window.webkit.messageHandlers.poa.postMessage(JSON.stringify(o)); return true; }"
        " catch (e) { return false; } };\n"
        "var pending = {}; var seq = 0;\n"
        "window.__poaBridgeResolve = function(id, ok, payload){\n"
        "  var p = pending[id]; if (!p) return; delete pending[id];\n"
        "  if (ok) p.resolve(payload); else p.reject(new Error(String(payload)));\n"
        "};\n"
        "var api = {};\n"
        f"var names = {json.dumps(list(methods))};\n"
        "names.forEach(function(name){\n"
        "  api[name] = function(){\n"
        "    var args = Array.prototype.slice.call(arguments);\n"
        "    return new Promise(function(resolve, reject){\n"
        "      var id = ++seq; pending[id] = {resolve: resolve, reject: reject};\n"
        "      if (!post({id: id, method: name, args: args})) { delete pending[id]; reject(new Error('bridge unavailable')); }\n"
        "    });\n"
        "  };\n"
        "});\n"
        "window.pywebview = {api: api, platform: 'linux', token: 'poa-gtk'};\n"
        "var ready = function(){ window.dispatchEvent(new Event('pywebviewready')); };\n"
        "document.addEventListener('DOMContentLoaded', ready);\n"
        "window.addEventListener('load', ready);\n"
        "// Layer-shell windows cannot be moved by the app; drag the surface margins instead.\n"
        "var drag = null;\n"
        "var interactive = 'button,a,input,textarea,select,label,[role=button]';\n"
        "document.addEventListener('mousedown', function(e){\n"
        "  if (e.button !== 0 || !e.target || !e.target.closest) return;\n"
        "  if (!e.target.closest('.pywebview-drag-region') || e.target.closest(interactive)) return;\n"
        "  drag = {x: e.clientX, y: e.clientY}; e.preventDefault();\n"
        "}, true);\n"
        "document.addEventListener('mousemove', function(e){\n"
        "  if (!drag) return;\n"
        "  var dx = e.clientX - drag.x, dy = e.clientY - drag.y;\n"
        "  if (dx || dy) post({drag: 'move', dx: dx, dy: dy});\n"
        "}, true);\n"
        "var end = function(){ if (drag) { drag = null; post({drag: 'end'}); } };\n"
        "document.addEventListener('mouseup', end, true);\n"
        "window.addEventListener('blur', end);\n"
        "})();\n"
    )


# --------------------------------------------------------------------------------------------------------------
# Controller (GTK-agnostic; talks to a window object)
# --------------------------------------------------------------------------------------------------------------
class LinuxOverlayController:
    """Overlay state + behaviour. `window` implements: show, hide, place, set_click_through,
    set_keyboard_mode, run_js, work_area, quit (see GtkOverlayWindow)."""

    def __init__(
        self,
        port: int,
        *,
        window: Any = None,
        positions_path: Path = oa.POSITIONS_PATH,
        settings_path: Path = oa.SETTINGS_PATH,
        http_post: Callable[..., dict[str, Any] | None] = oa._http_post_json,
        http_get: Callable[..., dict[str, Any] | None] = oa._http_get_json,
        read_clipboard: Callable[[], str] = read_clipboard_text,
        is_game_active: Callable[[], bool | None] = active_window_is_game,
    ) -> None:
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        self.window = window
        self._positions_path = positions_path
        self._settings_path = settings_path
        self._http_post = http_post
        self._http_get = http_get
        self._read_clipboard = read_clipboard
        self._is_game_active = is_game_active
        self._mode = "mini"
        self._visible = True
        self._hidden_by_focus = False
        self._click_through = False
        self._focus_grabbed = False
        self._opacity = 0.94
        self._auto_compare_clipboard = True
        self._auto_hide_outside_poe2 = False
        self._stop_event = threading.Event()
        self._lock = threading.RLock()
        self._last_clip_text = ""
        self._last_clip_at = 0.0
        self._anchor: oa.Anchor | None = oa._load_anchor(positions_path)
        self._origin: tuple[int, int] | None = None
        self._size: tuple[int, int] = oa.MODE_GEOMETRY["mini"]
        self._drag_dirty = False
        self.backend_name = "unknown"

    # -- window plumbing --------------------------------------------------------------------------------------
    def attach_window(self, window: Any) -> None:
        self.window = window

    def _work_area(self) -> Rect:
        try:
            return tuple(self.window.work_area())  # type: ignore[return-value]
        except Exception:
            return (0, 0, 1920, 1080)

    def compute_geometry(self, mode: str) -> tuple[int, int, int, int]:
        work = self._work_area()
        dx, dy, w, h = default_geometry(mode, work)
        saved = oa._origin_from_anchor(self._anchor, (w, h)) if self._anchor else None
        x, y = oa._resolve_position(saved, (w, h), work, (dx, dy))
        return (x, y, w, h)

    def _apply_geometry(self) -> None:
        if self.window is None:
            return
        x, y, w, h = self.compute_geometry(self._mode)
        self._origin, self._size = (x, y), (w, h)
        self.window.place(x, y, w, h)

    def _apply_input_state(self) -> None:
        if self.window is None:
            return
        self.window.set_click_through(self._click_through)
        self.window.set_keyboard_mode(self.keyboard_mode())

    def keyboard_mode(self) -> str:
        """A drawer the user opened takes the keyboard EXCLUSIVEly. That is also what lifts the pointer confinement a
        focused fullscreen XWayland game (Wine) holds: without it every click on the HUD lands in the game. Everything
        else (mini bar, the Ctrl+C compare card, hidden or click-through) takes no keyboard, so the game keeps its keys
        and the next Ctrl+C still reaches it."""
        if self._focus_grabbed and self._visible and not self._hidden_by_focus and not self._click_through:
            return "exclusive"
        return "none"

    def on_window_mapped(self) -> None:
        """Called by the window each time it is (re)mapped: layer-shell resets input region / keyboard mode."""
        self._apply_geometry()
        self._apply_input_state()

    # -- JS bridge API (names mirror overlay_app.OverlayBridge) -------------------------------------------------
    def set_mode(self, mode: str, *, activate: bool = False) -> dict[str, Any]:
        if mode not in oa.MODE_GEOMETRY:
            mode = "mini"
        self.persist_position()
        unlocked = False
        with self._lock:
            self._mode = mode
            # Echoes of the same mode (frontend setMode, SSE) keep the grab; collapsing always releases it.
            self._focus_grabbed = mode != "mini" and (activate or self._focus_grabbed)
            if mode != "mini" and self._click_through:  # expanding auto-unlocks click-through
                self._click_through = False
                unlocked = True
        if unlocked:
            self._publish_click_through(False)
        if self.window is not None:
            if not self._visible or self._hidden_by_focus:
                self._visible = True
                self._hidden_by_focus = False
                self.window.show()
            self._apply_geometry()
            self._apply_input_state()
        return {"mode": self._mode, "click_through": self._click_through}

    def set_opacity(self, opacity: float) -> dict[str, Any]:
        with self._lock:
            self._opacity = clamp_opacity(opacity)
        return {"opacity": self._opacity}

    def set_click_through(self, enabled: bool) -> dict[str, Any]:
        self.persist_position()
        with self._lock:
            self._click_through = bool(enabled)
            if self._click_through and self._mode != "mini":
                self._mode = "mini"
                self._focus_grabbed = False
        if self.window is not None:
            if self._click_through:
                self._apply_geometry()
            self._apply_input_state()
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
        return {"auto_hide_outside_poe2": self._auto_hide_outside_poe2}

    def compare_clipboard_now(self, source: str = "hotkey") -> dict[str, Any]:
        text = self._read_clipboard().strip()
        if not text or not is_poe_item_text(text):
            return {"ok": False, "reason": "Clipboard does not contain a PoE 2 Ctrl+C item."}
        resp = self._http_post(
            f"{self.base_url}/api/overlay/compare-item", {"raw_text": text, "source": source}, timeout=5.0
        )
        if not resp:
            return {"ok": False, "reason": "Backend comparison request failed."}
        if self._mode == "mini":
            self.set_mode("compare")
        return {"ok": True, "result": resp}

    def handle_clipboard_change(self) -> None:
        """Same processing as the Windows clipboard loop: PoE item text -> compare-item -> pop up compare card."""
        if not self._auto_compare_clipboard:
            return
        text = self._read_clipboard().strip()
        now = time.monotonic()
        if not text or not oa._is_new_clip(text, now, self._last_clip_text, self._last_clip_at):
            return
        if not is_poe_item_text(text):
            return
        self._last_clip_text = text
        self._last_clip_at = now
        logger.info("Detected PoE 2 Ctrl+C item in clipboard (%d chars)", len(text))
        resp = self._http_post(
            f"{self.base_url}/api/overlay/compare-item", {"raw_text": text, "source": "clipboard"}, timeout=5.0
        )
        if resp and self._mode == "mini":
            self.set_mode("compare")

    def toggle_visible(self) -> dict[str, Any]:
        return self.show() if not self._visible else self.hide()

    def show(self) -> dict[str, Any]:
        with self._lock:
            self._visible = True
            self._hidden_by_focus = False
        if self.window is not None:
            self.window.show()
        return {"visible": True}

    def hide(self) -> dict[str, Any]:
        self.persist_position()
        with self._lock:
            self._visible = False
            self._hidden_by_focus = False
        if self.window is not None:
            self.window.hide()
        return {"visible": False}

    def toggle_drawer(self) -> dict[str, Any]:
        next_mode = "mini" if self._mode == "drawer" else "drawer"
        result = self.set_mode(next_mode, activate=(next_mode == "drawer"))
        self.dispatch_ui_command("toggle_drawer", {"mode": next_mode})
        return result

    def open_full_workspace(self) -> dict[str, Any]:
        for opener in ("xdg-open",):
            exe = shutil.which(opener)
            if exe:
                subprocess.Popen([exe, self.base_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {"ok": True}
        import webbrowser

        webbrowser.open(self.base_url)
        return {"ok": True}

    def close_overlay(self) -> dict[str, Any]:
        self.persist_position()
        self._stop_event.set()
        if self.window is not None:
            self.window.quit()
        return {"ok": True}

    # Wayland has no app-level global hotkeys: the "drawer key" is a compositor bind (docs/linux.md).
    def get_hotkey(self) -> dict[str, Any]:
        return {"ok": True, "hotkey": {"vk": 0, "mods": 0, "label": WAYLAND_HOTKEY_LABEL, "external": True}}

    def set_hotkey(self, vk: Any = 0, mods: Any = 0, label: Any = "") -> dict[str, Any]:
        return {
            "ok": False,
            "reason": "On Wayland the drawer key is a Hyprland bind to /api/overlay/toggle (see docs/linux.md).",
            "hotkey": self.get_hotkey()["hotkey"],
        }

    def reset_hotkey(self) -> dict[str, Any]:
        return {"ok": True, "hotkey": self.get_hotkey()["hotkey"]}

    def pause_hotkey(self, paused: bool = False) -> dict[str, Any]:
        return {"ok": True}

    def get_status(self) -> dict[str, Any]:
        return {
            "pid": os.getpid(),
            "visible": self._visible and not self._hidden_by_focus,
            "mode": self._mode,
            "click_through": self._click_through,
            "keyboard": self.keyboard_mode(),
            "opacity": self._opacity,
            "backend": self.backend_name,
        }

    # -- dragging (layer-shell windows are positioned through margins) -----------------------------------------
    def move_by(self, dx: float, dy: float) -> None:
        if self._origin is None or self.window is None:
            return
        work = self._work_area()
        w, h = self._size
        x = max(work[0], min(self._origin[0] + int(round(dx)), work[2] - w))
        y = max(work[1], min(self._origin[1] + int(round(dy)), work[3] - h))
        if (x, y) == self._origin:
            return
        self._origin = (x, y)
        self._drag_dirty = True
        self.window.place(x, y, w, h)

    def persist_position(self) -> None:
        """Remember where the user dragged the HUD (shared anchor for every mode, like the Windows overlay)."""
        if not self._drag_dirty or self._origin is None:
            return
        self._drag_dirty = False
        w, h = self._size
        x, y = self._origin
        self._anchor = oa._anchor_from_rect((x, y, x + w, y + h), self._work_area())
        oa._save_anchor(self._positions_path, self._anchor)
        logger.info("Remembered overlay anchor %s", self._anchor)

    # -- server sync -------------------------------------------------------------------------------------------
    def dispatch_ui_command(self, command: str, payload: dict[str, Any] | None = None) -> None:
        data = payload or {}
        if self.window is not None:
            self.window.run_js(
                "window.__poaOverlayCommand && "
                f"window.__poaOverlayCommand({json.dumps(command)}, {json.dumps(data)})"
            )
        self._http_post(f"{self.base_url}/api/overlay/command", {"command": command, "payload": data})

    def _publish_click_through(self, enabled: bool) -> None:
        threading.Thread(
            target=self._http_post,
            args=(f"{self.base_url}/api/overlay/config", {"click_through": bool(enabled)}),
            daemon=True,
        ).start()

    def sync_preferences_from_server(self) -> None:
        state = self._http_get(f"{self.base_url}/api/overlay/state", timeout=3.0) or {}
        prefs = state.get("preferences") or {}
        if not prefs:
            return
        if "auto_compare_clipboard" in prefs:
            self.set_auto_compare(bool(prefs["auto_compare_clipboard"]))
        if "auto_hide_outside_poe2" in prefs:
            self.set_auto_hide(bool(prefs["auto_hide_outside_poe2"]))
        if isinstance(prefs.get("opacity"), (int, float)):
            self.set_opacity(float(prefs["opacity"]))
        if prefs.get("click_through"):  # a fresh overlay always starts clickable
            self._publish_click_through(False)

    def post_status(self) -> None:
        self._http_post(f"{self.base_url}/api/overlay/status", self.get_status(), timeout=2.0)

    # -- commands from the backend (Hyprland binds -> POST /api/overlay/...) -----------------------------------
    def handle_native_command(self, command: str, payload: dict[str, Any] | None = None) -> None:
        payload = payload or {}
        logger.info("Control command: %s %s", command, payload or "")
        if command == "toggle_drawer":
            self.toggle_drawer()
        elif command == "toggle_visible":
            self.toggle_visible()
        elif command == "show":
            self.show()
        elif command == "hide":
            self.hide()
        elif command == "click_through":
            enabled = payload.get("enabled")
            target = (not self._click_through) if enabled is None else bool(enabled)
            self.set_click_through(target)
            self._publish_click_through(self._click_through)
        else:
            logger.debug("Ignoring unknown control command %r", command)
            return
        self.post_status()

    def _control_loop(self) -> None:
        """Follow the backend's SSE stream for `overlay_native_command` events; reconnect when it drops."""
        url = f"{self.base_url}/api/overlay/events"
        backoff = 0.5
        while not self._stop_event.is_set():
            try:
                with urllib.request.urlopen(url, timeout=30) as resp:
                    backoff = 0.5
                    for raw in resp:
                        if self._stop_event.is_set():
                            return
                        self._handle_sse_line(raw.decode("utf-8", errors="replace"))
            except Exception as exc:
                logger.debug("Control stream dropped: %s", exc)
            self._stop_event.wait(backoff)
            backoff = min(backoff * 2, 5.0)

    def _handle_sse_line(self, line: str) -> None:
        line = line.strip()
        if not line.startswith("data:"):
            return
        try:
            msg = json.loads(line[5:].strip())
        except ValueError:
            return
        if msg.get("type") == "overlay_native_command":
            body = msg.get("payload") or {}
            self.handle_native_command(str(body.get("command", "")), body.get("payload") or {})

    def _focus_loop(self) -> None:
        """Optional auto-hide when PoE 2 is not the focused window (hyprctl)."""
        while not self._stop_event.wait(0.5):
            try:
                if not (self._auto_hide_outside_poe2 and self._visible and self.window is not None):
                    continue
                game = self._is_game_active()
                if game is None:
                    continue
                if game and self._hidden_by_focus:
                    self._hidden_by_focus = False
                    self.window.show()
                elif not game and not self._hidden_by_focus:
                    self._hidden_by_focus = True
                    self.window.hide()
            except Exception as exc:
                logger.debug("Focus poll error: %s", exc)

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.wait(HEARTBEAT_SECONDS):
            self.post_status()

    def start_background_services(self) -> None:
        for target, name in (
            (self._control_loop, "poa-control"),
            (self._focus_loop, "poa-focus"),
            (self._heartbeat_loop, "poa-heartbeat"),
        ):
            threading.Thread(target=target, name=name, daemon=True).start()
        threading.Thread(target=self._post_start_sync, name="poa-sync", daemon=True).start()

    def _post_start_sync(self) -> None:
        self.sync_preferences_from_server()
        self.post_status()

    def stop(self) -> None:
        self._stop_event.set()


class LinuxOverlayBridge:
    """Dispatches `window.pywebview.api.<method>(...)` calls coming from the page (whitelist only)."""

    def __init__(self, controller: LinuxOverlayController) -> None:
        self._c = controller

    def call(self, method: str, args: list[Any]) -> Any:
        if method not in BRIDGE_METHODS:
            raise ValueError(f"unknown bridge method: {method}")
        c = self._c
        if method == "set_mode":
            return c.set_mode(args[0], activate=(args[0] == "drawer"))
        if method == "compare_clipboard_now":
            return c.compare_clipboard_now(source="hotkey")
        if method == "hide_overlay":
            return c.toggle_visible()
        if method == "show_overlay":
            return c.show()
        if method == "toggle_overlay":
            return c.toggle_visible()
        return getattr(c, method)(*args)


# --------------------------------------------------------------------------------------------------------------
# GTK window (imported lazily so unit tests and --browser never need GTK)
# --------------------------------------------------------------------------------------------------------------
class GtkOverlayWindow:
    def __init__(
        self,
        url: str,
        *,
        use_layer_shell: bool,
        title: str = oa.OVERLAY_TITLE,
        debug: bool = False,
        monitor_index: int | None = None,
        on_script_message: Callable[[str], None] | None = None,
        on_mapped: Callable[[], None] | None = None,
    ) -> None:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("WebKit2", "4.1")
        from gi.repository import GLib, Gdk, Gtk, WebKit2

        self.GLib, self.Gdk, self.Gtk, self.WebKit2 = GLib, Gdk, Gtk, WebKit2
        self.layer: Any = None
        if use_layer_shell:
            try:
                gi.require_version("GtkLayerShell", "0.1")
                from gi.repository import GtkLayerShell

                if GtkLayerShell.is_supported():
                    self.layer = GtkLayerShell
            except (ValueError, ImportError) as exc:
                logger.warning("GtkLayerShell unavailable (%s); using a plain window.", exc)
        import cairo

        self.cairo = cairo
        self.url = url
        self._on_mapped = on_mapped
        self._on_script_message = on_script_message
        self._click_through = False
        self.load_finished = False
        self.load_failed = False
        self.mapped_count = 0
        self.main_thread_id = threading.get_ident()

        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_title(title)
        win.set_decorated(False)
        win.set_resizable(False)
        win.set_app_paintable(True)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_accept_focus(True)
        screen = win.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            win.set_visual(visual)
        self.win = win
        self.display = Gdk.Display.get_default()
        self.monitor = self._pick_monitor(monitor_index)

        if self.layer is not None:
            L = self.layer
            L.init_for_window(win)
            L.set_layer(win, L.Layer.OVERLAY)  # above fullscreen and borderless PoE 2
            L.set_namespace(win, LAYER_SHELL_NAMESPACE)
            L.set_anchor(win, L.Edge.TOP, True)
            L.set_anchor(win, L.Edge.LEFT, True)
            L.set_exclusive_zone(win, -1)  # margins are relative to the output, never pushed by bars
            L.set_keyboard_mode(win, L.KeyboardMode.NONE)
            if self.monitor is not None:
                L.set_monitor(win, self.monitor)
        else:
            win.set_keep_above(True)
            win.stick()
            win.set_type_hint(Gdk.WindowTypeHint.UTILITY)

        ucm = WebKit2.UserContentManager()
        script = WebKit2.UserScript(
            bridge_user_script(),
            WebKit2.UserContentInjectedFrames.TOP_FRAME,
            WebKit2.UserScriptInjectionTime.START,
            None,
            None,
        )
        ucm.add_script(script)
        ucm.connect("script-message-received::poa", self._on_message)
        ucm.register_script_message_handler("poa")
        self.ucm = ucm

        webview = WebKit2.WebView.new_with_user_content_manager(ucm)
        # Opaque on purpose: WebKitGTK (2.54, software rendering) keeps only the repainted rects of a transparent
        # view, so after every hover or click everything else in the HUD vanished. Same for window opacity < 1.
        webview.set_background_color(Gdk.RGBA(*HUD_BACKGROUND_RGB, 1.0))
        settings = webview.get_settings()
        settings.set_enable_developer_extras(bool(debug))
        settings.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.NEVER)
        webview.connect("load-changed", self._on_load_changed)
        webview.connect("load-failed", self._on_load_failed)
        self.webview = webview
        win.add(webview)
        win.connect("map-event", self._on_map_event)
        win.connect("realize", lambda *_: self._apply_input_region())
        win.connect("delete-event", lambda *_: (self.quit(), True)[1])
        webview.show()

    # -- helpers --------------------------------------------------------------------------------------------
    def _pick_monitor(self, index: int | None) -> Any:
        display = self.display
        if display is None:
            return None
        n = display.get_n_monitors()
        if index is not None and 0 <= index < n:
            return display.get_monitor(index)
        return display.get_primary_monitor() or (display.get_monitor(0) if n else None)

    def on_main_thread(self) -> bool:
        return threading.get_ident() == self.main_thread_id

    def call(self, fn: Callable[..., Any], *args: Any) -> None:
        """Run `fn` on the GTK main thread (immediately when already there)."""
        if self.on_main_thread():
            fn(*args)
        else:
            self.GLib.idle_add(lambda: (fn(*args), False)[1])

    # -- window interface used by the controller -------------------------------------------------------------
    def work_area(self) -> Rect:
        if self.monitor is not None:
            g = self.monitor.get_geometry()
            return (g.x, g.y, g.x + g.width, g.y + g.height)
        return (0, 0, 1920, 1080)

    def place(self, x: int, y: int, w: int, h: int) -> None:
        def _do() -> None:
            self.win.set_size_request(w, h)
            self.win.resize(w, h)
            if self.layer is not None:
                left, top = self.work_area()[:2]
                self.layer.set_margin(self.win, self.layer.Edge.LEFT, max(0, x - left))
                self.layer.set_margin(self.win, self.layer.Edge.TOP, max(0, y - top))
            else:
                self.win.move(x, y)

        self.call(_do)

    def show(self) -> None:
        self.call(self.win.show_all)

    def hide(self) -> None:
        self.call(self.win.hide)

    def _apply_input_region(self) -> None:
        if self.win.get_window() is None:
            return
        # An empty region = the surface receives no pointer input: real click-through.
        self.win.input_shape_combine_region(self.cairo.Region() if self._click_through else None)

    def set_click_through(self, enabled: bool) -> None:
        self._click_through = bool(enabled)
        self.call(self._apply_input_region)

    def set_keyboard_mode(self, mode: str) -> None:
        """`exclusive` takes the keyboard (and with it the pointer) from the focused game, `none` gives it back."""
        grab = mode == "exclusive"

        def _do() -> None:
            if self.layer is None:
                self.win.set_accept_focus(grab)
                if grab:
                    self.win.present()
                return
            L = self.layer
            wanted = L.KeyboardMode.EXCLUSIVE if grab else L.KeyboardMode.NONE
            if L.get_keyboard_mode(self.win) != wanted:
                L.set_keyboard_mode(self.win, wanted)
                logger.info("Layer keyboard mode -> %s", mode)

        self.call(_do)

    def run_js(self, js: str, callback: Callable[[str | None], None] | None = None) -> None:
        def _do() -> None:
            if callback is None:
                self.webview.run_javascript(js, None, None, None)
                return

            def _finished(view: Any, task: Any, _data: Any) -> None:
                try:
                    value = view.run_javascript_finish(task).get_js_value()
                    callback(value.to_string())
                except Exception as exc:
                    logger.debug("run_javascript failed: %s", exc)
                    callback(None)

            self.webview.run_javascript(js, None, _finished, None)

        self.call(_do)

    def quit(self) -> None:
        self.call(self.Gtk.main_quit)

    def current_uri(self) -> str:
        return self.webview.get_uri() or ""

    # -- signals ----------------------------------------------------------------------------------------------
    def _on_message(self, _ucm: Any, value: Any) -> None:
        if self._on_script_message is None:
            return
        # Only the overlay page (loopback) may talk to the bridge.
        if not self.current_uri().startswith(("http://127.0.0.1:", "http://localhost:")):
            logger.warning("Ignoring bridge message from %r", self.current_uri())
            return
        try:
            js_value = value.get_js_value() if hasattr(value, "get_js_value") else value
            raw = js_value.to_string() if hasattr(js_value, "to_string") else str(js_value)
        except Exception:
            return
        logger.debug("bridge message: %s", raw[:200])
        self._on_script_message(raw)

    def _on_load_changed(self, _view: Any, event: Any) -> None:
        if event == self.WebKit2.LoadEvent.FINISHED:
            self.load_finished = True
            logger.info("Overlay page loaded: %s", self.current_uri())

    def _on_load_failed(self, _view: Any, _event: Any, uri: str, error: Any) -> bool:
        self.load_failed = True
        logger.error("Overlay page failed to load (%s): %s", uri, error)
        return False

    def _on_map_event(self, *_args: Any) -> None:
        self.mapped_count += 1
        self._apply_input_region()
        if self._on_mapped is not None:
            self._on_mapped()

    def load(self) -> None:
        self.webview.load_uri(self.url)


# --------------------------------------------------------------------------------------------------------------
# Browser fallback
# --------------------------------------------------------------------------------------------------------------
CHROMIUM_CANDIDATES = ("chromium", "chromium-browser", "google-chrome-stable", "google-chrome", "brave", "chrome")


def browser_command(url: str) -> list[str]:
    for name in CHROMIUM_CANDIDATES:
        exe = shutil.which(name)
        if exe:
            return [exe, f"--app={url}"]
    return [shutil.which("xdg-open") or "xdg-open", url]


# --------------------------------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Path of Assistant — native Linux/Wayland PoE 2 overlay")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", str(DEFAULT_PORT))))
    parser.add_argument("--mode", choices=tuple(oa.MODE_GEOMETRY.keys()), default="mini")
    parser.add_argument("--debug", action="store_true", help="Enable WebKit developer tools")
    parser.add_argument("--browser", action="store_true", help="Skip layer-shell: open the overlay in a Chromium --app window")
    parser.add_argument("--monitor", type=int, default=None, help="Monitor index for the layer-shell surface")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Start, verify GTK/WebKit/layer-shell/click-through/bridge for a few seconds, print SMOKE_RESULT, exit",
    )
    parser.add_argument("--test-duration", type=float, default=None, help="Seconds to run (implies --smoke-test)")
    parser.add_argument("--require-layer-shell", action="store_true", help="Smoke test fails unless layer-shell is active")
    return parser


def _configure_logging(smoke: bool) -> None:
    warnings.filterwarnings("ignore", category=DeprecationWarning)  # PyGI: Gtk/WebKit calls kept for 3.x/4.1 compat
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if not smoke:
        try:
            oa.LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(logging.FileHandler(str(oa.LOG_PATH), encoding="utf-8", mode="w"))
        except OSError:
            pass
    logging.basicConfig(
        level=logging.DEBUG if os.environ.get("POA_OVERLAY_DEBUG") else logging.INFO,
        format="%(asctime)s [overlay-linux] %(levelname)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def overlay_mode_requested(args: argparse.Namespace, environ: dict[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    if args.browser or env.get(MODE_ENV, "").strip().lower() == "browser":
        return "browser"
    return "layer-shell"


def ensure_backend(port: int) -> subprocess.Popen[bytes] | None:
    """Reuse a running backend (cheap health probe) or start one; returns the process we own, if any."""
    if oa._http_get_json(f"http://127.0.0.1:{port}/api/health", timeout=3.0):
        logger.info("Reusing existing Path of Assistant server on port %d.", port)
        return None
    return oa._ensure_backend_running(port)


def run_browser_mode(args: argparse.Namespace, controller: LinuxOverlayController) -> int:
    url = f"http://127.0.0.1:{args.port}/overlay"
    cmd = browser_command(url)
    logger.info("Browser fallback: %s", " ".join(cmd))
    controller.backend_name = "browser"
    watcher = ClipboardWatcher(controller.handle_clipboard_change)
    watcher.start()
    controller.start_background_services()
    deadline = None
    if args.smoke_test:
        deadline = time.monotonic() + (args.test_duration or 3.0)
    try:
        if args.smoke_test:
            # Don't open a real browser window during the automated test; just prove the page is served.
            time.sleep(min(args.test_duration or 3.0, 1.0))
            ok = bool(oa._http_get_json(f"http://127.0.0.1:{args.port}/api/overlay/state", timeout=3.0))
            print("SMOKE_RESULT " + json.dumps({"ok": ok, "mode": "browser", "url": url, "command": cmd}))
            return 0 if ok else 1
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.path.basename(cmd[0]) == "xdg-open":
            while not controller._stop_event.wait(1.0):  # nothing to wait for; stay alive for the clipboard watcher
                pass
            return 0
        while proc.poll() is None and not controller._stop_event.wait(0.5):
            pass
        return 0
    finally:
        _ = deadline
        watcher.stop()
        controller.stop()


def run_gtk_mode(args: argparse.Namespace, controller: LinuxOverlayController, layer_shell_ok: bool) -> int:
    window = GtkOverlayWindow(
        f"http://127.0.0.1:{args.port}/overlay?native=1",
        use_layer_shell=layer_shell_ok,
        debug=args.debug,
        monitor_index=args.monitor,
    )
    controller.attach_window(window)
    controller.backend_name = "layer-shell" if window.layer is not None else "gtk-window"
    controller._mode = args.mode
    bridge = LinuxOverlayBridge(controller)
    GLib = window.GLib
    results: dict[str, Any] = {}

    def _reply(call_id: Any, ok: bool, payload: Any) -> None:
        if call_id is None:
            return
        js = f"window.__poaBridgeResolve({json.dumps(call_id)}, {json.dumps(ok)}, {json.dumps(payload, default=str)})"
        window.run_js(js)

    def _handle_message(raw: str) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        drag = msg.get("drag")
        if drag == "move":
            window.call(controller.move_by, float(msg.get("dx", 0)), float(msg.get("dy", 0)))
            return
        if drag == "end":
            threading.Thread(target=controller.persist_position, daemon=True).start()
            return

        def _work() -> None:
            try:
                _reply(msg.get("id"), True, bridge.call(str(msg.get("method")), list(msg.get("args") or [])))
            except Exception as exc:
                logger.warning("Bridge call %s failed: %s", msg.get("method"), exc)
                _reply(msg.get("id"), False, str(exc))

        threading.Thread(target=_work, name="poa-bridge", daemon=True).start()

    window._on_script_message = _handle_message
    window._on_mapped = controller.on_window_mapped

    watcher = ClipboardWatcher(controller.handle_clipboard_change)

    def _quit_signal() -> bool:
        window.quit()
        return False

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, _quit_signal)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, _quit_signal)

    controller._apply_geometry()
    controller._apply_input_state()
    window.load()
    window.show()
    watcher.start()
    controller.start_background_services()

    if args.smoke_test:
        duration = args.test_duration or 3.0
        _schedule_smoke(args, controller, window, results, duration)

    exit_code = 0
    try:
        window.Gtk.main()
    finally:
        watcher.stop()
        controller.stop()
    if args.smoke_test:
        exit_code = 0 if results.get("ok") else 1
        print("SMOKE_RESULT " + json.dumps(results, default=str), flush=True)
    return exit_code


def _schedule_smoke(
    args: argparse.Namespace,
    controller: LinuxOverlayController,
    window: GtkOverlayWindow,
    results: dict[str, Any],
    duration: float,
) -> None:
    GLib = window.GLib
    checks: dict[str, Any] = {}

    def _exercise() -> bool:
        errors: list[str] = []
        try:
            controller.set_click_through(True)   # empty cairo.Region() input shape
            checks["click_through_on"] = controller._click_through
            controller.set_click_through(False)  # None input shape
            checks["click_through_off"] = not controller._click_through
            controller.set_opacity(0.8)
            checks["opacity"] = window.win.get_opacity() == 1.0  # see set_background_color
            controller.set_mode("compare")
            controller.set_mode("mini")
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
        checks["errors"] = errors
        window.run_js(
            "window.pywebview.api.set_opacity(0.7).then(function(r){window.__poaSmoke=JSON.stringify(r);})"
            ".catch(function(e){window.__poaSmoke='ERR '+e;})"
        )
        return False

    def _finish() -> bool:
        def _done(js_value: str | None) -> None:
            bridge_roundtrip = bool(js_value) and js_value not in ("null", "undefined") and not str(js_value).startswith("ERR")
            ok_checks = {
                "gi_gtk_webkit_import": True,
                "layer_shell_supported": window.layer is not None,
                "layer_shell_initialized": bool(window.layer and window.layer.is_layer_window(window.win)),
                "window_mapped": window.mapped_count > 0 and window.win.get_mapped(),
                "page_loaded": window.load_finished and not window.load_failed,
                "bridge_roundtrip": bridge_roundtrip and abs(controller._opacity - 0.7) < 0.01,
                "click_through_toggle": bool(checks.get("click_through_on") and checks.get("click_through_off")),
                "window_opaque": bool(checks.get("opacity")),
                "no_errors": not checks.get("errors"),
            }
            required = ["window_mapped", "page_loaded", "bridge_roundtrip", "click_through_toggle", "window_opaque", "no_errors"]
            if args.require_layer_shell:
                required += ["layer_shell_supported", "layer_shell_initialized"]
            results.update(
                {
                    "ok": all(ok_checks[k] for k in required),
                    "mode": controller.backend_name,
                    "uri": window.current_uri(),
                    "checks": ok_checks,
                    "errors": checks.get("errors", []),
                    "ld_preload": os.environ.get("LD_PRELOAD", ""),
                    "wayland": os.environ.get("WAYLAND_DISPLAY", ""),
                }
            )
            window.quit()

        window.run_js("String(window.__poaSmoke)", _done)
        return False

    GLib.timeout_add(int(max(0.5, duration * 0.4) * 1000), _exercise)
    GLib.timeout_add(int(max(1.0, duration) * 1000), _finish)
    # Safety net: never hang the test.
    GLib.timeout_add(int((duration + 8) * 1000), lambda: (window.quit(), False)[1])


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.test_duration is not None:
        args.smoke_test = True
    _configure_logging(args.smoke_test)
    mode = overlay_mode_requested(args)

    layer_shell_ok = False
    if mode == "layer-shell":
        # Must run before GTK/Wayland libraries are imported: re-execs with LD_PRELOAD when needed.
        layer_shell_ok = ensure_layer_shell_preload()

    if not args.smoke_test:
        existing = running_overlay_pid()
        if existing and existing != os.getpid():
            logger.info("Overlay already running (pid %d); asking it to show itself.", existing)
            oa._http_post_json(f"http://127.0.0.1:{args.port}/api/overlay/show", {}, timeout=2.0)
            return 0

    server_proc = ensure_backend(args.port)
    controller = LinuxOverlayController(args.port)
    controller._mode = args.mode
    pid_written = False
    try:
        if not args.smoke_test:
            write_overlay_pid()
            pid_written = True
        if mode == "browser":
            return run_browser_mode(args, controller)
        try:
            return run_gtk_mode(args, controller, layer_shell_ok)
        except (ImportError, ValueError) as exc:
            logger.error("GTK3 / WebKit2GTK 4.1 is not available (%s). Falling back to the browser mode.", exc)
            return run_browser_mode(args, controller)
    finally:
        if pid_written:
            remove_overlay_pid()
        if server_proc is not None and server_proc.poll() is None:
            server_proc.terminate()


if __name__ == "__main__":
    sys.exit(main())
