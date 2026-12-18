from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from app.agent import stream_poe2_chat
from app.cache import cache
from app.config import get_settings
from app.item_compare import compare_item_against_build
from app.item_parser import parse_poe2_items
from app.item_translate import is_english_item, translate_item_offline, translate_item_to_english
from app.mobalytics_parser import fetch_and_parse_mobalytics_build
from app.overlay_runtime import REPO_ROOT, running_overlay_pid
from app.overlay_state import overlay_hub
from app.passive_tree import get_passive_tree
from app.pob_engine import pob_engine
from app.pob_parser import (
    find_local_pob2_builds,
    import_local_pob2_xml,
    import_pob2_build,
    read_build_xml,
)
from app.sessions import session_store

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
settings = get_settings()


async def _client_log_poll_loop() -> None:
    """Background 1.5s read-only tailer for PoE 2 Client.txt (100% ToS-safe)."""
    while True:
        try:
            overlay_hub.poll_client_log()
        except Exception:
            logger.debug("Client.txt poll iteration failed", exc_info=True)
        await asyncio.sleep(1.5)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    overlay_hub.poll_client_log()
    poll_task = asyncio.create_task(_client_log_poll_loop())
    try:
        yield
    finally:
        poll_task.cancel()
        try:
            await poll_task
        except asyncio.CancelledError:
            pass
        pob_engine.shutdown()
        await cache.close()


app = FastAPI(
    title="PoE 2 Live Build & Wiki Assistant API",
    version="1.4.1",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=0, max_length=200000)


MAX_ATTACHED_IMAGES = 4
MAX_IMAGE_DATA_URL_CHARS = 12_000_000  # ~9MB decoded per screenshot


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(..., min_length=1, max_length=2000)
    mode: Literal["auto", "fast", "deep"] = "auto"
    sources_mode: Literal["full", "wiki_only"] = "wiki_only"
    session_id: str | None = None
    attached_elements: list[dict] | None = None
    loaded_build: dict | None = None
    images: list[str] | None = Field(default=None, max_length=MAX_ATTACHED_IMAGES)

    @field_validator("images")
    @classmethod
    def _validate_images(cls, value: list[str] | None) -> list[str] | None:
        if not value:
            return value
        for data_url in value:
            if len(data_url) > MAX_IMAGE_DATA_URL_CHARS:
                raise ValueError("Attached image is too large (max ~9MB).")
            if not data_url.startswith("data:image/") or ";base64," not in data_url[:64]:
                raise ValueError("Attached image must be a base64 data:image/ URL.")
        return value


class ParseMobalyticsRequest(BaseModel):
    url: str = Field(..., min_length=10, max_length=500)
    session_id: str | None = None


class ImportPoBRequest(BaseModel):
    code_or_url: str = Field(..., min_length=10, max_length=150000)
    session_id: str | None = None


class SyncLocalPoBRequest(BaseModel):
    file_path: str | None = None
    session_id: str | None = None


class CreateSessionRequest(BaseModel):
    title: str = "New Build Session"
    character_memory: dict | None = None
    env_key: str = "general"
    env_title: str = "General"
    loaded_build: dict | None = None


class UpdateSessionRequest(BaseModel):
    title: str | None = None
    character_memory: dict | None = None
    env_key: str | None = None
    env_title: str | None = None
    loaded_build: dict | None = None


class ParseItemRequest(BaseModel):
    raw_text: str = Field(..., min_length=1, max_length=20000)


class OverlayCompareRequest(BaseModel):
    raw_text: str = Field(..., min_length=1, max_length=20000)
    session_id: str | None = None
    slot_override: str | None = None
    source: Literal["manual", "clipboard", "hotkey"] = "manual"


class OverlayConfigRequest(BaseModel):
    client_txt_path: str | None = None
    auto_compare_clipboard: bool | None = None
    auto_hide_outside_poe2: bool | None = None
    opacity: float | None = None
    click_through: bool | None = None


class OverlayCommandRequest(BaseModel):
    command: Literal["toggle_drawer", "open_compare", "open_chat", "open_build", "collapse", "toggle_click_through"]
    payload: dict | None = None


