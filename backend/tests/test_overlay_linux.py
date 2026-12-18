from __future__ import annotations

import json
import re
import stat
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import overlay_app as oa
import overlay_linux as ol

FRONTEND_HUD = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "OverlayHUD.tsx"
REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- game window detection
@pytest.mark.parametrize(
    "window",
    [
        {"class": "steam_app_2694490", "title": "whatever"},
        {"class": "PathOfExileSteam.exe", "title": ""},
        {"class": "", "initialClass": "STEAM_APP_2694490"},
        {"class": "wine", "title": "Path of Exile 2"},
        {"class": "x", "title": "PATH OF EXILE 2"},
    ],
)
def test_is_game_window_positive(window):
    assert ol.is_game_window(window) is True


@pytest.mark.parametrize(
    "window",
    [
        None,
        {},
        "not a dict",
        {"class": "firefox", "title": "Path of Exile 2 build guide - Mozilla Firefox"},
        {"class": "steam_app_1234", "title": "Other game"},
    ],
)
def test_is_game_window_negative(window):
    assert ol.is_game_window(window) is False


def test_hyprctl_missing_degrades_without_crash(monkeypatch):
    monkeypatch.setattr(ol.shutil, "which", lambda name: None)
    assert ol.hyprctl_json("activewindow") is None
    assert ol.active_window_is_game() is None
    assert ol.game_window_present() is None


def test_hyprctl_active_and_clients(monkeypatch):
    payloads = {
        "activewindow": {"class": "steam_app_2694490", "title": "Path of Exile 2"},
        "clients": [{"class": "kitty"}, {"class": "steam_app_2694490"}],
    }
    monkeypatch.setattr(ol, "hyprctl_json", lambda *args, **kw: payloads[args[0]])
    assert ol.active_window_is_game() is True
    assert ol.game_window_present() is True
    payloads["activewindow"] = {"class": "kitty"}
    payloads["clients"] = [{"class": "kitty"}]
    assert ol.active_window_is_game() is False
    assert ol.game_window_present() is False


def test_hyprctl_json_handles_bad_output(monkeypatch):
    class Proc:
        returncode = 0
        stdout = "not json"

    monkeypatch.setattr(ol.shutil, "which", lambda name: "/usr/bin/hyprctl")
    monkeypatch.setattr(ol.subprocess, "run", lambda *a, **k: Proc())
    assert ol.hyprctl_json("activewindow") is None


# ---------------------------------------------------------------- LD_PRELOAD guard
def test_layer_shell_preloaded_detection(tmp_path: Path):
    maps = tmp_path / "maps"
    maps.write_text("7f00 r-xp /usr/lib/libwayland-client.so.0\n")
    assert ol.layer_shell_preloaded({}, str(maps)) is False
    assert ol.layer_shell_preloaded({"LD_PRELOAD": "/usr/lib/libgtk-layer-shell.so"}, str(maps)) is True
    maps.write_text("7f00 r-xp /usr/lib/libgtk-layer-shell.so.0.9\n")
    assert ol.layer_shell_preloaded({}, str(maps)) is True


def test_build_reexec_env_prepends_and_marks():
    env = ol.build_reexec_env({"LD_PRELOAD": "/x/other.so", "A": "1"}, "/usr/lib/libgtk-layer-shell.so")
    assert env["LD_PRELOAD"] == "/usr/lib/libgtk-layer-shell.so:/x/other.so"
    assert env[ol.REEXEC_ENV] == "1" and env["A"] == "1"


def test_ensure_preload_reexecs_once(monkeypatch):
    monkeypatch.setattr(ol, "layer_shell_preloaded", lambda env=None, maps_path="": False)
    monkeypatch.setattr(ol, "find_layer_shell_lib", lambda: "/usr/lib/libgtk-layer-shell.so")
    calls: list[tuple] = []
    ol.ensure_layer_shell_preload(["/repo/backend/overlay_linux.py", "--port", "1"], {"PATH": "/bin"}, lambda *a: calls.append(a))
    assert len(calls) == 1
    exe, argv, env = calls[0]
    assert argv[1].endswith("overlay_linux.py") and argv[2:] == ["--port", "1"]
    assert env["LD_PRELOAD"] == "/usr/lib/libgtk-layer-shell.so"


