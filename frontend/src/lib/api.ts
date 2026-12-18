export type ModelMode = "auto" | "fast" | "deep";
export type SourcesMode = "wiki_only" | "full";

export interface SourceCitation {
  title: string;
  url: string;
  domain: string;
}

export interface UsageStats {
  input_tokens: number;
  output_tokens: number;
  cache_read_input_tokens: number;
  cache_creation_input_tokens: number;
}

export interface ChatMessagePayload {
  role: "user" | "assistant";
  content: string;
}

export interface ParsedPoEItem {
  item_class?: string;
  rarity?: string;
  name?: string;
  base_type?: string;
  item_level?: number;
  quality?: number;
  dps?: {
    physical_dps: number;
    elemental_dps: number;
    chaos_dps: number;
    total_dps: number;
    attacks_per_second: number;
    critical_hit_chance_pct?: number;
    fire_dps?: number;
    cold_dps?: number;
    lightning_dps?: number;
  };
  defences?: Record<string, number>;
  resistances?: Record<string, number>;
  highlights?: Record<string, number>;
  mods?: string[];
}

export interface CharacterMemory {
  class_name: string;
  ascendancy: string;
  level_or_stage: string;
  main_skills: string[];
  equipped_items: ParsedPoEItem[];
  passive_nodes: string[];
  notes: string;
}

export interface SessionSummary {
  id: string;
  title: string;
  env_key: string;
  env_title: string;
  has_build?: boolean;
  character_memory: CharacterMemory;
  created_at: number;
  updated_at: number;
}

export interface StoredMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources: SourceCitation[];
  created_at: number;
}

export interface SessionDetail extends SessionSummary {
  messages: StoredMessage[];
  loaded_build?: MobalyticsBuild | null;
}

export interface MobalyticsItem {
  slot: string;
  slot_label: string;
  name: string;
  slug: string;
  item_class: string;
  is_unique: boolean;
  rarity: string;
  icon_url: string;
  stats: string[];
  modifiers: string[];
  runes: string[];
}

export interface MobalyticsSkill {
  name: string;
  icon_url: string;
  gem_icon_url: string;
  supports: { name: string; icon_url: string }[];
}

export interface MobalyticsPassives {
  total_selected: number;
  selected_ids: string[];
  keystones: { id?: string; name: string; stats: string[] }[];
  notables: { id?: string; name: string; stats: string[] }[];
}

export interface MobalyticsVariant {
  id: string;
  title: string;
  items: MobalyticsItem[];
  skills: MobalyticsSkill[];
  gem_requirements?: { str?: number; dex?: number; int?: number };
  passives: MobalyticsPassives;
}

export interface TreeLayoutNode {
  id: string;
  x: number;
  y: number;
  t: "keystone" | "notable" | "jewel" | "start" | "small";
  n: string;
  s: string[];
}

export interface TreeLayoutData {
  version: string;
  nodes: TreeLayoutNode[];
  edges: [string, string][];
}

export interface PoBCalculatedStats {
  offence?: {
    dps?: number | null;
    dps_source?: string;
    full_dps?: number | null;
    combined_dps?: number | null;
    total_dps?: number | null;
    average_hit?: number | null;
    speed?: number | null;
    crit_chance?: number | null;
    crit_multiplier?: number | null;
    hit_chance?: number | null;
  };
  defence?: {
    life?: number | null;
    life_unreserved?: number | null;
    energy_shield?: number | null;
    mana?: number | null;
    mana_unreserved?: number | null;
    spirit?: number | null;
    spirit_unreserved?: number | null;
    armour?: number | null;
    evasion?: number | null;
    block_chance?: number | null;
    ehp?: number | null;
    phys_max_hit?: number | null;
    fire_max_hit?: number | null;
    cold_max_hit?: number | null;
    lightning_max_hit?: number | null;
    chaos_max_hit?: number | null;
  };
  resistances?: {
    fire?: number | null;
    fire_overcap?: number | null;
    cold?: number | null;
    cold_overcap?: number | null;
    lightning?: number | null;
    lightning_overcap?: number | null;
    chaos?: number | null;
    chaos_overcap?: number | null;
  };
  attributes?: {
    str?: number | null;
    dex?: number | null;
    int?: number | null;
  };
  movement_speed_mod?: number | null;
  raw?: Record<string, number>;
}

export interface PoBConfigSummary {
  title?: string;
  resistance_penalty?: number | string | null;
  enemy_level?: number | null;
  enemy_is_boss?: string | null;
  inputs?: Record<string, unknown>;
}

export interface MobalyticsBuild {
  url: string;
  title: string;
  author: string;
  tags: string[];
  guide_notes: string;
  pob_stats?: PoBCalculatedStats;
  pob_config?: PoBConfigSummary;
  variants: MobalyticsVariant[];
  cached?: boolean;
  session?: SessionDetail;
}

export interface AttachedBuildElement {
  kind: "item" | "skill" | "passive";
  name: string;
  subtitle: string;
  icon_url?: string;
  data: Record<string, unknown>;
}

