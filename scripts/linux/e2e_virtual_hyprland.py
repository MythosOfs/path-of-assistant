#!/usr/bin/env python3
"""End-to-end test of the native Linux overlay over a fullscreen game, in a private headless Hyprland.

Nothing here touches the user's desktop: every process gets its own XDG_RUNTIME_DIR (mktemp),
its own Hyprland instance, Wayland socket and XWayland display, and the host's
HYPRLAND_INSTANCE_SIGNATURE / WAYLAND_DISPLAY / DISPLAY / DBUS_* are removed from the environment.
mutter --headless hosts a nested Hyprland; Hyprland gets a 1920x1080 headless output.

Stack under test (port 18766): `uvicorn app.main:app` and `backend/overlay_linux.py` with
gtk-layer-shell preloaded, both running from a copy of backend/ so no personal data is read or written.
A fake XWayland game (WM_CLASS steam_app_2694490, title "Path of Exile 2", fullscreen) logs every
click, key, focus and map event. Input comes from the Wayland virtual pointer/keyboard protocols;
that input injection lives only in this test harness, never in the product.

Usage: scripts/linux/e2e_virtual_hyprland.py [--screenshots DIR] [--keep-logs DIR] [--no-confine]
Exit code 0 means every scenario passed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PORT = 18766
FORBIDDEN_PORTS = {8765, 8766}
WIDTH, HEIGHT = 1920, 1080
GAME_CLASS = "steam_app_2694490"
GAME_TITLE = "Path of Exile 2"
NAMESPACE = "path-of-assistant-overlay"
HOST_DISPLAY_VARS = ("HYPRLAND_INSTANCE_SIGNATURE", "WAYLAND_DISPLAY", "DISPLAY", "WAYLAND_SOCKET",
                     "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY", "SWAYSOCK", "I3SOCK", "LD_PRELOAD",
                     "GDK_BACKEND", "QT_QPA_PLATFORM", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")


def log(msg: str) -> None:
    print(f"[e2e {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def wait_until(predicate, timeout: float, what: str, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            raise TimeoutError(f"timed out after {timeout:.0f}s waiting for {what}")
        time.sleep(interval)


# --------------------------------------------------------------------------------------------
# Fake game (runs as a child process: `e2e_virtual_hyprland.py fake-game --log FILE`)
# --------------------------------------------------------------------------------------------

def fake_game(log_path: str, confine: bool) -> None:
    from PIL import Image, ImageDraw, ImageFont
    from Xlib import X, XK, Xatom, display
    from Xlib.protocol import event

    d = display.Display()
    screen = d.screen()
    root = screen.root
    win = root.create_window(
        0, 0, WIDTH, HEIGHT, 0, screen.root_depth, X.InputOutput, X.CopyFromParent,
        background_pixel=0x3a1010,
        event_mask=(X.ExposureMask | X.ButtonPressMask | X.ButtonReleaseMask | X.KeyPressMask
                    | X.KeyReleaseMask | X.FocusChangeMask | X.StructureNotifyMask
                    | X.EnterWindowMask | X.LeaveWindowMask),
    )
    win.set_wm_class(GAME_CLASS, GAME_CLASS)
    win.set_wm_name(GAME_TITLE)
    atom = d.intern_atom
    win.change_property(atom("_NET_WM_NAME"), atom("UTF8_STRING"), 8, GAME_TITLE.encode())
    win.change_property(atom("_NET_WM_STATE"), Xatom.ATOM, 32, [atom("_NET_WM_STATE_FULLSCREEN")])
    win.set_wm_protocols([atom("WM_DELETE_WINDOW")])
    gc = win.create_gc(foreground=0xffffff, background=0x3a1010)
    out = open(log_path, "a", buffering=1)
    counts = {"click": 0, "key": 0}
    state = {"focused": False, "w": WIDTH, "h": HEIGHT}

    def emit(kind: str, **fields) -> None:
        out.write(json.dumps({"t": time.time(), "type": kind, **fields}) + "\n")

    big = ImageFont.load_default(size=96)
    small = ImageFont.load_default(size=36)

    def redraw() -> None:
        w, h = state["w"], state["h"]
        img = Image.new("RGB", (w, h), (58, 16, 16))
        draw = ImageDraw.Draw(img)
        for x in range(0, w, 120):
            draw.line([(x, 0), (x, h)], fill=(80, 28, 24))
        for y in range(0, h, 120):
            draw.line([(0, y), (w, y)], fill=(80, 28, 24))
        draw.text((w // 2, h // 2 - 60), "FAKE PoE 2 FULLSCREEN", font=big, fill=(240, 220, 160), anchor="mm")
        draw.text((w // 2, h // 2 + 60),
                  f"clicks {counts['click']}   keys {counts['key']}   focus {'yes' if state['focused'] else 'no'}",
                  font=small, fill=(220, 200, 190), anchor="mm")
        raw = img.tobytes("raw", "BGRX")
        rows = max(1, 200_000 // (w * 4))
        for y in range(0, h, rows):
            n = min(rows, h - y)
            win.put_image(gc, 0, y, w, n, X.ZPixmap, 24, 0, raw[y * w * 4:(y + n) * w * 4])
        d.flush()

    def grab() -> None:
        # Wine clips the cursor to a fullscreen window while it is active (an X pointer grab with confine_to).
        status = win.grab_pointer(True, X.ButtonPressMask | X.ButtonReleaseMask | X.PointerMotionMask,
                                  X.GrabModeAsync, X.GrabModeAsync, win, X.NONE, X.CurrentTime)
        emit("grab", status=status)

    win.map()
    d.flush()
    emit("start", pid=os.getpid(), confine=confine)
    while True:
        ev = d.next_event()
        if ev.type == X.Expose and ev.count == 0:
            redraw()
        elif ev.type == X.ButtonPress:
            counts["click"] += 1
            emit("click", x=ev.event_x, y=ev.event_y, root_x=ev.root_x, root_y=ev.root_y, button=ev.detail)
            redraw()
        elif ev.type == X.KeyPress:
            counts["key"] += 1
            sym = d.keycode_to_keysym(ev.detail, 0)
            emit("key", keycode=ev.detail, evdev=ev.detail - 8, keysym=XK.keysym_to_string(sym) or hex(sym),
                 state=ev.state)
            redraw()
        elif ev.type == X.FocusIn:
            state["focused"] = True
            emit("focus_in", mode=ev.mode, detail=ev.detail)
            if confine and ev.mode == X.NotifyNormal:
                grab()
            redraw()
        elif ev.type == X.FocusOut:
            state["focused"] = False
            emit("focus_out", mode=ev.mode, detail=ev.detail)
            if confine and ev.mode == X.NotifyNormal:
                d.ungrab_pointer(X.CurrentTime)
                emit("ungrab")
            redraw()
        elif ev.type == X.MapNotify:
            emit("map")
            # Ask the window manager for real fullscreen, like a game switching to exclusive fullscreen.
            req = event.ClientMessage(window=win, client_type=atom("_NET_WM_STATE"),
                                      data=(32, [1, atom("_NET_WM_STATE_FULLSCREEN"), 0, 1, 0]))
            root.send_event(req, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
            d.flush()
        elif ev.type == X.UnmapNotify:
            emit("unmap")
        elif ev.type == X.ConfigureNotify:
            if (ev.width, ev.height) != (state["w"], state["h"]):
                state["w"], state["h"] = ev.width, ev.height
                emit("configure", x=ev.x, y=ev.y, w=ev.width, h=ev.height)
        elif ev.type == X.EnterNotify:
            emit("enter", x=ev.event_x, y=ev.event_y)
        elif ev.type == X.LeaveNotify:
            emit("leave", x=ev.event_x, y=ev.event_y)
        elif ev.type == X.ClientMessage:
            emit("client_message")
            return


# --------------------------------------------------------------------------------------------
# Minimal Wayland client for zwlr_virtual_pointer_v1 / zwp_virtual_keyboard_v1
# --------------------------------------------------------------------------------------------

BTN_LEFT, BTN_RIGHT = 0x110, 0x111
KEY = {"esc": 1, "backspace": 14, "tab": 15, "enter": 28, "lctrl": 29, "lshift": 42, "lalt": 56,
       "space": 57, "super": 125, "o": 24, "a": 30, "c": 46, "v": 47, "x": 45, "w": 17}
_ROWS = {"1234567890-=": 2, "qwertyuiop[]": 16, "asdfghjkl;'`": 30, "\\zxcvbnm,./": 43}
_SHIFTED = {"!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9",
            ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", ":": ";", '"': "'", "~": "`", "|": "\\",
            "<": ",", ">": ".", "?": "/"}
MOD_SHIFT, MOD_CTRL, MOD_ALT, MOD_SUPER = 1, 4, 8, 64


def char_key(ch: str) -> tuple[int, bool]:
    if ch == " ":
        return KEY["space"], False
    shift = ch.isupper() or ch in _SHIFTED
    base = _SHIFTED.get(ch, ch.lower())
    for row, first in _ROWS.items():
        if base in row:
            return first + row.index(base), shift
    raise ValueError(f"no key for {ch!r}")


class WaylandInput:
    def __init__(self, socket_path: str, keymap: bytes):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(socket_path)
        self.next_id = 2
        self.buf = b""
        self.globals: dict[str, tuple[int, int]] = {}
        self.registry = self._new()
        self._send(1, 1, self._u32(self.registry))
        self.roundtrip()
        seat = self._bind("wl_seat", 1)
        vpm = self._bind("zwlr_virtual_pointer_manager_v1", 1)
        vkm = self._bind("zwp_virtual_keyboard_manager_v1", 1)
        self.pointer = self._new()
        self._send(vpm, 0, self._u32(seat) + self._u32(self.pointer))
        self.keyboard = self._new()
        self._send(vkm, 0, self._u32(seat) + self._u32(self.keyboard))
        fd = os.memfd_create("poa-e2e-keymap")
        os.write(fd, keymap + b"\0")
        self._send(self.keyboard, 0, self._u32(1) + self._u32(len(keymap) + 1), fds=[fd])
        os.close(fd)
        self.roundtrip()

    @staticmethod
    def _u32(v: int) -> bytes:
        return struct.pack("<I", v & 0xFFFFFFFF)

    @staticmethod
    def _str(s: str) -> bytes:
        data = s.encode() + b"\0"
        return struct.pack("<I", len(data)) + data + b"\0" * (-len(data) % 4)

    def _new(self) -> int:
        self.next_id += 1
        return self.next_id - 1

    def _send(self, obj: int, opcode: int, payload: bytes = b"", fds: list[int] | None = None) -> None:
        msg = struct.pack("<II", obj, ((8 + len(payload)) << 16) | opcode) + payload
        if fds:
            self.sock.sendmsg([msg], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack(f"{len(fds)}i", *fds))])
        else:
            self.sock.sendall(msg)

    def _bind(self, iface: str, version: int) -> int:
        if iface not in self.globals:
            raise RuntimeError(f"compositor does not offer {iface}")
        name, _ = self.globals[iface]
        new = self._new()
        self._send(self.registry, 0, self._u32(name) + self._str(iface) + self._u32(version) + self._u32(new))
        return new

    def roundtrip(self) -> None:
        cb = self._new()
        self._send(1, 0, self._u32(cb))
        while True:
            while len(self.buf) < 8 or len(self.buf) < (struct.unpack_from("<I", self.buf, 4)[0] >> 16):
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise RuntimeError("Wayland connection closed")
                self.buf += chunk
            obj, word = struct.unpack_from("<II", self.buf)
            size, opcode = word >> 16, word & 0xFFFF
            body, self.buf = self.buf[8:size], self.buf[size:]
            if obj == 1 and opcode == 0:
                oid, code = struct.unpack_from("<II", body)
                raise RuntimeError(f"Wayland protocol error on object {oid} code {code}: {body[12:].split(b'\0')[0]!r}")
            if obj == self.registry and opcode == 0:
                name, slen = struct.unpack_from("<II", body)
                iface = body[8:8 + slen - 1].decode()
                version = struct.unpack_from("<I", body, 8 + slen + (-slen % 4))[0]
                self.globals.setdefault(iface, (name, version))
            if obj == cb and opcode == 0:
                return

    @staticmethod
    def _ms() -> int:
        return int(time.monotonic() * 1000)

    def move(self, x: float, y: float) -> None:
        self._send(self.pointer, 1, b"".join(self._u32(v) for v in (self._ms(), round(x), round(y), WIDTH, HEIGHT)))
        self._send(self.pointer, 4)
        self.roundtrip()

    def click(self, x: float, y: float, button: int = BTN_LEFT) -> None:
        # Arrive with motion like a hand: the compositor re-picks the surface under the pointer only on motion,
        # so a press at the previous spot after an input-region change would go to the old surface.
        self.move(x + 4, y + 4)
        time.sleep(0.05)
        self.move(x, y)
        time.sleep(0.05)
        for state in (1, 0):
            self._send(self.pointer, 2, self._u32(self._ms()) + self._u32(button) + self._u32(state))
            self._send(self.pointer, 4)
            self.roundtrip()
            time.sleep(0.03)

    def drag(self, x0: float, y0: float, x1: float, y1: float, steps: int = 12) -> None:
        self.move(x0 + 4, y0 + 4)  # hover first, like a hand does
        time.sleep(0.1)
        self.move(x0, y0)
        time.sleep(0.1)
        self._send(self.pointer, 2, self._u32(self._ms()) + self._u32(BTN_LEFT) + self._u32(1))
        self._send(self.pointer, 4)
        self.roundtrip()
        for i in range(1, steps + 1):
            self.move(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
            time.sleep(0.02)
        self._send(self.pointer, 2, self._u32(self._ms()) + self._u32(BTN_LEFT) + self._u32(0))
        self._send(self.pointer, 4)
        self.roundtrip()

    def _mods(self, mask: int) -> None:
        self._send(self.keyboard, 2, self._u32(mask) + self._u32(0) + self._u32(0) + self._u32(0))

    def _key(self, code: int, state: int) -> None:
        self._send(self.keyboard, 1, self._u32(self._ms()) + self._u32(code) + self._u32(state))

    def press(self, code: int, mods: tuple[str, ...] = ()) -> None:
        mod_codes = {"shift": (KEY["lshift"], MOD_SHIFT), "ctrl": (KEY["lctrl"], MOD_CTRL),
                     "alt": (KEY["lalt"], MOD_ALT), "super": (KEY["super"], MOD_SUPER)}
        mask = 0
        for m in mods:
            mcode, mbit = mod_codes[m]
            mask |= mbit
            self._key(mcode, 1)
            self._mods(mask)
        self._key(code, 1)
        self.roundtrip()
        time.sleep(0.02)
        self._key(code, 0)
        for m in reversed(mods):
            mcode, mbit = mod_codes[m]
            mask &= ~mbit
            self._key(mcode, 0)
            self._mods(mask)
        self.roundtrip()
        time.sleep(0.02)

    def type_text(self, text: str) -> None:
        for ch in text:
            code, shift = char_key(ch)
            self.press(code, ("shift",) if shift else ())

    def close(self) -> None:
        self.sock.close()


# --------------------------------------------------------------------------------------------
# Isolated session: mutter host -> nested Hyprland -> XWayland, backend, overlay, fake game
# --------------------------------------------------------------------------------------------

HYPR_CONFIG = """
hl.monitor({{ output = "WAYLAND-1", disabled = true }})
hl.monitor({{ output = "HEADLESS-1", mode = "{w}x{h}@60", position = "0x0", scale = 1 }})
hl.config({{
  xwayland = {{ enabled = true }},
  animations = {{ enabled = false }},
  misc = {{ disable_hyprland_logo = true, disable_splash_rendering = true, disable_watchdog_warning = true }},
}})
hl.layer_rule({{ name = "{ns}", match = {{ namespace = "{ns}" }}, no_anim = true }})
local poa = "curl -fsS -X POST http://127.0.0.1:{port}/api/overlay/"
hl.bind("SUPER + O", hl.dsp.exec_cmd(poa .. "toggle"))
hl.bind("SUPER + SHIFT + O", hl.dsp.exec_cmd(poa .. "click-through"))
hl.bind("SUPER + ALT + O", hl.dsp.exec_cmd(poa .. "toggle?target=visibility"))
"""

BACKEND_IGNORE = shutil.ignore_patterns(
    "__pycache__", ".pytest_cache", "tests", "evals", ".env", "*.log", "sessions.db*", "overlay_*.json",
    "tmp_uploads", "pob_builds", "item_translations.json", "trade_price_state.*")


class Session:
    def __init__(self, keep_logs: Path | None):
        self.rt = Path(tempfile.mkdtemp(prefix="poa-e2e-"))
        os.chmod(self.rt, 0o700)
        self.keep_logs = keep_logs
        self.procs: list[subprocess.Popen] = []
        self.sig = ""
        self.wl_socket = ""
        self.x_display = ""
        self.xwayland_pid = 0
        self.hypr: subprocess.Popen | None = None
        self.input: WaylandInput | None = None
        self.confine = True
        home = self.rt / "home"
        for sub in ("", ".config", ".cache", ".local/share", ".local/state"):
            (home / sub).mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in HOST_DISPLAY_VARS}
        env.update(HOME=str(home), XDG_RUNTIME_DIR=str(self.rt), XDG_CONFIG_HOME=str(home / ".config"),
                   XDG_CACHE_HOME=str(home / ".cache"), XDG_DATA_HOME=str(home / ".local/share"),
                   XDG_STATE_HOME=str(home / ".local/state"), POA_E2E_RUNTIME=str(self.rt))
        for key in [k for k in env if k.startswith(("DBUS_", "HYPR", "WAYLAND", "XDG_SESSION", "XDG_SEAT"))]:
            env.pop(key)
        self.base_env = env

    # -- process helpers ---------------------------------------------------------------------
    def spawn(self, name: str, cmd: list[str], env: dict[str, str], cwd: Path | None = None) -> subprocess.Popen:
        out = open(self.rt / f"{name}.log", "ab")
        proc = subprocess.Popen(cmd, env=env, cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        out.close()
        self.procs.append(proc)
        return proc

    def wl_env(self) -> dict[str, str]:
        env = dict(self.base_env)
        env.update(WAYLAND_DISPLAY=self.wl_socket, HYPRLAND_INSTANCE_SIGNATURE=self.sig, DISPLAY=self.x_display,
                   XDG_SESSION_TYPE="wayland")
        return env

    def hyprctl(self, *args: str, as_json: bool = True):
        env = dict(self.base_env, HYPRLAND_INSTANCE_SIGNATURE=self.sig)
        cmd = ["hyprctl", "-j", *args] if as_json else ["hyprctl", *args]
        res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
        return json.loads(res.stdout) if as_json else res.stdout

    # -- startup -----------------------------------------------------------------------------
    def start_display(self) -> None:
        conf = self.rt / "hyprland.lua"
        conf.write_text(HYPR_CONFIG.format(w=WIDTH, h=HEIGHT, ns=NAMESPACE, port=PORT))
        self.spawn("mutter", ["dbus-run-session", "--", "mutter", "--headless", "--no-x11",
                              "--wayland-display=host-0", "--virtual-monitor", "640x480"], self.base_env)
        wait_until(lambda: (self.rt / "host-0").exists(), 20, "mutter host socket")
        self.hypr = self.spawn("hyprland", ["Hyprland", "-c", str(conf)],
                               dict(self.base_env, WAYLAND_DISPLAY="host-0"))
        hypr_dir = self.rt / "hypr"
        sock = wait_until(lambda: next(hypr_dir.glob("*/.socket.sock"), None) if hypr_dir.exists() else None,
                          30, "Hyprland control socket")
        self.sig = sock.parent.name
        wait_until(lambda: self._hyprctl_ok(), 20, "hyprctl to answer")
        inst = [i for i in self.hyprctl("instances") if i.get("instance") == self.sig]
        self.wl_socket = inst[0]["wl_socket"] if inst else "wayland-1"
        self.hyprctl("output", "create", "headless", as_json=False)
        wait_until(lambda: any(m["name"] == "HEADLESS-1" and m["width"] == WIDTH and not m.get("disabled")
                               for m in self.hyprctl("monitors")), 20, "HEADLESS-1 at 1920x1080")
        monitors = self.hyprctl("monitors")
        active = [(m["name"], m["width"], m["height"], m["x"], m["y"]) for m in monitors]
        if active != [("HEADLESS-1", WIDTH, HEIGHT, 0, 0)]:
            raise RuntimeError(f"unexpected monitor layout: {active}")
        self.x_display = wait_until(self._find_xwayland, 20, "XWayland display")
        log(f"virtual Hyprland {self.sig[:12]}... wayland={self.wl_socket} DISPLAY={self.x_display}")
        keymap = subprocess.run(["xkbcli", "compile-keymap", "--layout", "us"], capture_output=True,
                                check=True, env=self.base_env).stdout
        self.input = WaylandInput(str(self.rt / self.wl_socket), keymap)

    def _hyprctl_ok(self) -> bool:
        try:
            self.hyprctl("version")
            return True
        except (json.JSONDecodeError, subprocess.SubprocessError):
            return False

    def _own_pids(self) -> list[int]:
        """Every process whose environment carries this session's runtime dir."""
        marker = f"POA_E2E_RUNTIME={self.rt}".encode()
        pids = []
        for entry in os.listdir("/proc"):
            if not entry.isdigit() or int(entry) == os.getpid():
                continue
            try:
                with open(f"/proc/{entry}/environ", "rb") as fh:
                    if marker in fh.read().split(b"\0"):
                        pids.append(int(entry))
            except OSError:
                continue
        return pids

    def _find_xwayland(self) -> str:
        for pid in self._own_pids():
            try:
                argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if argv and argv[0].endswith(b"Xwayland"):
                disp = next((a.decode() for a in argv[1:] if a.startswith(b":")), "")
                if disp and Path(f"/tmp/.X11-unix/X{disp[1:]}").exists():
                    self.xwayland_pid = pid
                    return disp
        return ""

    def start_stack(self, confine: bool, game_log: Path) -> None:
        for port in (PORT,):
            if port in FORBIDDEN_PORTS:
                raise SystemExit(f"refusing to use port {port}")
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    raise SystemExit(f"port {port} is already in use")
        game_cmd = [sys.executable, str(Path(__file__).resolve()), "fake-game", "--log", str(game_log)]
        if confine:
            game_cmd.append("--confine")
        self.spawn("fake-game", game_cmd, self.wl_env())
        wait_until(lambda: (self.game_client() or {}).get("fullscreen") == 2, 20, "fake game in fullscreen 2")
        copy = self.rt / "app"
        shutil.copytree(REPO / "backend", copy / "backend", ignore=BACKEND_IGNORE)
        (copy / "frontend").mkdir()
        (copy / "frontend" / "out").symlink_to(REPO / "frontend" / "out")
        client_txt = self.rt / "Client.txt"
        client_txt.write_text("")
        py = str(REPO / ".venv" / "bin" / "python") if (REPO / ".venv" / "bin" / "python").exists() else sys.executable
        env = self.wl_env()
        env.update(POE2_CLIENT_TXT=str(client_txt), PORT=str(PORT))
        self.spawn("backend", [py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
                   env, cwd=copy / "backend")
        wait_until(lambda: self.http("GET", "/api/health") is not None, 60, "backend health")
        overlay_env = dict(env, LD_PRELOAD="/usr/lib/libgtk-layer-shell.so", GDK_BACKEND="wayland")
        self.spawn("overlay", [py, str(copy / "backend" / "overlay_linux.py"), "--port", str(PORT)], overlay_env,
                   cwd=copy)
        wait_until(lambda: self.overlay_layer(), 40, "overlay layer surface")

    # -- state queries -----------------------------------------------------------------------
    def http(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except (OSError, ValueError):
            return None

    def game_client(self) -> dict | None:
        return next((c for c in self.hyprctl("clients") if c.get("class") == GAME_CLASS), None)

    def overlay_layer(self) -> dict | None:
        for mon in self.hyprctl("layers").values():
            for level in mon.get("levels", {}).values():
                for layer in level:
                    if layer.get("namespace") == NAMESPACE:
                        return layer
        return None

    def screenshot(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["grim", "-o", "HEADLESS-1", str(path)], env=self.wl_env(), check=True, timeout=15)

    # -- teardown ----------------------------------------------------------------------------
    def close(self) -> None:
        if self.input:
            self.input.close()
        if self.keep_logs:
            self.keep_logs.mkdir(parents=True, exist_ok=True)
            for f in [*self.rt.glob("*.log"), *self.rt.glob("*.jsonl"), *self.rt.glob("*.png"), *self.rt.glob("*.json")]:
                shutil.copy(f, self.keep_logs / f.name)
            for f in (self.rt / "app" / "backend" / "data").glob("overlay*"):
                shutil.copy(f, self.keep_logs / f.name)
        for proc in reversed(self.procs):
            if proc is self.hypr or proc.poll() is not None:
                continue
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for proc in self.procs:
            if proc is not self.hypr:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
        if self.hypr and self.hypr.poll() is None and self.sig:
            try:  # a clean exit lets Xwayland remove its /tmp/.X11-unix socket and lock file
                subprocess.run(["hyprctl", "eval", "hl.dispatch(hl.dsp.exit())"], timeout=5, capture_output=True,
                               env=dict(self.base_env, HYPRLAND_INSTANCE_SIGNATURE=self.sig))
                self.hypr.wait(timeout=10)
            except (subprocess.SubprocessError, OSError):
                pass
        for proc in self.procs:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=5)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    os.killpg(proc.pid, signal.SIGKILL)
        for _ in range(50):
            stray = self._own_pids()
            if not stray:
                break
            for pid in stray:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            time.sleep(0.1)
        if self.x_display and self.xwayland_pid:
            n = self.x_display[1:]
            lock = Path(f"/tmp/.X{n}-lock")
            try:
                ours = lock.exists() and int(lock.read_text().strip()) == self.xwayland_pid
            except ValueError:
                ours = False
            if ours:
                lock.unlink(missing_ok=True)
                Path(f"/tmp/.X11-unix/X{n}").unlink(missing_ok=True)
        shutil.rmtree(self.rt, ignore_errors=True)


# --------------------------------------------------------------------------------------------
# Scenarios
# --------------------------------------------------------------------------------------------

MODIFIER_CODES = {29, 42, 54, 56, 97, 100, 125, 126}  # Hyprland hands modifier presses of a bind to the focused app
MINI, COMPARE, DRAWER = (340, 38), (430, 460), (450, 660)
ITEM_TEXT = """Item Class: Rings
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


class Failed(AssertionError):
    pass


def check(cond, msg: str) -> None:
    if not cond:
        raise Failed(msg)


class Run:
    def __init__(self, session: Session, shots: Path):
        self.s = session
        self.inp = session.input
        self.shots = shots
        self.game_log = session.rt / "game-events.jsonl"
        self.snaps = open(session.rt / "hypr-snapshots.jsonl", "a", buffering=1)
        self.notes: dict[str, list[str]] = {}
        self.current = ""

    def note(self, msg: str) -> None:
        self.notes.setdefault(self.current, []).append(msg)
        log(f"  {msg}")

    # -- observation ---------------------------------------------------------------------------
    def mark(self) -> int:
        return len(self.game_log.read_text().splitlines())

    def game_input(self, since: int) -> tuple[list[dict], list[dict]]:
        events = [json.loads(line) for line in self.game_log.read_text().splitlines()[since:]]
        clicks = [e for e in events if e["type"] == "click"]
        keys = [e for e in events if e["type"] == "key" and e["evdev"] not in MODIFIER_CODES]
        return clicks, keys

    def snapshot(self, label: str) -> dict | None:
        """hyprctl clients/layers after every input; the game has to stay mapped in real fullscreen."""
        clients, layers = self.s.hyprctl("clients"), self.s.hyprctl("layers")
        self.snaps.write(json.dumps({"t": time.time(), "label": label, "clients": clients, "layers": layers}) + "\n")
        game = next((c for c in clients if c.get("class") == GAME_CLASS), None)
        check(game is not None, f"{label}: fake game window is gone")
        check(game["fullscreen"] == 2 and game["mapped"] and not game["hidden"],
              f"{label}: game left fullscreen/mapped state: fullscreen={game['fullscreen']} "
              f"mapped={game['mapped']} hidden={game['hidden']}")
        return self.s.overlay_layer()

    def layer(self) -> dict:
        layer = self.s.overlay_layer()
        check(layer is not None, "overlay layer surface is not mapped")
        return layer

    def wait_size(self, size: tuple[int, int], what: str, timeout: float = 6) -> dict:
        try:
            return wait_until(lambda: (lambda l: l if l and (l["w"], l["h"]) == size else None)(self.s.overlay_layer()),
                              timeout, what)
        except TimeoutError:
            raise Failed(f"{what}: overlay is {self.s.overlay_layer()}, expected {size[0]}x{size[1]}") from None

    def stable(self, size: tuple[int, int], what: str, seconds: float = 1.5) -> dict:
        """No despawn, no bounce (e.g. a double toggle via run_js + SSE echo) for `seconds`."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            layer = self.layer()
            check((layer["w"], layer["h"]) == size, f"{what}: overlay changed to {layer['w']}x{layer['h']}")
            time.sleep(0.1)
        return layer

    def hud_pixels(self, layer: dict, name: str, keep: bool = False) -> tuple[float, int, "object"]:
        from PIL import Image

        path = (self.shots / name) if keep else (self.s.rt / name)
        self.s.screenshot(path)
        img = Image.open(path).convert("RGB")
        crop = img.crop((layer["x"], layer["y"], layer["x"] + layer["w"], layer["y"] + layer["h"]))
        px = crop.load()
        samples = [px[x, y] for x in range(2, crop.width - 2, 4) for y in range(2, crop.height - 2, 4)]
        dark = sum(1 for p in samples if sum(p) < 60) / len(samples)   # HUD background, the game is brighter
        ink = sum(1 for p in samples if sum(p) > 300)                   # text, icons, borders
        return dark, ink, crop

    def hud_intact(self, layer: dict, name: str, min_ink: int, keep: bool = False):
        dark, ink, crop = self.hud_pixels(layer, name, keep)
        check(dark > 0.6 and ink >= min_ink,
              f"{name}: HUD content missing (dark {dark:.0%}, ink {ink}) - partially despawned/transparent")
        return crop

    # -- input -----------------------------------------------------------------------------------
    def click(self, x: float, y: float, label: str) -> dict | None:
        self.inp.click(x, y)
        time.sleep(0.3)
        return self.snapshot(f"click {label} @{x:.0f},{y:.0f}")

    def key(self, name: str, *mods: str) -> dict | None:
        self.inp.press(KEY[name], mods)
        time.sleep(0.3)
        return self.snapshot(f"key {'+'.join((*mods, name))}")

    def type(self, text: str) -> None:
        self.inp.type_text(text)
        time.sleep(0.3)
        self.snapshot(f"type {text!r}")

    def state(self) -> dict:
        return self.s.http("GET", "/api/overlay/state") or {}

    def game_reacts(self, what: str) -> None:
        m = self.mark()
        self.click(300, 900, "game area")
        self.key("a")
        try:
            wait_until(lambda: all(self.game_input(m)), 3, f"{what}: click and key in the game")
        except TimeoutError:
            pass
        clicks, keys = self.game_input(m)
        check([(c["x"], c["y"]) for c in clicks] == [(300, 900)], f"{what}: game clicks {clicks}")
        check([k["keysym"] for k in keys] == ["a"], f"{what}: game keys {keys}")

    def game_untouched(self, since: int, what: str) -> None:
        clicks, keys = self.game_input(since)
        check(not clicks and not keys, f"{what}: game received clicks {clicks} keys {keys}")

    # -- scenarios -------------------------------------------------------------------------------
    def s1_start(self) -> None:
        """Game focused at start, mini bar visible; a click and a key reach the game."""
        layer = self.wait_size(MINI, "mini bar after start")
        check((layer["x"], layer["y"]) == (790, 8), f"mini bar at {layer['x']},{layer['y']}, expected 790,8")
        wait_until(lambda: self.hud_pixels(self.layer(), "boot.png")[0] > 0.6, 40, "the HUD page to paint")
        self.hud_intact(layer, "01-mini-over-fake-game.png", 10, keep=True)
        self.game_reacts("game at start")
        if self.s.confine:
            m = self.mark()
            self.click(layer["x"] + 265, layer["y"] + 19, "mini Bind while the game confines the pointer")
            clicks, _ = self.game_input(m)
            check(len(clicks) == 1 and self.layer()["w"] == MINI[0],
                  f"expected the confined game to keep this click (clicks {clicks}, overlay {self.layer()})")
            self.note("documented: while a fullscreen XWayland game confines the pointer, a click on the mini bar "
                      "goes to the game; the drawer bind is the way in")

    def s2_toggle(self) -> None:
        """Toggle opens the 450x660 drawer, stable; the game stays fullscreen."""
        m = self.mark()
        self.key("o", "super")
        layer = self.wait_size(DRAWER, "drawer after Super+O")
        check((layer["x"], layer["y"]) == (1458, 12), f"drawer at {layer['x']},{layer['y']}")
        self.stable(DRAWER, "drawer after Super+O")
        self.game_untouched(m, "Super+O")
        check(self.s.http("POST", "/api/overlay/toggle") is not None, "POST /api/overlay/toggle failed")
        self.wait_size(MINI, "mini after POST toggle")
        self.stable(MINI, "mini after POST toggle", 1.0)
        self.s.http("POST", "/api/overlay/toggle")
        self.wait_size(DRAWER, "drawer after second POST toggle")
        layer = self.stable(DRAWER, "drawer after POST toggle")
        self.snapshot("after POST toggle")
        self.hud_intact(layer, "s2-drawer.png", 80)

    def s3_drawer(self) -> None:
        """Real tab/button clicks change the UI, background clicks keep it, typing shows up; game gets nothing."""
        m = self.mark()
        layer = self.layer()
        ox, oy = layer["x"], layer["y"]
        _, _, before = self.hud_pixels(layer, "s3-before.png")
        self.click(ox + 225, oy + 85, "tab Quick AI")
        after = self.hud_intact(layer, "s3-quick-ai.png", 80)
        check(_diff(before, after, (0, 110, 450, 320)) > 0.05, "Quick AI tab click did not change the drawer")
        self.click(ox + 205, oy + 604, "chat input")
        self.type("hello exile")
        typed = self.hud_intact(layer, "s3-typed.png", 80)
        check(_diff(after, typed, (12, 588, 398, 620)) > 0.02, "typed text does not show in the chat input")
        self.key("a", "ctrl")
        self.key("backspace")
        self.click(ox + 374, oy + 85, "tab Build & HUD")
        build = self.hud_intact(layer, "s3-build.png", 80)
        check(_diff(typed, build, (0, 110, 450, 560)) > 0.05, "Build & HUD tab click did not change the drawer")

        def prefs() -> dict:
            return self.state().get("preferences") or {}

        check(prefs().get("auto_compare_clipboard") is True, f"unexpected preferences {prefs()}")
        self.click(ox + 410, oy + 381, "setting Auto-Compare")
        try:
            wait_until(lambda: prefs().get("auto_compare_clipboard") is False, 4, "Auto-Compare off")
            self.click(ox + 410, oy + 381, "setting Auto-Compare")
            wait_until(lambda: prefs().get("auto_compare_clipboard") is True, 4, "Auto-Compare on")
        except TimeoutError as exc:
            raise Failed(f"settings checkbox: {exc}") from None

        target = self.s.rt / "Client-typed.txt"
        target.write_text("")
        self.click(ox + 200, oy + 298, "Client.txt input")
        self.key("a", "ctrl")
        self.type(str(target))
        self.click(ox + 398, oy + 298, "Client.txt Set")
        try:
            wait_until(lambda: (self.state().get("client_log") or {}).get("log_path") == str(target), 5,
                       "typed Client.txt path in the backend")
        except TimeoutError:
            raise Failed(f"typed path not applied: {(self.state().get('client_log') or {}).get('log_path')}") from None

        for x, y, what in ((225, 329, "gap between cards"), (420, 190, "card padding"), (300, 20, "header"),
                           (225, 645, "footer")):
            self.click(ox + x, oy + y, f"near miss: {what}")
            self.stable(DRAWER, f"near-miss click on {what}", 0.5)
        self.hud_intact(self.layer(), "s3-near-miss.png", 80)

        def near(layer: dict | None, x: int, y: int) -> bool:
            return bool(layer) and abs(layer["x"] - x) <= 30 and abs(layer["y"] - y) <= 30

        self.inp.drag(ox + 100, oy + 20, ox - 100, oy + 120)
        time.sleep(0.3)
        moved = self.snapshot("drag header")
        check(near(moved, ox - 200, oy + 100), f"drag by (-200, +100) moved the drawer to {moved}")
        self.inp.drag(moved["x"] + 100, moved["y"] + 20, ox + 100, oy + 20)
        time.sleep(0.3)
        back = self.snapshot("drag header back")
        check(near(back, ox, oy), f"drag back ended at {back}")
        self.stable(DRAWER, "after drag")
        self.click(ox + 225, oy + 85, "tab Quick AI")
        self.inp.move(ox + 300, oy + 400)
        time.sleep(0.4)
        self.hud_intact(self.layer(), "02-drawer-clicked-over-fake-game.png", 80, keep=True)
        self.game_untouched(m, "drawer interaction")

    def s4_outside(self) -> None:
        """Click outside with the drawer open: the click goes to the game, the drawer stays open with the keyboard."""
        m = self.mark()
        self.click(300, 900, "outside the drawer")
        self.key("a")
        layer = self.stable(DRAWER, "drawer after an outside click")
        clicks, keys = self.game_input(m)
        check([(c["x"], c["y"]) for c in clicks] == [(300, 900)], f"outside click not in the game: {clicks}")
        check(not keys, f"keys leaked to the game while the drawer is open: {keys}")
        m = self.mark()
        self.click(layer["x"] + 225, layer["y"] + 300, "drawer after the outside click")
        self.stable(DRAWER, "drawer clicked again")
        self.hud_intact(self.layer(), "s4-drawer.png", 80)
        self.game_untouched(m, "drawer click after an outside click")
        self.note("defined: an outside click reaches the game, the drawer stays open and keeps the keyboard "
                  "until Esc / the bind / minimise")

    def s5_collapse(self) -> None:
        """Esc and a second toggle collapse to the mini bar; the game gets focus, clicks and keys back."""
        m = self.mark()
        self.key("esc")
        self.wait_size(MINI, "mini after Esc")
        self.game_untouched(m, "Esc in the drawer")
        self.stable(MINI, "mini after Esc", 1.0)
        self.hud_intact(self.layer(), "s5-mini.png", 10)
        try:
            self.game_reacts("game after Esc")
            self.key("o", "super")
            self.wait_size(DRAWER, "drawer via Super+O")
            self.key("o", "super")
            self.wait_size(MINI, "mini via second Super+O")
            self.stable(MINI, "mini after second toggle", 1.0)
            self.game_reacts("game after second toggle")
            mini = self.layer()
            m = self.mark()
            self.click(mini["x"] + 265, mini["y"] + 19, "mini Bind")
            drawer = self.wait_size(DRAWER, "drawer via the mini bar button")
            self.click(drawer["x"] + 400, drawer["y"] + 20, "drawer minimise")
            self.wait_size(MINI, "mini via the minimise button")
            self.game_untouched(m, "mini bar / minimise clicks")
            self.game_reacts("game after minimise")
        except TimeoutError as exc:
            raise Failed(str(exc)) from None

    def s6_click_through(self) -> None:
        """Click-through ON: HUD visible, clicks reach the game. OFF: the HUD takes the click."""
        self.key("o", "super", "shift")
        layer = self.wait_size(MINI, "mini with click-through")
        try:
            wait_until(lambda: (self.s.http("GET", "/api/overlay/status") or {}).get("status", {}).get("click_through"),
                       4, "click-through on")
        except TimeoutError:
            raise Failed("click-through bind did not enable click-through") from None
        self.hud_intact(layer, "s6-click-through.png", 10)
        m = self.mark()
        x, y = layer["x"] + 100, layer["y"] + 19
        self.click(x, y, "mini bar with click-through")
        clicks, _ = self.game_input(m)
        check([(c["x"], c["y"]) for c in clicks] == [(x, y)], f"click-through click did not reach the game: {clicks}")
        self.key("o", "super", "shift")
        try:
            wait_until(lambda: (self.s.http("GET", "/api/overlay/status") or {}).get("status", {})
                       .get("click_through") is False, 4, "click-through off")
        except TimeoutError:
            raise Failed("click-through bind did not disable click-through") from None
        m = self.mark()
        self.click(x, y, "mini bar without click-through")
        self.stable(MINI, "mini after click", 0.5)
        clicks, _ = self.game_input(m)
        check(not clicks, f"game received a click on the interactive HUD: {clicks}")

    def s7_compare(self) -> None:
        """wl-copy of item text -> compare card (visible, clickable); visibility toggle hides and shows."""
        m = self.mark()
        subprocess.run(["wl-copy"], input=ITEM_TEXT.encode(), env=self.s.wl_env(), check=True, timeout=5)
        layer = self.wait_size(COMPARE, "compare card after wl-copy", 10)
        self.snapshot("compare card")
        time.sleep(0.5)
        self.hud_intact(layer, "03-compare-over-fake-game.png", 40, keep=True)
        self.key("a")
        _, keys = self.game_input(m)
        check([k["keysym"] for k in keys] == ["a"], f"the compare card took the game's keys: {keys}")
        m = self.mark()
        self.click(layer["x"] + 338, layer["y"] + 20, "compare card Drawer button")
        self.wait_size(DRAWER, "drawer via the compare card")
        self.game_untouched(m, "compare card click")
        self.key("esc")
        self.wait_size(MINI, "mini after Esc")
        for how in ("bind", "POST"):
            for visible in (False, True):
                if how == "bind":
                    self.key("o", "super", "alt")
                else:
                    self.s.http("POST", "/api/overlay/toggle?target=visibility")
                try:
                    wait_until(lambda: (self.s.overlay_layer() is not None) == visible, 5,
                               f"overlay {'shown' if visible else 'hidden'} via {how}")
                except TimeoutError as exc:
                    raise Failed(str(exc)) from None
                self.snapshot(f"visibility {how} -> {visible}")
        self.stable(MINI, "mini after hide/show", 1.0)
        self.hud_intact(self.layer(), "s7-shown-again.png", 10)
        self.game_reacts("game at the end")

    def run(self) -> bool:
        scenarios = [self.s1_start, self.s2_toggle, self.s3_drawer, self.s4_outside, self.s5_collapse,
                     self.s6_click_through, self.s7_compare]
        results = []
        failed = False
        for i, fn in enumerate(scenarios, 1):
            self.current = f"{i}"
            if failed:
                results.append((i, "SKIP", fn.__doc__.strip(), ""))
                continue
            log(f"scenario {i}: {fn.__doc__.strip()}")
            try:
                fn()
                results.append((i, "PASS", fn.__doc__.strip(), ""))
            except (Failed, TimeoutError) as exc:
                failed = True
                results.append((i, "FAIL", fn.__doc__.strip(), str(exc)))
                self.s.screenshot(self.s.rt / f"fail-scenario-{i}.png")
        print()
        for i, status, doc, err in results:
            print(f"{status}  {i}. {doc}" + (f"\n      {err}" if err else ""))
            for n in self.notes.get(str(i), []):
                print(f"      {n}")
        (self.s.rt / "summary.json").write_text(json.dumps(
            [{"scenario": i, "status": st, "what": doc, "error": err, "notes": self.notes.get(str(i), [])}
             for i, st, doc, err in results], indent=2))
        print(f"screenshots: {self.shots}")
        return not failed


def _diff(a, b, box) -> float:
    """Share of sampled pixels inside `box` that differ visibly between two crops."""
    pa, pb = a.crop(box).load(), b.crop(box).load()
    w, h = box[2] - box[0], box[3] - box[1]
    pts = [(x, y) for x in range(0, w, 2) for y in range(0, h, 2)]
    return sum(1 for x, y in pts if sum(abs(i - j) for i, j in zip(pa[x, y], pb[x, y])) > 60) / len(pts)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "fake-game":
        p = argparse.ArgumentParser()
        p.add_argument("cmd")
        p.add_argument("--log", required=True)
        p.add_argument("--confine", action="store_true")
        a = p.parse_args()
        fake_game(a.log, a.confine)
        return 0
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--screenshots", type=Path, default=REPO.parent / "poa-e2e-screenshots")
    p.add_argument("--keep-logs", type=Path)
    p.add_argument("--no-confine", dest="confine", action="store_false",
                   help="do not emulate Wine's fullscreen cursor clip in the fake game")
    args = p.parse_args()
    session = Session(args.keep_logs)
    session.confine = args.confine

    def on_signal(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGHUP, on_signal)
    try:
        session.start_display()
        game_log = session.rt / "game-events.jsonl"
        session.start_stack(args.confine, game_log)
        log(f"game: {json.dumps({k: session.game_client()[k] for k in ('class', 'title', 'fullscreen', 'xwayland', 'size')})}")
        log(f"overlay layer: {session.overlay_layer()}")
        args.screenshots.mkdir(parents=True, exist_ok=True)
        return 0 if Run(session, args.screenshots).run() else 1
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
