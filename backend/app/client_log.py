from __future__ import annotations

import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# PoE 2 Client.txt patterns (read-only log parsing — 100% ToS-safe, never touches game memory/files)
_TIMESTAMP_PREFIX = r"^(?P<ts>\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s+.*?\]\s*"

ZONE_ENTERED_RE = re.compile(
    _TIMESTAMP_PREFIX
    + r":\s*(?:You have entered\s+(?P<zone>.+?)\.|(?P<zone_tr>.+?)\s+bölgesine girdiniz\.)\s*$",
    re.IGNORECASE,
)

# Universal PoE 2 zone transition line (works in English, Turkish, and all client locales)
LOADING_SCREEN_ZONE_RE = re.compile(
    _TIMESTAMP_PREFIX + r"\[LOADING SCREEN\]\s*\((?P<zone>[^)]+)\)\s*Duration\s*=",
    re.IGNORECASE,
)

LEVEL_UP_RE = re.compile(
    _TIMESTAMP_PREFIX
    + r":\s*(?P<name>[^\s(]+)\s+\((?P<cls>[^)]+)\)\s+(?:is now level|artık seviye)\s+(?P<level>\d+)\s*$",
    re.IGNORECASE,
)

AREA_GEN_RE = re.compile(
    _TIMESTAMP_PREFIX
    + r"Generating level\s+(?P<area_level>\d+)\s+area\s+\"(?P<area_id>[^\"]+)\"",
    re.IGNORECASE,
)

STEAM_LIBRARY_PATH_RE = re.compile(r'"path"\s+"([^"]+)"')

INITIAL_TAIL_BYTES = 256 * 1024  # Read only last 256 KB on startup (fast even for 500 MB logs)


def _linux_steam_roots() -> list[Path]:
    """Default Steam install roots on Linux (native, legacy symlinks, Debian layout, Flatpak)."""
    home = Path.home()
    xdg_data = Path(os.environ.get("XDG_DATA_HOME", "").strip() or home / ".local/share")
    return [
        xdg_data / "Steam",
        home / ".local/share/Steam",
        home / ".steam/steam",
        home / ".steam/root",
        home / ".steam/debian-installation",
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    ]


def _parse_library_paths(text: str) -> list[Path]:
    paths: list[Path] = []
    for raw_path in STEAM_LIBRARY_PATH_RE.findall(text):
        # VDF escapes backslashes (C:\\Games -> C:\Games); POSIX paths are unaffected.
        paths.append(Path(raw_path.replace("\\\\", "\\")))
    return paths


def _discover_steam_libraries() -> list[Path]:
    """Read Steam libraryfolders.vdf to locate custom Steam library folders (Windows drives, Linux mounts).

    On Linux every default Steam root is also returned as a library itself, so a missing or unreadable
    vdf still finds the standard install.
    """
    candidates = [
        Path(r"C:\Program Files (x86)\Steam\steamapps\libraryfolders.vdf"),
        Path(r"C:\Program Files\Steam\steamapps\libraryfolders.vdf"),
    ]
    linux_roots: list[Path] = []
    if sys.platform != "win32":
        linux_roots = _linux_steam_roots()
        for root in linux_roots:
            candidates.append(root / "steamapps" / "libraryfolders.vdf")
            candidates.append(root / "config" / "libraryfolders.vdf")

    roots: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        key = str(p) if sys.platform != "win32" else str(p).lower()
        if key not in seen:
            seen.add(key)
            roots.append(p)

    for vdf in candidates:
        try:
            if not vdf.is_file():
                continue
            text = vdf.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for p in _parse_library_paths(text):
            _add(p)
    for root in linux_roots:
        try:
            if root.is_dir():
                _add(root)
        except OSError:
            continue
    return roots


