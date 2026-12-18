from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app import client_log, pob_parser
from app.main import app


@pytest.fixture()
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("POE2_CLIENT_TXT", raising=False)
    monkeypatch.delenv("POB2_BUILDS_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    return home


def _make_client_txt(library: Path) -> Path:
    path = library / "steamapps/common/Path of Exile 2/logs/Client.txt"
    path.parent.mkdir(parents=True)
    path.write_text("x\n")
    return path


def _write_vdf(steam_root: Path, libs: list[Path]) -> None:
    vdf = steam_root / "steamapps" / "libraryfolders.vdf"
    vdf.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(f'\t"{i}"\n\t{{\n\t\t"path"\t\t"{p}"\n\t}}' for i, p in enumerate(libs))
    vdf.write_text('"libraryfolders"\n{\n' + body + "\n}\n")


# ---------------------------------------------------------------- client_log
def test_client_txt_in_default_steam_dir(fake_home):
    expected = _make_client_txt(fake_home / ".local/share/Steam")
    assert client_log.detect_client_txt_path() == expected


def test_client_txt_in_second_steam_library_from_vdf(fake_home, tmp_path):
    steam = fake_home / ".local/share/Steam"
    steam.mkdir(parents=True)
    lib2 = tmp_path / "games" / "SteamLibrary"
    expected = _make_client_txt(lib2)
    _write_vdf(steam, [steam, lib2])
    assert client_log.detect_client_txt_path() == expected
    assert lib2 in client_log._discover_steam_libraries()


def test_client_txt_via_dot_steam_symlink_and_flatpak(fake_home):
    flatpak = fake_home / ".var/app/com.valvesoftware.Steam/.local/share/Steam"
    expected = _make_client_txt(flatpak)
    assert client_log.detect_client_txt_path() == expected


def test_client_txt_prefers_most_recent(fake_home, tmp_path):
    import os

    steam = fake_home / ".local/share/Steam"
    old = _make_client_txt(steam)
    lib2 = tmp_path / "lib2"
    new = _make_client_txt(lib2)
    os.utime(old, (1, 1))
    _write_vdf(steam, [steam, lib2])
    assert client_log.detect_client_txt_path() == new


def test_client_txt_overrides_and_missing(fake_home, tmp_path, monkeypatch):
    assert client_log.detect_client_txt_path() is None
    custom = tmp_path / "custom.txt"
    custom.write_text("x")
    assert client_log.detect_client_txt_path(str(custom)) == custom
    monkeypatch.setenv("POE2_CLIENT_TXT", str(custom))
    assert client_log.detect_client_txt_path() == custom


def test_vdf_with_garbage_or_unreadable_is_ignored(fake_home):
    steam = fake_home / ".local/share/Steam"
    (steam / "steamapps").mkdir(parents=True)
    (steam / "steamapps/libraryfolders.vdf").write_bytes(b"\xff\xfe garbage")
    assert client_log._discover_steam_libraries() == [steam]


def test_windows_vdf_backslashes_are_unescaped():
    assert client_log._parse_library_paths('"path"\t\t"D:\\\\SteamLibrary"') == [Path("D:\\SteamLibrary")]


# ---------------------------------------------------------------- pob_parser
def _xml(path: Path, name: str = "Build") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    f = path / f"{name}.xml"
    f.write_text("<PathOfBuilding2/>")
    return f


def test_pob2_builds_found_in_proton_prefix(fake_home):
    steam = fake_home / ".local/share/Steam"
    steam.mkdir(parents=True)
    docs = steam / "steamapps/compatdata/2694490/pfx/drive_c/users/steamuser/Documents"
    f = _xml(docs / "Path of Building (PoE2)" / "Builds", "Proton")
    assert [b["path"] for b in pob_parser.find_local_pob2_builds()] == [str(f.resolve())]


def test_pob2_builds_proton_prefix_in_extra_library(fake_home, tmp_path):
    steam = fake_home / ".local/share/Steam"
    lib2 = tmp_path / "SteamLibrary"
    _write_vdf(steam, [steam, lib2])
    docs = lib2 / "steamapps/compatdata/2694490/pfx/drive_c/users/steamuser/Documents"
    f = _xml(docs / "Path of Building (PoE2)" / "Builds", "Lib2")
    assert str(f.resolve()) in [b["path"] for b in pob_parser.find_local_pob2_builds()]


def test_pob2_builds_native_dirs(fake_home):
    a = _xml(fake_home / ".local/share/Path of Building (PoE2)/Builds", "native")
    b = _xml(fake_home / "Documents/Path of Building (PoE2)/Builds", "docs")
    paths = {x["path"] for x in pob_parser.find_local_pob2_builds()}
    assert paths == {str(a.resolve()), str(b.resolve())}


def test_pob2_env_dir_is_included_and_candidate_order(fake_home, tmp_path, monkeypatch):
    custom = tmp_path / "custom_builds"
    f = _xml(custom, "custom")
    monkeypatch.setenv("POB2_BUILDS_DIR", str(custom))
    assert [b["path"] for b in pob_parser.find_local_pob2_builds()] == [str(f.resolve())]

    # the env dir is the first candidate handed to the scanner
    seen: list[Path] = []
    real_exists = Path.exists

    def spy(self):
        seen.append(self)
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", spy)
    pob_parser.find_local_pob2_builds()
    assert seen[0] == custom


def test_pob2_linux_helper_is_empty_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert pob_parser._linux_pob2_builds_dirs() == []


# ---------------------------------------------------------------- /api/overlay/* on Linux
@pytest.fixture()
def native(monkeypatch):
    """Linux platform with a controllable 'overlay process'."""
    state = types.SimpleNamespace(pid=None, spawned=[], published=[])
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(main_mod, "running_overlay_pid", lambda: state.pid)
    monkeypatch.setattr(main_mod, "_overlay_proc", None)

    class Proc:
        pid = 4242

        def poll(self):
            return None

    def spawn(port):
        state.spawned.append(port)
        return Proc()

    monkeypatch.setattr(main_mod, "_launch_native_linux_overlay", spawn)
    monkeypatch.setattr(main_mod, "_publish_native_command", lambda cmd, payload=None: state.published.append((cmd, payload or {})))
    return state


def test_launch_starts_overlay_on_linux_then_is_idempotent(native):
    client = TestClient(app, base_url="http://127.0.0.1:18765")
    r = client.post("/api/overlay/launch")
    assert r.status_code == 200
    body = r.json()
    assert body["launched"] is True and body["already_running"] is False and body["pid"] == 4242
    assert native.spawned == [18765]
    # second click while the first process is still starting
    again = client.post("/api/overlay/launch").json()
    assert again["already_running"] is True and again["launched"] is False
    assert native.spawned == [18765]


def test_launch_reuses_running_overlay_and_shows_it(native):
    native.pid = 777
    r = TestClient(app).post("/api/overlay/launch").json()
    assert r["already_running"] is True and r["pid"] == 777
    assert native.spawned == []
    assert ("show", {}) in native.published


def test_launch_unsupported_platform_returns_400(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    r = TestClient(app).post("/api/overlay/launch")
    assert r.status_code == 400
    assert "Windows and Linux" in r.json()["detail"]


def test_launch_failure_is_reported(native, monkeypatch):
    def boom(port):
        raise OSError("no such file")

    monkeypatch.setattr(main_mod, "_launch_native_linux_overlay", boom)
    r = TestClient(app).post("/api/overlay/launch")
    assert r.status_code == 500 and "no such file" in r.json()["detail"]


def test_control_endpoints_publish_commands(native):
    native.pid = 123
    client = TestClient(app)
    expectations = [
        ("/api/overlay/toggle", None, ("toggle_drawer", {})),
        ("/api/overlay/toggle?target=visibility", None, ("toggle_visible", {})),
        ("/api/overlay/show", None, ("show", {})),
        ("/api/overlay/hide", None, ("hide", {})),
        ("/api/overlay/click-through", None, ("click_through", {"enabled": None})),
        ("/api/overlay/click-through", {"enabled": True}, ("click_through", {"enabled": True})),
        ("/api/overlay/click-through", {"enabled": False}, ("click_through", {"enabled": False})),
    ]
    for url, body, expected in expectations:
        native.published.clear()
        r = client.post(url, json=body) if body is not None else client.post(url)
        assert r.status_code == 200, url
        assert r.json()["ok"] is True and r.json()["running"] is True
        assert native.published == [expected], url


def test_control_endpoints_when_overlay_not_running(native):
    native.pid = None
    for url in ("/api/overlay/toggle", "/api/overlay/show", "/api/overlay/hide", "/api/overlay/click-through"):
        r = TestClient(app).post(url)
        assert r.status_code == 200
        assert r.json()["ok"] is False and r.json()["running"] is False
    assert native.published == []


def test_toggle_rejects_bad_target(native):
    assert TestClient(app).post("/api/overlay/toggle?target=nope").status_code == 422


def test_control_endpoints_not_available_off_linux(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert TestClient(app).post("/api/overlay/toggle").status_code == 400


def test_native_command_reaches_sse_subscribers(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(main_mod, "running_overlay_pid", lambda: 5)
    queue = main_mod.overlay_hub.subscribe()
    try:
        assert TestClient(app).post("/api/overlay/toggle").json()["ok"] is True
        event = queue.get_nowait()
    finally:
        main_mod.overlay_hub.unsubscribe(queue)
    assert event["type"] == "overlay_native_command"
    assert event["payload"] == {"command": "toggle_drawer", "payload": {}}


def test_status_roundtrip(native):
    client = TestClient(app)
    native.pid = 55
    main_mod._native_overlay_status.clear()
    main_mod._native_overlay_status_at = 0.0
    first = client.get("/api/overlay/status").json()
    assert first["running"] is True and first["pid"] == 55 and first["status"] == {}
    assert client.post("/api/overlay/status", json={"pid": 55, "visible": False, "mode": "drawer", "click_through": True}).json() == {"ok": True}
    status = client.get("/api/overlay/status").json()["status"]
    assert status["visible"] is False and status["mode"] == "drawer" and status["click_through"] is True
    native.pid = None
    assert client.get("/api/overlay/status").json()["running"] is False


def test_stale_status_is_dropped(native, monkeypatch):
    native.pid = 1
    client = TestClient(app)
    client.post("/api/overlay/status", json={"visible": True})
    monkeypatch.setattr(main_mod, "_native_overlay_status_at", main_mod.time.monotonic() - 999)
    assert client.get("/api/overlay/status").json()["status"] == {}


def test_launcher_prefers_script_and_sets_preload(monkeypatch, tmp_path):
    captured: dict = {}

    def fake_popen(cmd, **kw):
        captured.update(cmd=cmd, **kw)
        return object()

    monkeypatch.setattr(main_mod.subprocess, "Popen", fake_popen)
    main_mod._launch_native_linux_overlay(18765)
    assert captured["cmd"][-2:] == ["--port", "18765"]
    assert captured["cmd"][1].endswith("launch_overlay.sh")
    assert captured["start_new_session"] is True
    assert captured["stdin"] == main_mod.subprocess.DEVNULL