def test_ensure_preload_no_loop_and_no_lib(monkeypatch):
    monkeypatch.setattr(ol, "layer_shell_preloaded", lambda env=None, maps_path="": False)
    called: list[Any] = []
    # already re-executed once: warn and fall back instead of looping
    assert ol.ensure_layer_shell_preload(["x"], {ol.REEXEC_ENV: "1"}, lambda *a: called.append(a)) is False
    # library not installed: fall back
    monkeypatch.setattr(ol, "find_layer_shell_lib", lambda: None)
    assert ol.ensure_layer_shell_preload(["x"], {}, lambda *a: called.append(a)) is False
    assert called == []


def test_ensure_preload_noop_when_preloaded(monkeypatch):
    monkeypatch.setattr(ol, "layer_shell_preloaded", lambda env=None, maps_path="": True)
    assert ol.ensure_layer_shell_preload(["x"], {}, lambda *a: pytest.fail("must not exec")) is True


# ---------------------------------------------------------------- JS bridge
def _frontend_bridge_methods() -> set[str]:
    text = FRONTEND_HUD.read_text(encoding="utf-8")
    block = re.search(r"^interface PyWebViewBridge \{(.*?)^\}", text, re.S | re.M).group(1)
    return set(re.findall(r"^\s+(\w+)\?:", block, re.M))


def test_bridge_exposes_every_method_the_frontend_uses():
    used = _frontend_bridge_methods()
    assert {"set_mode", "set_opacity", "set_click_through", "close_overlay", "get_hotkey", "compare_clipboard_now"} <= used
    assert used <= set(ol.BRIDGE_METHODS)
    # And the controller really implements what the bridge dispatches to.
    controller = ol.LinuxOverlayController(1)
    bridge = ol.LinuxOverlayBridge(controller)
    for name in used - {"set_mode", "compare_clipboard_now", "hide_overlay"}:
        assert hasattr(controller, name), name
    assert bridge.call("get_hotkey", [])["ok"] is True


def test_user_script_contents():
    js = ol.bridge_user_script()
    assert "window.pywebview" in js and "webkit.messageHandlers.poa" in js
    assert "pywebviewready" in js and "__poaBridgeResolve" in js
    assert "pywebview-drag-region" in js
    for name in ol.BRIDGE_METHODS:
        assert f'"{name}"' in js


def test_bridge_rejects_unknown_methods():
    bridge = ol.LinuxOverlayBridge(ol.LinuxOverlayController(1))
    with pytest.raises(ValueError):
        bridge.call("__import__", ["os"])
    with pytest.raises(ValueError):
        bridge.call("stop", [])


# ---------------------------------------------------------------- controller
class FakeWindow:
    def __init__(self, work=(0, 0, 1920, 1080)):
        self._work = work
        self.calls: list[tuple] = []
        self.js: list[str] = []

    def work_area(self):
        return self._work

    def place(self, x, y, w, h):
        self.calls.append(("place", x, y, w, h))

    def show(self):
        self.calls.append(("show",))

    def hide(self):
        self.calls.append(("hide",))

    def set_click_through(self, v):
        self.calls.append(("click_through", v))

    def set_keyboard_mode(self, v):
        self.calls.append(("keyboard", v))

    def run_js(self, js, callback=None):
        self.js.append(js)

    def quit(self):
        self.calls.append(("quit",))

    def last(self, kind):
        return [c for c in self.calls if c[0] == kind][-1]


ITEM = """Item Class: Rings
Rarity: Rare
Viper Loop
Ruby Ring
--------
Item Level: 79
--------
+28% to Fire Resistance (implicit)
--------
+78 to maximum Life
"""


def make_controller(tmp_path: Path, *, clipboard="", posts=None, window=None):
    posts = posts if posts is not None else []
    window = window or FakeWindow()

    def post(url, payload, timeout=5.0):
        posts.append((url, payload))
        return {"ok": True}

    c = ol.LinuxOverlayController(
        8765,
        window=window,
        positions_path=tmp_path / "pos.json",
        settings_path=tmp_path / "settings.json",
        http_post=post,
        http_get=lambda url, timeout=2.0: None,
        read_clipboard=lambda: clipboard,
        is_game_active=lambda: True,
    )
    return c, window, posts


def test_default_geometry_matches_windows_layout():
    work = (0, 0, 1920, 1080)
    assert ol.default_geometry("mini", work) == (790, 8, 340, 38)
    assert ol.default_geometry("drawer", work) == (1458, 12, 450, 660)


def test_set_mode_places_window_and_toggles_keyboard(tmp_path):
    c, win, _ = make_controller(tmp_path)
    assert c.set_mode("drawer", activate=True)["mode"] == "drawer"
    assert win.last("place") == ("place", 1458, 12, 450, 660)
    assert win.last("click_through") == ("click_through", False)
    assert win.last("keyboard") == ("keyboard", "exclusive")
    assert c.set_mode("bogus")["mode"] == "mini"
    assert win.last("keyboard") == ("keyboard", "none")


