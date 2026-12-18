#!/usr/bin/env bash
# Path of Assistant — stop the Linux overlay and the background backend started by launch_app.sh.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-8765}"
RUN_DIR="${XDG_RUNTIME_DIR:-$ROOT/.run}/path-of-assistant"

stop_pidfile() {
    local file="$1" label="$2" pid
    [[ -f "$file" ]] || return 0
    pid="$(cat "$file" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
        kill "$pid" 2>/dev/null && echo "Stopped $label (pid $pid)."
        for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
    fi
    rm -f "$file"
}

stop_pidfile "$RUN_DIR/overlay.pid" "overlay"
stop_pidfile "$RUN_DIR/backend.pid" "backend"

# Backend started by the overlay itself (no pid file): match only our own uvicorn on our port.
for pid in $(pgrep -f "uvicorn app.main:app --host 127.0.0.1 --port $PORT" 2>/dev/null || true); do
    kill "$pid" 2>/dev/null && echo "Stopped backend (pid $pid)."
done
rmdir "$RUN_DIR" 2>/dev/null || true
echo "Path of Assistant stopped."
