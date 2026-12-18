#!/usr/bin/env bash
# Path of Assistant — native Linux/Wayland overlay (GTK3 + WebKit2GTK + gtk-layer-shell).
#   ./launch_overlay.sh [--port N] [--browser] [--smoke-test] [--debug] [--mode mini|compare|drawer]
# POA_OVERLAY_MODE=browser (or --browser) skips layer-shell and opens a Chromium --app window instead.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARGS=("$@")
PORT="${PORT:-8765}"
for ((i = 0; i < ${#ARGS[@]}; i++)); do
    [[ "${ARGS[i]}" == "--port" ]] && PORT="${ARGS[i + 1]:-$PORT}"
    [[ "${ARGS[i]}" == --port=* ]] && PORT="${ARGS[i]#--port=}"
done
export PORT

# Backend first (idempotent; no browser window).
"$ROOT/launch_app.sh" --no-browser

# libgtk-layer-shell must be loaded before libwayland-client, so it is preloaded.
LAYER_SHELL_LIB="${POA_GTK_LAYER_SHELL_LIB:-/usr/lib/libgtk-layer-shell.so}"
if [[ -f "$LAYER_SHELL_LIB" ]]; then
    export LD_PRELOAD="$LAYER_SHELL_LIB${LD_PRELOAD:+:$LD_PRELOAD}"
else
    echo "Warning: $LAYER_SHELL_LIB not found (pacman -S gtk-layer-shell); falling back to a plain window." >&2
fi

exec "$ROOT/.venv/bin/python" "$ROOT/backend/overlay_linux.py" --port "$PORT" "${ARGS[@]}"