def test_only_an_opened_drawer_takes_the_keyboard(tmp_path):
    """Regression: with ON_DEMAND a focused fullscreen XWayland game kept the pointer, so no click reached the HUD;
    the mini bar and the Ctrl+C compare card must never take the game's keys."""
    c, win, _ = make_controller(tmp_path, clipboard=ITEM)
    c.set_mode("mini")
    assert win.last("keyboard") == ("keyboard", "none")
    c.handle_clipboard_change()
    assert c._mode == "compare" and win.last("keyboard") == ("keyboard", "none")
    c.toggle_drawer()  # Super+O / POST /api/overlay/toggle
    assert c._mode == "drawer" and win.last("keyboard") == ("keyboard", "exclusive")
    # frontend setMode echo + SSE echo of the same command keep the grab
    ol.LinuxOverlayBridge(c).call("set_mode", ["drawer"])
    c.set_mode("drawer")
    assert win.last("keyboard") == ("keyboard", "exclusive")
    assert c.get_status()["keyboard"] == "exclusive"
    c.hide()
    assert c.keyboard_mode() == "none"
    c.show()
    assert c.keyboard_mode() == "exclusive"
    ol.LinuxOverlayBridge(c).call("set_mode", ["mini"])  # Esc / minimise in the page
    assert win.last("keyboard") == ("keyboard", "none")
    c.set_mode("compare")  # a later popup does not inherit the old grab
    assert win.last("keyboard") == ("keyboard", "none")


def test_click_through_forces_mini_passive_keyboard_and_empty_region(tmp_path):
    c, win, _ = make_controller(tmp_path)
    c.set_mode("drawer")
    res = c.set_click_through(True)
    assert res == {"click_through": True, "mode": "mini"}
    assert win.last("click_through") == ("click_through", True)
    assert win.last("keyboard") == ("keyboard", "none")
    c.set_click_through(False)
    assert win.last("click_through") == ("click_through", False)
    assert win.last("keyboard") == ("keyboard", "none")  # unlocking the mini bar must not steal game keys


def test_expanding_unlocks_click_through_and_tells_server(tmp_path):
    c, win, posts = make_controller(tmp_path)
    c.set_click_through(True)
    c.set_mode("compare")
    assert c._click_through is False
    deadline = time.time() + 2
    while time.time() < deadline and not any(u.endswith("/api/overlay/config") for u, _ in posts):
        time.sleep(0.02)
    assert any(u.endswith("/api/overlay/config") and p == {"click_through": False} for u, p in posts)


def test_opacity_is_clamped(tmp_path):
    c, win, _ = make_controller(tmp_path)
    assert c.set_opacity(0.1)["opacity"] == ol.OPACITY_MIN
    assert c.set_opacity(5)["opacity"] == 1.0
    assert c.set_opacity("junk")["opacity"] == 0.94
    # Regression: window opacity < 1 made WebKitGTK drop everything outside the repainted rect.
    assert not [call for call in win.calls if call[0] == "opacity"]


def test_visibility_commands(tmp_path):
    c, win, posts = make_controller(tmp_path)
    c.handle_native_command("hide")
    assert win.last("hide") and c.get_status()["visible"] is False
    c.handle_native_command("toggle_visible")
    assert c.get_status()["visible"] is True
    c.handle_native_command("show")
    c.handle_native_command("toggle_drawer")
    assert c._mode == "drawer"
    c.handle_native_command("toggle_drawer")
    assert c._mode == "mini"
    assert any(u.endswith("/api/overlay/command") and p["command"] == "toggle_drawer" for u, p in posts)
    assert any(u.endswith("/api/overlay/status") for u, _ in posts)
    assert any("__poaOverlayCommand" in js for js in win.js)


def test_click_through_command_toggles_and_sets(tmp_path):
    c, win, _ = make_controller(tmp_path)
    c.handle_native_command("click_through", {"enabled": None})
    assert c._click_through is True
    c.handle_native_command("click_through", {"enabled": None})
    assert c._click_through is False
    c.handle_native_command("click_through", {"enabled": True})
    assert c._click_through is True
    c.handle_native_command("nonsense")  # ignored


