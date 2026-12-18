from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import re
import sys
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.item_parser import parse_single_item
from app.mobalytics_parser import SLOT_LABELS
from app.passive_tree import get_passive_tree

logger = logging.getLogger(__name__)

WIKI_API_URL = "https://www.poe2wiki.net/w/api.php"
WIKI_HEADERS = {
    "User-Agent": "PoE2BuildAssistant/1.0 (https://poe2wiki.net)",
    "Accept": "application/json",
}

POB_SLOT_MAP: dict[str, str] = {
    "Weapon 1": "mainHand",
    "Weapon 2": "offHand",
    "Helmet": "helmet",
    "Body Armour": "body",
    "Gloves": "gloves",
    "Boots": "boots",
    "Amulet": "amulet",
    "Belt": "belt",
    "Ring 1": "leftRing",
    "Ring 2": "rightRing",
    "Ring 3": "extraRing",
    "Flask 1": "flask1",
    "Flask 2": "flask2",
    "Charm 1": "charm1",
    "Charm 2": "charm2",
    "Charm 3": "charm3",
}


ALLOWED_POB_HOSTS = {"pobb.in", "pastebin.com"}
MAX_POB_LINK_RESPONSE_BYTES = 2_000_000


async def _resolve_raw_code(code_or_url: str) -> tuple[str, str]:
    """Resolve a pobb.in / pastebin URL or raw PoB2 base64 code into (raw_code, source_url)."""
    raw = code_or_url.strip()
    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        hostname = (parsed.hostname or "").lower()
        host = hostname[4:] if hostname.startswith("www.") else hostname
        if parsed.scheme != "https" or host not in ALLOWED_POB_HOSTS:
            raise ValueError(
                "Sadece pobb.in veya pastebin.com linkleri desteklenir."
            )

        # Always rebuild the fetch URL from a fixed scheme+host; never reuse
        # the user-supplied URL, even for an already-allowlisted host.
        if host == "pobb.in":
            path_id = parsed.path.strip("/").split("/")[0]
            if not path_id:
                raise ValueError("Invalid pobb.in link.")
            fetch_url = f"https://pobb.in/{path_id}/raw"
        else:
            path_id = parsed.path.strip("/").split("/")[-1]
            if not path_id:
                raise ValueError("Invalid pastebin.com link.")
            fetch_url = f"https://pastebin.com/raw/{path_id}"

        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=False,
            headers={"User-Agent": "PoE2BuildAssistant/1.0"},
        ) as client:
            try:
                async with client.stream("GET", fetch_url) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        raise ValueError("The PoB2 link returned a redirect and was rejected.")
                    resp.raise_for_status()

                    content_length = resp.headers.get("content-length")
                    if content_length and int(content_length) > MAX_POB_LINK_RESPONSE_BYTES:
                        raise ValueError("The PoB2 link returned an unexpectedly large response.")

                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_POB_LINK_RESPONSE_BYTES:
                            raise ValueError("The PoB2 link returned an unexpectedly large response.")
                        chunks.append(chunk)
            except httpx.HTTPError as exc:
                raise ValueError("Could not fetch the PoB2 link.") from exc

            text = b"".join(chunks).decode("utf-8", errors="replace")
            return text.strip(), raw

    return raw, ""


MAX_DECOMPRESSED_XML_BYTES = 20 * 1024 * 1024  # 20MB is far beyond any real PoB2 build


def decode_pob_xml(raw_code: str) -> str:
    """Decode a Path of Building 2 base64+zlib export string into raw XML."""
    compact = re.sub(r"\s+", "", raw_code.strip())
    if compact.startswith("<PathOfBuilding"):
        return raw_code.strip()

    # Standard PoB encoding uses URL-safe base64 (- and _)
    b64 = compact.replace("-", "+").replace("_", "/")
    pad = len(b64) % 4
    if pad:
        b64 += "=" * (4 - pad)

    try:
        compressed = base64.b64decode(b64)
        decompressor = zlib.decompressobj()
        xml_bytes = decompressor.decompress(compressed, MAX_DECOMPRESSED_XML_BYTES)
        if decompressor.unconsumed_tail:
            raise ValueError("The PoB2 code is too large and was rejected.")
        return xml_bytes.decode("utf-8", errors="replace")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Invalid Path of Building 2 code: {exc}") from exc


