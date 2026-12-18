"""Linux support of the PoB2 engine: LuaJIT discovery, PoB2 data discovery and a real worker boot."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import pob_engine
from app.pob_engine import PobEngine, PobEngineError, find_pob2_install, worker

MINIMAL_XML = (
    '<PathOfBuilding2><Build level="20" className="Ranger" ascendClassName="None" targetVersion="0_1" '
    'mainSocketGroup="1"/><Items/><Skills/><Tree/><Config/></PathOfBuilding2>'
)


@pytest.fixture
def linux_env(tmp_path, monkeypatch):
    """Pretend to be Linux with an empty home and no PoB2 settings/env."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "home" / ".local" / "share"))
    for name in ("POB2_PATH", "POB2_INSTALL_DIR", "POB2_LUA_LIB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(pob_engine, "_configured_install_dir", lambda: "")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    return tmp_path / "home"


def _repo_layout(root: Path) -> Path:
    (root / "src" / "Modules").mkdir(parents=True)
    (root / "src" / "Launch.lua").write_text("-- stub")
    (root / "runtime" / "lua").mkdir(parents=True)
    return root


def _flat_layout(root: Path) -> Path:
    (root / "Modules").mkdir(parents=True)
    (root / "Launch.lua").write_text("-- stub")
    return root


# -- LuaJIT library discovery -------------------------------------------------
def test_lua_lib_env_override_wins(tmp_path, monkeypatch):
    lib = tmp_path / "libluajit-5.1.so"
    lib.write_bytes(b"")
    monkeypatch.setenv("POB2_LUA_LIB", str(lib))
    assert worker.find_lua_library() == str(lib)


def test_lua_lib_env_override_missing_file_is_not_silently_replaced(tmp_path, monkeypatch):
    monkeypatch.setenv("POB2_LUA_LIB", str(tmp_path / "nope.so"))
    assert worker.find_lua_library() is None


def test_lua_lib_searches_known_folders_in_name_order(tmp_path, monkeypatch):
    monkeypatch.delenv("POB2_LUA_LIB", raising=False)
    (tmp_path / "liblua5.1.so").write_bytes(b"")
    (tmp_path / "libluajit-5.1.so").write_bytes(b"")
    monkeypatch.setattr(worker, "LINUX_LUA_LIB_DIRS", (str(tmp_path),))
    assert worker.find_lua_library() == str(tmp_path / "libluajit-5.1.so")


def test_lua_lib_none_when_nothing_found(tmp_path, monkeypatch):
    monkeypatch.delenv("POB2_LUA_LIB", raising=False)
    monkeypatch.setattr(worker, "LINUX_LUA_LIB_DIRS", (str(tmp_path),))
    monkeypatch.setattr(worker.ctypes.util, "find_library", lambda name: None)
    assert worker.find_lua_library() is None


# -- PoB2 data discovery ------------------------------------------------------
def test_linux_finds_repo_layout_via_pob2_path_without_lua51_dll(linux_env, tmp_path, monkeypatch):
    root = _repo_layout(tmp_path / "checkout")
    monkeypatch.setenv("POB2_PATH", str(root))
    assert find_pob2_install() == root
    assert not (root / "lua51.dll").exists()


def test_linux_finds_flat_layout_via_install_dir_env(linux_env, tmp_path, monkeypatch):
    root = _flat_layout(tmp_path / "flat")
    monkeypatch.setenv("POB2_INSTALL_DIR", str(root))
    assert find_pob2_install() == root


def test_linux_pob2_path_beats_default_location(linux_env, tmp_path, monkeypatch):
    default = _repo_layout(linux_env / ".local" / "share" / "path-of-assistant" / "pob2")
    explicit = _repo_layout(tmp_path / "explicit")
    monkeypatch.setenv("POB2_PATH", str(explicit))
    assert find_pob2_install() == explicit
    monkeypatch.delenv("POB2_PATH")
    assert find_pob2_install() == default


@pytest.mark.parametrize("sub", ["PathOfBuilding-PoE2", "Path of Building (PoE2)"])
def test_linux_finds_data_folders_under_local_share(linux_env, sub):
    root = _repo_layout(linux_env / ".local" / "share" / sub)
    assert find_pob2_install() == root


def test_linux_finds_steam_proton_prefix_in_second_library(linux_env, tmp_path):
    steam = linux_env / ".local" / "share" / "Steam"
    (steam / "steamapps").mkdir(parents=True)
    library = tmp_path / "games"
    (steam / "steamapps" / "libraryfolders.vdf").write_text(
        '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n' % library
    )
    roaming = library / "steamapps" / "compatdata" / "2694490" / "pfx" / "drive_c" / "users" / "steamuser"
    root = _flat_layout(roaming / "AppData" / "Roaming" / "Path of Building Community (PoE2)")
    assert find_pob2_install() == root


def test_linux_ignores_folder_that_is_not_pob2(linux_env, tmp_path, monkeypatch):
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("POB2_PATH", str(tmp_path / "empty"))
    assert find_pob2_install() is None


def test_missing_pob2_data_gives_clear_error_and_unavailable(linux_env):
    engine = PobEngine()
    with pytest.raises(PobEngineError, match="not installed"):
        engine._ensure_started()


def test_worker_reports_boot_failure_for_non_pob2_folder(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(worker.WORKER_FILE if hasattr(worker, "WORKER_FILE") else worker.__file__), str(tmp_path)],
        capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
    )
    reply = json.loads(proc.stdout.strip().splitlines()[-1])
    assert reply["ok"] is False and "not a Path of Building 2 folder" in reply["error"]
    assert proc.returncode == 1


