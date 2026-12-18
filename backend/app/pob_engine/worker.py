"""Path of Building 2 calc worker (Windows and Linux).

Runs in its own process so a Lua error can never take the API server down.
It loads PoB2's calc modules through ``headless.lua`` once, using the LuaJIT
that ships with the Windows install (``lua51.dll``) or the system LuaJIT on
Linux (``libluajit-5.1.so``), then answers JSON-line requests on stdin:

    {"op": "load", "xml": "<PathOfBuilding2>...</PathOfBuilding2>"}
    {"op": "compare", "item": "Item Class: Bows\\n..."}

Every request gets exactly one JSON line back on stdout.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import sys
import tempfile
from pathlib import Path

HEADLESS_LUA = Path(__file__).resolve().parent / "headless.lua"
LUA_GLOBALSINDEX = -10002
IS_WINDOWS = sys.platform == "win32"

LINUX_LUA_LIB_NAMES = ("libluajit-5.1.so.2", "libluajit-5.1.so", "liblua5.1.so.0", "liblua5.1.so")
LINUX_LUA_LIB_DIRS = (
    "/usr/lib", "/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/usr/local/lib",
)


def find_lua_library() -> str | None:
    """Path of the Lua 5.1 / LuaJIT shared library on Linux, or None.

    ``POB2_LUA_LIB`` wins; then the usual system folders; then the dynamic loader's own search.
    """
    override = os.environ.get("POB2_LUA_LIB", "").strip()
    if override:
        return override if Path(override).is_file() else None
    for name in LINUX_LUA_LIB_NAMES:
        for folder in LINUX_LUA_LIB_DIRS:
            if (Path(folder) / name).is_file():
                return str(Path(folder) / name)
    for lib in ("luajit-5.1", "lua5.1"):
        found = ctypes.util.find_library(lib)
        if found:
            return found
    return None


def pob2_layout(install_dir: Path) -> tuple[Path, str] | None:
    """(work dir, extra ``package.path`` prefix) for a PoB2 folder, or None if it is not PoB2.

    Flat layout (Windows install): ``Launch.lua`` + ``Modules/`` + ``lua/`` side by side.
    Repo layout (git checkout of PathOfBuilding-PoE2): ``src/Launch.lua`` + ``runtime/lua/``.
    """
    if (install_dir / "Launch.lua").is_file() and (install_dir / "Modules").is_dir():
        return install_dir, "lua/?.lua;lua/?/init.lua;"
    src = install_dir / "src"
    if (src / "Launch.lua").is_file() and (src / "Modules").is_dir():
        return src, "../runtime/lua/?.lua;../runtime/lua/?/init.lua;lua/?.lua;lua/?/init.lua;"
    return None


class LuaJit:
    def __init__(self, install_dir: Path) -> None:
        if IS_WINDOWS:
            os.add_dll_directory(str(install_dir))
            lib = ctypes.CDLL(str(install_dir / "lua51.dll"))
        else:
            path = find_lua_library()
            if not path:
                raise RuntimeError("no LuaJIT shared library found (install luajit or set POB2_LUA_LIB)")
            lib = ctypes.CDLL(path)
        # Explicit prototypes everywhere: the default int return would truncate 64-bit pointers.
        lib.luaL_newstate.restype = ctypes.c_void_p
        lib.luaL_openlibs.argtypes = [ctypes.c_void_p]
        lib.luaL_loadbuffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p]
        lib.lua_pcall.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t)]
        lib.lua_tolstring.restype = ctypes.c_void_p
        lib.lua_settop.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.lua_getfield.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
        lib.lua_pushlstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        lib.luaL_loadbuffer.restype = ctypes.c_int
        lib.lua_pcall.restype = ctypes.c_int
        lib.lua_settop.restype = None
        lib.lua_getfield.restype = None
        lib.lua_pushlstring.restype = None
        lib.luaL_openlibs.restype = None
        self.lib = lib
        self.state = lib.luaL_newstate()
        if not self.state:
            raise RuntimeError("luaL_newstate failed")
        lib.luaL_openlibs(self.state)

    def _top_string(self) -> str | None:
        size = ctypes.c_size_t(0)
        ptr = self.lib.lua_tolstring(self.state, -1, ctypes.byref(size))
        text = ctypes.string_at(ptr, size.value).decode("utf-8", errors="replace") if ptr else None
        self.lib.lua_settop(self.state, 0)
        return text

    def _error(self) -> str:
        return self._top_string() or "unknown Lua error"

    def run(self, code: str) -> None:
        data = code.encode("utf-8")
        if self.lib.luaL_loadbuffer(self.state, data, len(data), b"poa") != 0:
            raise RuntimeError(self._error())
        if self.lib.lua_pcall(self.state, 0, 0, 0) != 0:
            raise RuntimeError(self._error())

    def call(self, function: str, arg: str) -> str:
        self.lib.lua_getfield(self.state, LUA_GLOBALSINDEX, function.encode("ascii"))
        data = arg.encode("utf-8")
        self.lib.lua_pushlstring(self.state, data, len(data))
        if self.lib.lua_pcall(self.state, 1, 1, 0) != 0:
            raise RuntimeError(self._error())
        return self._top_string() or "{}"


def _ascii_path(path: Path) -> str | None:
    """LuaJIT opens files with the ANSI API, so hand it an ASCII (8.3 short) path or nothing."""
    text = str(path)
    if not IS_WINDOWS or text.isascii():
        return text
    try:
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(text, buf, len(buf)) and buf.value.isascii():
            return buf.value
    except (AttributeError, OSError):
        pass
    return None


def _user_path() -> str:
    """A fixed scratch folder for PoB2's user files, so the real Settings.xml is never touched."""
    if IS_WINDOWS:
        folder = Path(tempfile.gettempdir()) / "path-of-assistant-pob2"
    else:
        cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        folder = Path(cache) / "path-of-assistant" / "pob2-user"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return ""
    ascii_folder = _ascii_path(folder)
    return (ascii_folder.replace("\\", "/") + "/") if ascii_folder else ""