def _parse_pob_item_block(raw_text: str) -> dict[str, Any]:
    """Parse PoB XML <Item> text into our standard item dict."""
    lines = [ln.strip() for ln in raw_text.strip().splitlines() if ln.strip()]
    rarity = "Rare"
    name = ""
    base_type = ""
    mods: list[str] = []
    stats: list[str] = []
    quality = 0

    # Try our deterministic Ctrl+C parser first if it has section separators
    if "--------" in raw_text:
        parsed = parse_single_item(raw_text)
        if "error" not in parsed:
            rarity = parsed.get("rarity") or "Rare"
            name = parsed.get("name") or parsed.get("base_type") or "Item"
            base_type = parsed.get("base_type") or ""
            mods = parsed.get("mods") or []
            if parsed.get("dps"):
                d = parsed["dps"]
                stats.append(f"Total DPS: {d.get('total_dps')} (pDPS {d.get('physical_dps')} / eDPS {d.get('elemental_dps')})")
            for k, v in (parsed.get("defences") or {}).items():
                stats.append(f"{k.replace('_', ' ').title()}: {v}")
            return {
                "name": name,
                "base_type": base_type,
                "rarity": rarity,
                "is_unique": rarity.lower() == "unique",
                "stats": stats,
                "modifiers": mods,
                "quality": parsed.get("quality") or 0,
                "parsed_full": parsed,
            }

    # Standard PoB XML item format (no -------- separators)
    header_lines: list[str] = []
    in_mods = False
    meta_prefixes = (
        "Rarity:", "Unique ID:", "Item Level:", "Quality:", "Sockets:",
        "LevelReq:", "Implicits:", "Prefix:", "Suffix:", "Crafted:", "Armour:",
        "Evasion:", "Energy Shield:", "Physical Damage:", "Elemental Damage:",
        "Critical Hit Chance:", "Attacks per Second:", "Variant:", "Selected Variant:",
        "Has Alt Variant:", "League:", "Radius:",
    )

    for ln in lines:
        if ln.startswith("Rarity:"):
            rarity = ln.split(":", 1)[1].strip().title()
        elif ln.startswith("Quality:"):
            q = _to_number(ln.split(":", 1)[1].strip().lstrip("+").rstrip("%"))
            quality = q if isinstance(q, (int, float)) else 0
        elif ln.startswith(("Armour:", "Evasion:", "Energy Shield:", "Physical Damage:", "Elemental Damage:", "Critical Hit Chance:", "Attacks per Second:")):
            stats.append(ln)
            in_mods = True
        elif ln.startswith("Implicits:"):
            in_mods = True
        elif ln.startswith(meta_prefixes):
            continue
        elif not in_mods and len(header_lines) < 2:
            header_lines.append(ln)
        else:
            # Strip PoB tags like {crafted}, {range:0.5}
            clean_mod = re.sub(r"\{[^}]+\}", "", ln).strip()
            if clean_mod:
                mods.append(clean_mod)

    if len(header_lines) >= 2:
        name, base_type = header_lines[0], header_lines[1]
    elif len(header_lines) == 1:
        name = base_type = header_lines[0]
    else:
        name = "PoB Item"

    return {
        "name": name,
        "base_type": base_type,
        "rarity": rarity,
        "is_unique": rarity.lower() == "unique",
        "stats": stats[:6],
        "modifiers": mods,
        "quality": quality,
    }


def _to_number(raw: str | None) -> int | float | None:
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        val = float(s)
        if not (val == val):  # NaN guard
            return None
        return int(val) if val.is_integer() else round(val, 2)
    except ValueError:
        return None