export type StreamEvent =
  | { type: "meta"; model: string; route_reason: string }
  | { type: "status"; tool: string; label: string }
  | { type: "token"; text: string }
  | { type: "citations"; sources: SourceCitation[] }
  | { type: "session_updated"; session: SessionSummary }
  | { type: "done"; usage: UsageStats }
  | { type: "error"; message: string };

const API_BASE =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") ?? "";

export async function listSessions(): Promise<SessionSummary[]> {
  const res = await fetch(`${API_BASE}/api/sessions`);
  if (!res.ok) throw new Error(`Failed to list sessions (${res.status})`);
  const data = await res.json();
  return data.sessions || [];
}

export async function createSession(
  title = "New Build Session",
  character_memory?: Partial<CharacterMemory>,
  env_key = "general",
  env_title = "General"
): Promise<SessionDetail> {
  const res = await fetch(`${API_BASE}/api/sessions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, character_memory, env_key, env_title }),
  });
  if (!res.ok) throw new Error(`Failed to create session (${res.status})`);
  return res.json();
}

export async function getSession(sessionId: string): Promise<SessionDetail> {
  const res = await fetch(`${API_BASE}/api/sessions/${sessionId}`);
  if (!res.ok) throw new Error(`Failed to load session (${res.status})`);
  return res.json();
}

export async function updateSession(
  sessionId: string,
  patch: { title?: string; character_memory?: CharacterMemory }
): Promise<SessionDetail> {
  const res = await fetch(`${API_BASE}/api/sessions/${sessionId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Failed to update session (${res.status})`);
  return res.json();
}

export async function deleteSession(sessionId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/sessions/${sessionId}`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(`Failed to delete session (${res.status})`);
}

export async function parsePoE2Items(rawText: string): Promise<ParsedPoEItem[]> {
  const res = await fetch(`${API_BASE}/api/parse-item`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ raw_text: rawText }),
  });
  if (!res.ok) {
    throw new Error(`Failed to parse item (${res.status})`);
  }
  const data = await res.json();
  return data.items || [];
}

export async function getPassiveTreeLayout(): Promise<TreeLayoutData> {
  const res = await fetch(`${API_BASE}/api/passive-tree/layout`);
  if (!res.ok) throw new Error(`Failed to load passive tree layout (${res.status})`);
  return res.json();
}

export async function syncLocalPoB2Build(
  sessionId?: string | null,
  filePath?: string | null
): Promise<MobalyticsBuild> {
  const res = await fetch(`${API_BASE}/api/pob/sync-local`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId || null, file_path: filePath || null }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: `Error (${res.status})` }));
    throw new Error(err.detail || `Failed to refresh local PoB2 build (${res.status})`);
  }
  return res.json();
}

export async function importPoB2Build(
  codeOrUrl: string,
  sessionId?: string | null
): Promise<MobalyticsBuild> {
  const res = await fetch(`${API_BASE}/api/pob/import`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code_or_url: codeOrUrl, session_id: sessionId || null }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: `Error (${res.status})` }));
    throw new Error(err.detail || `Failed to import PoB2 character (${res.status})`);
  }
  return res.json();
}

export async function parseMobalyticsBuild(
  url: string,
  sessionId?: string | null
): Promise<MobalyticsBuild> {
  const res = await fetch(`${API_BASE}/api/mobalytics/parse`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url, session_id: sessionId || null }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: `Error (${res.status})` }));
    throw new Error(err.detail || `Failed to load Mobalytics build (${res.status})`);
  }
  return res.json();
}