class OverlayClickThroughRequest(BaseModel):
    enabled: bool | None = None  # None = toggle


class OverlayNativeStatusRequest(BaseModel):
    """Heartbeat the native Linux overlay posts about itself."""

    pid: int | None = None
    visible: bool | None = None
    mode: str | None = None
    click_through: bool | None = None
    opacity: float | None = None
    backend: str | None = None  # "layer-shell" | "gtk-window" | ...


@app.get("/api/health")
async def health():
    tree = get_passive_tree()
    active_bin = settings.active_cli_bin()
    return {
        "status": "ok",
        "backend_engine": f"{settings.cli_provider}-cli",
        "cli_provider": settings.cli_provider,
        "cli_bin": active_bin,
        "cli_found": bool(shutil.which(active_bin)),
        "agy_cli_found": bool(shutil.which(settings.agy_bin)),
        "tavily_configured": bool(settings.tavily_api_key),
        "redis_configured": bool(settings.redis_url),
        "passive_tree": {
            "version": tree.version,
            "nodes": len(tree.nodes),
        },
        "models": settings.active_cli_models(),
    }


@app.get("/api/passive-tree/layout")
async def passive_tree_layout_endpoint():
    """Return compact x/y coordinates, types, and edges for the interactive PoE 2 Passive Skill Tree canvas."""
    tree = get_passive_tree()
    nodes_out = []
    edges_out = []
    seen_edges: set[tuple[str, str]] = set()
    valid_ids: set[str] = set()

    for nid, n in tree.nodes.items():
        if n.get("isOnlyImage") or n.get("ascendancyName"):
            continue
        x, y = n.get("x"), n.get("y")
        if x is None or y is None:
            continue
        valid_ids.add(nid)
        ntype = (
            "keystone"
            if n.get("isKeystone")
            else (
                "notable"
                if n.get("isNotable")
                else (
                    "jewel"
                    if n.get("isJewelSocket")
                    else ("start" if n.get("classesStart") else "small")
                )
            )
        )
        nodes_out.append(
            {
                "id": nid,
                "x": x,
                "y": y,
                "t": ntype,
                "n": n.get("name") or "",
                "s": (n.get("stats") or [])[:4],
            }
        )

    for nid in valid_ids:
        for nb in tree.nodes[nid].get("neighbors") or []:
            if nb not in valid_ids:
                continue
            edge = (nid, nb) if nid < nb else (nb, nid)
            if edge not in seen_edges:
                seen_edges.add(edge)
                edges_out.append([edge[0], edge[1]])

    return {
        "version": tree.version,
        "nodes": nodes_out,
        "edges": edges_out,
    }


@app.post("/api/parse-item")
async def parse_item_endpoint(req: ParseItemRequest):
    items = parse_poe2_items(req.raw_text)
    return {"count": len(items), "items": items}


@app.get("/api/sessions")
async def list_sessions_endpoint():
    return {"sessions": session_store.list_sessions()}


@app.post("/api/sessions")
async def create_session_endpoint(req: CreateSessionRequest):
    return session_store.create_session(
        title=req.title,
        character_memory=req.character_memory,
        env_key=req.env_key,
        env_title=req.env_title,
        loaded_build=req.loaded_build,
    )


@app.get("/api/sessions/{session_id}")
async def get_session_endpoint(session_id: str):
    session = session_store.get_session(session_id, include_messages=True, include_build=True)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@app.patch("/api/sessions/{session_id}")
async def update_session_endpoint(session_id: str, req: UpdateSessionRequest):
    session = session_store.update_session(
        session_id,
        title=req.title,
        character_memory=req.character_memory,
        env_key=req.env_key,
        env_title=req.env_title,
        loaded_build=req.loaded_build,
    )
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@app.delete("/api/sessions/{session_id}")
async def delete_session_endpoint(session_id: str):
    deleted = session_store.delete_session(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"deleted": True}


@app.get("/api/pob/local-builds")
async def list_local_pob_builds_endpoint():
    return {"builds": find_local_pob2_builds()}