def _parse_pob_player_stats(build_el: ET.Element | None) -> dict[str, Any]:
    """Extract PoB2's datamined/calculated <PlayerStat> values directly from <Build>."""
    if build_el is None:
        return {}

    raw_stats: dict[str, int | float] = {}
    for ps in build_el.findall("PlayerStat"):
        stat_name = (ps.attrib.get("stat") or "").strip()
        num = _to_number(ps.attrib.get("value"))
        if stat_name and num is not None:
            raw_stats[stat_name] = num

    if not raw_stats:
        return {}

    def pick(*keys: str) -> int | float | None:
        for k in keys:
            if k in raw_stats:
                return raw_stats[k]
        return None

    def pick_positive(*keys: str) -> int | float | None:
        for k in keys:
            v = raw_stats.get(k)
            if v is not None and v > 0:
                return v
        return pick(*keys)

    dps = pick_positive("FullDPS", "CombinedDPS", "TotalDPS", "AverageDamage")
    dps_source = next(
        (k for k in ("FullDPS", "CombinedDPS", "TotalDPS", "AverageDamage") if raw_stats.get(k, 0) > 0),
        "",
    )

    structured: dict[str, Any] = {
        "offence": {
            "dps": dps,
            "dps_source": dps_source,
            "full_dps": pick("FullDPS"),
            "combined_dps": pick("CombinedDPS"),
            "total_dps": pick("TotalDPS"),
            "average_hit": pick("AverageDamage", "AverageHit"),
            "speed": pick("Speed"),
            "crit_chance": pick("CritChance"),
            "crit_multiplier": pick("CritMultiplier"),
            "hit_chance": pick("HitChance"),
        },
        "defence": {
            "life": pick("Life"),
            "life_unreserved": pick("LifeUnreserved"),
            "energy_shield": pick("EnergyShield"),
            "mana": pick("Mana"),
            "mana_unreserved": pick("ManaUnreserved"),
            "spirit": pick("Spirit"),
            "spirit_unreserved": pick("SpiritUnreserved"),
            "armour": pick("Armour"),
            "evasion": pick("Evasion"),
            "block_chance": pick("BlockChance", "EffectiveBlockChance"),
            "ehp": pick("TotalEHP"),
            "phys_max_hit": pick("PhysicalMaximumHitTaken"),
            "fire_max_hit": pick("FireMaximumHitTaken"),
            "cold_max_hit": pick("ColdMaximumHitTaken"),
            "lightning_max_hit": pick("LightningMaximumHitTaken"),
            "chaos_max_hit": pick("ChaosMaximumHitTaken"),
        },
        "resistances": {
            "fire": pick("FireResist"),
            "fire_overcap": pick("FireResistOverCap"),
            "cold": pick("ColdResist"),
            "cold_overcap": pick("ColdResistOverCap"),
            "lightning": pick("LightningResist"),
            "lightning_overcap": pick("LightningResistOverCap"),
            "chaos": pick("ChaosResist"),
            "chaos_overcap": pick("ChaosResistOverCap"),
        },
        "attributes": {
            "str": pick("Str"),
            "dex": pick("Dex"),
            "int": pick("Int"),
        },
        "movement_speed_mod": pick("EffectiveMovementSpeedMod"),
        "raw": raw_stats,
    }
    return structured


def _parse_pob_config(root: ET.Element) -> dict[str, Any]:
    """Extract active PoB2 <Config> settings (Act/resistance penalty, enemy level, boss, charges, etc.)."""
    config_el = root.find("Config")
    if config_el is None:
        return {}

    active_id = config_el.attrib.get("activeConfigSet")
    config_sets = config_el.findall("ConfigSet")
    target_set = None
    for cset in config_sets:
        if active_id and cset.attrib.get("id") == active_id:
            target_set = cset
            break
    if target_set is None and config_sets:
        target_set = config_sets[0]

    input_parent = target_set if target_set is not None else config_el
    inputs: dict[str, Any] = {}
    for inp in input_parent.findall("Input"):
        name = (inp.attrib.get("name") or "").strip()
        if not name:
            continue
        if "boolean" in inp.attrib:
            val = inp.attrib["boolean"].strip().lower() == "true"
            if val:
                inputs[name] = True
        elif "number" in inp.attrib:
            num = _to_number(inp.attrib["number"])
            if num is not None:
                inputs[name] = num
        elif "string" in inp.attrib:
            sval = inp.attrib["string"].strip()
            if sval:
                inputs[name] = sval

    if not inputs:
        return {}

    summary: dict[str, Any] = {
        "title": (target_set.attrib.get("title") if target_set is not None else "") or "Default",
        "resistance_penalty": inputs.get("resistancePenalty"),
        "enemy_level": inputs.get("enemyLevel"),
        "enemy_is_boss": inputs.get("enemyIsBoss"),
        "inputs": inputs,
    }
    return summary


