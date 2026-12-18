"""Runtime bookkeeping (PID file) for the native Linux overlay process.

The overlay (backend/overlay_linux.py) writes its PID here; the backend uses it to tell whether an overlay
is already running and to avoid launching a second one. Nothing here touches the game.
"""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
OVERLAY_PROCESS_MARKERS = ("overlay_linux.py", "overlay_app.py")


def run_dir() -> Path:
    """`$XDG_RUNTIME_DIR/path-of-assistant`, else `<repo>/.run` (git-ignored). Created on demand."""
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = Path(xdg) / "path-of-assistant" if xdg and Path(xdg).is_dir() else REPO_ROOT / ".run"
    base.mkdir(parents=True, exist_ok=True)
    return base


def overlay_pid_file() -> Path:
    return run_dir() / "overlay.pid"


def _looks_like_overlay(pid: int) -> bool:
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "ignore")
    except OSError:
        return False
    return any(marker in cmdline for marker in OVERLAY_PROCESS_MARKERS)


def read_overlay_pid(pid_file: Path | None = None) -> int | None:
    try:
        return int((pid_file or overlay_pid_file()).read_text().strip())
    except (OSError, ValueError):
        return None


def running_overlay_pid(pid_file: Path | None = None) -> int | None:
    """PID of a live overlay process, or None (stale/missing PID file, PID reused by another program)."""
    pid = read_overlay_pid(pid_file)
    if pid is None or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return None
    return pid if _looks_like_overlay(pid) else None


def write_overlay_pid(pid: int | None = None, pid_file: Path | None = None) -> Path:
    path = pid_file or overlay_pid_file()
    path.write_text(str(pid or os.getpid()), encoding="utf-8")
    return path


def remove_overlay_pid(pid_file: Path | None = None) -> None:
    path = pid_file or overlay_pid_file()
    if read_overlay_pid(path) == os.getpid():
        try:
            path.unlink()
        except OSError:
            pass
