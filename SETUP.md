# PoE 2 Oracle — Agent-Ready Setup Guide

> **Instructions for AI Coding Agents (Antigravity / Claude Code / OpenAI Codex / Cursor / Gemini CLI / OpenCode):**
> Read this file from top to bottom and execute every step in order for the user's operating system.
> - **REQUIRED FIRST STEP — ASK THE USER ABOUT SETUP MODE & CLI:**
>   1. **First, tell the user both setup options** and ask which one they want (do **NOT** auto-pick silently):
>      - **Option 1 — Full Hybrid Workspace (Recommended):** FastAPI + Next.js desktop web app with the full visual UI (Passive Tree Canvas, Equipment Paperdoll, Skills Grid, Mobalytics visual panel, Drag-to-Chat, Build Environments) powered by a local AI CLI.
>      - **Option 2 — MCP Server Only ([`mcp-setup.md`](mcp-setup.md)):** Lightweight Python-only `stdio` MCP server (`backend/mcp_server.py`) that exposes all 14 deterministic PoE 2 tools directly inside your AI client (Antigravity, Claude Desktop/Code, Cursor, Codex, Gemini CLI). **Explicitly warn the user** that MCP-only mode does **NOT** include the visual/interactive UI (no Passive Tree Canvas, Equipment Paperdoll, Skills Grid, Mobalytics visual panel, Drag-to-Chat, Item Paste/Build Memory modals, or Build Environments sidebar).
>      - **Option 3 — Both:** Set up the Full Hybrid Workspace **and** register the MCP server using the same `backend/.venv`.
>   2. If the user chooses **Option 2 (MCP Server Only)**, switch to [`mcp-setup.md`](mcp-setup.md) and skip Node.js / frontend / `CLI_PROVIDER` setup.
>   3. If the user chooses **Option 1 or 3**, **ask which local AI CLI** they want to use as the app's runtime (`agy`, `gemini`, `codex`, `claude`, `opencode`, `cursor`, `copilot`, `qwen`, `amp`, or `goose`) before configuring `backend/.env`.
> - Do **NOT** ask for paid LLM API keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, etc.) — this app runs **100% locally via the user's chosen CLI** plus free deterministic PoE 2 tools.
> - After setup, use the bundled PoE 2 Oracle skill (`.agents/skills/poe2-oracle/SKILL.md` / `.claude/skills/poe2-oracle/SKILL.md`) whenever working on PoE 2 data, passive tree queries, or build debugging.

---

## 1. Architecture Overview

- **LLM Engine (`backend/app/agent.py`):** Configurable local AI CLI runtime (`CLI_PROVIDER` in `backend/.env`), supporting:
  - **`agy`** — Antigravity CLI (`gemini-4-neon-low` / `medium` / `high`) via `stream-json` *(default)*
  - **`gemini`** — Google Gemini CLI (`gemini-2.5-flash` / `gemini-2.5-pro`) via `stream-json`
  - **`codex`** — OpenAI Codex CLI (`codex exec --json`)
  - **`claude`** — Claude Code CLI (`claude -p --output-format stream-json`) *(see ToS warning below)*
  - **`opencode`** — OpenCode CLI (`opencode run --format json`) *(open-source multi-provider CLI, supports session resume)*
  - **`cursor`** — Cursor Agent CLI (`agent -p --output-format stream-json`) *(supports session resume)*
  - **`copilot`** — GitHub Copilot CLI (`copilot -p --allow-all-tools --silent`)
  - **`qwen`** — Qwen Code CLI (`qwen --output-format stream-json --yolo`) *(supports session resume)*
  - **`amp`** — Sourcegraph Amp CLI (`amp -x --stream-json`)
  - **`goose`** — Block Goose CLI (`goose run --output-format stream-json`)
- **Deterministic PoE 2 Engines (100% Free, Local):**
  - `backend/data/tree.json`: Full PoE 2 v1.0 Passive Skill Tree (5,422 nodes, x/y coordinates, BFS shortest-path & stat aggregation).
  - `backend/app/item_parser.py`: Deterministic PoE 2 `Ctrl+C` item DPS & resistance calculator.
  - `backend/app/pob_parser.py`: Path of Building 2 (PoB2) importer (share code, `pobb.in`, and 1-click local PoB2 XML refresh) extracting authoritative `<PlayerStat>` calculations (DPS, Life/ES/Spirit, EHP, Act-adjusted resistances) and `<Config>` settings, plus `poe2wiki.net` artwork enrichment.
  - `backend/app/tools/wiki.py`: Official `poe2wiki.net` MediaWiki + Cargo JSON API (12h cache).
  - `backend/app/sessions.py`: Local SQLite database (`backend/data/sessions.db`, gitignored) storing isolated **Build Environments**, chat sessions, and pinned character memory.