def parse_pob_xml(xml_text: str, source_url: str = "") -> dict[str, Any]:
    """Parse PoB2 XML into the exact same visual build schema used by MobalyticsPaperdoll/Skills/Tree."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Could not parse PoB2 XML: {exc}") from exc

    build_el = root.find("Build")
    class_name = (build_el.attrib.get("className") if build_el is not None else "") or ""
    ascendancy = (build_el.attrib.get("ascendClassName") if build_el is not None else "") or ""
    level = (build_el.attrib.get("level") if build_el is not None else "") or ""
    if ascendancy.lower() in {"none", ""}:
        ascendancy = ""

    pob_stats = _parse_pob_player_stats(build_el)
    pob_config = _parse_pob_config(root)

    # 1. Parse Items & Active ItemSet slots
    items_by_id: dict[str, dict[str, Any]] = {}
    items_el = root.find("Items")
    if items_el is not None:
        for it_el in items_el.findall("Item"):
            iid = it_el.attrib.get("id")
            if iid and it_el.text:
                items_by_id[iid] = _parse_pob_item_block(it_el.text)

    equipped_items: list[dict[str, Any]] = []
    if items_el is not None:
        active_set_id = items_el.attrib.get("activeItemSet")
        item_sets = items_el.findall("ItemSet")
        target_set = None
        for iset in item_sets:
            if active_set_id and iset.attrib.get("id") == active_set_id:
                target_set = iset
                break
        if target_set is None and item_sets:
            target_set = item_sets[0]

        slot_parent = target_set if target_set is not None else items_el
        for slot_el in slot_parent.findall("Slot"):
            pob_slot = slot_el.attrib.get("name", "")
            iid = slot_el.attrib.get("itemId", "")
            mapped_slot = POB_SLOT_MAP.get(pob_slot)
            if not mapped_slot or not iid or iid == "0" or iid not in items_by_id:
                continue
            item_data = items_by_id[iid]
            equipped_items.append(
                {
                    "slot": mapped_slot,
                    "slot_label": SLOT_LABELS.get(mapped_slot, pob_slot),
                    "name": item_data["name"],
                    "slug": item_data["name"].lower().replace(" ", "-"),
                    "item_class": item_data.get("base_type") or "",
                    "base_type": item_data.get("base_type") or "",
                    "quality": item_data.get("quality") or 0,
                    "is_unique": item_data["is_unique"],
                    "rarity": item_data["rarity"],
                    "icon_url": "",
                    "stats": item_data.get("stats") or [],
                    "modifiers": item_data.get("modifiers") or [],
                    "runes": [],
                }
            )

    # 2. Parse Skills & Support Gems
    skills_out: list[dict[str, Any]] = []
    skills_el = root.find("Skills")
    if skills_el is not None:
        active_skill_set = skills_el.attrib.get("activeSkillSet")
        skill_sets = skills_el.findall("SkillSet")
        target_ss = None
        for ss in skill_sets:
            if active_skill_set and ss.attrib.get("id") == active_skill_set:
                target_ss = ss
                break
        if target_ss is None and skill_sets:
            target_ss = skill_sets[0]

        skill_parent = target_ss if target_ss is not None else skills_el
        for sk_el in skill_parent.findall("Skill"):
            if sk_el.attrib.get("enabled", "true").lower() == "false":
                continue
            gems = [
                g
                for g in sk_el.findall("Gem")
                if g.attrib.get("enabled", "true").lower() != "false"
            ]
            if not gems:
                continue

            active_name = ""
            supports: list[dict[str, str]] = []
            for idx, g in enumerate(gems):
                gname = (g.attrib.get("nameSpec") or g.attrib.get("skillId") or "").strip()
                if not gname:
                    continue
                is_support = (
                    "support" in (g.attrib.get("gemId") or "").lower()
                    or "support" in (g.attrib.get("skillId") or "").lower()
                    or (idx > 0 and bool(active_name))
                )
                if not active_name and not is_support:
                    active_name = gname
                else:
                    supports.append({"name": gname, "icon_url": ""})

            if not active_name and supports:
                active_name = supports.pop(0)["name"]
            if active_name:
                skills_out.append(
                    {
                        "name": active_name,
                        "icon_url": "",
                        "gem_icon_url": "",
                        "supports": supports,
                    }
                )

    # 3. Parse Passive Tree Selected Nodes & Resolve Against Local tree.json
    selected_ids: list[str] = []
    tree_el = root.find("Tree")
    if tree_el is not None:
        active_spec = int(tree_el.attrib.get("activeSpec") or 1)
        specs = tree_el.findall("Spec")
        spec = specs[active_spec - 1] if 0 < active_spec <= len(specs) else (specs[0] if specs else None)
        if spec is not None:
            raw_nodes = spec.attrib.get("nodes") or ""
            selected_ids = [n.strip() for n in raw_nodes.split(",") if n.strip().isdigit()]

    tree = get_passive_tree()
    keystones: list[dict[str, Any]] = []
    notables: list[dict[str, Any]] = []
    for nid in selected_ids:
        node = tree.nodes.get(nid)
        if not node:
            continue
        if node.get("isKeystone"):
            keystones.append({"id": nid, "name": node["name"], "stats": node.get("stats", [])})
        elif node.get("isNotable"):
            notables.append({"id": nid, "name": node["name"], "stats": node.get("stats", [])})

    # Notes
    notes_el = root.find("Notes")
    notes_text = (notes_el.text or "").strip()[:2000] if notes_el is not None else ""

    title_parts = [p for p in [ascendancy or class_name, skills_out[0]["name"] if skills_out else ""] if p]
    build_title = " ".join(title_parts) if title_parts else "PoB2 Character"
    if level:
        build_title = f"{build_title} (Lv {level})"

    tags = [t for t in [class_name, ascendancy, f"Lv {level}" if level else "", "PoB2 Import"] if t]

    return {
        "url": source_url or f"pob2://{build_title.lower().replace(' ', '-')}",
        "title": build_title,
        "author": "PoB2 Import",
        "tags": tags,
        "guide_notes": notes_text,
        "class_name": class_name,
        "ascendancy": ascendancy,
        "level": level,
        "pob_stats": pob_stats,
        "pob_config": pob_config,
        "variants": [
            {
                "id": "pob-main",
                "title": "PoB2 Character",
                "items": equipped_items,
                "skills": skills_out,
                "gem_requirements": {},
                "passives": {
                    "total_selected": len(selected_ids),
                    "selected_ids": selected_ids,
                    "keystones": keystones,
                    "notables": notables[:40],
                },
            }
        ],
    }


def _candidate_wiki_names(name: str) -> list[str]:
    """Generate clean lookup variants for PoE 2 items/gems (handles Magic affixes, tier prefixes & Roman numerals)."""
    clean = " ".join(name.strip().split())
    if not clean:
        return []
    out = [clean]

    # Strip trailing "of <Suffix>" (e.g. "Heated Iron Ring of the Lynx" -> "Heated Iron Ring")
    no_of = re.sub(r"\s+of\s+.*$", "", clean, flags=re.I).strip()
    if no_of and no_of != clean:
        out.append(no_of)

    # Strip Advanced / Expert / Superior / Exceptional prefixes
    for base in list(out):
        stripped_prefix = re.sub(
            r"^(?:Advanced|Expert|Superior|Exceptional)\s+", "", base, flags=re.I
        ).strip()
        if stripped_prefix and stripped_prefix not in out:
            out.append(stripped_prefix)

    # Strip Magic item prefix words (e.g. "Simmering Lesser Life Flask" -> "Lesser Life Flask" -> "Life Flask")
    words = no_of.split()
    if len(words) >= 3:
        for drop in (1, 2):
            if len(words) - drop >= 2:
                tail = " ".join(words[drop:])
                if tail not in out:
                    out.append(tail)

    # Strip trailing Roman numeral tiers on PoE 2 support gems (e.g. "Rapid Attacks I" -> "Rapid Attacks")
    stripped_roman = re.sub(r"\s+(?:I|II|III|IV|V)$", "", clean)
    if stripped_roman and stripped_roman not in out:
        out.append(stripped_roman)

    return list(dict.fromkeys(out))


async def _enrich_pob_icons(build: dict[str, Any]) -> None:
    """Batch-fetch real PoE 2 item, active skill, and support gem icons from poe2wiki.net."""
    if not build.get("variants"):
        return
    v0 = build["variants"][0]
    items = v0.get("items") or []
    skills = v0.get("skills") or []

    item_lookup_names: set[str] = set()
    for it in items:
        for field in ("name", "item_class"):
            val = it.get(field) or ""
            for cand in _candidate_wiki_names(val):
                item_lookup_names.add(cand)
    for sk in skills:
        for cand in _candidate_wiki_names(sk.get("name") or ""):
            item_lookup_names.add(cand)
        for sub in sk.get("supports") or []:
            for cand in _candidate_wiki_names(sub.get("name") or ""):
                item_lookup_names.add(cand)

    skill_lookup_names: set[str] = set()
    for sk in skills:
        for cand in _candidate_wiki_names(sk.get("name") or ""):
            skill_lookup_names.add(cand)

    def _sql_in(names: set[str]) -> str:
        escaped = [n.replace("\\", "\\\\").replace("'", "\\'") for n in list(names)[:120]]
        return ",".join(f"'{n}'" for n in escaped)

    try:
        async with httpx.AsyncClient(timeout=15.0, headers=WIKI_HEADERS, follow_redirects=True) as client:
            tasks = []
            if item_lookup_names:
                tasks.append(
                    client.get(
                        WIKI_API_URL,
                        params={
                            "action": "cargoquery",
                            "tables": "items",
                            "fields": "name,inventory_icon",
                            "where": f"name IN ({_sql_in(item_lookup_names)})",
                            "limit": 100,
                            "format": "json",
                        },
                    )
                )
            else:
                tasks.append(None)

            if skill_lookup_names:
                tasks.append(
                    client.get(
                        WIKI_API_URL,
                        params={
                            "action": "cargoquery",
                            "tables": "skill",
                            "fields": "active_skill_name,skill_icon",
                            "where": f"active_skill_name IN ({_sql_in(skill_lookup_names)})",
                            "limit": 60,
                            "format": "json",
                        },
                    )
                )
            else:
                tasks.append(None)

            coros = [t for t in tasks if t is not None]
            responses = await asyncio.gather(*coros, return_exceptions=True)

            item_name_to_file: dict[str, str] = {}
            skill_name_to_file: dict[str, str] = {}

            resp_idx = 0
            if tasks[0] is not None:
                r = responses[resp_idx]
                resp_idx += 1
                if not isinstance(r, Exception) and r.status_code == 200:
                    for row in r.json().get("cargoquery", []):
                        t = row.get("title") or {}
                        nm = (t.get("name") or "").lower()
                        ic = t.get("inventory icon") or t.get("inventory_icon")
                        if nm and ic:
                            item_name_to_file[nm] = ic

            if tasks[1] is not None:
                r = responses[resp_idx]
                if not isinstance(r, Exception) and r.status_code == 200:
                    for row in r.json().get("cargoquery", []):
                        t = row.get("title") or {}
                        nm = (t.get("active skill name") or t.get("active_skill_name") or "").lower()
                        ic = t.get("skill icon") or t.get("skill_icon")
                        if nm and ic:
                            skill_name_to_file[nm] = ic

            all_files = list(
                dict.fromkeys(
                    list(item_name_to_file.values()) + list(skill_name_to_file.values())
                )
            )
            if not all_files:
                return

            # Resolve all File:... titles to real PNG URLs in batches of 45
            file_to_url: dict[str, str] = {}
            for i in range(0, len(all_files), 45):
                batch = all_files[i : i + 45]
                r_img = await client.get(
                    WIKI_API_URL,
                    params={
                        "action": "query",
                        "titles": "|".join(batch),
                        "prop": "imageinfo",
                        "iiprop": "url",
                        "format": "json",
                    },
                )
                if r_img.status_code != 200:
                    continue
                for page in r_img.json().get("query", {}).get("pages", {}).values():
                    title = page.get("title")
                    infos = page.get("imageinfo") or []
                    if title and infos and infos[0].get("url"):
                        file_to_url[title] = infos[0]["url"]

            def _resolve(name_list: list[str], mapping: dict[str, str]) -> str:
                for raw_nm in name_list:
                    for cand in _candidate_wiki_names(raw_nm):
                        f = mapping.get(cand.lower())
                        if f and f in file_to_url:
                            return file_to_url[f]
                return ""

            for it in items:
                # For Unique items match by name first; for Rare items match by base_type (item_class)
                order = [it.get("name") or "", it.get("item_class") or ""]
                if not it.get("is_unique"):
                    order = [it.get("item_class") or "", it.get("name") or ""]
                url = _resolve(order, item_name_to_file)
                if url:
                    it["icon_url"] = url

            for sk in skills:
                sname = sk.get("name") or ""
                surl = _resolve([sname], skill_name_to_file) or _resolve([sname], item_name_to_file)
                if surl:
                    sk["icon_url"] = surl
                for sub in sk.get("supports") or []:
                    sub_url = _resolve([sub.get("name") or ""], item_name_to_file)
                    if sub_url:
                        sub["icon_url"] = sub_url
    except Exception as exc:
        logger.warning("PoB2 wiki icon enrichment failed (non-fatal): %s", exc)


def _get_windows_documents_dirs() -> list[Path]:
    """Resolve the real Windows Documents directory regardless of OS language or OneDrive redirection."""
    dirs: list[Path] = []
    if sys.platform != "win32":
        return dirs

    # 1. Windows Shell API (CSIDL_PERSONAL = 5) — handles localized folders (Belgeler, Dokumente, etc.) & OneDrive
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            dirs.append(Path(buf.value))
    except Exception:
        pass

    # 2. Windows Registry User Shell Folders / Shell Folders ("Personal")
    try:
        import winreg

        for subkey in (
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
        ):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "Personal")
                    if val:
                        dirs.append(Path(os.path.expandvars(str(val))))
            except OSError:
                continue
    except Exception:
        pass

    return dirs


def _linux_pob2_builds_dirs() -> list[Path]:
    """PoB2 build folders on Linux: Proton prefixes of PoE 2 (Steam app 2694490), XDG data dir and ~/Documents."""
    if sys.platform == "win32":
        return []
    home = Path.home()
    dirs: list[Path] = []
    try:
        from app.client_log import _discover_steam_libraries

        libraries = _discover_steam_libraries()
    except Exception:
        libraries = []
    for lib in libraries:
        docs = lib / "steamapps" / "compatdata" / "2694490" / "pfx" / "drive_c" / "users" / "steamuser" / "Documents"
        dirs.append(docs / "Path of Building (PoE2)" / "Builds")
        dirs.append(docs / "Path of Building Community (PoE2)" / "Builds")
    xdg_data = Path(os.environ.get("XDG_DATA_HOME", "").strip() or home / ".local/share")
    for base in (xdg_data, home / ".local/share"):
        dirs.append(base / "Path of Building (PoE2)" / "Builds")
        dirs.append(base / "Path of Building Community (PoE2)" / "Builds")
    dirs.append(home / "Documents" / "Path of Building (PoE2)" / "Builds")
    dirs.append(home / "Documents" / "Path of Building Community (PoE2)" / "Builds")
    return dirs


BUILD_XML_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "pob_builds"


def cache_build_xml(xml_text: str, cache_dir: Path | None = None) -> str | None:
    """Keep an imported build's raw PoB2 XML so the PoB2 calc engine can re-run it later."""
    target_dir = cache_dir or BUILD_XML_CACHE_DIR
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"{hashlib.sha1(xml_text.encode('utf-8')).hexdigest()}.xml"
        if not path.exists():
            path.write_text(xml_text, encoding="utf-8")
        return str(path)
    except OSError:
        return None