@app.post("/api/pob/sync-local")
async def sync_local_pob_endpoint(req: SyncLocalPoBRequest):
    try:
        build = await import_local_pob2_xml(file_path=req.file_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to read PoB2 file: {exc}")

    v0 = build["variants"][0] if build.get("variants") else {}
    passives = v0.get("passives") or {}
    mem = {
        "class_name": build.get("class_name") or "",
        "ascendancy": build.get("ascendancy") or "",
        "level_or_stage": f"Lv {build['level']}" if build.get("level") else "",
        "main_skills": [s["name"] for s in (v0.get("skills") or [])[:6]],
        "equipped_items": [
            {
                "name": it["name"],
                "base_type": it.get("item_class") or "",
                "rarity": it.get("rarity") or "",
                "mods": (it.get("modifiers") or [])[:6],
            }
            for it in (v0.get("items") or [])
        ],
        "passive_nodes": (
            [k["name"] for k in (passives.get("keystones") or [])]
            + [n["name"] for n in (passives.get("notables") or [])[:20]]
        ),
        "notes": build.get("guide_notes") or "",
    }

    env_key = build["url"]
    env_title = build["title"]

    # Update active session IN PLACE (preserving chat history!) if it belongs to this PoB2 env or is empty general
    updated_session = None
    if req.session_id:
        existing = session_store.get_session(req.session_id, include_messages=True, include_build=False)
        if existing and (
            existing["env_key"] == env_key
            or existing["env_key"].startswith("pob2")
            or (existing["env_key"] == "general" and len(existing.get("messages") or []) == 0)
        ):
            merged_mem = {**existing["character_memory"], **mem}
            updated_session = session_store.update_session(
                req.session_id,
                character_memory=merged_mem,
                env_key=env_key,
                env_title=env_title,
                loaded_build=build,
            )

    if updated_session is None:
        updated_session = session_store.create_session(
            title=f"{env_title} — Character",
            character_memory=mem,
            env_key=env_key,
            env_title=env_title,
            loaded_build=build,
        )

    return {**build, "session": updated_session}


@app.post("/api/pob/import")
async def import_pob_endpoint(req: ImportPoBRequest):
    try:
        build = await import_pob2_build(req.code_or_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("PoB2 import failed")
        raise HTTPException(status_code=502, detail="Could not read the PoB2 code or link.")

    v0 = build["variants"][0] if build.get("variants") else {}
    passives = v0.get("passives") or {}
    mem = {
        "class_name": build.get("class_name") or "",
        "ascendancy": build.get("ascendancy") or "",
        "level_or_stage": f"Lv {build['level']}" if build.get("level") else "",
        "main_skills": [s["name"] for s in (v0.get("skills") or [])[:6]],
        "equipped_items": [
            {
                "name": it["name"],
                "base_type": it.get("item_class") or "",
                "rarity": it.get("rarity") or "",
                "mods": (it.get("modifiers") or [])[:6],
            }
            for it in (v0.get("items") or [])
        ],
        "passive_nodes": (
            [k["name"] for k in (passives.get("keystones") or [])]
            + [n["name"] for n in (passives.get("notables") or [])[:20]]
        ),
        "notes": build.get("guide_notes") or "",
    }

    env_key = build["url"]
    env_title = build["title"]
    created_session = session_store.create_session(
        title=f"{env_title} — Character",
        character_memory=mem,
        env_key=env_key,
        env_title=env_title,
        loaded_build=build,
    )
    return {**build, "session": created_session}


@app.post("/api/mobalytics/parse")
async def parse_mobalytics_endpoint(req: ParseMobalyticsRequest):
    try:
        build = await fetch_and_parse_mobalytics_build(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not read the Mobalytics page: {exc}")

    # Create or attach an isolated Environment for this Mobalytics build URL!
    env_key = build["url"]
    env_title = build["title"]
    created_session = None

    if req.session_id:
        existing = session_store.get_session(req.session_id, include_messages=True, include_build=False)
        # If current session is empty & general, bind it to this build environment;
        # otherwise create a brand-new isolated session under this build's environment so builds NEVER mix!
        if existing and existing["env_key"] == "general" and len(existing.get("messages") or []) == 0:
            created_session = session_store.update_session(
                req.session_id,
                title=f"{env_title} — Chat 1",
                env_key=env_key,
                env_title=env_title,
                loaded_build=build,
            )
        else:
            created_session = session_store.create_session(
                title=f"{env_title} — New Chat",
                env_key=env_key,
                env_title=env_title,
                loaded_build=build,
            )
    else:
        created_session = session_store.create_session(
            title=f"{env_title} — Chat 1",
            env_key=env_key,
            env_title=env_title,
            loaded_build=build,
        )

    return {**build, "session": created_session}


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    history = [m.model_dump() for m in req.messages]

    async def event_generator():
        async for event in stream_poe2_chat(
            history=history,
            mode=req.mode,
            sources_mode=req.sources_mode,
            session_id=req.session_id,
            attached_elements=req.attached_elements,
            loaded_build=req.loaded_build,
            images=req.images,
        ):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _resolve_active_overlay_session(session_id: str | None = None) -> dict | None:
    """Resolve the requested session or fall back to the most recently updated build session."""
    if session_id:
        found = session_store.get_session(session_id, include_messages=False, include_build=True)
        if found:
            return found

    sessions = session_store.list_sessions()
    # Prefer the newest session that has a loaded PoB2/Mobalytics build
    for s in sessions:
        if s.get("has_build"):
            detail = session_store.get_session(s["id"], include_messages=False, include_build=True)
            if detail:
                return detail
    if sessions:
        return session_store.get_session(sessions[0]["id"], include_messages=False, include_build=True)
    return None


@app.get("/api/overlay/state")
async def overlay_state_endpoint(session_id: str | None = Query(default=None)):
    """Return a lightweight HUD snapshot (active build stats, equipped gear, Client.txt status, last compare)."""
    client_log_state = overlay_hub.poll_client_log()
    active_session = _resolve_active_overlay_session(session_id)

    build_summary = None
    if active_session and active_session.get("loaded_build"):
        lb = active_session["loaded_build"]
        v0 = (lb.get("variants") or [{}])[0] if lb.get("variants") else {}
        passives = v0.get("passives") or {}
        build_summary = {
            "title": lb.get("title") or active_session.get("env_title") or "Loaded Build",
            "url": lb.get("url") or "",
            "class_name": lb.get("class_name") or active_session.get("character_memory", {}).get("class_name") or "",
            "ascendancy": lb.get("ascendancy") or active_session.get("character_memory", {}).get("ascendancy") or "",
            "level": lb.get("level"),
            "pob_stats": lb.get("pob_stats") or {},
            "pob_config": lb.get("pob_config") or {},
            "guide_notes": lb.get("guide_notes") or "",
            "items": v0.get("items") or [],
            "skills": v0.get("skills") or [],
            "keystones": passives.get("keystones") or [],
            "notables": (passives.get("notables") or [])[:16],
        }

    return {
        "sessions": session_store.list_sessions(),
        "active_session": (
            {
                "id": active_session["id"],
                "title": active_session["title"],
                "env_key": active_session["env_key"],
                "env_title": active_session["env_title"],
                "character_memory": active_session["character_memory"],
            }
            if active_session
            else None
        ),
        "build": build_summary,
        "client_log": client_log_state,
        "preferences": dict(overlay_hub.preferences),
        "latest_comparison": overlay_hub.latest_comparison,
        "latest_comparison_raw": overlay_hub.latest_comparison_raw,
        "latest_comparison_at": overlay_hub.latest_comparison_at,
    }


_background_tasks: set[asyncio.Task] = set()


async def _overlay_translated_character_dps(
    req: OverlayCompareRequest,
    loaded_build: dict | None,
    build_xml: str,
    raw_text: str,
) -> None:
    """Translate a non-English item, let PoB2 equip it, and update the overlay card."""
    note = ""
    pob_calc = None
    try:
        translated = await translate_item_to_english(raw_text)
        if translated.get("ok"):
            pob_calc = await asyncio.to_thread(pob_engine.compare_item, build_xml, translated["text"])
            if not pob_calc:
                note = "PoB2 could not read the translated item, so only the weapon DPS is shown."
        else:
            note = f"Character DPS unavailable: {translated.get('error')}"
    except Exception as exc:  # never leave the card stuck on "translating"
        logger.warning("Translated character DPS failed: %s", exc)
        note = "Character DPS unavailable: the item could not be translated for PoB2."

    if overlay_hub.latest_comparison_raw != raw_text:
        return  # the player has copied another item since
    try:
        comparison = compare_item_against_build(
            raw_text,
            loaded_build=loaded_build,
            slot_override=req.slot_override,
            pob_calc=pob_calc,
        )
    except ValueError:
        return
    character = comparison.get("deltas", {}).get("character")
    if character:
        character["translated"] = True
    if note:
        comparison.setdefault("warnings", []).append(note)
    overlay_hub.record_comparison(raw_text, comparison, source=req.source, update=True)


@app.post("/api/overlay/compare-item")
async def overlay_compare_item_endpoint(req: OverlayCompareRequest):
    """Parse a PoE 2 Ctrl+C item, compare against equipped PoB2 gear, and broadcast to the Overlay HUD."""
    active_session = _resolve_active_overlay_session(req.session_id)
    loaded_build = active_session.get("loaded_build") if active_session else None
    # Exact character stats from the user's own PoB2 install (None when PoB2 is missing)
    pob_calc = None
    build_xml = read_build_xml(loaded_build) if pob_engine.available() else None
    english = is_english_item(req.raw_text)
    pob_text = None
    if build_xml:
        if english:
            pob_text = req.raw_text
        else:
            # Non-English copy: the game's own text table translates it instantly when it can
            offline = translate_item_offline(req.raw_text)
            pob_text = offline["text"] if offline.get("ok") else None
            if not pob_text:
                logger.info(
                    "Game text table could not translate the item (%s): %s",
                    offline.get("error"), offline.get("unknown"),
                )
    if pob_text:
        pob_calc = await asyncio.to_thread(pob_engine.compare_item, build_xml, pob_text)
    try:
        comparison = compare_item_against_build(
            req.raw_text,
            loaded_build=loaded_build,
            slot_override=req.slot_override,
            pob_calc=pob_calc,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    character = comparison.get("deltas", {}).get("character")
    if character and not english:
        character["translated"] = True
    if build_xml and not pob_text:
        # Lines the game text table does not know: show the instant result now, let the AI CLI
        # translate in the background and update the same card with PoB2's character DPS.
        comparison["character_pending"] = True
        task = asyncio.create_task(
            _overlay_translated_character_dps(req, loaded_build, build_xml, req.raw_text)
        )
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)

    overlay_hub.record_comparison(req.raw_text, comparison, source=req.source)
    return {
        "session_id": active_session["id"] if active_session else None,
        "comparison": comparison,
    }


@app.post("/api/overlay/clear-comparison")
async def overlay_clear_comparison_endpoint():
    overlay_hub.clear_comparison()
    return {"cleared": True}


@app.post("/api/overlay/config")
async def overlay_config_endpoint(req: OverlayConfigRequest):
    return overlay_hub.update_config(
        client_txt_path=req.client_txt_path,
        auto_compare_clipboard=req.auto_compare_clipboard,
        auto_hide_outside_poe2=req.auto_hide_outside_poe2,
        opacity=req.opacity,
        click_through=req.click_through,
    )


@app.post("/api/overlay/command")
async def overlay_command_endpoint(req: OverlayCommandRequest):
    event = overlay_hub.publish(
        "overlay_command",
        {"command": req.command, "payload": req.payload or {}},
    )
    return {"ok": True, "event": event}


OVERLAY_SETTINGS_PATH = Path(__file__).resolve().parent.parent / "data" / "overlay_settings.json"
# The overlay process this server started last; guards against a double click launching two overlays
# in the second or two before the first one's window exists.
_overlay_proc: subprocess.Popen | None = None


def _overlay_drawer_key_label() -> str:
    """The drawer key as the user bound it in the overlay settings (default `"`)."""
    try:
        label = json.loads(OVERLAY_SETTINGS_PATH.read_text(encoding="utf-8"))["hotkey"]["label"]
        if isinstance(label, str) and label.strip():
            return label.strip()
    except Exception:
        pass
    return '"'


def _find_running_overlay_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.WinDLL("user32")
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowW.restype = ctypes.c_void_p
        return int(user32.FindWindowW(None, "Path of Assistant Overlay") or 0)
    except Exception:
        return 0


_native_overlay_status: dict = {}
_native_overlay_status_at: float = 0.0
NATIVE_STATUS_STALE_SECONDS = 15.0


def _publish_native_command(command: str, payload: dict | None = None) -> dict:
    """Push a control command to the running native (Linux) overlay over the SSE hub."""
    return overlay_hub.publish("overlay_native_command", {"command": command, "payload": payload or {}})


def _native_overlay_snapshot() -> dict:
    pid = running_overlay_pid()
    age = time.monotonic() - _native_overlay_status_at if _native_overlay_status_at else None
    reported = dict(_native_overlay_status) if age is not None and age < NATIVE_STATUS_STALE_SECONDS else {}
    return {
        "platform": sys.platform,
        "supported": sys.platform.startswith("linux"),
        "running": pid is not None,
        "pid": pid,
        "status": reported,
    }


def _native_control(command: str, payload: dict | None = None) -> dict:
    if not sys.platform.startswith("linux"):
        raise HTTPException(status_code=400, detail="Native overlay control is only available on Linux.")
    snapshot = _native_overlay_snapshot()
    if not snapshot["running"]:
        return {"ok": False, "running": False, "detail": "Overlay is not running. POST /api/overlay/launch first."}
    _publish_native_command(command, payload)
    return {"ok": True, "running": True, "command": command}


@app.get("/api/overlay/status")
async def overlay_status_endpoint():
    """Is the native overlay running, and what does it report about itself (visible / mode / click-through)?"""
    return _native_overlay_snapshot()


@app.post("/api/overlay/status")
async def overlay_status_report_endpoint(req: OverlayNativeStatusRequest):
    """Heartbeat from the native overlay process (loopback use only)."""
    global _native_overlay_status, _native_overlay_status_at
    _native_overlay_status = req.model_dump(exclude_none=True)
    _native_overlay_status_at = time.monotonic()
    return {"ok": True}


@app.post("/api/overlay/toggle")
async def overlay_toggle_endpoint(target: Literal["drawer", "visibility"] = Query(default="drawer")):
    """Hotkey target: toggle the drawer (default) or the overlay's visibility. Bind it with a Hyprland `bind`."""
    return _native_control("toggle_drawer" if target == "drawer" else "toggle_visible")


@app.post("/api/overlay/show")
async def overlay_show_endpoint():
    return _native_control("show")


@app.post("/api/overlay/hide")
async def overlay_hide_endpoint():
    return _native_control("hide")


@app.post("/api/overlay/click-through")
async def overlay_click_through_endpoint(req: OverlayClickThroughRequest | None = None):
    """Set (`{"enabled": true|false}`) or toggle (no body) click-through on the native overlay."""
    enabled = req.enabled if req else None
    return _native_control("click_through", {"enabled": enabled})


def _launch_native_linux_overlay(port: int) -> subprocess.Popen:
    launcher = REPO_ROOT / "launch_overlay.sh"
    env = dict(os.environ)
    if launcher.is_file():
        cmd = ["bash", str(launcher), "--port", str(port)]
    else:
        script = REPO_ROOT / "backend" / "overlay_app.py"
        if not script.is_file():
            raise HTTPException(status_code=404, detail="overlay_app.py not found.")
        preload = "/usr/lib/libgtk-layer-shell.so"
        if os.path.isfile(preload):
            env["LD_PRELOAD"] = f"{preload}:{env['LD_PRELOAD']}" if env.get("LD_PRELOAD") else preload
        cmd = [sys.executable, str(script), "--port", str(port)]
    return subprocess.Popen(
        cmd,
        cwd=str(REPO_ROOT / "backend"),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


@app.post("/api/overlay/launch")
async def overlay_launch_endpoint(request: Request):
    """Launch the native In-Game Overlay (Windows WebView2 / Linux GTK layer-shell) from the workspace (idempotent)."""
    global _overlay_proc
    is_linux = sys.platform.startswith("linux")
    if sys.platform != "win32" and not is_linux:
        raise HTTPException(
            status_code=400,
            detail="Native In-Game Overlay is supported on Windows and Linux.",
        )

    key = _overlay_drawer_key_label()
    # Boot PoB2's calc engine now so the first in-game Ctrl+C compare is instant
    pob_engine.warm_up()

    if is_linux:
        port = request.url.port or 8765
        existing_pid = running_overlay_pid()
        if existing_pid or (_overlay_proc is not None and _overlay_proc.poll() is None):
            if existing_pid:
                _publish_native_command("show")
            return {
                "launched": False,
                "already_running": True,
                "pid": existing_pid,
                "hotkey": "Bind",
                "message": "In-Game Overlay is already running. Bind a Hyprland key to /api/overlay/toggle (docs/linux.md).",
            }
        try:
            proc = _overlay_proc = _launch_native_linux_overlay(port)
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Failed to launch In-Game Overlay")
            raise HTTPException(status_code=500, detail=f"Failed to launch overlay: {exc}")
        return {
            "launched": True,
            "already_running": False,
            "pid": proc.pid,
            "hotkey": "Bind",
            "message": "In-Game Overlay launched! Toggle it with your Hyprland bind (docs/linux.md).",
        }

    existing_hwnd = _find_running_overlay_hwnd()
    if not existing_hwnd and _overlay_proc is not None and _overlay_proc.poll() is None:
        return {
            "launched": False,
            "already_running": True,
            "message": f"In-Game Overlay is starting. Press {key} to toggle the drawer.",
        }
    if existing_hwnd:
        try:
            user32 = ctypes.WinDLL("user32")
            user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user32.ShowWindow(existing_hwnd, 4)  # SW_SHOWNOACTIVATE
        except Exception:
            pass
        return {
            "launched": False,
            "already_running": True,
            "message": f"In-Game Overlay is already running. Press {key} to toggle the drawer.",
        }

    backend_dir = Path(__file__).resolve().parent.parent
    overlay_script = backend_dir / "overlay_app.py"
    if not overlay_script.is_file():
        raise HTTPException(status_code=404, detail="overlay_app.py not found.")

    pythonw = backend_dir / ".venv" / "Scripts" / "pythonw.exe"
    python_exe = backend_dir / ".venv" / "Scripts" / "python.exe"
    exe = str(pythonw if pythonw.is_file() else (python_exe if python_exe.is_file() else Path(sys.executable)))

    try:
        proc = _overlay_proc = subprocess.Popen(
            [exe, str(overlay_script)],
            cwd=str(backend_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        logger.exception("Failed to launch In-Game Overlay")
        raise HTTPException(status_code=500, detail=f"Failed to launch overlay: {exc}")

    return {
        "launched": True,
        "already_running": False,
        "pid": proc.pid,
        "message": f"In-Game Overlay launched! Press {key} to toggle the drawer over PoE 2.",
    }


@app.get("/api/overlay/events")
async def overlay_events_endpoint():
    """Live Server-Sent Events stream for the In-Game Overlay (clipboard compares, Client.txt zone/level, hotkeys)."""
    queue = overlay_hub.subscribe()

    async def event_stream():
        try:
            yield f"data: {json.dumps({'type': 'connected', 'payload': {'client_log': overlay_hub.client_log.state.to_dict(), 'preferences': overlay_hub.preferences}}, ensure_ascii=False)}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            overlay_hub.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# Serve static exported Next.js frontend when running as a single-server desktop app
FRONTEND_OUT_DIR = Path(__file__).resolve().parent.parent.parent / "frontend" / "out"


@app.get("/overlay", include_in_schema=False)
@app.get("/overlay/", include_in_schema=False)
async def serve_overlay_page():
    for candidate in (
        FRONTEND_OUT_DIR / "overlay.html",
        FRONTEND_OUT_DIR / "overlay" / "index.html",
    ):
        if candidate.is_file():
            return FileResponse(str(candidate))
    raise HTTPException(status_code=404, detail="Overlay UI not built yet. Run npm run build in frontend/.")


if FRONTEND_OUT_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_OUT_DIR), html=True), name="frontend")