def detect_client_txt_path(configured_path: str = "") -> Path | None:
    """Locate Path of Exile 2's logs/Client.txt automatically (Steam & Standalone installs)."""
    if configured_path:
        custom = Path(configured_path).expanduser()
        if custom.is_file():
            return custom

    env_override = os.environ.get("POE2_CLIENT_TXT", "").strip()
    if env_override:
        p = Path(env_override).expanduser()
        if p.is_file():
            return p

    candidates: list[Path] = []

    # 1. Dynamic Steam library folders from libraryfolders.vdf
    for lib_root in _discover_steam_libraries():
        candidates.append(lib_root / "steamapps/common/Path of Exile 2/logs/Client.txt")

    # 2. Common Windows drives & standalone GGG client locations
    for drive in ("C", "D", "E", "F", "G"):
        candidates.extend(
            [
                Path(f"{drive}:/Program Files (x86)/Steam/steamapps/common/Path of Exile 2/logs/Client.txt"),
                Path(f"{drive}:/SteamLibrary/steamapps/common/Path of Exile 2/logs/Client.txt"),
                Path(f"{drive}:/Games/Steam/steamapps/common/Path of Exile 2/logs/Client.txt"),
                Path(f"{drive}:/Program Files (x86)/Grinding Gear Games/Path of Exile 2/logs/Client.txt"),
                Path(f"{drive}:/Program Files/Grinding Gear Games/Path of Exile 2/logs/Client.txt"),
                Path(f"{drive}:/Games/Path of Exile 2/logs/Client.txt"),
            ]
        )

    # 3. Proton / Linux Steam fallback (Client.txt lives in the game install dir, not in the Wine prefix)
    for steam_root in _linux_steam_roots():
        candidates.append(steam_root / "steamapps/common/Path of Exile 2/logs/Client.txt")

    found: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        key = str(p).lower() if sys.platform == "win32" else str(p)
        if key in seen:
            continue
        seen.add(key)
        try:
            if p.is_file():
                found.append(p)
        except OSError:
            continue

    if not found:
        return None

    # Prefer the most recently modified Client.txt if multiple installs exist
    found.sort(key=lambda item: item.stat().st_mtime, reverse=True)
    return found[0]


def parse_client_log_line(line: str) -> dict[str, Any] | None:
    """Parse a single PoE 2 Client.txt line into a structured event dict (or None if irrelevant)."""
    stripped = line.strip()
    if not stripped:
        return None

    m_zone = ZONE_ENTERED_RE.match(stripped)
    if m_zone:
        zone = (m_zone.group("zone") or m_zone.group("zone_tr") or "").strip()
        if zone:
            return {
                "event": "zone_entered",
                "timestamp": m_zone.group("ts"),
                "zone": zone,
            }

    m_loading = LOADING_SCREEN_ZONE_RE.match(stripped)
    if m_loading:
        zone = m_loading.group("zone").strip()
        if zone and zone.lower() not in {"(null)", "null", "login"}:
            return {
                "event": "zone_entered",
                "timestamp": m_loading.group("ts"),
                "zone": zone,
            }

    m_level = LEVEL_UP_RE.match(stripped)
    if m_level:
        return {
            "event": "level_up",
            "timestamp": m_level.group("ts"),
            "character_name": m_level.group("name").strip(),
            "character_class": m_level.group("cls").strip(),
            "character_level": int(m_level.group("level")),
        }

    m_area = AREA_GEN_RE.match(stripped)
    if m_area:
        return {
            "event": "area_generated",
            "timestamp": m_area.group("ts"),
            "area_level": int(m_area.group("area_level")),
            "area_id": m_area.group("area_id").strip(),
        }

    return None


@dataclass
class ClientLogState:
    found: bool = False
    log_path: str = ""
    zone: str = ""
    area_id: str = ""
    area_level: int | None = None
    character_name: str = ""
    character_class: str = ""
    character_level: int | None = None
    last_event_at: str = ""
    updated_at: float = 0.0
    recent_zones: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "found": self.found,
            "log_path": self.log_path,
            "zone": self.zone,
            "area_id": self.area_id,
            "area_level": self.area_level,
            "character_name": self.character_name,
            "character_class": self.character_class,
            "character_level": self.character_level,
            "last_event_at": self.last_event_at,
            "updated_at": self.updated_at,
            "recent_zones": list(self.recent_zones),
        }