def _xml_matches_build(xml_text: str, loaded_build: dict[str, Any]) -> bool:
    """True when a PoB2 save still holds the build that was imported (same saved DPS and Life)."""
    try:
        build_el = ET.fromstring(xml_text).find("Build")
    except ET.ParseError:
        return False
    if build_el is None:
        return False
    saved = _parse_pob_player_stats(build_el)
    known = loaded_build.get("pob_stats") or {}

    def _key(stats: dict[str, Any]) -> tuple[Any, Any]:
        return (
            (stats.get("offence") or {}).get("dps"),
            (stats.get("defence") or {}).get("life"),
        )

    return bool(known) and _key(saved) == _key(known)


def read_build_xml(loaded_build: dict[str, Any] | None) -> str | None:
    """Return the PoB2 XML behind a loaded build.

    Prefers the snapshot taken at import. Builds imported before snapshots existed fall
    back to the local PoB2 save, but only while it still matches the imported build, so
    the overlay never mixes stats from two different versions of a character.
    """
    if not loaded_build:
        return None
    snapshot = loaded_build.get("pob_xml_path")
    if snapshot and Path(str(snapshot)).is_file():
        try:
            return Path(str(snapshot)).read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    local = loaded_build.get("local_file")
    if local and Path(str(local)).is_file():
        try:
            xml_text = Path(str(local)).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return xml_text if _xml_matches_build(xml_text, loaded_build) else None
    return None


