# Linux PoB engine

Exact item-swap stats come from a real Path of Building 2 (PoB2) calculation. On Windows the engine uses the
installed PoB2 with its bundled `lua51.dll`. On Linux it runs PoB2's Lua sources on the **system LuaJIT**.

## Prerequisites

- LuaJIT 2.1 as a shared library (`libluajit-5.1.so`): Arch `pacman -S luajit`, Debian/Ubuntu `apt install libluajit-5.1-2`.
- `libz.so.1` (zlib, present on practically every system) for PoB2's build-code `Inflate`/`Deflate`.
- `git`, to fetch the PoB2 sources.

## Fetch the PoB2 data

```bash
scripts/linux/fetch-pob2-data.sh
```

This shallow-clones `PathOfBuildingCommunity/PathOfBuilding-PoE2` to `~/.local/share/path-of-assistant/pob2`
(or `$POB2_PATH`). Run it again to update; it never touches a folder that is not its own git checkout.

## Discovery

PoB2 folder, first match wins (both the repo layout `src/Launch.lua` + `runtime/lua/` and the flat install layout
`Launch.lua` + `Modules/` are recognised):

1. `POB2_PATH`, `POB2_INSTALL_DIR`, the `pob2_install_dir` setting
2. `~/.local/share/path-of-assistant/pob2`
3. `~/.local/share/PathOfBuilding-PoE2`
4. `~/.local/share/Path of Building (PoE2)`
5. `/opt/PathOfBuilding-PoE2`
6. Steam/Proton prefix of app 2694490 (all libraries from `libraryfolders.vdf`), under
   `AppData/Roaming/Path of Building Community (PoE2)` and `Path of Building (PoE2)`

LuaJIT library: `POB2_LUA_LIB` (full path) if set, else `libluajit-5.1.so.2`, `libluajit-5.1.so`,
`liblua5.1.so.0`, `liblua5.1.so` from `/usr/lib`, `/usr/lib64`, `/usr/lib/x86_64-linux-gnu`, `/usr/local/lib`,
then the dynamic loader's search.

## How it differs from Windows

- No `GetShortPathNameW`; UTF-8 paths are passed straight through.
- `package.cpath` looks for `.so`; PoB2's Windows DLLs are not used.
- PoB2's `#@ SimpleGraphic` marker line is stripped when the system LuaJIT rejects it.
- `lua-utf8` (a Windows DLL in PoB2) is replaced by a small pure-Lua stand-in.
- `Inflate`/`Deflate` use the system zlib through the LuaJIT FFI; `MakeDir` uses `mkdir`.
- PoB2's scratch user folder is `~/.cache/path-of-assistant/pob2-user`, so a real PoB2 `Settings.xml` is never touched.

## Known limits

- `NewFileSearch` is a stub: PoB2 sees no files in its build or user folders (irrelevant for XML loading).
- UTF-8 helpers beyond ASCII patterns are approximations.
- Without PoB2 data or LuaJIT the engine reports itself unavailable and the overlay falls back to its weapon-only comparison.
- After a failed start the engine waits 10 minutes before retrying.
