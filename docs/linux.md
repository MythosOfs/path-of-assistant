# Path of Assistant on Linux (Arch / CachyOS, Hyprland / Wayland)

The backend and web UI run anywhere Python runs. On Wayland there is additionally a **native overlay** for
Path of Exile 2 (Steam / Proton, app id `2694490`).

It is read-only, like the Windows overlay: it reads the clipboard (`wl-paste`), the window list (`hyprctl`)
and `Client.txt`. It never injects keys or mouse input (no `wtype`, `ydotool`, `xdotool`), never touches game
memory or files.

## Dependencies

```bash
sudo pacman -S --needed python uv nodejs npm \
    gtk3 webkit2gtk-4.1 gtk-layer-shell python-gobject python-cairo \
    wl-clipboard curl chromium        # chromium: only for the browser fallback / app window
```

`overlay_linux.py` uses the **system** `gi` bindings, so the virtualenv is created with
`--system-site-packages` (the launchers do this for you).

## Start

```bash
./launch_app.sh          # backend on 127.0.0.1:8765 + app window (PORT=... to change the port)
./launch_overlay.sh      # starts the backend if needed, then the overlay
./stop_app.sh            # stops overlay + backend
```

First run: build the UI once (`cd frontend && npm ci && npm run build`), the backend serves `frontend/out`.
PID files and the backend log live in `$XDG_RUNTIME_DIR/path-of-assistant/` (fallback: `.run/`, git-ignored).

You can also click **Overlay** in the web app: on Linux `POST /api/overlay/launch` starts `launch_overlay.sh`
(idempotent, a second click just shows the running overlay).

## Overlay modes

| Mode | When | What you get |
| --- | --- | --- |
| `layer-shell` (default) | Hyprland / Sway / other wlroots compositors | `OVERLAY` layer surface (above fullscreen + borderless PoE 2), namespace `path-of-assistant-overlay`, real click-through (empty input region), keyboard focus only while a drawer you opened is up (see below) |
| plain GTK window | `GtkLayerShell.is_supported()` is false (X11, GNOME, ...) | frameless always-on-top GTK/WebKit window |
| `browser` | `./launch_overlay.sh --browser` or `POA_OVERLAY_MODE=browser` | Chromium `--app=http://127.0.0.1:8765/overlay` (or `xdg-open`); clipboard auto-compare still works |

`libgtk-layer-shell.so` has to be loaded before `libwayland-client`. `launch_overlay.sh` sets
`LD_PRELOAD=/usr/lib/libgtk-layer-shell.so`; if you start `backend/overlay_linux.py` by hand without it, the
script re-executes itself with the preload (and warns). Override the path with `POA_GTK_LAYER_SHELL_LIB`.

Useful flags: `--port N`, `--mode mini|compare|drawer`, `--monitor N`, `--debug` (WebKit inspector),
`--smoke-test` / `--test-duration SEC` (starts, self-checks GTK / layer-shell / click-through / JS bridge,
prints `SMOKE_RESULT {...}` and exits 0 on success), `POA_OVERLAY_DEBUG=1` for verbose logs.

Drag the HUD by its header; the spot is remembered per mode family (same as on Windows).

### Focus over a fullscreen game

A fullscreen Proton game confines the pointer while it has keyboard focus (Wine clips the cursor), and Hyprland then
keeps every click on the game, even over an overlay layer. So:

* The drawer opened with the bind (or a HUD button) takes the keyboard exclusively. That releases the pointer, all of
  the drawer is clickable and you can type into it. A click outside goes to the game, but the drawer stays open and
  keeps the keyboard until `Esc`, the bind again, or the minimise button; then the game has keyboard and mouse back.
* The mini bar and the Ctrl+C compare card never take the keyboard, so the game keeps its keys and the next Ctrl+C
  still reaches it. While the game still confines the pointer (before the drawer was opened once), clicks on them
  go to the game: use the bind.
* The HUD is drawn opaque. WebKitGTK in software mode dropped everything outside the repainted area of a transparent
  view (hover or click made the rest of the HUD vanish), so the opacity slider has no effect on Linux.