- **Visual Mobalytics Build Inspector (`backend/app/mobalytics_parser.py`):**
  - Extracts `.avif` item artwork, skill/support links, and passive nodes from `https://mobalytics.gg/poe-2/builds/...` URLs (12h cache).
- **Single-Server Desktop App:** Next.js frontend is exported statically to `frontend/out` and served directly by FastAPI on `http://127.0.0.1:8765`.

---

## 2. Choose Your Local CLI Runtime & Prerequisites Check

### Step 2.1 — Ask the User Which Local CLI Runtime to Use
**AI Agent Instruction:** Ask the user directly which CLI runtime they want to configure for this app, and wait for their answer before writing `backend/.env`:

1. **Antigravity (`agy`)** *(Recommended — default, Gemini 4 Neon, permitted local binary usage)*
2. **Google Gemini CLI (`gemini`)** *(Open-source Google CLI, free Google account tier available)*
3. **OpenAI Codex CLI (`codex`)** *(Uses your local Codex CLI installation)*
4. **Claude Code CLI (`claude`)** *(⚠️ **Anthropic ToS Warning:** Anthropic prohibits routing consumer Claude Pro/Max OAuth subscriptions through third-party apps and may suspend accounts. Only choose `claude` if you accept this risk or authenticate Claude Code via `ANTHROPIC_API_KEY`.)*
5. **OpenCode CLI (`opencode`)** *(Open-source multi-provider CLI — uses whichever provider/model you configured in OpenCode, or optional `provider/model` overrides)*
6. **Cursor Agent CLI (`cursor`)** *(Uses your local Cursor CLI `agent` / `cursor-agent` binary)*
7. **GitHub Copilot CLI (`copilot`)** *(Uses your local GitHub Copilot CLI installation)*
8. **Qwen Code CLI (`qwen`)** *(Open-source Qwen Code CLI with session resume)*
9. **Sourcegraph Amp CLI (`amp`)** *(Uses your local Amp CLI installation)*
10. **Block Goose CLI (`goose`)** *(Open-source Goose CLI — uses your configured Goose provider/model)*

### Step 2.2 — Verify Base Runtimes & Chosen CLI
Verify Python, Node.js, and the **user's chosen CLI** are installed and authenticated before proceeding:

```bash
python --version    # Requires Python 3.11+ (use python3 on macOS/Linux)
node --version      # Requires Node.js 20+
```

Then verify **only the CLI the user selected**:
- If **`agy`**:
  ```bash
  agy --version
  agy models          # Must list gemini-4-neon-low / medium / high (if not logged in, ask the user to run `agy login`)
  ```
- If **`gemini`**:
  ```bash
  gemini --version    # If not logged in, ask the user to run `gemini` once to complete Google login
  ```
- If **`codex`**:
  ```bash
  codex --version     # If not logged in, ask the user to run `codex login`
  ```
- If **`claude`**:
  ```bash
  claude --version    # Confirm the user acknowledges the Anthropic ToS warning above
  ```
- If **`opencode`**:
  ```bash
  opencode --version  # Verify OpenCode is installed and has a configured provider/model (`opencode models`)
  ```

---

## 3. Backend Setup (Python + FastAPI + Tools)

### Windows (PowerShell)
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

### macOS / Linux (Bash/Zsh)
```bash
cd backend
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
```

### Configure `backend/.env`
Write the block matching the **user's chosen CLI** into `backend/.env`:

- **Option A — Antigravity (`agy`):**
```env
CLI_PROVIDER=agy
AGY_BIN=agy
AGY_FAST_MODEL=gemini-4-neon-low
AGY_AUTO_MODEL=gemini-4-neon-medium
AGY_DEEP_MODEL=gemini-4-neon-high
AGY_TIMEOUT_SECONDS=120
```

- **Option B — Google Gemini CLI (`gemini`):**
```env
CLI_PROVIDER=gemini
GEMINI_BIN=gemini
GEMINI_FAST_MODEL=gemini-2.5-flash
GEMINI_AUTO_MODEL=gemini-2.5-pro
GEMINI_DEEP_MODEL=gemini-2.5-pro
CLI_TIMEOUT_SECONDS=120
```

- **Option C — OpenAI Codex CLI (`codex`):**
```env
CLI_PROVIDER=codex
CODEX_BIN=codex
# Leave model values blank to use your Codex CLI default model, or override them
CODEX_FAST_MODEL=
CODEX_AUTO_MODEL=
CODEX_DEEP_MODEL=
CLI_TIMEOUT_SECONDS=120
```

- **Option D — Claude Code CLI (`claude`):**
```env
CLI_PROVIDER=claude
CLAUDE_BIN=claude
CLAUDE_FAST_MODEL=haiku
CLAUDE_AUTO_MODEL=sonnet
CLAUDE_DEEP_MODEL=opus
CLI_TIMEOUT_SECONDS=120
```

