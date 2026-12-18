"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clipboard,
  Eye,
  EyeOff,
  GripVertical,
  Loader2,
  Lock,
  MapPin,
  MessageSquare,
  Minus,
  PanelRightOpen,
  RefreshCw,
  Send,
  Shield,
  Sparkles,
  Square,
  Swords,
  Trash2,
  Unlock,
  X,
} from "lucide-react";
import {
  AttachedBuildElement,
  ClientLogState,
  MobalyticsBuild,
  OverlayComparisonResult,
  OverlayPreferences,
  OverlayStateResponse,
  clearOverlayComparison,
  compareOverlayItem,
  getOverlayEventsUrl,
  getOverlayState,
  streamChat,
  syncLocalPoB2Build,
  updateOverlayConfig,
} from "@/lib/api";
import MarkdownRenderer from "./MarkdownRenderer";

type OverlayMode = "mini" | "compare" | "drawer";
type DrawerTab = "compare" | "chat" | "build";

interface OverlayChatMsg {
  id: string;
  role: "user" | "assistant";
  content: string;
  isStreaming?: boolean;
  error?: string;
}

interface PyWebViewBridge {
  set_mode?: (mode: OverlayMode) => Promise<unknown>;
  set_opacity?: (opacity: number) => Promise<unknown>;
  set_click_through?: (enabled: boolean) => Promise<unknown>;
  set_auto_compare?: (enabled: boolean) => Promise<unknown>;
  set_auto_hide?: (enabled: boolean) => Promise<unknown>;
  compare_clipboard_now?: () => Promise<{ ok: boolean; reason?: string }>;
  get_hotkey?: () => Promise<HotkeyResult>;
  set_hotkey?: (vk: number, mods: number, label: string) => Promise<HotkeyResult>;
  reset_hotkey?: () => Promise<HotkeyResult>;
  pause_hotkey?: (paused: boolean) => Promise<unknown>;
  hide_overlay?: () => Promise<unknown>;
  close_overlay?: () => Promise<unknown>;
}

interface DrawerHotkey {
  vk: number;
  mods: number;
  label: string;
  /** True when the key is owned by the compositor (Linux/Hyprland `bind`), so it cannot be rebound here. */
  external?: boolean;
}

interface HotkeyResult {
  ok: boolean;
  reason?: string;
  hotkey: DrawerHotkey;
}

// Win32 RegisterHotKey modifier flags
const MOD_ALT = 0x1;
const MOD_CONTROL = 0x2;
const MOD_SHIFT = 0x4;
const MODIFIER_KEYS = new Set(["Control", "Alt", "Shift", "Meta", "AltGraph", "CapsLock"]);