export async function streamChat(
  messages: ChatMessagePayload[],
  mode: ModelMode,
  sourcesMode: SourcesMode,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
  sessionId?: string | null,
  attachedElements?: AttachedBuildElement[],
  loadedBuildContext?: Record<string, unknown> | null,
  images?: string[]
): Promise<void> {
  const res = await fetch(`${API_BASE}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      messages,
      mode,
      sources_mode: sourcesMode,
      session_id: sessionId || null,
      attached_elements: attachedElements && attachedElements.length > 0 ? attachedElements : null,
      loaded_build: loadedBuildContext || null,
      images: images && images.length > 0 ? images : null,
    }),
    signal,
  });

  if (!res.ok || !res.body) {
    const errText = await res.text().catch(() => "Unknown server error");
    onEvent({ type: "error", message: `API error (${res.status}): ${errText}` });
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";

    for (const part of parts) {
      const line = part
        .split("\n")
        .find((l) => l.startsWith("data: "));
      if (!line) continue;
      const jsonStr = line.slice(6).trim();
      if (!jsonStr) continue;
      try {
        const parsed = JSON.parse(jsonStr) as StreamEvent;
        onEvent(parsed);
      } catch {
        // Ignore partial or malformed SSE lines
      }
    }
  }
}

export interface ClientLogState {
  found: boolean;
  log_path: string;
  zone: string;
  area_id: string;
  area_level?: number | null;
  character_name: string;
  character_class: string;
  character_level?: number | null;
  last_event_at: string;
  updated_at: number;
  recent_zones: { zone: string; area_level?: number | null; timestamp: string }[];
}

export interface OverlayPreferences {
  auto_compare_clipboard: boolean;
  auto_hide_outside_poe2: boolean;
  opacity: number;
  click_through: boolean;
}

export interface ResistanceImpact {
  element: "fire" | "cold" | "lightning" | "chaos";
  label: string;
  current: number;
  overcap: number;
  delta: number;
  projected: number;
  projected_uncapped: number;
  status: "drops_below_cap" | "reaches_cap" | "gain" | "loss" | "neutral";
}

/** Exact before/after character stats from equipping the item in the user's own PoB2. */
export interface OverlayCharacterImpact {
  source: "PoB2";
  pob_slot: string;
  slot: string | null;
  dps_stat: string;
  dps_label: string;
  dps_before: number | null;
  dps_after: number | null;
  dps_pct: number | null;
  life_before?: number;
  life_after?: number;
  energy_shield_before?: number;
  energy_shield_after?: number;
  ehp_before?: number;
  ehp_after?: number;
  resistances: Record<string, { before: number; after: number }>;
  /** Mod lines PoB2 could not read; they are left out of the numbers. */
  unsupported?: string[];
  /** True when the item came from a non-English client and was translated for PoB2. */
  translated?: boolean;
}

export interface OverlayComparisonResult {
  verdict: "upgrade" | "sidegrade" | "downgrade" | "inspect";
  /** PoB2 character DPS is still being worked out (non-English item being translated). */
  character_pending?: boolean;
  matched_slot: string | null;
  matched_slot_label: string;
  available_slots: { slot: string; label: string }[];
  candidate: ParsedPoEItem;
  equipped: {
    slot: string;
    name: string;
    rarity: string;
    item_class: string;
    icon_url?: string;
    stats: string[];
    modifiers: string[];
  } | null;
  deltas: {
    dps?: {
      candidate_total: number;
      equipped_total: number;
      diff: number;
      pct: number;
      pdps_diff: number;
      edps_diff: number;
      cdps_diff: number;
    };
    defences?: Record<string, number>;
    resistances?: Record<string, number>;
    highlights?: Record<string, number>;
    character?: OverlayCharacterImpact;
  };
  resistance_impact: ResistanceImpact[];
  warnings: string[];
  summary: string;
}

export interface OverlayBuildSummary {
  title: string;
  url: string;
  class_name: string;
  ascendancy: string;
  level?: number | null;
  pob_stats?: PoBCalculatedStats;
  pob_config?: PoBConfigSummary;
  guide_notes?: string;
  items: MobalyticsItem[];
  skills: MobalyticsSkill[];
  keystones: { id?: string; name: string; stats: string[] }[];
  notables: { id?: string; name: string; stats: string[] }[];
}

export interface OverlayStateResponse {
  sessions: SessionSummary[];
  active_session: {
    id: string;
    title: string;
    env_key: string;
    env_title: string;
    character_memory: CharacterMemory;
  } | null;
  build: OverlayBuildSummary | null;
  client_log: ClientLogState;
  preferences: OverlayPreferences;
  latest_comparison: OverlayComparisonResult | null;
  latest_comparison_raw: string;
  latest_comparison_at: number;
}

export async function getOverlayState(
  sessionId?: string | null
): Promise<OverlayStateResponse> {
  const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const res = await fetch(`${API_BASE}/api/overlay/state${qs}`);
  if (!res.ok) throw new Error(`Failed to fetch overlay state (${res.status})`);
  return res.json();
}

export async function compareOverlayItem(
  rawText: string,
  options?: {
    sessionId?: string | null;
    slotOverride?: string | null;
    source?: "manual" | "clipboard" | "hotkey";
  }
): Promise<{ session_id: string | null; comparison: OverlayComparisonResult }> {
  const res = await fetch(`${API_BASE}/api/overlay/compare-item`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      raw_text: rawText,
      session_id: options?.sessionId || null,
      slot_override: options?.slotOverride || null,
      source: options?.source || "manual",
    }),
  });
  if (!res.ok) {
    let detail = `Item compare failed (${res.status})`;
    try {
      const err = await res.json();
      if (err?.detail) detail = err.detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

export async function clearOverlayComparison(): Promise<void> {
  await fetch(`${API_BASE}/api/overlay/clear-comparison`, { method: "POST" });
}

export async function updateOverlayConfig(patch: {
  client_txt_path?: string;
  auto_compare_clipboard?: boolean;
  auto_hide_outside_poe2?: boolean;
  opacity?: number;
  click_through?: boolean;
}): Promise<{ preferences: OverlayPreferences; client_log: ClientLogState }> {
  const res = await fetch(`${API_BASE}/api/overlay/config`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Failed to update overlay config (${res.status})`);
  return res.json();
}

export function getOverlayEventsUrl(): string {
  return `${API_BASE}/api/overlay/events`;
}

export async function launchInGameOverlay(): Promise<{
  launched: boolean;
  already_running: boolean;
  message: string;
  hotkey?: string;
}> {
  const res = await fetch(`${API_BASE}/api/overlay/launch`, {
    method: "POST",
  });
  if (!res.ok) {
    let detail = `Failed to launch overlay (${res.status})`;
    try {
      const err = await res.json();
      if (err?.detail) detail = err.detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}