def test_clipboard_pipeline_matches_windows_behaviour(tmp_path):
    c, win, posts = make_controller(tmp_path, clipboard=ITEM)
    c.handle_clipboard_change()
    compare = [(u, p) for u, p in posts if u.endswith("/api/overlay/compare-item")]
    assert compare == [("http://127.0.0.1:8765/api/overlay/compare-item", {"raw_text": ITEM.strip(), "source": "clipboard"})]
    assert c._mode == "compare"  # popup opens from the mini HUD
    c.handle_clipboard_change()  # same text inside the debounce window
    assert len([1 for u, _ in posts if u.endswith("compare-item")]) == 1


def test_clipboard_ignores_non_items_and_respects_auto_compare(tmp_path):
    c, _, posts = make_controller(tmp_path, clipboard="hello world")
    c.handle_clipboard_change()
    assert posts == []
    c2, _, posts2 = make_controller(tmp_path, clipboard=ITEM)
    c2.set_auto_compare(False)
    c2.handle_clipboard_change()
    assert posts2 == []


def test_compare_clipboard_now_reports_reason(tmp_path):
    c, _, _ = make_controller(tmp_path, clipboard="nothing")
    res = c.compare_clipboard_now()
    assert res["ok"] is False and "PoE 2" in res["reason"]
    c2, _, posts = make_controller(tmp_path, clipboard=ITEM)
    assert c2.compare_clipboard_now()["ok"] is True
    assert posts[0][1]["source"] == "hotkey"


def test_drag_moves_clamps_and_persists_anchor(tmp_path):
    c, win, _ = make_controller(tmp_path)
    c.set_mode("mini")
    start = c._origin
    c.move_by(-100, 40)
    assert c._origin == (start[0] - 100, start[1] + 40)
    c.move_by(-99999, -99999)
    assert c._origin == (0, 0)
    c.move_by(50, 60)
    c.persist_position()
    saved = oa._load_anchor(tmp_path / "pos.json")
    assert saved == (50, 60, "left")
    # next mode opens from the same anchor
    c.set_mode("drawer")
    assert win.last("place")[1:3] == (50, 60)
    # a fresh controller restores it
    c2, win2, _ = make_controller(tmp_path)
    c2.set_mode("mini")
    assert win2.last("place")[1:3] == (50, 60)


def test_hotkey_api_is_wayland_aware(tmp_path):
    c, _, _ = make_controller(tmp_path)
    hk = c.get_hotkey()["hotkey"]
    assert hk["external"] is True and hk["label"] == ol.WAYLAND_HOTKEY_LABEL
    res = c.set_hotkey(192, 0, "`")
    assert res["ok"] is False and "Hyprland" in res["reason"]
    assert c.pause_hotkey(True)["ok"] is True


def test_close_overlay_quits_window(tmp_path):
    c, win, _ = make_controller(tmp_path)
    c.close_overlay()
    assert win.last("quit")
    assert c._stop_event.is_set()


def test_sse_line_dispatches_only_native_commands(tmp_path):
    c, win, _ = make_controller(tmp_path)
    c._handle_sse_line(": keepalive")
    c._handle_sse_line("data: not json")
    c._handle_sse_line('data: {"type": "item_compared", "payload": {}}')
    assert c._mode == "mini"
    msg = {"type": "overlay_native_command", "payload": {"command": "toggle_drawer", "payload": {}}}
    c._handle_sse_line("data: " + json.dumps(msg))
    assert c._mode == "drawer"


def test_mapped_reapplies_input_state(tmp_path):
    c, win, _ = make_controller(tmp_path)
    c._click_through = True
    c.on_window_mapped()
    assert win.last("click_through") == ("click_through", True)
    assert win.last("keyboard") == ("keyboard", "none")
    assert win.last("place")