// Turn a keydown into a Win32 hotkey. In WebView2 on Windows, keyCode is the Windows virtual-key code.
function hotkeyFromEvent(e: KeyboardEvent): DrawerHotkey | null {
  if (MODIFIER_KEYS.has(e.key)) return null;
  const vk = e.keyCode;
  if (!vk) return null;
  const mods = (e.ctrlKey ? MOD_CONTROL : 0) | (e.altKey ? MOD_ALT : 0) | (e.shiftKey ? MOD_SHIFT : 0);
  let name = e.key;
  if (name === " ") name = "Space";
  else if (name.length === 1) name = name.toUpperCase();
  // Shift changes the printed character (Shift+1 = "!"); show the unshifted key instead.
  if (e.shiftKey && /^Digit\d$/.test(e.code)) name = e.code.slice(5);
  const parts = [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift", name].filter(Boolean);
  return { vk, mods, label: parts.join("+") };
}

declare global {
  interface Window {
    pywebview?: { api?: PyWebViewBridge };
    __poaOverlayCommand?: (cmd: string, payload?: Record<string, unknown>) => void;
  }
}

function getBridge(): PyWebViewBridge | null {
  if (typeof window === "undefined") return null;
  return window.pywebview?.api ?? null;
}

function fmtCompact(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  if (Math.abs(val) >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (Math.abs(val) >= 10_000) return `${(val / 1_000).toFixed(1)}k`;
  return Math.round(val).toLocaleString();
}

function rarityTextClass(rarity?: string | null): string {
  switch ((rarity || "").toLowerCase()) {
    case "unique":
      return "text-[#e08245]";
    case "rare":
      return "text-[#f2d079]";
    case "magic":
      return "text-[#8ea6ff]";
    default:
      return "text-[#e6dfd7]";
  }
}

function verdictStyle(verdict: OverlayComparisonResult["verdict"]): {
  label: string;
  cls: string;
} {
  switch (verdict) {
    case "upgrade":
      return {
        label: "UPGRADE",
        cls: "border-emerald-500/45 bg-emerald-500/15 text-emerald-300",
      };
    case "downgrade":
      return {
        label: "DOWNGRADE",
        cls: "border-rose-500/45 bg-rose-500/15 text-rose-300",
      };
    case "sidegrade":
      return {
        label: "SIDEGRADE",
        cls: "border-[#dfba78]/45 bg-[#dfba78]/15 text-[#f2d291]",
      };
    default:
      return {
        label: "INSPECT",
        cls: "border-zinc-500/40 bg-zinc-500/15 text-zinc-200",
      };
  }
}

export default function OverlayHUD() {
  const [isNative, setIsNative] = useState(false);
  const [drawerKey, setDrawerKey] = useState<string>('"');
  const [drawerKeyExternal, setDrawerKeyExternal] = useState(false);
  const [isCapturingKey, setIsCapturingKey] = useState(false);
  const [mode, setModeState] = useState<OverlayMode>("mini");
  const [drawerTab, setDrawerTab] = useState<DrawerTab>("compare");

  const [state, setState] = useState<OverlayStateResponse | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string>("");
  const [clientLog, setClientLog] = useState<ClientLogState | null>(null);
  const [prefs, setPrefs] = useState<OverlayPreferences>({
    auto_compare_clipboard: true,
    auto_hide_outside_poe2: false,
    opacity: 0.94,
    click_through: false,
  });

  // Comparison state
  const [comparison, setComparison] = useState<OverlayComparisonResult | null>(null);
  const [comparisonRaw, setComparisonRaw] = useState<string>("");
  const [manualPaste, setManualPaste] = useState<string>("");
  const [compareError, setCompareError] = useState<string>("");
  const [isComparing, setIsComparing] = useState<boolean>(false);

  // Sync & settings state
  const [isRefreshingPoB, setIsRefreshingPoB] = useState(false);
  const [statusNotice, setStatusNotice] = useState<string>("");
  const [customLogPath, setCustomLogPath] = useState<string>("");

  // Quick AI Chat state
  const [messages, setMessages] = useState<OverlayChatMsg[]>([]);
  const [chatInput, setChatInput] = useState<string>("");
  const [isStreaming, setIsStreaming] = useState<boolean>(false);
  const [attachCompared, setAttachCompared] = useState<boolean>(true);
  const abortRef = useRef<AbortController | null>(null);
  const chatEndRef = useRef<HTMLDivElement | null>(null);
  const isDraggingOpacityRef = useRef<boolean>(false);
  const opacitySaveTimerRef = useRef<number | null>(null);

  const setMode = useCallback((next: OverlayMode) => {
    setModeState(next);
    const bridge = getBridge();
    if (bridge?.set_mode) {
      bridge.set_mode(next).catch(() => {});
    }
  }, []);

  const flashNotice = useCallback((msg: string) => {
    setStatusNotice(msg);
    window.setTimeout(() => {
      setStatusNotice((prev) => (prev === msg ? "" : prev));
    }, 3200);
  }, []);

  const loadState = useCallback(async (sessionId?: string | null) => {
    try {
      const data = await getOverlayState(sessionId);
      setState(data);
      if (data.active_session?.id) {
        setSelectedSessionId(data.active_session.id);
      }
      setClientLog(data.client_log);
      setCustomLogPath((prev) => prev || data.client_log.log_path || "");
      setPrefs(data.preferences);
      if (data.latest_comparison) {
        setComparison(data.latest_comparison);
        setComparisonRaw(data.latest_comparison_raw || "");
      }
    } catch {
      // Backend might still be warming up
    }
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const nativeFlag = params.get("native") === "1" || Boolean(window.pywebview?.api);
    setIsNative(nativeFlag);
    if (!nativeFlag) {
      // When previewed in a regular browser tab, open the full drawer immediately
      setModeState("drawer");
    }
    loadState();
  }, [loadState]);

  // The drawer hotkey lives in the native overlay process; ask it once the pywebview bridge is ready.
  useEffect(() => {
    if (!isNative) return;
    const load = () => {
      getBridge()
        ?.get_hotkey?.()
        .then((res) => {
          if (!res?.hotkey?.label) return;
          setDrawerKey(res.hotkey.label);
          setDrawerKeyExternal(Boolean(res.hotkey.external));
        })
        .catch(() => {});
    };
    load();
    window.addEventListener("pywebviewready", load);
    return () => window.removeEventListener("pywebviewready", load);
  }, [isNative]);

  const startKeyCapture = useCallback(() => {
    setIsCapturingKey(true);
    getBridge()?.pause_hotkey?.(true).catch(() => {});
  }, []);

  const stopKeyCapture = useCallback(() => {
    setIsCapturingKey(false);
    getBridge()?.pause_hotkey?.(false).catch(() => {});
  }, []);

  const applyHotkeyResult = useCallback(
    (res: HotkeyResult | undefined) => {
      if (!res) return;
      if (res.hotkey?.label) setDrawerKey(res.hotkey.label);
      flashNotice(res.ok ? `Drawer key set to ${res.hotkey.label}` : res.reason || "Could not set that key.");
    },
    [flashNotice]
  );

  const resetDrawerKey = useCallback(() => {
    getBridge()
      ?.reset_hotkey?.()
      .then(applyHotkeyResult)
      .catch(() => {});
  }, [applyHotkeyResult]);

  // Listening for a new drawer key: the next non-modifier key (with Ctrl/Alt/Shift) becomes the binding; Esc cancels.
  useEffect(() => {
    if (!isCapturingKey) return;
    const onKey = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (e.key === "Escape") {
        stopKeyCapture();
        return;
      }
      const hotkey = hotkeyFromEvent(e);
      if (!hotkey) return;
      setIsCapturingKey(false);
      const bridge = getBridge();
      if (!bridge?.set_hotkey) {
        stopKeyCapture();
        return;
      }
      bridge
        .set_hotkey(hotkey.vk, hotkey.mods, hotkey.label)
        .then((res) => {
          applyHotkeyResult(res);
          if (!res?.ok) bridge.pause_hotkey?.(false).catch(() => {});
        })
        .catch(() => stopKeyCapture());
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [isCapturingKey, stopKeyCapture, applyHotkeyResult]);

  const applyOverlayCommand = useCallback(
    (cmd: string, payload?: Record<string, unknown>) => {
      if (cmd === "toggle_drawer") {
        const target = (payload?.mode as OverlayMode) || "drawer";
        setModeState(target);
      } else if (cmd === "open_compare") {
        setDrawerTab("compare");
        setModeState("drawer");
      } else if (cmd === "open_chat") {
        setDrawerTab("chat");
        setModeState("drawer");
      } else if (cmd === "toggle_click_through") {
        const locked = Boolean(payload?.click_through);
        setPrefs((p) => ({ ...p, click_through: locked }));
        if (locked) setModeState("mini");
      } else if (cmd === "collapse") {
        setModeState("mini");
      }
    },
    []
  );

  // Register direct 0ms JS command receiver for native pywebview hotkey calls
  useEffect(() => {
    window.__poaOverlayCommand = applyOverlayCommand;
    return () => {
      delete window.__poaOverlayCommand;
    };
  }, [applyOverlayCommand]);

  // Live SSE subscription for clipboard item compares, Client.txt zone/level updates, and global hotkeys
  useEffect(() => {
    const es = new EventSource(getOverlayEventsUrl());

    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "client_log" && msg.payload) {
          setClientLog(msg.payload as ClientLogState);
        } else if (msg.type === "preferences" && msg.payload) {
          const incoming = msg.payload as OverlayPreferences;
          setPrefs((prev) =>
            isDraggingOpacityRef.current
              ? { ...incoming, opacity: prev.opacity }
              : incoming
          );
        } else if (msg.type === "comparison_cleared") {
          setComparison(null);
          setComparisonRaw("");
          setManualPaste("");
          setCompareError("");
        } else if (msg.type === "item_compared" && msg.payload?.comparison && msg.payload?.update) {
          // Background result (e.g. PoB2 character DPS of a translated item): refresh the card only
          // while it still shows the same item, without reopening a popup the player closed.
          const raw = msg.payload.raw_text || "";
          setComparisonRaw((prevRaw) => {
            if (prevRaw === raw) setComparison(msg.payload.comparison as OverlayComparisonResult);
            return prevRaw;
          });
        } else if (msg.type === "item_compared" && msg.payload?.comparison) {
          setComparison(msg.payload.comparison as OverlayComparisonResult);
          setComparisonRaw(msg.payload.raw_text || "");
          setCompareError("");
          setAttachCompared(true);
          setDrawerTab("compare");
          setModeState((prev) => (prev === "drawer" ? "drawer" : "compare"));
        } else if (msg.type === "overlay_command" && msg.payload?.command) {
          applyOverlayCommand(msg.payload.command as string, msg.payload.payload);
        }
      } catch {
        // Ignore malformed keepalive frames
      }
    };

    return () => {
      es.close();
    };
  }, [applyOverlayCommand]);

  // ESC collapses popup/drawer back to Mini HUD when running inside native WebView2
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && isNative && mode !== "mini" && !isCapturingKey) {
        setMode("mini");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isNative, mode, setMode, isCapturingKey]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  const handleManualCompare = useCallback(
    async (raw: string, slotOverride?: string | null) => {
      const cleaned = raw.trim();
      if (!cleaned) return;
      setIsComparing(true);
      setCompareError("");
      try {
        const res = await compareOverlayItem(cleaned, {
          sessionId: selectedSessionId || null,
          slotOverride: slotOverride || null,
          source: "manual",
        });
        setComparison(res.comparison);
        setComparisonRaw(cleaned);
        setManualPaste("");
        setAttachCompared(true);
      } catch (err) {
        setCompareError(err instanceof Error ? err.message : "Could not parse item.");
      } finally {
        setIsComparing(false);
      }
    },
    [selectedSessionId]
  );

  const handleClearComparison = useCallback(async () => {
    setComparison(null);
    setComparisonRaw("");
    setManualPaste("");
    setCompareError("");
    try {
      await clearOverlayComparison();
    } catch {
      // Local state already cleared
    }
  }, []);

  const handleClipboardButton = useCallback(async () => {
    const bridge = getBridge();
    if (bridge?.compare_clipboard_now) {
      const res = await bridge.compare_clipboard_now();
      if (!res?.ok) {
        setCompareError(res?.reason || "No PoE 2 Ctrl+C item found in clipboard.");
        setDrawerTab("compare");
        setMode("drawer");
      }
      return;
    }
    if (navigator.clipboard?.readText) {
      try {
        const text = await navigator.clipboard.readText();
        await handleManualCompare(text);
      } catch {
        setCompareError("Clipboard read blocked by browser — paste item text below.");
      }
    }
  }, [handleManualCompare, setMode]);

  const handleRefreshPoB = useCallback(async () => {
    setIsRefreshingPoB(true);
    try {
      const res = await syncLocalPoB2Build(selectedSessionId || undefined);
      await loadState(res.session?.id || selectedSessionId);
      flashNotice("PoB2 build synced!");
    } catch (err) {
      flashNotice(err instanceof Error ? err.message : "PoB2 sync failed.");
    } finally {
      setIsRefreshingPoB(false);
    }
  }, [flashNotice, loadState, selectedSessionId]);

  const handleSessionChange = useCallback(
    async (newId: string) => {
      setSelectedSessionId(newId);
      await loadState(newId);
      if (comparisonRaw) {
        handleManualCompare(comparisonRaw);
      }
    },
    [comparisonRaw, handleManualCompare, loadState]
  );

  const handleOpacityChange = useCallback((nextOpacity: number) => {
    const clamped = Math.max(0.35, Math.min(1, nextOpacity));
    isDraggingOpacityRef.current = true;
    // Update slider thumb immediately (zero lag!)
    setPrefs((prev) => ({ ...prev, opacity: clamped }));
    const bridge = getBridge();
    if (bridge?.set_opacity) {
      bridge.set_opacity(clamped).catch(() => {});
    }
    if (opacitySaveTimerRef.current) {
      window.clearTimeout(opacitySaveTimerRef.current);
    }
    opacitySaveTimerRef.current = window.setTimeout(() => {
      isDraggingOpacityRef.current = false;
      updateOverlayConfig({ opacity: clamped }).catch(() => {});
    }, 180);
  }, []);

  const updatePref = useCallback(
    async (patch: Partial<OverlayPreferences> & { client_txt_path?: string }) => {
      // Optimistic synchronous state update so checkboxes/toggles respond instantly
      setPrefs((prev) => ({
        ...prev,
        ...(patch.auto_compare_clipboard !== undefined
          ? { auto_compare_clipboard: patch.auto_compare_clipboard }
          : {}),
        ...(patch.auto_hide_outside_poe2 !== undefined
          ? { auto_hide_outside_poe2: patch.auto_hide_outside_poe2 }
          : {}),
        ...(patch.opacity !== undefined ? { opacity: patch.opacity } : {}),
        ...(patch.click_through !== undefined
          ? { click_through: patch.click_through }
          : {}),
      }));
      const bridge = getBridge();
      if (patch.opacity !== undefined && bridge?.set_opacity) {
        bridge.set_opacity(patch.opacity).catch(() => {});
      }
      if (patch.click_through !== undefined && bridge?.set_click_through) {
        bridge.set_click_through(patch.click_through).catch(() => {});
      }
      if (patch.auto_compare_clipboard !== undefined && bridge?.set_auto_compare) {
        bridge.set_auto_compare(patch.auto_compare_clipboard).catch(() => {});
      }
      if (patch.auto_hide_outside_poe2 !== undefined && bridge?.set_auto_hide) {
        bridge.set_auto_hide(patch.auto_hide_outside_poe2).catch(() => {});
      }
      try {
        const res = await updateOverlayConfig(patch);
        setPrefs(res.preferences);
        setClientLog(res.client_log);
        if (patch.client_txt_path !== undefined) {
          flashNotice(
            res.client_log.found ? "Client.txt connected!" : "Client.txt not found at that path."
          );
        }
      } catch {
        flashNotice("Could not save overlay preference.");
      }
    },
    [flashNotice]
  );

  const loadedBuildForChat: Record<string, unknown> | null = useMemo(() => {
    if (!state?.build) return null;
    const buildPayload: MobalyticsBuild = {
      url: state.build.url,
      title: state.build.title,
      author: "",
      tags: [],
      guide_notes: state.build.guide_notes || "",
      pob_stats: state.build.pob_stats,
      pob_config: state.build.pob_config,
      variants: [
        {
          id: "active",
          title: state.build.title,
          items: state.build.items,
          skills: state.build.skills,
          passives: {
            total_selected: state.build.keystones.length + state.build.notables.length,
            selected_ids: [],
            keystones: state.build.keystones,
            notables: state.build.notables,
          },
        },
      ],
    };
    return buildPayload as unknown as Record<string, unknown>;
  }, [state?.build]);

  const sendOverlayPrompt = useCallback(
    async (promptText: string, includeComparedItem = attachCompared) => {
      const trimmed = promptText.trim();
      if (!trimmed || isStreaming) return;

      const userId = `u-${Date.now()}`;
      const assistantId = `a-${Date.now() + 1}`;
      const nextHistory = [
        ...messages.map((m) => ({ role: m.role, content: m.content })),
        { role: "user" as const, content: trimmed },
      ];

      const attachedElements: AttachedBuildElement[] = [];
      if (includeComparedItem && comparison) {
        attachedElements.push({
          kind: "item",
          name:
            comparison.candidate.name ||
            comparison.candidate.base_type ||
            "Candidate Item",
          subtitle: `${comparison.matched_slot_label} (${comparison.verdict.toUpperCase()})`,
          data: {
            source: "overlay_compare",
            verdict: comparison.verdict,
            candidate: comparison.candidate,
            equipped: comparison.equipped,
            deltas: comparison.deltas,
            resistance_impact: comparison.resistance_impact,
            warnings: comparison.warnings,
            summary: comparison.summary,
          },
        });
      }

      setMessages((prev) => [
        ...prev,
        { id: userId, role: "user", content: trimmed },
        { id: assistantId, role: "assistant", content: "", isStreaming: true },
      ]);
      setChatInput("");
      setIsStreaming(true);

      const controller = new AbortController();
      abortRef.current = controller;

      try {
        await streamChat(
          nextHistory,
          "auto",
          "wiki_only",
          (ev) => {
            if (ev.type === "token") {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantId ? { ...m, content: m.content + ev.text } : m
                )
              );
            } else if (ev.type === "error") {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantId
                    ? { ...m, error: ev.message, isStreaming: false }
                    : m
                )
              );
            } else if (ev.type === "done") {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantId ? { ...m, isStreaming: false } : m
                )
              );
            }
          },
          controller.signal,
          selectedSessionId || undefined,
          attachedElements.length > 0 ? attachedElements : undefined,
          loadedBuildForChat
        );
      } catch (err) {
        if ((err as Error)?.name !== "AbortError") {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId
                ? {
                    ...m,
                    error: err instanceof Error ? err.message : "Chat failed.",
                    isStreaming: false,
                  }
                : m
            )
          );
        }
      } finally {
        setIsStreaming(false);
        abortRef.current = null;
      }
    },
    [
      attachCompared,
      comparison,
      isStreaming,
      loadedBuildForChat,
      messages,
      selectedSessionId,
    ]
  );

  const askAIAboutComparedItem = useCallback(() => {
    if (!comparison) return;
    setDrawerTab("chat");
    setMode("drawer");
    const name =
      comparison.candidate.name || comparison.candidate.base_type || "this item";
    const q = `Should I swap in "${name}" for my ${comparison.matched_slot_label}? Summary: ${comparison.summary}. Give a concise 3-bullet verdict considering my PoB2 build and resistance caps.`;
    sendOverlayPrompt(q, true);
  }, [comparison, sendOverlayPrompt, setMode]);

  const pobOff = state?.build?.pob_stats?.offence;
  const pobDef = state?.build?.pob_stats?.defence;
  const pobRes = state?.build?.pob_stats?.resistances;

  const renderResBadge = (label: string, val: number | null | undefined, color: string) => {
    if (val === null || val === undefined) return null;
    const low = label !== "Ch" && val < 75;
    return (
      <span
        className={`inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
          low
            ? "border border-rose-500/50 bg-rose-500/20 text-rose-200"
            : "border border-[#2e1b1d] bg-[#140b0c] " + color
        }`}
        title={`${label} Resistance: ${val}%`}
      >
        <span className="opacity-70">{label}</span>
        <span>{val}%</span>
      </span>
    );
  };

  // =========================================================================
  // RENDER MODE 1: ULTRA-COMPACT MINI FLOATING HUD PILL (340 x 38)
  // =========================================================================
  if (mode === "mini") {
    return (
      <div
        className={`flex h-screen w-screen items-center justify-between gap-1.5 overflow-hidden border px-2 select-none ${
          prefs.click_through
            ? "border-[#dfba78]/35 bg-[#0b0607]/85"
            : "border-[#543427] bg-[#0b0607]/95"
        }`}
      >
        {/* Draggable handle + Zone / DPS */}
        <div className="pywebview-drag-region flex min-w-0 flex-1 cursor-grab items-center gap-1.5 active:cursor-grabbing">
          <GripVertical className="h-3 w-3 shrink-0 text-[#8a7066]" />
          {clientLog?.zone ? (
            <span className="flex min-w-0 items-center gap-1 truncate text-[11px] font-medium text-[#f2e8dc]">
              <MapPin className="h-2.5 w-2.5 shrink-0 text-[#dfba78]" />
              <span className="truncate">{clientLog.zone}</span>
              {clientLog.area_level ? (
                <span className="shrink-0 font-mono text-[10px] text-[#dfba78]">
                  L{clientLog.area_level}
                </span>
              ) : null}
            </span>
          ) : (
            <span className="truncate font-serif text-[11px] font-semibold tracking-wide text-[#dfba78]">
              PoA HUD
            </span>
          )}
          {pobOff?.dps ? (
            <span className="shrink-0 font-mono text-[10.5px] font-semibold text-[#f3cf88]">
              · {fmtCompact(pobOff.dps)}
            </span>
          ) : null}
        </div>

        {/* Compact Controls */}
        <div className="flex shrink-0 items-center gap-1">
          {prefs.click_through ? (
            <span
              className="flex items-center gap-1 rounded border border-[#dfba78]/35 bg-[#1b110d] px-1.5 py-0.5 font-mono text-[10px] text-[#dfba78]"
              title={`Click-through locked (press ${drawerKey} to open drawer & unlock)`}
            >
              <Lock className="h-2.5 w-2.5" />
              {drawerKey}
            </span>
          ) : (
            <>
              <button
                type="button"
                onClick={handleClipboardButton}
                title="Compare clipboard item"
                className="flex items-center gap-1 rounded border border-[#3a2224] bg-[#160c0d] px-1.5 py-0.5 text-[10.5px] font-medium text-[#dfba78] transition hover:border-[#dfba78]/70 hover:bg-[#221214]"
              >
                <Swords className="h-2.5 w-2.5" />
              </button>
              <button
                type="button"
                onClick={() => setMode("drawer")}
                title={`Open Overlay Drawer (${drawerKey})`}
                className="flex items-center gap-1 rounded border border-[#a83234] bg-[#8e2527] px-1.5 py-0.5 text-[10.5px] font-semibold text-[#fff7ef] transition hover:bg-[#a92e30]"
              >
                <PanelRightOpen className="h-2.5 w-2.5" />
                <span className="font-mono text-[10px]">{drawerKey}</span>
              </button>
              <button
                type="button"
                onClick={() => updatePref({ click_through: true })}
                title={`Lock Click-Through (press ${drawerKey} to unlock)`}
                className="rounded p-0.5 text-[#998680] hover:text-[#dfba78]"
              >
                <Unlock className="h-3 w-3" />
              </button>
              {isNative && (
                <button
                  type="button"
                  onClick={() => getBridge()?.close_overlay?.()}
                  title="Close Overlay completely"
                  className="rounded p-0.5 text-[#998680] hover:text-rose-300"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </>
          )}
        </div>
      </div>
    );
  }

  // =========================================================================
  // SHARED COMPARISON CARD COMPONENT (used in both Compare Popup & Drawer)
  // =========================================================================
  const renderComparisonCard = () => {
    if (!comparison) {
      return (
        <div className="rounded-lg border border-dashed border-[#3b2224] bg-[#100809]/80 p-4 text-center">
          <Swords className="mx-auto mb-2 h-6 w-6 text-[#dfba78]/70" />
          <p className="text-xs font-semibold text-[#efe6da]">
            Hover any item in PoE 2 and press <kbd className="rounded border border-[#4c2d23] bg-[#1a0f10] px-1.5 py-0.5 font-mono text-[11px] text-[#dfba78]">Ctrl+C</kbd>
          </p>
          <p className="mt-1 text-[11px] text-[#a69590]">
            Instant weapon DPS, defences, and live PoB2 resistance cap delta against your equipped gear.
          </p>
          <button
            type="button"
            onClick={handleClipboardButton}
            className="mt-3 inline-flex items-center gap-1.5 rounded-md border border-[#5c392a] bg-[#1b0f11] px-3 py-1.5 text-xs font-medium text-[#dfba78] hover:border-[#dfba78]"
          >
            <Clipboard className="h-3.5 w-3.5" />
            Read Clipboard Now
          </button>
        </div>
      );
    }

    const vStyle = verdictStyle(comparison.verdict);
    const dpsDelta = comparison.deltas.dps;
    const character = comparison.deltas.character;
    const defDeltas = comparison.deltas.defences || {};
    const hiDeltas = comparison.deltas.highlights || {};

    return (
      <div className="space-y-2.5">
        {/* Verdict + Slot Selector */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span
              className={`rounded border px-2 py-0.5 font-mono text-[11px] font-bold tracking-wider ${vStyle.cls}`}
            >
              {vStyle.label}
            </span>
            <span className="text-[11px] text-[#a69590]">
              vs. <strong className="text-[#efe6da]">{comparison.matched_slot_label}</strong>
            </span>
          </div>

          <div className="flex items-center gap-1">
            {comparison.available_slots.length > 1 &&
              comparison.available_slots.map((s) => (
                <button
                  key={s.slot}
                  type="button"
                  onClick={() => handleManualCompare(comparisonRaw, s.slot)}
                  className={`rounded px-1.5 py-0.5 text-[10.5px] font-medium transition ${
                    comparison.matched_slot === s.slot
                      ? "border border-[#dfba78]/60 bg-[#241612] text-[#dfba78]"
                      : "border border-[#2f1c1e] bg-[#120a0b] text-[#9b8984] hover:text-[#efe6da]"
                  }`}
                >
                  {s.label}
                </button>
              ))}
            <button
              type="button"
              onClick={handleClearComparison}
              title="Clear compared item"
              className="inline-flex items-center gap-1 rounded border border-[#3a2224] bg-[#140a0b] px-1.5 py-0.5 text-[10.5px] text-[#b49f99] transition hover:border-rose-500/50 hover:text-rose-200"
            >
              <Trash2 className="h-3 w-3" />
              Clear
            </button>
          </div>
        </div>

        {/* Item Header */}
        <div className="rounded-lg border border-[#3d2324] bg-[#110809] p-3">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div
                className={`truncate font-serif text-sm font-semibold ${rarityTextClass(
                  comparison.candidate.rarity
                )}`}
              >
                {comparison.candidate.name || comparison.candidate.base_type || "Item"}
              </div>
              {comparison.candidate.base_type &&
                comparison.candidate.base_type !== comparison.candidate.name && (
                  <div className="truncate text-[11px] text-[#a69590]">
                    {comparison.candidate.base_type}
                  </div>
                )}
            </div>
            <div className="shrink-0 text-right font-mono text-[10.5px] text-[#8a7671]">
              {comparison.candidate.item_class || ""}
              {comparison.candidate.item_level ? ` · iLvl ${comparison.candidate.item_level}` : ""}
            </div>
          </div>

          {comparison.equipped && (
            <div className="mt-2 flex items-center justify-between border-t border-[#261416] pt-1.5 text-[11px] text-[#8f7c77]">
              <span className="truncate">
                Equipped: <span className="text-[#d6c9bf]">{comparison.equipped.name}</span>
              </span>
            </div>
          )}
        </div>

        {/* Character DPS from the user's own PoB2 (exact) */}
        {character && character.dps_after !== null && character.dps_before !== null && (
          <div className="rounded-lg border border-[#dfba78]/40 bg-gradient-to-b from-[#21140f] to-[#110809] p-3">
            <div className="flex items-baseline justify-between gap-2">
              <div>
                <div className="text-[10px] uppercase tracking-wider text-[#c9a86a]">
                  Character {character.dps_label} · PoB2
                </div>
                <div className="font-mono text-xl font-bold text-[#f3cf88]">
                  {Math.round(character.dps_after).toLocaleString()}
                  <span className="ml-1.5 text-xs font-normal text-[#8e7a74]">
                    (was {Math.round(character.dps_before).toLocaleString()})
                  </span>
                </div>
              </div>
              {character.dps_pct !== null && (
                <div
                  className={`rounded-md border px-2 py-1 font-mono text-sm font-bold ${
                    character.dps_pct > 0
                      ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                      : character.dps_pct < 0
                      ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                      : "border-zinc-600/40 bg-zinc-700/20 text-zinc-300"
                  }`}
                >
                  {character.dps_pct > 0 ? "+" : ""}
                  {character.dps_pct}%
                </div>
              )}
            </div>
            <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px]">
              {(
                [
                  ["Life", character.life_before, character.life_after],
                  ["ES", character.energy_shield_before, character.energy_shield_after],
                  ["EHP", character.ehp_before, character.ehp_after],
                ] as [string, number | undefined, number | undefined][]
              )
                .filter(
                  ([, before, after]) =>
                    before !== undefined && after !== undefined && Math.round(after) !== Math.round(before)
                )
                .map(([label, before, after]) => (
                  <span
                    key={label}
                    className={`rounded border px-1.5 py-0.5 ${
                      (after as number) > (before as number)
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                        : "border-rose-500/30 bg-rose-500/10 text-rose-300"
                    }`}
                  >
                    {label} {Math.round(before as number).toLocaleString()} → {Math.round(after as number).toLocaleString()}
                  </span>
                ))}
              <span className="rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 text-[#8f7c77]">
                as {character.pob_slot}, calculated by your PoB2
                {character.translated ? " (item translated to English)" : ""}
              </span>
            </div>
            {character.unsupported && character.unsupported.length > 0 && (
              <div className="mt-1.5 text-[10px] text-[#a08a7f]">
                PoB2 could not read {character.unsupported.length} line
                {character.unsupported.length > 1 ? "s" : ""}, left out of these numbers:{" "}
                {character.unsupported.join(" · ")}
              </div>
            )}
          </div>
        )}
        {!character && comparison.character_pending && (
          <div className="rounded-lg border border-[#dfba78]/25 bg-[#120a0b] p-2.5 text-[11px] text-[#c9a86a]">
            <span className="animate-pulse">Translating the item for PoB2…</span> character DPS will
            appear here in a few seconds.
          </div>
        )}

        {/* Weapon DPS Delta */}
        {dpsDelta ? (
          <div className="rounded-lg border border-[#4c2d23] bg-gradient-to-b from-[#1a0e10] to-[#110809] p-3">
            <div className="flex items-baseline justify-between gap-2">
              <div>
                <div className="text-[10px] uppercase tracking-wider text-[#9c8983]">
                  Weapon Total DPS
                </div>
                <div className="font-mono text-xl font-bold text-[#f3cf88]">
                  {dpsDelta.candidate_total.toLocaleString()}
                  <span className="ml-1.5 text-xs font-normal text-[#8e7a74]">
                    (was {dpsDelta.equipped_total.toLocaleString()})
                  </span>
                </div>
              </div>
              <div
                className={`rounded-md border px-2 py-1 font-mono text-sm font-bold ${
                  dpsDelta.diff > 0
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                    : dpsDelta.diff < 0
                    ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                    : "border-zinc-600/40 bg-zinc-700/20 text-zinc-300"
                }`}
              >
                {dpsDelta.pct > 0 ? "+" : ""}
                {dpsDelta.pct}%
              </div>
            </div>
            <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px]">
              {dpsDelta.pdps_diff !== 0 && (
                <span className="rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 text-[#dcd1c7]">
                  pDPS {dpsDelta.pdps_diff > 0 ? "+" : ""}
                  {dpsDelta.pdps_diff}
                </span>
              )}
              {dpsDelta.edps_diff !== 0 && (
                <span className="rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 text-[#8fc7f8]">
                  eDPS {dpsDelta.edps_diff > 0 ? "+" : ""}
                  {dpsDelta.edps_diff}
                </span>
              )}
              {dpsDelta.cdps_diff !== 0 && (
                <span className="rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 text-[#d8b4fe]">
                  cDPS {dpsDelta.cdps_diff > 0 ? "+" : ""}
                  {dpsDelta.cdps_diff}
                </span>
              )}
            </div>
          </div>
        ) : comparison.candidate.dps?.total_dps ? (
          <div className="rounded-lg border border-[#4c2d23] bg-[#140a0b] p-3">
            <div className="flex items-baseline justify-between">
              <span className="text-[10px] uppercase tracking-wider text-[#9c8983]">
                Parsed Total DPS
              </span>
              <span className="font-mono text-lg font-bold text-[#f3cf88]">
                {comparison.candidate.dps.total_dps.toLocaleString()}
              </span>
            </div>
            <div className="mt-1 flex flex-wrap gap-2 font-mono text-[11px] text-[#a69590]">
              <span>pDPS {comparison.candidate.dps.physical_dps}</span>
              <span>eDPS {comparison.candidate.dps.elemental_dps}</span>
              <span>APS {comparison.candidate.dps.attacks_per_second}</span>
            </div>
          </div>
        ) : null}

        {/* Defences & Highlights Delta Pills */}
        {(Object.keys(defDeltas).length > 0 || Object.keys(hiDeltas).length > 0) && (
          <div className="flex flex-wrap gap-1.5">
            {Object.entries(hiDeltas).map(([k, v]) => (
              <span
                key={k}
                className={`rounded border px-2 py-0.5 font-mono text-[11px] font-semibold ${
                  v > 0
                    ? "border-emerald-500/35 bg-emerald-500/12 text-emerald-300"
                    : "border-rose-500/35 bg-rose-500/12 text-rose-300"
                }`}
              >
                {v > 0 ? "+" : ""}
                {v} {k.replace("max_", "").replace("_", " ")}
              </span>
            ))}
            {Object.entries(defDeltas).map(([k, v]) => (
              <span
                key={k}
                className={`rounded border px-2 py-0.5 font-mono text-[11px] font-semibold ${
                  v > 0
                    ? "border-emerald-500/35 bg-emerald-500/12 text-emerald-300"
                    : "border-rose-500/35 bg-rose-500/12 text-rose-300"
                }`}
              >
                {v > 0 ? "+" : ""}
                {v} {k.replace("_rating", "").replace("_", " ")}
              </span>
            ))}
          </div>
        )}

        {/* Live PoB2 Resistance Cap Impact */}
        {comparison.resistance_impact.length > 0 && (
          <div className="rounded-lg border border-[#352022] bg-[#110809] p-2.5">
            <div className="mb-1.5 flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-wider text-[#b7a39c]">
              <Shield className="h-3 w-3 text-[#dfba78]" />
              Live PoB2 Resistance Cap Impact
            </div>
            <div className="grid grid-cols-2 gap-1.5">
              {comparison.resistance_impact.map((r) => (
                <div
                  key={r.element}
                  className={`flex items-center justify-between rounded border px-2 py-1 font-mono text-[11px] ${
                    r.status === "drops_below_cap"
                      ? "border-rose-500/50 bg-rose-500/15 text-rose-200"
                      : r.status === "reaches_cap"
                      ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-200"
                      : "border-[#2a181a] bg-[#0b0607] text-[#d6c9bf]"
                  }`}
                >
                  <span>{r.label}</span>
                  <span>
                    {r.current}% → <strong>{r.projected}%</strong>
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Warnings */}
        {comparison.warnings.length > 0 && (
          <div className="space-y-1">
            {comparison.warnings.map((w, i) => (
              <div
                key={i}
                className="flex items-center gap-1.5 rounded-md border border-rose-500/45 bg-rose-500/15 px-2.5 py-1.5 text-[11.5px] font-medium text-rose-200"
              >
                <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                <span>{w}</span>
              </div>
            ))}
          </div>
        )}

        {/* Candidate Key Mods */}
        {comparison.candidate.mods && comparison.candidate.mods.length > 0 && (
          <div className="max-h-28 overflow-y-auto rounded-lg border border-[#2a1719] bg-[#0c0607] px-2.5 py-2">
            <ul className="space-y-0.5 text-[11px] text-[#9eb4e8]">
              {comparison.candidate.mods.slice(0, 8).map((mod, idx) => (
                <li key={idx} className="leading-snug">
                  {mod}
                </li>
              ))}
            </ul>
          </div>
        )}

        {/* 1-Click Ask AI CTA */}
        <button
          type="button"
          onClick={askAIAboutComparedItem}
          className="flex w-full items-center justify-center gap-1.5 rounded-md border border-[#c94648] bg-gradient-to-b from-[#b83335] to-[#9e2a2b] px-3 py-2 text-xs font-semibold text-[#fff8f0] shadow transition hover:from-[#c93d3f] hover:to-[#ab2d2f]"
        >
          <Sparkles className="h-3.5 w-3.5" />
          Ask AI Strategist: Should I Equip This?
        </button>
      </div>
    );
  };

  // =========================================================================
  // RENDER MODE 2: INSTANT ITEM COMPARE POPUP
  // =========================================================================
  if (mode === "compare") {
    return (
      <div className="flex h-screen w-screen flex-col overflow-hidden rounded-xl border border-[#5c392a] bg-[#0b0607]/95 text-[#efe6da] shadow-2xl backdrop-blur-md">
        <div className="flex items-center justify-between border-b border-[#2e1a1c] bg-[#12090a] px-3 py-2">
          <div className="pywebview-drag-region flex min-w-0 flex-1 cursor-grab items-center gap-1.5 active:cursor-grabbing">
            <GripVertical className="h-3.5 w-3.5 shrink-0 text-[#7d6862]" />
            <Swords className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
            <span className="truncate font-serif text-xs font-semibold tracking-wide text-[#dfba78]">
              Live Item Compare
            </span>
          </div>
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => {
                setDrawerTab("compare");
                setMode("drawer");
              }}
              title='Expand to full overlay drawer (")'
              className="rounded border border-[#3a2224] bg-[#180d0e] px-2 py-0.5 text-[10.5px] font-medium text-[#d6c9bf] hover:border-[#dfba78] hover:text-[#dfba78]"
            >
              Drawer
            </button>
            <button
              type="button"
              onClick={() => setMode("mini")}
              title="Minimize to Mini HUD (Esc)"
              className="rounded p-1 text-[#9a8680] hover:bg-[#1e1012] hover:text-[#efe6da]"
            >
              <Minus className="h-3.5 w-3.5" />
            </button>
            {isNative && (
              <button
                type="button"
                onClick={() => getBridge()?.close_overlay?.()}
                title="Close Overlay completely"
                className="rounded p-1 text-[#9a8680] hover:bg-rose-500/20 hover:text-rose-300"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-3">{renderComparisonCard()}</div>

        <div className="flex items-center justify-between border-t border-[#241416] bg-[#0e0708] px-3 py-1.5 font-mono text-[10px] text-[#7f6d68]">
          <span>Esc: Mini HUD · {drawerKey}: Drawer · Ctrl+C: Auto-Compare</span>
          <span>100% ToS-Safe</span>
        </div>
      </div>
    );
  }

  // =========================================================================
  // RENDER MODE 3: FULL OVERLAY DRAWER (Alt+A)
  // =========================================================================
  return (
    <div
      className={`flex flex-col overflow-hidden bg-[#0b0607]/95 text-[#efe6da] backdrop-blur-md ${
        isNative
          ? "h-screen w-screen rounded-xl border border-[#5c392a] shadow-2xl"
          : "mx-auto my-4 h-[min(760px,calc(100vh-32px))] w-[min(490px,calc(100vw-24px))] rounded-xl border border-[#5c392a] shadow-2xl"
      }`}
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-2 border-b border-[#2e1a1c] bg-[#12090a] px-3 py-2">
        <div className="pywebview-drag-region flex min-w-0 flex-1 cursor-grab items-center gap-2 active:cursor-grabbing">
          <GripVertical className="h-3.5 w-3.5 shrink-0 text-[#7d6862]" />
          <span className="truncate font-serif text-xs font-semibold tracking-wide text-[#dfba78]">
            Path of Assistant Overlay
          </span>
          {clientLog?.zone && (
            <span className="flex min-w-0 items-center gap-1 truncate rounded border border-[#321e20] bg-[#190e10] px-1.5 py-0.5 text-[10.5px] text-[#d6c9bf]">
              <MapPin className="h-2.5 w-2.5 shrink-0 text-[#dfba78]" />
              <span className="truncate">{clientLog.zone}</span>
              {clientLog.area_level ? (
                <span className="font-mono text-[#dfba78]">L{clientLog.area_level}</span>
              ) : null}
            </span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => setMode("mini")}
            title='Minimize to Mini HUD (Esc / ")'
            className="rounded p-1 text-[#9a8680] hover:bg-[#1e1012] hover:text-[#efe6da]"
          >
            <Minus className="h-3.5 w-3.5" />
          </button>
          {isNative && (
            <button
              type="button"
              onClick={() => getBridge()?.close_overlay?.()}
              title="Close Overlay completely"
              className="rounded p-1 text-[#9a8680] hover:bg-rose-500/20 hover:text-rose-300"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Live PoB2 Stat Strip */}
      <div className="flex flex-wrap items-center justify-between gap-1.5 border-b border-[#241416] bg-[#0f0809] px-3 py-1.5">
        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
          {pobOff?.dps ? (
            <span className="font-semibold text-[#f3cf88]">
              DPS {fmtCompact(pobOff.dps)}
            </span>
          ) : (
            <span className="text-[#8a7671]">No PoB2 build loaded</span>
          )}
          {pobDef?.life ? (
            <span className="text-[#ef8a8a]">Life {fmtCompact(pobDef.life)}</span>
          ) : null}
          {pobDef?.energy_shield ? (
            <span className="text-[#8fc7f8]">ES {fmtCompact(pobDef.energy_shield)}</span>
          ) : null}
          {pobDef?.ehp ? (
            <span className="text-[#d6c9bf]">EHP {fmtCompact(pobDef.ehp)}</span>
          ) : null}
        </div>
        <div className="flex items-center gap-1">
          {renderResBadge("F", pobRes?.fire, "text-[#f28c6b]")}
          {renderResBadge("C", pobRes?.cold, "text-[#7cc7f7]")}
          {renderResBadge("L", pobRes?.lightning, "text-[#f5db73]")}
          {renderResBadge("Ch", pobRes?.chaos, "text-[#d8b4fe]")}
        </div>
      </div>

      {/* Navigation Tabs */}
      <div className="grid grid-cols-3 border-b border-[#2a1719] bg-[#110809] text-xs font-medium">
        {(
          [
            { id: "compare", label: "Item Compare", icon: Swords },
            { id: "chat", label: "Quick AI", icon: MessageSquare },
            { id: "build", label: "Build & HUD", icon: Shield },
          ] as const
        ).map((tab) => {
          const Icon = tab.icon;
          const active = drawerTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setDrawerTab(tab.id)}
              className={`flex items-center justify-center gap-1.5 border-b-2 py-2 transition ${
                active
                  ? "border-[#dfba78] bg-[#190e10] text-[#dfba78]"
                  : "border-transparent text-[#9d8a84] hover:text-[#efe6da]"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {statusNotice && (
        <div className="flex items-center gap-1.5 border-b border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-[11px] text-emerald-200">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          <span>{statusNotice}</span>
        </div>
      )}

      {/* TAB 1: ITEM COMPARE */}
      {drawerTab === "compare" && (
        <div className="flex-1 space-y-3 overflow-y-auto p-3">
          {renderComparisonCard()}

          {compareError && (
            <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 text-xs text-rose-200">
              {compareError}
            </div>
          )}

          <div className="rounded-lg border border-[#2c191b] bg-[#100809] p-2.5">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="text-[11px] font-semibold text-[#c5b4ad]">
                Manual Ctrl+C Item Paste
              </span>
              <div className="flex items-center gap-2">
                {manualPaste && (
                  <button
                    type="button"
                    onClick={() => setManualPaste("")}
                    className="text-[11px] text-[#9b8984] hover:text-rose-200"
                  >
                    Clear
                  </button>
                )}
                <button
                  type="button"
                  onClick={handleClipboardButton}
                  className="inline-flex items-center gap-1 text-[11px] text-[#dfba78] hover:underline"
                >
                  <Clipboard className="h-3 w-3" />
                  Read Clipboard
                </button>
              </div>
            </div>
            <textarea
              value={manualPaste}
              onChange={(e) => setManualPaste(e.target.value)}
              onPaste={(e) => {
                const pasted = e.clipboardData.getData("text");
                if (pasted.includes("--------")) {
                  window.setTimeout(() => handleManualCompare(pasted), 20);
                }
              }}
              placeholder="Paste PoE 2 Ctrl+C item text here..."
              className="h-20 w-full resize-none rounded border border-[#351f21] bg-[#080405] p-2 font-mono text-[11px] text-[#e6dfd7] placeholder:text-[#6d5c57] focus:border-[#dfba78] focus:outline-none"
            />
            <button
              type="button"
              disabled={isComparing || !manualPaste.trim()}
              onClick={() => handleManualCompare(manualPaste)}
              className="mt-1.5 flex w-full items-center justify-center gap-1.5 rounded border border-[#4c2d23] bg-[#1a0e10] py-1.5 text-xs font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
            >
              {isComparing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Swords className="h-3.5 w-3.5" />
              )}
              Compare Against Equipped Gear
            </button>
          </div>
        </div>
      )}

      {/* TAB 2: QUICK AI CHAT */}
      {drawerTab === "chat" && (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="flex-1 space-y-2.5 overflow-y-auto p-3">
            {messages.length === 0 ? (
              <div className="space-y-2.5 pt-2">
                <p className="text-xs text-[#a69590]">
                  Ask your local AI CLI strategist without Alt+Tabbing. Uses your active PoB2 build stats &amp; Act resistance penalty automatically.
                </p>
                <div className="grid gap-1.5">
                  {[
                    "What is my highest-impact gear upgrade right now?",
                    "How should I cap my missing resistances without losing DPS?",
                    "Which support gem swap gives the biggest damage boost?",
                  ].map((q) => (
                    <button
                      key={q}
                      type="button"
                      onClick={() => sendOverlayPrompt(q, false)}
                      className="rounded-md border border-[#331e20] bg-[#130a0b] px-2.5 py-2 text-left text-xs text-[#dfd3c8] transition hover:border-[#dfba78]/60 hover:bg-[#1a0e10]"
                    >
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              messages.map((m) => (
                <div
                  key={m.id}
                  className={`rounded-lg border px-3 py-2 text-xs ${
                    m.role === "user"
                      ? "ml-6 border-[#5c362a] bg-[#1d0f11] text-[#f5ece2]"
                      : "mr-2 border-[#2a1719] bg-[#110809] text-[#e6dfd7]"
                  }`}
                >
                  {m.role === "assistant" ? (
                    m.error ? (
                      <span className="text-rose-300">{m.error}</span>
                    ) : m.content ? (
                      <div className="prose prose-invert max-w-none text-xs leading-relaxed">
                        <MarkdownRenderer content={m.content} />
                      </div>
                    ) : (
                      <span className="inline-flex items-center gap-1.5 text-[#a69590]">
                        <Loader2 className="h-3 w-3 animate-spin text-[#dfba78]" />
                        Thinking...
                      </span>
                    )
                  ) : (
                    <span>{m.content}</span>
                  )}
                </div>
              ))
            )}
            <div ref={chatEndRef} />
          </div>

          <div className="border-t border-[#2a1719] bg-[#100809] p-2.5">
            {comparison && (
              <label className="mb-1.5 flex cursor-pointer items-center gap-1.5 text-[11px] text-[#b9a59e]">
                <input
                  type="checkbox"
                  checked={attachCompared}
                  onChange={(e) => setAttachCompared(e.target.checked)}
                  className="accent-[#dfba78]"
                />
                <span className="truncate">
                  Attach compared item:{" "}
                  <strong className="text-[#dfba78]">
                    {comparison.candidate.name || comparison.candidate.base_type}
                  </strong>
                </span>
              </label>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                sendOverlayPrompt(chatInput);
              }}
              className="flex items-center gap-1.5"
            >
              <input
                type="text"
                value={chatInput}
                onChange={(e) => setChatInput(e.target.value)}
                placeholder="Ask about your build, item, or passive..."
                className="min-w-0 flex-1 rounded-md border border-[#3a2224] bg-[#080405] px-2.5 py-2 text-xs text-[#efe6da] placeholder:text-[#705e59] focus:border-[#dfba78] focus:outline-none"
              />
              {isStreaming ? (
                <button
                  type="button"
                  onClick={() => abortRef.current?.abort()}
                  className="rounded-md border border-rose-500/50 bg-rose-600/20 p-2 text-rose-200 hover:bg-rose-600/30"
                  title="Stop generation"
                >
                  <Square className="h-3.5 w-3.5" />
                </button>
              ) : (
                <button
                  type="submit"
                  disabled={!chatInput.trim()}
                  className="rounded-md border border-[#c94648] bg-[#9e2a2b] p-2 text-[#fff8f0] hover:bg-[#b83335] disabled:opacity-45"
                  title="Send"
                >
                  <Send className="h-3.5 w-3.5" />
                </button>
              )}
            </form>
          </div>
        </div>
      )}

      {/* TAB 3: BUILD, CLIENT.TXT LOG & OVERLAY HUD SETTINGS */}
      {drawerTab === "build" && (
        <div className="flex-1 space-y-3 overflow-y-auto p-3 text-xs">
          {/* Active Build Session + 1-click PoB2 Sync */}
          <div className="rounded-lg border border-[#382123] bg-[#110809] p-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="font-serif text-xs font-semibold text-[#dfba78]">
                Active Build Environment
              </span>
              <button
                type="button"
                disabled={isRefreshingPoB}
                onClick={handleRefreshPoB}
                className="inline-flex items-center gap-1 rounded border border-[#543427] bg-[#1a0e10] px-2 py-1 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78] disabled:opacity-50"
              >
                <RefreshCw className={`h-3 w-3 ${isRefreshingPoB ? "animate-spin" : ""}`} />
                Refresh PoB2
              </button>
            </div>

            {state?.sessions && state.sessions.length > 0 ? (
              <select
                value={selectedSessionId}
                onChange={(e) => handleSessionChange(e.target.value)}
                className="w-full rounded border border-[#362022] bg-[#090506] px-2 py-1.5 text-xs text-[#efe6da] focus:border-[#dfba78] focus:outline-none"
              >
                {state.sessions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.env_title || s.title}
                  </option>
                ))}
              </select>
            ) : (
              <p className="text-[11px] text-[#9b8984]">
                Click <strong>Refresh PoB2</strong> or import a build in the main workspace.
              </p>
            )}

            {state?.build?.keystones && state.build.keystones.length > 0 && (
              <div className="mt-2.5 flex flex-wrap gap-1">
                {state.build.keystones.map((k) => (
                  <span
                    key={k.name}
                    className="rounded border border-[#5c3d24] bg-[#1c130d] px-1.5 py-0.5 text-[10.5px] text-[#ecc681]"
                  >
                    {k.name}
                  </span>
                ))}
              </div>
            )}
          </div>

          {/* Client.txt Live Tracker */}
          <div className="rounded-lg border border-[#382123] bg-[#110809] p-3">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="flex items-center gap-1.5 font-serif text-xs font-semibold text-[#dfba78]">
                <MapPin className="h-3.5 w-3.5" />
                Live Client.txt Tracker
              </span>
              <span
                className={`rounded-full px-2 py-0.5 font-mono text-[10px] ${
                  clientLog?.found
                    ? "bg-emerald-500/15 text-emerald-300"
                    : "bg-zinc-700/30 text-zinc-400"
                }`}
              >
                {clientLog?.found ? "Connected" : "Not Found"}
              </span>
            </div>

            {clientLog?.zone ? (
              <div className="mb-2 space-y-1 text-[11.5px]">
                <div className="flex items-center justify-between">
                  <span className="text-[#9e8a84]">Current Zone</span>
                  <span className="font-medium text-[#efe6da]">
                    {clientLog.zone}
                    {clientLog.area_level ? ` (Area Lv ${clientLog.area_level})` : ""}
                  </span>
                </div>
                {clientLog.character_level && (
                  <div className="flex items-center justify-between">
                    <span className="text-[#9e8a84]">Character</span>
                    <span className="font-medium text-[#dfba78]">
                      {clientLog.character_name} · Lv {clientLog.character_level}
                    </span>
                  </div>
                )}
              </div>
            ) : (
              <p className="mb-2 text-[11px] text-[#9b8984]">
                Reads PoE 2&apos;s <code className="text-[#dfba78]">logs/Client.txt</code> in read-only mode to track your active zone &amp; level-ups.
              </p>
            )}

            <div className="flex gap-1.5">
              <input
                type="text"
                value={customLogPath}
                onChange={(e) => setCustomLogPath(e.target.value)}
                placeholder="C:\...\Path of Exile 2\logs\Client.txt"
                className="min-w-0 flex-1 rounded border border-[#321d1f] bg-[#080405] px-2 py-1 font-mono text-[10.5px] text-[#dcd1c7] placeholder:text-[#665651] focus:border-[#dfba78] focus:outline-none"
              />
              <button
                type="button"
                onClick={() => updatePref({ client_txt_path: customLogPath })}
                className="shrink-0 rounded border border-[#4c2d23] bg-[#1a0e10] px-2 py-1 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78]"
              >
                Set
              </button>
            </div>
          </div>

          {/* Overlay Behavior & Hotkeys */}
          <div className="space-y-2.5 rounded-lg border border-[#382123] bg-[#110809] p-3">
            <div className="font-serif text-xs font-semibold text-[#dfba78]">
              Overlay Controls
            </div>

            <label className="flex cursor-pointer items-center justify-between gap-2">
              <span className="text-[#d6c9bf]">Auto-Compare on PoE 2 Ctrl+C</span>
              <input
                type="checkbox"
                checked={prefs.auto_compare_clipboard}
                onChange={(e) => updatePref({ auto_compare_clipboard: e.target.checked })}
                className="accent-[#dfba78]"
              />
            </label>

            <label className="flex cursor-pointer items-center justify-between gap-2">
              <span className="text-[#d6c9bf]">Auto-Hide outside Path of Exile 2</span>
              <input
                type="checkbox"
                checked={prefs.auto_hide_outside_poe2}
                onChange={(e) => updatePref({ auto_hide_outside_poe2: e.target.checked })}
                className="accent-[#dfba78]"
              />
            </label>

            <div>
              <div className="mb-1 flex items-center justify-between text-[11px] text-[#b4a19b]">
                <span>Overlay Opacity</span>
                <span className="font-mono text-[#dfba78]">
                  {Math.round(prefs.opacity * 100)}%
                </span>
              </div>
              <input
                type="range"
                min={0.4}
                max={1}
                step={0.02}
                value={prefs.opacity}
                onChange={(e) => handleOpacityChange(parseFloat(e.target.value))}
                className="w-full cursor-pointer accent-[#dfba78]"
              />
            </div>

            {isNative && drawerKeyExternal && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-[#d6c9bf]">Drawer key</span>
                <span
                  className="font-mono text-[10.5px] text-[#b29e98]"
                  title="Global hotkeys are compositor binds on Wayland: bind a key to POST /api/overlay/toggle (see docs/linux.md)."
                >
                  Hyprland bind (docs/linux.md)
                </span>
              </div>
            )}

            {isNative && !drawerKeyExternal && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-[#d6c9bf]">Drawer key</span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={isCapturingKey ? stopKeyCapture : startKeyCapture}
                    title="Click, then press the key you want (Ctrl/Alt/Shift combos work). Esc cancels."
                    className={`min-w-[84px] rounded border px-2 py-1 font-mono text-[11px] font-semibold transition ${
                      isCapturingKey
                        ? "animate-pulse border-[#dfba78] bg-[#2a1a12] text-[#fff7ef]"
                        : "border-[#4c2d23] bg-[#1a0e10] text-[#dfba78] hover:border-[#dfba78]"
                    }`}
                  >
                    {isCapturingKey ? "Press a key…" : drawerKey}
                  </button>
                  {drawerKey !== '"' && !isCapturingKey && (
                    <button
                      type="button"
                      onClick={resetDrawerKey}
                      title='Reset to the default " key'
                      className="rounded border border-[#382123] px-1.5 py-1 text-[10.5px] text-[#8f7a74] hover:border-[#dfba78] hover:text-[#dfba78]"
                    >
                      Reset
                    </button>
                  )}
                </div>
              </div>
            )}

            <div className="grid grid-cols-2 gap-1.5 pt-1 font-mono text-[10.5px] text-[#b29e98]">
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">{drawerKey}</strong> Toggle Drawer
              </div>
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">Ctrl+C</strong> Auto Compare
              </div>
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">Esc</strong> Mini HUD
              </div>
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">×</strong> Quit Overlay
              </div>
            </div>

            {isNative && (
              <div className="flex gap-1.5 pt-1">
                <button
                  type="button"
                  onClick={() => updatePref({ click_through: true })}
                  className="flex flex-1 items-center justify-center gap-1 rounded border border-[#4c2d23] bg-[#190e10] py-1.5 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78]"
                >
                  <Lock className="h-3 w-3" />
                  Lock Mini HUD
                </button>
                <button
                  type="button"
                  onClick={() => getBridge()?.close_overlay?.()}
                  className="flex items-center justify-center gap-1 rounded border border-rose-500/40 bg-rose-500/15 px-3 py-1.5 text-[11px] font-medium text-rose-200 hover:bg-rose-500/25"
                >
                  {prefs.auto_hide_outside_poe2 ? (
                    <EyeOff className="h-3 w-3" />
                  ) : (
                    <Eye className="h-3 w-3" />
                  )}
                  Quit Overlay
                </button>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Footer */}
      <div className="flex items-center justify-between border-t border-[#241416] bg-[#0e0708] px-3 py-1.5 font-mono text-[10px] text-[#7f6d68]">
        <span>{drawerKey} Toggle Drawer · Ctrl+C Auto Compare · Esc Mini</span>
        <span>Borderless ToS-Safe</span>
      </div>
    </div>
  );
}
