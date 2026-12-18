#!/usr/bin/env bash
# Path of Assistant — Linux launcher: starts the local backend (serves the UI) and opens it as an app window.
#   ./launch_app.sh [--no-browser]        PORT=8765 by default
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-8765}"
URL="http://127.0.0.1:${PORT}"
RUN_DIR="${XDG_RUNTIME_DIR:-$ROOT/.run}/path-of-assistant"
PID_FILE="$RUN_DIR/backend.pid"
LOG_FILE="$RUN_DIR/backend.log"
OPEN_BROWSER=1
[[ "${1:-}" == "--no-browser" ]] && OPEN_BROWSER=0

mkdir -p "$RUN_DIR"

healthy() { curl -fsS --max-time 2 "$URL/api/health" >/dev/null 2>&1; }

ensure_venv() {
    command -v uv >/dev/null 2>&1 || { echo "uv is required (https://docs.astral.sh/uv/)." >&2; exit 1; }
    # --system-site-packages: the system gi / GTK3 / WebKit2GTK / gtk-layer-shell bindings must stay importable.
    [[ -x "$ROOT/.venv/bin/python" ]] || uv venv --system-site-packages "$ROOT/.venv"
    if ! "$ROOT/.venv/bin/python" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
        uv pip install --python "$ROOT/.venv/bin/python" -r "$ROOT/backend/requirements.txt"
    fi
}

if ! healthy; then
    ensure_venv
    [[ -d "$ROOT/frontend/out" ]] || echo "Note: frontend/out is missing - run 'cd frontend && npm ci && npm run build' for the web UI." >&2
    (
        cd "$ROOT/backend"
        nohup "$ROOT/.venv/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" \
            >"$LOG_FILE" 2>&1 </dev/null &
        echo $! >"$PID_FILE"
    )
    for _ in $(seq 1 60); do
        healthy && break
        sleep 0.4
    done
    healthy || { echo "Backend did not become healthy; see $LOG_FILE" >&2; exit 1; }
fi
echo "Path of Assistant backend ready at $URL"

if [[ "$OPEN_BROWSER" == 1 ]]; then
    for browser in chromium chromium-browser google-chrome-stable google-chrome brave; do
        if command -v "$browser" >/dev/null 2>&1; then
            nohup "$browser" "--app=$URL" --window-size=1180,820 >/dev/null 2>&1 </dev/null &
            exit 0
        fi
    done
    command -v xdg-open >/dev/null 2>&1 && xdg-open "$URL" >/dev/null 2>&1 || echo "Open $URL in your browser."
fi