### End-to-end test

`scripts/linux/e2e_virtual_hyprland.py` runs the real backend and overlay (port 18766) over a fake fullscreen XWayland
game in a private headless Hyprland and drives them with virtual pointer/keyboard input. It never touches your
session. Needs `hyprland`, `mutter`, `xorg-xwayland`, `grim`, `wl-clipboard`, `python-xlib`, `python-pillow`, and a
built `frontend/out`. Exit code 0 = all scenarios passed; screenshots land in `../poa-e2e-screenshots/`.

## Hotkeys = Hyprland binds

Wayland has no app-level global hotkeys, so the overlay is controlled by the local backend. Each bind just
calls an endpoint (all `POST`, no body needed):

| Endpoint | Effect |
| --- | --- |
| `/api/overlay/toggle` | toggle the drawer (mini <-> drawer); `?target=visibility` toggles show/hide instead |
| `/api/overlay/show`, `/api/overlay/hide` | show / hide the overlay |
| `/api/overlay/click-through` | toggle click-through; `{"enabled": true\|false}` sets it |
| `/api/overlay/launch` | start the overlay (idempotent) |
| `GET /api/overlay/status` | `{running, pid, status:{visible, mode, click_through, ...}}` |

### Hyprland Lua (0.55+) — `~/.config/hypr-macshell/custom/hyprland.lua` or your own Lua config

```lua
local poa = "curl -fsS -X POST http://127.0.0.1:8765/api/overlay/"

hl.bind("SUPER + grave",         hl.dsp.exec_cmd(poa .. "toggle"))          -- drawer
hl.bind("SUPER + SHIFT + grave", hl.dsp.exec_cmd(poa .. "click-through"))   -- lock / unlock click-through
hl.bind("SUPER + ALT + grave",   hl.dsp.exec_cmd(poa .. "toggle?target=visibility"))
```

### Classic `hyprland.conf`

```ini
bind = SUPER, grave, exec, curl -fsS -X POST http://127.0.0.1:8765/api/overlay/toggle
bind = SUPER SHIFT, grave, exec, curl -fsS -X POST http://127.0.0.1:8765/api/overlay/click-through
bind = SUPER ALT, grave, exec, curl -fsS -X POST "http://127.0.0.1:8765/api/overlay/toggle?target=visibility"
```

Optional: start the overlay with the session — `exec-once = /path/to/path-of-assistant/launch_overlay.sh`.

## Game detection

`hyprctl activewindow -j` / `hyprctl clients -j`: a window is PoE 2 if its class contains `steam_app_2694490`
or `pathofexile`, or its title is exactly `Path of Exile 2` (case-insensitive). Used for *Auto-hide outside
PoE 2*. Without `hyprctl` (other compositors) this degrades silently: auto-hide is a no-op.

## Files PoE 2 / PoB2 are read from

* `Client.txt`: `<steam library>/steamapps/common/Path of Exile 2/logs/Client.txt` — libraries come from
  `~/.local/share/Steam/steamapps/libraryfolders.vdf` (also `~/.steam/steam`, Flatpak Steam). Override with
  `POE2_CLIENT_TXT`.
* PoB2 builds, first match wins: `POB2_BUILDS_DIR`, Proton prefix
  `<steam library>/steamapps/compatdata/2694490/pfx/drive_c/users/steamuser/Documents/Path of Building (PoE2)/Builds`,
  `~/.local/share/Path of Building (PoE2)/Builds`, `~/Documents/Path of Building (PoE2)/Builds`.

## Troubleshooting

* `Gtk-WARNING ... layer shell` / window not on top: the preload is missing — use `launch_overlay.sh`.
* `Disabled hardware acceleration because GTK failed to initialize GL`: harmless, WebKit runs in software mode.
* Nothing happens on a bind: `curl -s http://127.0.0.1:8765/api/overlay/status` — `running: false` means the
  overlay process is not up (`./launch_overlay.sh`).
* Verify the stack without a game: `./launch_overlay.sh --smoke-test --require-layer-shell`.