def find_local_pob2_builds() -> list[dict[str, Any]]:
    """Find saved Path of Building 2 .xml build files across OS-localized Documents and PoB2 folders."""
    home = Path.home()
    candidate_dirs: list[Path] = []

    # Optional explicit override via env var
    custom_dir = os.environ.get("POB2_BUILDS_DIR", "").strip()
    if custom_dir:
        candidate_dirs.append(Path(os.path.expandvars(custom_dir)))

    # Real Windows Documents folder(s) (handles Turkish 'Belgeler', German 'Dokumente', OneDrive, etc.)
    for docs_dir in _get_windows_documents_dirs():
        candidate_dirs.append(docs_dir / "Path of Building (PoE2)" / "Builds")
        candidate_dirs.append(docs_dir / "Path of Building Community (PoE2)" / "Builds")

    # Linux: Proton prefixes of PoE 2 + native PoB2 data dirs
    candidate_dirs.extend(_linux_pob2_builds_dirs())

    # Standard fallbacks (English Windows, macOS, Linux, OneDrive, AppData)
    base_homes = [home]
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        base_homes.append(Path(userprofile))

    for base in base_homes:
        for docs_sub in ("Documents", "OneDrive/Documents", "Belgeler", "OneDrive/Belgeler"):
            candidate_dirs.append(base / docs_sub / "Path of Building (PoE2)" / "Builds")
            candidate_dirs.append(base / docs_sub / "Path of Building Community (PoE2)" / "Builds")

    appdata = os.environ.get("APPDATA")
    if appdata:
        candidate_dirs.append(Path(appdata) / "Path of Building Community (PoE2)" / "Builds")
        candidate_dirs.append(Path(appdata) / "Path of Building (PoE2)" / "Builds")

    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d in candidate_dirs:
        if not d.exists() or not d.is_dir():
            continue
        for xml_file in d.rglob("*.xml"):
            resolved = str(xml_file.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            stat = xml_file.stat()
            found.append(
                {
                    "name": xml_file.stem,
                    "path": resolved,
                    "modified_at": stat.st_mtime,
                }
            )

    found.sort(key=lambda x: x["modified_at"], reverse=True)
    return found


async def import_local_pob2_xml(file_path: str | None = None) -> dict[str, Any]:
    """Read and parse the latest (or specified) local PoB2 XML build file with full wiki icon enrichment."""
    local_builds = find_local_pob2_builds()
    if not local_builds:
        raise ValueError(
            "No saved builds found in the Path of Building (PoE2) Builds folder (set POB2_BUILDS_DIR to override). "
            "Import your character in Path of Building 2 and press Ctrl+S to save it first."
        )

    chosen = local_builds[0]
    if file_path:
        match = next((b for b in local_builds if b["path"] == file_path), None)
        if not match:
            raise ValueError("Selected PoB2 build file could not be found.")
        chosen = match

    xml_text = Path(chosen["path"]).read_text(encoding="utf-8", errors="replace")
    parsed = parse_pob_xml(xml_text, source_url=f"pob2-local://{chosen['name']}")
    parsed["local_file"] = chosen["path"]
    # Snapshot the XML so PoB2 calcs match this import even after the file is re-saved
    parsed["pob_xml_path"] = cache_build_xml(xml_text)
    await _enrich_pob_icons(parsed)
    return parsed


async def import_pob2_build(code_or_url: str) -> dict[str, Any]:
    raw_code, source_url = await _resolve_raw_code(code_or_url)
    xml_text = decode_pob_xml(raw_code)
    parsed = parse_pob_xml(xml_text, source_url=source_url)
    parsed["pob_xml_path"] = cache_build_xml(xml_text)
    await _enrich_pob_icons(parsed)
    return parsed