# ---------------------------------------------------------------- clipboard watcher / reader
def _fake_bin(tmp_path: Path, name: str, body: str) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    exe = bindir / name
    exe.write_text("#!/bin/sh\n" + body + "\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return bindir


def test_clipboard_watcher_skips_initial_event_and_cleans_up(tmp_path, monkeypatch):
    # fake `wl-paste --watch`: announces the existing clipboard, then two changes, then stays alive
    bindir = _fake_bin(tmp_path, "wl-paste", "echo changed; sleep 0.2; echo changed; sleep 0.2; echo changed; sleep 30")
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    seen: list[int] = []
    watcher = ol.ClipboardWatcher(lambda: seen.append(1))
    assert watcher.start() == "wl-paste"
    deadline = time.time() + 5
    while time.time() < deadline and len(seen) < 2:
        time.sleep(0.05)
    assert len(seen) == 2
    proc = watcher._proc
    assert proc is not None and proc.poll() is None
    watcher.stop()
    assert proc.poll() is not None  # child process cleaned up


def test_clipboard_watcher_without_any_reader(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert ol.ClipboardWatcher(lambda: None).start() == "none"


def test_read_clipboard_text_uses_wl_paste(tmp_path, monkeypatch):
    bindir = _fake_bin(tmp_path, "wl-paste", "printf 'Item Class: Rings'")
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    assert ol.read_clipboard_text() == "Item Class: Rings"


def test_read_clipboard_text_failure_is_empty(tmp_path, monkeypatch):
    bindir = _fake_bin(tmp_path, "wl-paste", "exit 1")
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    assert ol.read_clipboard_text() == ""


def test_x11_fallback_when_no_wayland(tmp_path, monkeypatch):
    bindir = _fake_bin(tmp_path, "xclip", "printf 'from x11'")
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert ol.read_clipboard_text() == "from x11"
    assert ol.ClipboardWatcher(lambda: None).start() == "x11-poll"


# ---------------------------------------------------------------- modes / CLI
def test_overlay_mode_selection(monkeypatch):
    parser = ol.build_parser()
    assert ol.overlay_mode_requested(parser.parse_args([]), {}) == "layer-shell"
    assert ol.overlay_mode_requested(parser.parse_args(["--browser"]), {}) == "browser"
    assert ol.overlay_mode_requested(parser.parse_args([]), {ol.MODE_ENV: "Browser"}) == "browser"


def test_cli_flags():
    args = ol.build_parser().parse_args(["--smoke-test", "--test-duration", "2.5", "--port", "18765", "--require-layer-shell"])
    assert args.smoke_test and args.test_duration == 2.5 and args.port == 18765 and args.require_layer_shell


def test_browser_command_prefers_chromium_app(monkeypatch):
    monkeypatch.setattr(ol.shutil, "which", lambda n: f"/usr/bin/{n}" if n == "chromium" else None)
    assert ol.browser_command("http://x/overlay") == ["/usr/bin/chromium", "--app=http://x/overlay"]
    monkeypatch.setattr(ol.shutil, "which", lambda n: None)
    assert ol.browser_command("http://x/overlay") == ["xdg-open", "http://x/overlay"]


def test_overlay_app_dispatches_to_linux(monkeypatch):
    monkeypatch.setattr(oa.sys, "platform", "linux")
    monkeypatch.setattr(ol, "main", lambda argv=None: 7)
    with pytest.raises(SystemExit) as exc:
        oa.main()
    assert exc.value.code == 7


# ---------------------------------------------------------------- repo scripts
@pytest.mark.parametrize("name", ["launch_app.sh", "launch_overlay.sh", "stop_app.sh"])
def test_launch_scripts_are_executable_and_sane(name):
    path = REPO_ROOT / name
    assert path.stat().st_mode & stat.S_IXUSR
    text = path.read_text()
    assert text.startswith("#!/usr/bin/env bash")
    for banned in ("wtype", "ydotool", "xdotool"):
        assert banned not in text


def test_launch_overlay_preloads_layer_shell():
    assert "LD_PRELOAD" in (REPO_ROOT / "launch_overlay.sh").read_text()
    assert "libgtk-layer-shell.so" in (REPO_ROOT / "launch_overlay.sh").read_text()


def test_no_input_injection_tools_in_overlay_code():
    code = Path(ol.__file__).read_text()
    # Only the module docstring may mention them (as a prohibition).
    body = code.split('"""', 2)[2]
    for banned in ("wtype", "ydotool", "xdotool", "uinput"):
        assert banned not in body


def test_pid_runtime_helpers(tmp_path, monkeypatch):
    from app import overlay_runtime as rt

    pid_file = tmp_path / "overlay.pid"
    assert rt.running_overlay_pid(pid_file) is None
    pid_file.write_text("999999")
    assert rt.running_overlay_pid(pid_file) is None  # stale
    pid_file.write_text("not a number")
    assert rt.running_overlay_pid(pid_file) is None
    # this very process is not an overlay process -> a recycled PID is not mistaken for it
    rt.write_overlay_pid(pid_file=pid_file)
    assert rt.running_overlay_pid(pid_file) is None
    monkeypatch.setattr(rt, "OVERLAY_PROCESS_MARKERS", ("pytest", "python"))
    assert rt.running_overlay_pid(pid_file) is not None
    rt.remove_overlay_pid(pid_file)
    assert not pid_file.exists()


def test_run_dir_prefers_xdg_runtime_dir(tmp_path, monkeypatch):
    from app import overlay_runtime as rt

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert rt.run_dir() == tmp_path / "path-of-assistant"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "missing"))
    assert rt.run_dir() == rt.REPO_ROOT / ".run"
