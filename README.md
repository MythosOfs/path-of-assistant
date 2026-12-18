# Path of Assistant (PoE 2 Assistant)

**Website:** [pathofassistant.ariftahab.dev](https://pathofassistant.ariftahab.dev/)

**Path of Assistant** is an open-source, local-first **Path of Exile 2 (PoE 2)** build guide workspace, Path of Building 2 (PoB2) companion, and AI mechanics advisor. Runs as a single-server desktop app (FastAPI + Next.js static export) with **zero paid LLM API keys required** — powered by your chosen local CLI (`agy`, `gemini`, `codex`, `claude`, `opencode`, `cursor`, `copilot`, `qwen`, `amp`, or `goose`) plus deterministic PoE 2 engines.

[![Watch the 1-Minute Path of Assistant Live Demo](assets/demo-thumbnail.jpg)](https://www.youtube.com/watch?v=Gkoc9WLpJpE)

> **▶ [Watch the 1-minute live demo on YouTube](https://www.youtube.com/watch?v=Gkoc9WLpJpE)** (or on [pathofassistant.ariftahab.dev](https://pathofassistant.ariftahab.dev/#workspace)) — 1-click PoB2 import, live Act resistance analysis, support gem optimization, Passive Skill Tree routing, and `Ctrl+C` item DPS comparison.

[![Watch the 36-second In-Game Overlay demo for Path of Exile 2](assets/overlay-demo-thumbnail.jpg)](https://www.youtube.com/watch?v=wi0swacoKSk)

> **▶ [New in v1.2.0: In-Game Overlay](#in-game-overlay-windows) (36s on [YouTube](https://www.youtube.com/watch?v=wi0swacoKSk))**: `Ctrl+C` any item in PoE 2 for an instant DPS verdict against your PoB2 gear, then one click on "Should I equip this?". Toggle it with one key, no Alt+Tab.

---

## Features

- **In-Game Overlay for PoE 2 (Windows) — [details below](#in-game-overlay-windows):**
  - A small HUD on top of the game: `Ctrl+C` any item to see exactly how it changes your **character DPS** (calculated by your own Path of Building 2), then one click on **"Should I equip this?"** for an AI answer based on your PoB2 build. Toggle the drawer with `"` (rebindable), so you never Alt+Tab.
- **Visual Build Workspace (Collapsible, Chat-First):**
  - **Equipment Paperdoll:** Full PoE 2 gear grid with real `poe2wiki.net` / `.avif` item artwork.
  - **3-Column Skills & Support Gems Grid:** Drag-and-drop any skill, support gem, item, or passive node straight into chat to ask about synergies or upgrades.
  - **Interactive Passive Tree Canvas:** Full PoE 2 v1.0 Passive Skill Tree (5,422 nodes) with pan/zoom and highlighted allocated nodes.
- **Path of Building 2 (PoB2) Full Character Import:**
  - Import from a PoB2 share code, `pobb.in` link, or **1-click local PoB2 XML refresh** directly from your PC.
  - Reads PoB2's authoritative datamined `<PlayerStat>` and `<Config>` values directly (DPS, Life, ES, Spirit, EHP, and resistances **including your active PoB2 Configuration Act penalty & overcap**) — displayed in a live character stats bar and injected into the AI context so the assistant never manually re-sums or guesses your numbers.
  - Automatically enriches items, skills, and support gems with real `poe2wiki.net` artwork and syncs your character into Build Memory.
- **Visual Mobalytics Build Inspector:**
  - Paste any `mobalytics.gg/poe-2/builds/...` URL to extract items, skills, passives, and guide notes.
- **Build Environments & Persistent Memory (SQLite):**
  - Organize separate builds/characters into isolated environments with persistent chat history, stateful `agy` CLI conversation resume, smart context budgeting, and pinned Build Memory (`backend/data/sessions.db`).
- **Deterministic Local PoE 2 Tools (`backend/scripts/poe2_tool.py`):**
  - **Passive Tree Graph Engine:** Exact BFS shortest-path point cost and summed route stats across all 5,422 nodes.
  - **`Ctrl+C` Item DPS & Resistance Parser:** Deterministic pDPS, eDPS, Total DPS, Crit, and Resistance calculations before the LLM analyzes your gear.
  - **`poe2wiki.net` MediaWiki + Cargo API:** Live structured item & skill database queries with 12-hour caching.
  - **Trade Search Links:** Ready-to-open `pathofexile.com/trade2` searches with filters already applied (category, unique/base, pDPS/defences, level and price caps, mods resolved to official trade stat IDs). Names and mod lines from the Turkish client (`Yüzük`, `Maksimum cana +60`) are translated with the game's own text.
  - **Trade Price Check:** Cheapest and typical asking price from the live listings of the same search. It never waits on GGG's rate limit: near the limit it sends nothing and says "try again in N seconds/minutes", so your IP doesn't get locked out. Every check (the chat, the CLI, the MCP server) shares one request count in `backend/data/trade_price_state.json`, plus what the trade API last reported for your IP (which also counts searches you made in the browser). If any filter cannot be matched it sends nothing rather than price a broader search.
- **Pluggable Local CLI Runtime (`CLI_PROVIDER` — 10 CLIs supported):**
  - Choose your local CLI during setup: **Antigravity (`agy`)** *(recommended default)*, **Google Gemini CLI (`gemini`)**, **OpenAI Codex CLI (`codex`)**, **OpenCode CLI (`opencode`)**, **Cursor Agent CLI (`cursor`)**, **GitHub Copilot CLI (`copilot`)**, **Qwen Code CLI (`qwen`)**, **Sourcegraph Amp CLI (`amp`)**, **Block Goose CLI (`goose`)**, or **Claude Code CLI (`claude`)** *(⚠️ note: Anthropic's Consumer ToS prohibits routing Pro/Max OAuth subscriptions through third-party apps; use `claude` CLI at your own risk or with API auth)*.
- **MCP Server Mode (`backend/mcp_server.py` — [`mcp-setup.md`](mcp-setup.md)):**
  - Can also be installed as a standalone `stdio` MCP server for Antigravity, Claude Desktop, Claude Code, Cursor, Codex, or Gemini CLI (exposes all 14 deterministic PoE 2 tools; visual web UI panels like Passive Tree Canvas, Paperdoll, and Drag-to-Chat are only available in the full Hybrid Workspace).
  - Browse tools, inspect quality score, or test online via [Glama MCP Server Listing](https://glama.ai/mcp/servers/ariftahab/path-of-assistant):

  [![Path of Assistant MCP server](https://glama.ai/mcp/servers/ariftahab/path-of-assistant/badges/score.svg)](https://glama.ai/mcp/servers/ariftahab/path-of-assistant)
- **Multi-Agent Ready for Setup & Development (Antigravity, Claude Code, Codex, Cursor, Gemini CLI, OpenCode):**
  - Includes [`SETUP.md`](SETUP.md) (your agent asks whether you want the Full Hybrid Workspace, MCP Server only, or both, and which local CLI to use), [`mcp-setup.md`](mcp-setup.md), [`AGENTS.md`](AGENTS.md), [`CLAUDE.md`](CLAUDE.md), and cross-agent skills in [`.agents/skills/poe2-oracle/SKILL.md`](.agents/skills/poe2-oracle/SKILL.md) and [`.claude/skills/poe2-oracle/SKILL.md`](.claude/skills/poe2-oracle/SKILL.md).

---

## In-Game Overlay (Windows)

> **▶ [Watch the 36-second overlay demo on YouTube](https://www.youtube.com/watch?v=wi0swacoKSk)**: open the overlay, `Ctrl+C` an item, ask "Should I equip this?", and toggle it with one key.

A frameless, always-on-top window that sits over Path of Exile 2 and talks to the same local server as the workspace.

| Step | What you do | What happens |
| --- | --- | --- |
| 1 | Click **Overlay** in the app (or run `launch_overlay.vbs`) | A mini HUD appears at the top of the screen, showing your zone and build DPS. |
| 2 | `Ctrl+C` an item in game | The **Item Compare** popup opens instantly with an upgrade, sidegrade or downgrade verdict and your **character DPS before → after** (plus Life, ES and EHP), calculated by your installed Path of Building 2. |
| 3 | Click **Ask AI Strategist: Should I Equip This?** | The **Quick AI** tab answers using your real PoB2 stats, resistances and skills. You can also type any question there. |
| 4 | Press `"` (the key left of `1` on a Turkish Q layout, `` ` `` on US) | The drawer opens or collapses back to the mini HUD. No Alt+Tab. |

- **Rebind the drawer key:** open the drawer → **Build & HUD** tab → **Overlay Controls** → **Drawer key**, click it and press any key (Ctrl/Alt/Shift combos work). Esc cancels; **Reset** brings back `"`. The key is only captured while PoE 2 or the overlay is in front, so it types normally in every other app.
- **Character DPS from your own PoB2:** the overlay runs your installed Path of Building 2's calc engine in the background (no window, no updates, nothing written to your PoB2 folder) and equips the copied item in the matching slot, exactly like PoB2's own item tooltip. The verdict follows that character DPS change, so a weapon your main skill can't use shows up as a downgrade. Without PoB2 installed, it falls back to comparing the item's own weapon DPS. **Any game language:** PoB2 only reads English items. A copy from the Turkish client is translated instantly with the game's own text (`data/item_text_turkish.json`, built from the game files by `scripts/update_item_translations.py`), so the character DPS shows at once. An item with a line that table doesn't know (or another language) shows its weapon DPS right away and is translated by your AI CLI in the background; the character DPS then appears on the same card a few seconds later. A translation is only used if every number matches the original and, for weapons, the base type reproduces the damage the item shows; lines PoB2 still can't read are listed on the card. If an older import has since been re-saved in PoB2, press **Refresh PoB2** once to enable it. A custom install folder can be set with `POB2_INSTALL_DIR` in `backend/.env`.
- **Settings that stick:** Auto-Compare on `Ctrl+C`, Auto-Hide outside PoE 2, opacity and a click-through lock. The overlay also remembers where you drag it (second monitors included) and reopens there.
- **Zone & level:** read from PoE 2's `logs/Client.txt` (auto-detected for Steam and standalone installs, or set the path in **Build & HUD**, or `POE2_CLIENT_TXT` in `backend/.env`).
- **ToS-safe by design:** it never reads game memory, injects anything, modifies game files or sends input to the game. It only reads the item text you copy and the game's own log file.
- **Requirements:** Windows 10/11, PoE 2 in **Windowed Fullscreen** or **Windowed** mode (an always-on-top window cannot show over exclusive Fullscreen), and the Microsoft Edge WebView2 runtime (preinstalled on Windows 11). `pywebview` is installed with `backend/requirements.txt`.
- **On macOS** the overlay page still works in a browser at `http://127.0.0.1:8765/overlay` (manual item paste and Quick AI), without the on-top window, hotkey or clipboard watcher.

### Linux / Wayland (Hyprland)

A native overlay for Linux is included: GTK3 + WebKit2GTK + `gtk-layer-shell` (a real click-through overlay layer above fullscreen games), clipboard auto-compare via `wl-paste` and PoE 2 window detection via `hyprctl`. Start it with `./launch_overlay.sh`; global hotkeys are Hyprland `bind`s that call the local control endpoints (`/api/overlay/toggle`, `/show`, `/hide`, `/click-through`). Like the Windows overlay it is read-only: no input injection, no game memory, no game files. Setup, dependencies and copy-paste Hyprland snippets: **[docs/linux.md](docs/linux.md)**.

---

## Quick Setup (Let Your AI Coding Agent Do It)

Open this repository in **Antigravity**, **Claude Code**, **OpenAI Codex**, **Cursor**, **Gemini CLI**, or **OpenCode** and tell it:

> *"Read `SETUP.md` and set up the entire project for me."*

Or follow [`SETUP.md`](SETUP.md) manually (takes ~2 minutes on Windows, macOS, or Linux).

---

## Project Structure

```text
path-of-assistant/
├── backend/
│   ├── overlay_app.py            # Windows in-game overlay (WebView2 window, drawer hotkey, Ctrl+C watcher)
│   ├── app/
│   │   ├── agent.py              # Local CLI streaming agent (agy/gemini/codex/claude/opencode) + tool orchestration
│   │   ├── main.py               # FastAPI server + static frontend host
│   │   ├── passive_tree.py       # PoE 2 v1.0 Passive Tree BFS & stat engine
│   │   ├── item_parser.py        # Deterministic Ctrl+C PoE 2 item DPS parser
│   │   ├── item_compare.py       # Overlay: compare a copied item against equipped PoB2 gear
│   │   ├── pob_engine/           # Runs your installed PoB2's calc engine headless (exact item-swap DPS)
│   │   ├── item_translate.py     # Overlay: verified translation of non-English Ctrl+C items for PoB2
│   │   ├── item_text_table.py    # Overlay: Turkish -> English item text from the game's own data
│   │   ├── client_log.py         # Overlay: read-only PoE 2 Client.txt tailer (zone, level)
│   │   ├── overlay_state.py      # Overlay: live events (SSE) & saved HUD preferences
│   │   ├── pob_parser.py         # Path of Building 2 (code / pobb.in / local XML + PlayerStat & Config)
│   │   ├── mobalytics_parser.py  # Visual Mobalytics build extractor
│   │   ├── sessions.py           # SQLite Build Environments & chat history
│   │   └── tools/                # poe2wiki.net MediaWiki + Cargo API tools, trade2 search link builder
│   ├── data/tree.json            # PoE 2 v1.0 Passive Skill Tree (5,422 nodes)
│   ├── mcp_server.py             # Standalone MCP stdio server (13 PoE 2 tools)
│   ├── scripts/
│   │   ├── poe2_tool.py          # CLI wrapper for all deterministic PoE 2 tools
│   │   └── update_tree.py        # Refresh tree.json for future PoE 2 patches
│   └── tests/                    # Pytest test suite
├── frontend/                     # Next.js + Tailwind visual workspace & chat UI
├── .agents/skills/poe2-oracle/   # Cross-agent skill (Antigravity / Codex / Cursor)
├── .claude/skills/poe2-oracle/   # Claude Code skill mirror
├── AGENTS.md                     # Universal agent instructions
├── CLAUDE.md                     # Claude Code instructions
├── SETUP.md                      # Step-by-step agent & human setup guide
├── mcp-setup.md                  # MCP Server setup guide & feature comparison
├── launch_app.ps1 / .vbs         # Silent Windows desktop app launcher
├── launch_overlay.ps1 / .vbs     # Start the in-game overlay on its own
└── stop_app.ps1                  # Stop background server
```

---

## Credits & Acknowledgements

- **[Path of Building Community (PoE 2)](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2):** Passive Skill Tree data (`tree.json` via `scripts/update_tree.py`) and Path of Building 2 XML / share-code build import & local sync support.
- **[PoE 2 Wiki (poe2wiki.net)](https://www.poe2wiki.net):** Community-maintained MediaWiki & Cargo API for structured item/skill data and real in-game item & gem artwork.
- **[pobb.in](https://pobb.in) & [Mobalytics](https://mobalytics.gg/poe-2):** Supported build link sources for importing builds into the visual workspace.
- **Disclaimer:** This is an independent, fan-made open-source project and is not affiliated with, endorsed, or sponsored by **Grinding Gear Games**. Path of Exile 2 is a trademark of Grinding Gear Games.

## License

This project is licensed under the [MIT License](LICENSE).