def test_pob2_layout_package_paths(tmp_path):
    repo = _repo_layout(tmp_path / "repo")
    flat = _flat_layout(tmp_path / "flat")
    assert worker.pob2_layout(repo) == (repo / "src", "../runtime/lua/?.lua;../runtime/lua/?/init.lua;lua/?.lua;lua/?/init.lua;")
    assert worker.pob2_layout(flat) == (flat, "lua/?.lua;lua/?/init.lua;")
    assert worker.pob2_layout(tmp_path) is None


# -- Real LuaJIT ----------------------------------------------------------------
# These tests need the system LuaJIT (pacman -S luajit / apt install libluajit-5.1-2); they fail loudly without it.


def test_system_luajit_runs_lua_and_returns_utf8():
    lua = worker.LuaJit(Path("."))
    lua.run('function echo(s) return "ä:" .. s .. ":" .. tostring(jit ~= nil) end')
    assert lua.call("echo", "ö") == "ä:ö:true"


def test_lua_error_is_raised_with_message_and_state_stays_usable():
    lua = worker.LuaJit(Path("."))
    with pytest.raises(RuntimeError, match="boom"):
        lua.run('error("boom")')
    lua.run("function ok() return 'fine' end")
    assert lua.call("ok", "") == "fine"


def test_lua_result_longer_than_a_pointer_roundtrips_with_embedded_nul():
    lua = worker.LuaJit(Path("."))
    lua.run('function big(s) return string.rep("x", 100000) .. s end')
    assert len(lua.call("big", "tail")) == 100004


def test_ascii_path_passes_utf8_through_on_linux():
    assert worker._ascii_path(Path("/tmp/äö")) == "/tmp/äö"


# -- Real PoB2 (needs the data from scripts/linux/fetch-pob2-data.sh) ---------------
def _real_pob2() -> Path | None:
    return find_pob2_install() if sys.platform.startswith("linux") and worker.find_lua_library() else None


def test_real_pob2_boots_loads_build_and_roundtrips_zlib():
    if _real_pob2() is None:
        return  # no PoB2 data here (run scripts/linux/fetch-pob2-data.sh to enable this check)
    cwd = os.getcwd()
    try:
        lua = worker.boot(_real_pob2())
        lua.run('assert(Inflate(Deflate(string.rep("abc", 500))) == string.rep("abc", 500), "zlib roundtrip")')
        lua.run('assert(Inflate("not zlib") == nil, "corrupt input must give nil")')
        lua.run('assert(require("lua-utf8").reverse("ab") == "ba")')
        stats = json.loads(lua.call("poa_load_build", MINIMAL_XML))
    finally:
        os.chdir(cwd)
    assert stats["ok"] is True
    assert stats["stats"]["Life"] > 0 and stats["stats"]["Mana"] > 0