class ClientLogWatcher:
    """Incremental read-only tailer for Path of Exile 2's Client.txt."""

    def __init__(self, configured_path: str = "") -> None:
        self._configured_path = configured_path
        self._resolved_path: Path | None = None
        self._offset: int = 0
        self._initialized: bool = False
        self._last_redetect: float = 0.0
        self.state = ClientLogState()

    def set_path(self, new_path: str) -> dict[str, Any]:
        """Override the Client.txt path and immediately re-scan its tail."""
        self._configured_path = new_path.strip()
        self._resolved_path = None
        self._offset = 0
        self._initialized = False
        self.state = ClientLogState()
        self.poll()
        return self.state.to_dict()

    def _apply_event(self, ev: dict[str, Any]) -> bool:
        changed = False
        etype = ev["event"]
        ts = ev.get("timestamp") or ""

        if etype == "area_generated":
            area_lvl = ev.get("area_level")
            area_id = ev.get("area_id") or ""
            if area_lvl != self.state.area_level or area_id != self.state.area_id:
                self.state.area_level = area_lvl
                self.state.area_id = area_id
                self.state.last_event_at = ts
                changed = True

        elif etype == "zone_entered":
            zone = ev["zone"]
            if zone != self.state.zone or ts != self.state.last_event_at:
                self.state.zone = zone
                self.state.last_event_at = ts
                entry = {
                    "zone": zone,
                    "area_level": self.state.area_level,
                    "timestamp": ts,
                }
                if not self.state.recent_zones or self.state.recent_zones[0]["zone"] != zone:
                    self.state.recent_zones = [entry, *self.state.recent_zones[:4]]
                else:
                    self.state.recent_zones[0] = entry
                changed = True

        elif etype == "level_up":
            self.state.character_name = ev["character_name"]
            self.state.character_class = ev["character_class"]
            self.state.character_level = ev["character_level"]
            self.state.last_event_at = ts
            changed = True

        if changed:
            self.state.updated_at = time.time()
        return changed

    def poll(self) -> tuple[bool, dict[str, Any]]:
        """Read any newly appended lines from Client.txt. Returns (changed, state_dict)."""
        now = time.time()
        if self._resolved_path is None or not self._resolved_path.is_file():
            # Avoid hammering the filesystem every second if PoE 2 isn't installed yet
            if self._initialized and (now - self._last_redetect) < 15.0:
                return False, self.state.to_dict()
            self._last_redetect = now
            self._resolved_path = detect_client_txt_path(self._configured_path)
            if self._resolved_path is None:
                self._initialized = True
                was_found = self.state.found
                self.state.found = False
                self.state.log_path = self._configured_path
                return was_found, self.state.to_dict()
            self._offset = 0
            self._initialized = False

        path = self._resolved_path
        try:
            size = path.stat().st_size
        except OSError:
            return False, self.state.to_dict()

        changed = False
        if not self.state.found or self.state.log_path != str(path):
            self.state.found = True
            self.state.log_path = str(path)
            changed = True

        jumped_mid_file = False
        if not self._initialized:
            start = max(0, size - INITIAL_TAIL_BYTES)
            jumped_mid_file = start > 0
            self._offset = start
            self._initialized = True
        elif size < self._offset:
            # File was truncated / rotated
            self._offset = 0

        if size == self._offset:
            return changed, self.state.to_dict()

        try:
            with path.open("rb") as fh:
                fh.seek(self._offset)
                chunk = fh.read()
        except OSError:
            return changed, self.state.to_dict()

        # PoE may be mid-way through writing the last line: consume only complete lines and pick the rest up
        # on the next poll, so a zone/level line is never split in two and lost.
        last_newline = chunk.rfind(b"\n")
        if last_newline < 0:
            return changed, self.state.to_dict()
        chunk = chunk[: last_newline + 1]
        self._offset += len(chunk)

        text = chunk.decode("utf-8", errors="ignore")
        # Only drop the first potentially partial line when initial seek jumped into the middle of a large file
        lines = text.splitlines()
        if jumped_mid_file and lines:
            lines = lines[1:]

        for line in lines:
            ev = parse_client_log_line(line)
            if ev and self._apply_event(ev):
                changed = True

        return changed, self.state.to_dict()
