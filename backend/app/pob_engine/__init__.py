"""Exact item-swap stats from the user's own Path of Building 2 install.

``PobEngine`` keeps one ``worker.py`` process alive with PoB2 booted and the
current build loaded, so a Ctrl+C compare costs a few milliseconds. When PoB2
is not installed (Windows install or a Linux data checkout) every call returns ``None`` and the
overlay falls back to its weapon-only comparison.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .worker import pob2_layout

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).resolve().parent / "worker.py"
BOOT_TIMEOUT_S = 60.0
LOAD_TIMEOUT_S = 30.0
COMPARE_TIMEOUT_S = 10.0
# After PoB2 fails to start (e.g. a PoB2 update changed its internals) stop retrying for a while,
# so every in-game Ctrl+C does not wait on a doomed boot.
FAILURE_BACKOFF_S = 600.0


def _configured_install_dir() -> str:
    try:
        from app.config import get_settings

        return (get_settings().pob2_install_dir or "").strip()
    except Exception:  # noqa: BLE001 - settings are optional for the engine
        return ""


POB2_STEAM_APP_ID = "2694490"
POB2_PROTON_SUBDIRS = (
    "Path of Building Community (PoE2)",
    "Path of Building (PoE2)",
)


def _steam_library_roots(steam: Path) -> list[Path]:
    roots = [steam]
    vdf = steam / "steamapps" / "libraryfolders.vdf"
    try:
        text = vdf.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return roots
    for match in re.finditer(r'"path"\s+"([^"]+)"', text):
        path = Path(match.group(1).replace("\\\\", "\\"))
        if path not in roots:
            roots.append(path)
    return roots


def _linux_candidates() -> list[Path]:
    candidates: list[Path] = []
    for custom in (
        os.environ.get("POB2_PATH", "").strip(),
        os.environ.get("POB2_INSTALL_DIR", "").strip(),
        _configured_install_dir(),
    ):
        if custom:
            candidates.append(Path(custom).expanduser())
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    candidates += [
        data / "path-of-assistant" / "pob2",
        data / "PathOfBuilding-PoE2",
        data / "Path of Building (PoE2)",
        Path("/opt/PathOfBuilding-PoE2"),
    ]
    for steam in (data / "Steam", home / ".steam" / "steam"):
        for root in _steam_library_roots(steam):
            roaming = root / "steamapps" / "compatdata" / POB2_STEAM_APP_ID / "pfx" / "drive_c"
            roaming = roaming / "users" / "steamuser" / "AppData" / "Roaming"
            candidates += [roaming / sub for sub in POB2_PROTON_SUBDIRS]
    return candidates


def find_pob2_install() -> Path | None:
    """Locate Path of Building 2: a Windows install (with its ``lua51.dll``) or, on Linux, a data folder.

    On Linux the LuaJIT comes from the system, so only PoB2's own Lua sources are needed, either the flat
    install layout or a git checkout of PathOfBuilding-PoE2 (``src/Launch.lua`` + ``runtime/lua``).
    """
    if sys.platform != "win32":
        for path in _linux_candidates():
            try:
                if pob2_layout(path) is not None:
                    return path
            except OSError:
                continue
        return None
    candidates: list[Path] = []
    for custom in (_configured_install_dir(), os.environ.get("POB2_INSTALL_DIR", "").strip()):
        if custom:
            candidates.append(Path(custom))
    for env_name, sub in (
        ("APPDATA", "Path of Building Community (PoE2)"),
        ("LOCALAPPDATA", "Programs/Path of Building Community (PoE2)"),
        ("PROGRAMDATA", "Path of Building Community (PoE2)"),
        ("PROGRAMFILES", "Path of Building Community (PoE2)"),
    ):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / sub)
    for path in candidates:
        if (path / "lua51.dll").is_file() and (path / "Launch.lua").is_file() and (path / "Modules").is_dir():
            return path
    return None


class PobEngineError(RuntimeError):
    pass


class PobEngine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._loaded_key: str | None = None
        self._disabled_until = 0.0

    # -- process management -------------------------------------------------
    def _reader(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def _read_json(self, timeout: float) -> dict[str, Any]:
        while True:
            try:
                line = self._lines.get(timeout=timeout)
            except queue.Empty as exc:
                raise PobEngineError("PoB2 worker timed out") from exc
            if line is None:
                raise PobEngineError("PoB2 worker exited")
            line = line.strip()
            if line.startswith("{"):
                return json.loads(line)

    def _ensure_started(self) -> None:
        if self._proc and self._proc.poll() is None:
            return
        install = find_pob2_install()
        if not install:
            raise PobEngineError("Path of Building 2 is not installed")
        self._lines = queue.Queue()
        self._loaded_key = None
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            [sys.executable, str(WORKER), str(install)],
            cwd=str(BACKEND_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            creationflags=creationflags,
        )
        threading.Thread(target=self._reader, args=(self._proc,), daemon=True).start()
        try:
            ready = self._read_json(BOOT_TIMEOUT_S)
        except PobEngineError as exc:
            self._kill()
            self._back_off(exc)
            raise
        if not ready.get("ready"):
            self._kill()
            self._back_off(ready.get("error"))
            raise PobEngineError(str(ready.get("error") or "PoB2 failed to start"))
        logger.info("PoB2 calc engine started from %s", install)

    def _kill(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.kill()
        self._proc = None
        self._loaded_key = None

    def _request(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        assert self._proc and self._proc.stdin
        self._proc.stdin.write(json.dumps(payload) + "\n")
        self._proc.stdin.flush()
        return self._read_json(timeout)

    # -- public API -----------------------------------------------------------
    def available(self) -> bool:
        return time.monotonic() >= self._disabled_until and find_pob2_install() is not None

    def _back_off(self, reason: object) -> None:
        self._disabled_until = time.monotonic() + FAILURE_BACKOFF_S
        logger.warning(
            "PoB2 calc engine disabled for %d min (overlay falls back to weapon DPS): %s",
            FAILURE_BACKOFF_S // 60, reason,
        )

    def warm_up(self) -> None:
        """Boot PoB2 in the background so the first Ctrl+C is instant."""
        def _go() -> None:
            with self._lock:
                try:
                    self._ensure_started()
                except Exception as exc:  # noqa: BLE001
                    logger.info("PoB2 calc engine unavailable: %s", exc)
        if self.available():
            threading.Thread(target=_go, daemon=True).start()

    def compare_item(self, build_xml: str, item_text: str) -> dict[str, Any] | None:
        """Equip ``item_text`` in ``build_xml`` with PoB2 and return before/after stats per slot."""
        if not build_xml or not item_text or not self.available():
            return None
        key = hashlib.sha1(build_xml.encode("utf-8")).hexdigest()
        with self._lock:
            for attempt in range(2):
                try:
                    self._ensure_started()
                    if self._loaded_key != key:
                        loaded = self._request({"op": "load", "xml": build_xml}, LOAD_TIMEOUT_S)
                        if not loaded.get("ok"):
                            logger.info("PoB2 could not load build: %s", loaded.get("error"))
                            return None
                        self._loaded_key = key
                    result = self._request({"op": "compare", "item": item_text}, COMPARE_TIMEOUT_S)
                    return result if result.get("ok") else None
                except PobEngineError as exc:
                    logger.warning("PoB2 calc engine error (attempt %d): %s", attempt + 1, exc)
                    self._kill()
                    if "not installed" in str(exc):
                        return None
            self._back_off("PoB2 failed twice in a row")
            return None

    def shutdown(self) -> None:
        with self._lock:
            self._kill()


pob_engine = PobEngine()