def boot(install_dir: Path) -> LuaJit:
    # PoB2 loads Data/, Modules/ and its C modules relative to its own folder, so every
    # path Lua sees is relative to the install (safe even with non-ASCII user names).
    layout = pob2_layout(install_dir)
    if layout is None:
        raise RuntimeError(f"{install_dir} is not a Path of Building 2 folder (no Launch.lua + Modules)")
    work_dir, lua_path = layout
    os.chdir(work_dir)
    lua = LuaJit(install_dir)
    lua.run(
        f'package.path = "{lua_path}" .. package.path\n'
        f'package.cpath = "./?.{"dll" if IS_WINDOWS else "so"};" .. package.cpath\n'
        f"POA_USER_PATH = [[{_user_path()}]]\n"
    )
    # Load our wrapper from memory instead of dofile(<absolute path>) for the same reason.
    lua.run(HEADLESS_LUA.read_text(encoding="utf-8"))
    return lua


def _reply(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def main() -> int:
    if len(sys.argv) < 2:
        _reply({"ok": False, "error": "usage: worker.py <PoB2 install dir>"})
        return 2
    try:
        lua = boot(Path(sys.argv[1]))
    except Exception as exc:  # noqa: BLE001 - report any boot failure to the parent
        _reply({"ok": False, "ready": False, "error": f"PoB2 failed to start: {exc}"})
        return 1
    _reply({"ok": True, "ready": True})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            op = req.get("op")
            if op == "load":
                _reply(json.loads(lua.call("poa_load_build", str(req.get("xml") or ""))))
            elif op == "compare":
                _reply(json.loads(lua.call("poa_compare", str(req.get("item") or ""))))
            else:
                _reply({"ok": False, "error": f"unknown op: {op}"})
        except Exception as exc:  # noqa: BLE001 - one bad request must not kill the worker
            _reply({"ok": False, "error": str(exc)[:500]})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