- **Option E — OpenCode CLI (`opencode`):**
```env
CLI_PROVIDER=opencode
OPENCODE_BIN=opencode
# Leave model values blank to use your OpenCode default model, or set provider/model (e.g. google/gemini-2.5-pro)
OPENCODE_FAST_MODEL=
OPENCODE_AUTO_MODEL=
OPENCODE_DEEP_MODEL=
CLI_TIMEOUT_SECONDS=120
```

- **Option F — Cursor (`cursor`), GitHub Copilot (`copilot`), Qwen Code (`qwen`), Amp (`amp`), or Goose (`goose`):**
  Set `CLI_PROVIDER=<provider>` (and uncomment the matching `<PROVIDER>_BIN` / model variables in `backend/.env.example`; leave models blank to use the CLI's default model).

Common settings (keep in `backend/.env` for all options):
```env
# Optional
REDIS_URL=
CACHE_TTL_SECONDS=43200
MAX_PAGE_CHARS=12000
CORS_ORIGINS=http://localhost:3000,http://127.0.0.1:8765
```
*(Do NOT ask for or configure paid LLM API keys.)*

### Refresh PoE 2 Passive Skill Tree (Optional — `tree.json` is already bundled)
To update `backend/data/tree.json` for a newer PoE 2 patch:
```bash
# Windows
.\.venv\Scripts\python.exe scripts\update_tree.py 1_0
# macOS / Linux
./.venv/bin/python scripts/update_tree.py 1_0
```

### Verify Backend Tests
```bash
# Windows
.\.venv\Scripts\pytest.exe -v
# macOS / Linux
./.venv/bin/pytest -v
```
Expected: All tests pass (`test_agent_prompting.py`, `test_cli_providers.py`, `test_item_parser.py`, `test_passive_tree.py`, `test_pob_parser.py`, `test_sessions.py`).

---

## 4. Frontend Build (Static Export for Single-Server App)

From the repo root:

### Windows (PowerShell)
```powershell
cd frontend
npm install
$env:NEXT_PUBLIC_API_URL=""
npm run build
```

### macOS / Linux
```bash
cd frontend
npm install
NEXT_PUBLIC_API_URL="" npm run build
```

Expected: Static files exported cleanly into `frontend/out/`.

---

## 5. Launch the App

### Windows — Silent Desktop App + Shortcuts (Zero Terminal Window)
Run from the repo root to create Desktop and Start Menu shortcuts:
```powershell
$RepoRoot = (Get-Location).Path
$WshShell = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath('Desktop'), "$env:APPDATA\Microsoft\Windows\Start Menu\Programs")) {
    $lnk = $WshShell.CreateShortcut((Join-Path $dir 'PoE 2 Oracle.lnk'))
    $lnk.TargetPath = 'wscript.exe'
    $lnk.Arguments = "`"$RepoRoot\launch_app.vbs`""
    $lnk.WorkingDirectory = $RepoRoot
    $lnk.IconLocation = "$RepoRoot\assets\poe2-oracle.ico,0"
    $lnk.Description = 'PoE 2 Build & Mechanics Oracle'
    $lnk.Save()
}
```
Launch immediately:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\launch_app.ps1
```
Stop background server:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop_app.ps1
```

### macOS / Linux
```bash
cd backend
./.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8765
```
Then open `http://127.0.0.1:8765` in your browser.

### Linux (Arch / CachyOS, Hyprland / Wayland)
```bash
./launch_app.sh        # backend + app window (creates .venv with --system-site-packages via uv)
./launch_overlay.sh    # native layer-shell overlay (sets LD_PRELOAD for gtk-layer-shell)
./stop_app.sh          # stop overlay + backend
```
System packages, overlay modes and Hyprland keybinds are described in [docs/linux.md](docs/linux.md).

---

## 6. Final Verification Checklist

Verify the health and passive tree endpoints after launching:
```bash
curl -s http://127.0.0.1:8765/api/health
curl -s http://127.0.0.1:8765/api/passive-tree/layout | head -c 300
```
*(On Windows PowerShell, use `Invoke-WebRequest -Uri http://127.0.0.1:8765/api/health -UseBasicParsing`.)*

- `backend_engine` must match `<chosen-provider>-cli` (e.g. `"agy-cli"`, `"gemini-cli"`, `"codex-cli"`, `"claude-cli"`, or `"opencode-cli"`) and `cli_found` must be `true`.
- `passive_tree.nodes` must be `> 4000`.

---

## 7. Multi-Agent Skills & Conventions

This repo ships with agent instructions and skills automatically discovered by modern coding agents:
- **Antigravity / OpenAI Codex / Cursor / Gemini CLI / OpenCode:** Reads `AGENTS.md` and `.agents/skills/poe2-oracle/SKILL.md`.
- **Claude Code:** Reads `CLAUDE.md` and `.claude/skills/poe2-oracle/SKILL.md`.

All coding agents working in this repo can invoke `backend/scripts/poe2_tool.py` directly for deterministic PoE 2 passive tree pathing, wiki/Cargo lookups, and build verification.
