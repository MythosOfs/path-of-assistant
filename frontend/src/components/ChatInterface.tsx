"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  BookOpen,
  BookmarkCheck,
  ChevronDown,
  ChevronRight,
  ClipboardPaste,
  ExternalLink,
  FolderKanban,
  ImagePlus,
  Layers,
  Link2,
  Loader2,
  Maximize2,
  MessageSquare,
  Minimize2,
  Network,
  PanelLeft,
  Plus,
  RefreshCw,
  Send,
  Shield,
  Sparkles,
  Square,
  Swords,
  Trash2,
  X,
} from "lucide-react";
import {
  AttachedBuildElement,
  CharacterMemory,
  MobalyticsBuild,
  ModelMode,
  ParsedPoEItem,
  SessionSummary,
  SourceCitation,
  SourcesMode,
  createSession,
  deleteSession,
  getSession,
  importPoB2Build,
  launchInGameOverlay,
  listSessions,
  parseMobalyticsBuild,
  parsePoE2Items,
  streamChat,
  syncLocalPoB2Build,
  updateSession,
} from "@/lib/api";
import BuildMemoryModal from "./BuildMemoryModal";
import EquipmentPaperdoll from "./EquipmentPaperdoll";
import ItemPasteModal from "./ItemPasteModal";
import MarkdownRenderer from "./MarkdownRenderer";
import { DRAG_MIME } from "./MobalyticsPanel";
import PassiveTreeCanvas from "./PassiveTreeCanvas";
import SkillsGrid from "./SkillsGrid";

interface UIMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  attachedElements?: AttachedBuildElement[];
  images?: string[];
  statuses?: string[];
  sources?: SourceCitation[];
  isStreaming?: boolean;
  error?: string;
}

type WorkspaceTab = "equipment" | "skills" | "tree";

const EMPTY_MEMORY: CharacterMemory = {
  class_name: "",
  ascendancy: "",
  level_or_stage: "",
  main_skills: [],
  equipped_items: [],
  passive_nodes: [],
  notes: "",
};

function domainBadgeClass(domain: string): string {
  if (domain.includes("mobalytics")) {
    return "border-[#6b2f5c]/50 bg-[#23101f] text-[#e0a8d4]";
  }
  if (domain.includes("poe2db")) {
    return "border-[#385470]/50 bg-[#101821] text-[#9cc4e4]";
  }
  return "border-[#5c4324]/60 bg-[#19120b] text-[#e2b66d]";
}

function summarizeMemory(mem?: CharacterMemory): string {
  if (!mem) return "";
  const parts: string[] = [];
  if (mem.ascendancy) parts.push(mem.ascendancy);
  else if (mem.class_name) parts.push(mem.class_name);
  const itemCount = mem.equipped_items?.length || 0;
  const nodeCount = mem.passive_nodes?.length || 0;
  if (itemCount > 0) parts.push(`${itemCount} ${itemCount === 1 ? "item" : "items"}`);
  if (nodeCount > 0) parts.push(`${nodeCount} ${nodeCount === 1 ? "node" : "nodes"}`);
  return parts.join(" • ");
}

const ITEM_CLASS_PREFIXES = ["Item Class:", "Eşya Sınıfı:"];
const RARITY_PREFIXES = [
  "Rarity:",
  "Nadirlik:",
  "Seltenheit:",
  "Rareté:",
  "Rareza:",
  "Raridade:",
  "Редкость:",
];

const RARITY_NORMALIZE: Record<string, string> = {
  nadir: "Rare",
  eşsiz: "Unique",
  benzersiz: "Unique",
  büyülü: "Magic",
  sihirli: "Magic",
  normal: "Normal",
  "para birimi": "Currency",
  mücevher: "Gem",
  taş: "Gem",
};

function isPoeItemText(text: string): boolean {
  if (!text.includes("--------")) return false;
  return (
    RARITY_PREFIXES.some((p) => text.includes(p)) ||
    ITEM_CLASS_PREFIXES.some((p) => text.includes(p))
  );
}

function splitPoeItemChunks(rawText: string): string[] {
  const normalized = rawText.replace(/\r\n/g, "\n").trim();
  if (!normalized) return [];
  const parts = normalized
    .split(/(?=(?:^|\n)(?:Item Class|Eşya Sınıfı):)/)
    .map((p) => p.trim())
    .filter((p) => p && isPoeItemText(p));
  return parts.length > 0 ? parts : isPoeItemText(normalized) ? [normalized] : [];
}

function quickParseItemPreview(rawText: string): ParsedPoEItem {
  const firstSection = rawText.replace(/\r\n/g, "\n").split("--------")[0] || "";
  const lines = firstSection
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);

  let item_class = "";
  let rarity = "";
  const rest: string[] = [];
  for (const line of lines) {
    const clsPrefix = ITEM_CLASS_PREFIXES.find((p) => line.startsWith(p));
    const rarPrefix = RARITY_PREFIXES.find((p) => line.startsWith(p));
    if (clsPrefix) {
      item_class = line.slice(clsPrefix.length).trim();
    } else if (rarPrefix) {
      const rawRar = line.slice(rarPrefix.length).trim();
      rarity = RARITY_NORMALIZE[rawRar.toLowerCase()] || rawRar;
    } else {
      rest.push(line);
    }
  }
  const name = rest[0] || item_class || "PoE 2 Item";
  const base_type = rest[1] || rest[0] || item_class || "";
  return {
    item_class: item_class || undefined,
    rarity: rarity || undefined,
    name,
    base_type: base_type || undefined,
  };
}

function rarityTheme(rarity?: string): {
  border: string;
  bg: string;
  title: string;
  badge: string;
} {
  const r = (rarity || "").toLowerCase();
  if (r === "unique") {
    return {
      border: "border-[#9c5221]/80",
      bg: "bg-[#1a0f09]",
      title: "text-[#e99552]",
      badge: "border-[#9c5221]/50 bg-[#2a150b] text-[#e99552]",
    };
  }
  if (r === "rare") {
    return {
      border: "border-[#8a6a2e]/80",
      bg: "bg-[#171209]",
      title: "text-[#f3dca4]",
      badge: "border-[#7a5828]/50 bg-[#241b0c] text-[#dfba78]",
    };
  }
  if (r === "magic") {
    return {
      border: "border-[#3c568f]/80",
      bg: "bg-[#0d1220]",
      title: "text-[#9bb8ff]",
      badge: "border-[#3c568f]/50 bg-[#131d36] text-[#9bb8ff]",
    };
  }
  return {
    border: "border-[#543a33]/80",
    bg: "bg-[#140d0c]",
    title: "text-[#ebe2d8]",
    badge: "border-[#4a312c]/60 bg-[#1e1312] text-[#c7b8b2]",
  };
}

function formatPastedItemStatBadge(parsed?: ParsedPoEItem): string | null {
  if (!parsed) return null;
  if (parsed.dps?.total_dps) {
    return `${Math.round(parsed.dps.total_dps)} DPS`;
  }
  if (parsed.resistances?.total_elemental_res) {
    return `${parsed.resistances.total_elemental_res}% Ele Res`;
  }
  if (parsed.defences) {
    const entries = Object.entries(parsed.defences);
    if (entries.length > 0) {
      const [k, v] = entries[0];
      const short = k.replace(/_/g, " ").replace(/energy shield/i, "ES");
      return `${v} ${short}`;
    }
  }
  if (parsed.item_level) {
    return `iLvl ${parsed.item_level}`;
  }
  return null;
}

const MIN_CHAT_WIDTH = 340;
const ABSOLUTE_MAX_CHAT_WIDTH = 720;
const MIN_BUILD_STAGE_WIDTH = 480;
const SIDEBAR_WIDTH = 240;
const RESIZE_HANDLE_WIDTH = 6;

function computeMaxChatWidth(sidebarOpen: boolean): number {
  if (typeof window === "undefined") return 560;
  const available =
    window.innerWidth - (sidebarOpen ? SIDEBAR_WIDTH : 0) - RESIZE_HANDLE_WIDTH;
  const byRemainingStage = available - MIN_BUILD_STAGE_WIDTH;
  return Math.max(
    MIN_CHAT_WIDTH,
    Math.min(ABSOLUTE_MAX_CHAT_WIDTH, byRemainingStage)
  );
}

interface EnvGroup {
  envKey: string;
  envTitle: string;
  isBuildEnv: boolean;
  sessions: SessionSummary[];
}

// Rendering every message in a long session at once (hundreds of turns)
// makes the whole app jank. Only render the most recent window, and grow
// it as the user scrolls up toward older history.
const MESSAGE_WINDOW_SIZE = 60;
const MAX_ATTACHED_IMAGES = 4;
const MAX_IMAGE_DATA_URL_CHARS = 12_000_000;

export default function ChatInterface() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [activeEnvKey, setActiveEnvKey] = useState("general");
  const [activeEnvTitle, setActiveEnvTitle] = useState("General");
  const [activeTitle, setActiveTitle] = useState("New Build Session");
  const [activeMemory, setActiveMemory] = useState<CharacterMemory>(EMPTY_MEMORY);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [collapsedEnvs, setCollapsedEnvs] = useState<Record<string, boolean>>({});

  // Main Visual Build Workspace State (collapsible in hybrid-workspace: chat-first by default!)
  const [buildStageOpen, setBuildStageOpen] = useState(false);
  const [mobaUrl, setMobaUrl] = useState("");
  const [mobaLoading, setMobaLoading] = useState(false);
  const [mobaError, setMobaError] = useState<string | null>(null);
  const [overlayLaunching, setOverlayLaunching] = useState(false);
  const [overlayStatus, setOverlayStatus] = useState<string | null>(null);
  const [loadedBuild, setLoadedBuild] = useState<MobalyticsBuild | null>(null);
  const [activeVariantIdx, setActiveVariantIdx] = useState(0);
  const [workspaceTab, setWorkspaceTab] = useState<WorkspaceTab>("equipment");

  // Resizable Right Chat Panel State (clamped so Build Stage never collapses)
  const [chatWidth, setChatWidth] = useState(420);
  const [isResizing, setIsResizing] = useState(false);

  // Chat State
  const [messages, setMessages] = useState<UIMessage[]>([]);
  const [visibleCount, setVisibleCount] = useState(MESSAGE_WINDOW_SIZE);
  const [input, setInput] = useState("");
  const mode: ModelMode = "auto";
  const sourcesMode: SourcesMode = "full";
  const [isStreaming, setIsStreaming] = useState(false);
  const [itemModalOpen, setItemModalOpen] = useState(false);
  const [memoryModalOpen, setMemoryModalOpen] = useState(false);
  const [attachedElements, setAttachedElements] = useState<AttachedBuildElement[]>([]);
  const [attachedImages, setAttachedImages] = useState<string[]>([]);
  const [imageNotice, setImageNotice] = useState<string | null>(null);
  const [lightboxImage, setLightboxImage] = useState<string | null>(null);
  const [isDragOver, setIsDragOver] = useState(false);

  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const messagesContainerRef = useRef<HTMLDivElement | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const pendingScrollRestoreRef = useRef<{
    scrollHeight: number;
    scrollTop: number;
  } | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  // Group sessions by Build Environment (Claude Code style)
  const envGroups = useMemo<EnvGroup[]>(() => {
    const map = new Map<string, EnvGroup>();
    for (const s of sessions) {
      const key = s.env_key || "general";
      const title =
        s.env_title && s.env_title !== "Genel / Serbest" ? s.env_title : "General";
      if (!map.has(key)) {
        map.set(key, {
          envKey: key,
          envTitle: title,
          isBuildEnv: key !== "general",
          sessions: [],
        });
      }
      map.get(key)!.sessions.push(s);
    }
    return Array.from(map.values());
  }, [sessions]);

  // Auto-clamp chat width when window resizes or sidebar toggles
  useEffect(() => {
    const clampWidth = () => {
      const maxW = computeMaxChatWidth(sidebarOpen);
      setChatWidth((prev) => Math.min(maxW, Math.max(MIN_CHAT_WIDTH, prev)));
    };
    clampWidth();
    window.addEventListener("resize", clampWidth);
    return () => window.removeEventListener("resize", clampWidth);
  }, [sidebarOpen]);

  // Drag-resize handler for right chat panel
  useEffect(() => {
    if (!isResizing) return;
    const onMouseMove = (e: MouseEvent) => {
      const maxW = computeMaxChatWidth(sidebarOpen);
      const nextW = Math.min(maxW, Math.max(MIN_CHAT_WIDTH, window.innerWidth - e.clientX));
      setChatWidth(nextW);
    };
    const onMouseUp = () => setIsResizing(false);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("mouseup", onMouseUp);
    return () => {
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("mousemove", onMouseMove);
      window.removeEventListener("mouseup", onMouseUp);
    };
  }, [isResizing, sidebarOpen]);

  useEffect(() => {
    (async () => {
      try {
        const list = await listSessions();
        setSessions(list);
        if (list.length > 0) {
          await loadSession(list[0].id);
        }
      } catch {
        // Backend açılış aşamasında olabilir
      }
    })();
  }, []);

  useEffect(() => {
    const container = messagesContainerRef.current;
    if (!container) return;
    const distanceFromBottom =
      container.scrollHeight - container.scrollTop - container.clientHeight;
    if (distanceFromBottom < 120) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages]);

  const visibleMessages = useMemo(
    () => messages.slice(-visibleCount),
    [messages, visibleCount]
  );

  const handleMessagesScroll = () => {
    const container = messagesContainerRef.current;
    if (!container) return;
    if (container.scrollTop < 80 && visibleCount < messages.length) {
      pendingScrollRestoreRef.current = {
        scrollHeight: container.scrollHeight,
        scrollTop: container.scrollTop,
      };
      setVisibleCount((v) => Math.min(v + MESSAGE_WINDOW_SIZE, messages.length));
    }
  };

  useLayoutEffect(() => {
    const container = messagesContainerRef.current;
    const prev = pendingScrollRestoreRef.current;
    if (container && prev != null) {
      container.scrollTop = prev.scrollTop + (container.scrollHeight - prev.scrollHeight);
      pendingScrollRestoreRef.current = null;
    }
  }, [visibleCount]);

  useEffect(() => {
    if (!lightboxImage) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setLightboxImage(null);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lightboxImage]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.max(40, el.scrollHeight)}px`;
  }, [input]);

  const loadSession = async (sid: string) => {
    if (isStreaming) handleStop();
    try {
      const detail = await getSession(sid);
      setActiveSessionId(detail.id);
      setActiveEnvKey(detail.env_key || "general");
      setActiveEnvTitle(
        detail.env_title && detail.env_title !== "Genel / Serbest"
          ? detail.env_title
          : "General"
      );
      setActiveTitle(detail.title);
      setActiveMemory(detail.character_memory || EMPTY_MEMORY);
      setLoadedBuild(detail.loaded_build || null);
      setBuildStageOpen(Boolean(detail.loaded_build));
      setMobaUrl(detail.loaded_build?.url || "");
      setActiveVariantIdx(0);
      setAttachedElements([]);
      setAttachedImages([]);
      setImageNotice(null);
      setMessages(
        (detail.messages || []).map((m) => ({
          id: m.id,
          role: m.role,
          content: m.content,
          sources: m.sources || [],
        }))
      );
      setVisibleCount(MESSAGE_WINDOW_SIZE);
    } catch {
      // Yoksay
    }
  };

  const handleNewSessionInEnv = async (
    envKey = "general",
    envTitle = "General"
  ) => {
    if (isStreaming) handleStop();
    try {
      const created = await createSession(
        envKey === "general" ? "New Build Session" : `${envTitle} — New Chat`,
        undefined,
        envKey,
        envTitle
      );
      setSessions((prev) => [created, ...prev]);
      setActiveSessionId(created.id);
      setActiveEnvKey(created.env_key || envKey);
      setActiveEnvTitle(created.env_title || envTitle);
      setActiveTitle(created.title);
      setActiveMemory(created.character_memory || EMPTY_MEMORY);
      setLoadedBuild(created.loaded_build || null);
      setBuildStageOpen(Boolean(created.loaded_build));
      setMobaUrl(created.loaded_build?.url || "");
      setActiveVariantIdx(0);
      setAttachedElements([]);
      setAttachedImages([]);
      setImageNotice(null);
      setMessages([]);
      setVisibleCount(MESSAGE_WINDOW_SIZE);
      setInput("");
    } catch {
      setActiveSessionId(null);
      setMessages([]);
    }
  };

  const handleDeleteSession = async (e: React.MouseEvent, sid: string) => {
    e.stopPropagation();
    try {
      await deleteSession(sid);
      const remaining = sessions.filter((s) => s.id !== sid);
      setSessions(remaining);
      if (activeSessionId === sid) {
        if (remaining.length > 0) {
          await loadSession(remaining[0].id);
        } else {
          setActiveSessionId(null);
          setActiveEnvKey("general");
          setActiveEnvTitle("General");
          setActiveTitle("New Build Session");
          setActiveMemory(EMPTY_MEMORY);
          setLoadedBuild(null);
          setMessages([]);
        }
      }
    } catch {
      // Yoksay
    }
  };

  const handleSaveMemory = async (newTitle: string, newMemory: CharacterMemory) => {
    const sid = activeSessionId;
    if (!sid) {
      const created = await createSession(newTitle, newMemory, activeEnvKey, activeEnvTitle);
      setSessions((prev) => [created, ...prev]);
      setActiveSessionId(created.id);
      setActiveTitle(created.title);
      setActiveMemory(created.character_memory);
      return;
    }
    const updated = await updateSession(sid, {
      title: newTitle,
      character_memory: newMemory,
    });
    setActiveTitle(updated.title);
    setActiveMemory(updated.character_memory);
    setSessions((prev) =>
      prev.map((s) =>
        s.id === updated.id
          ? {
              ...s,
              title: updated.title,
              character_memory: updated.character_memory,
              updated_at: updated.updated_at,
            }
          : s
      )
    );
  };

  const handleLaunchOverlay = async () => {
    setOverlayLaunching(true);
    setMobaError(null);
    try {
      const res = await launchInGameOverlay();
      const keyHint = res.hotkey ?? '"';
      setOverlayStatus(res.already_running ? `Overlay active (${keyHint})` : `Overlay launched (${keyHint})`);
      window.setTimeout(() => {
        setOverlayStatus(null);
      }, 4000);
    } catch (err) {
      setMobaError(err instanceof Error ? err.message : "Could not launch In-Game Overlay.");
    } finally {
      setOverlayLaunching(false);
    }
  };

  const handleSyncLocalPoB = async () => {
    if (mobaLoading) return;
    setMobaLoading(true);
    setMobaError(null);
    try {
      const parsed = await syncLocalPoB2Build(activeSessionId);
      setLoadedBuild(parsed);
      setBuildStageOpen(true);
      setActiveVariantIdx(0);
      setWorkspaceTab("equipment");
      setAttachedElements([]);

      if (parsed.session) {
        const s = parsed.session;
        setActiveSessionId(s.id);
        setActiveEnvKey(s.env_key || parsed.url);
        setActiveEnvTitle(s.env_title || parsed.title);
        setActiveTitle(s.title);
        setActiveMemory(s.character_memory || EMPTY_MEMORY);
        setMessages(
          (s.messages || []).map((m) => ({
            id: m.id,
            role: m.role,
            content: m.content,
            sources: m.sources || [],
          }))
        );
        setSessions((prev) => [s, ...prev.filter((item) => item.id !== s.id)]);
      }
    } catch (err) {
      setMobaError(err instanceof Error ? err.message : "Could not refresh local PoB2 file.");
    } finally {
      setMobaLoading(false);
    }
  };

  const handleLoadMobalytics = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const clean = mobaUrl.trim();
    if (!clean || mobaLoading) return;
    setMobaLoading(true);
    setMobaError(null);
    try {
      const isMobalytics = clean.toLowerCase().includes("mobalytics.gg");
      const parsed = isMobalytics
        ? await parseMobalyticsBuild(clean, activeSessionId)
        : await importPoB2Build(clean, activeSessionId);
      setLoadedBuild(parsed);
      setBuildStageOpen(true);
      setActiveVariantIdx(0);
      setWorkspaceTab("equipment");
      setAttachedElements([]);

      // Switch immediately to the new/isolated Environment session returned by backend
      if (parsed.session) {
        const s = parsed.session;
        setActiveSessionId(s.id);
        setActiveEnvKey(s.env_key || parsed.url);
        setActiveEnvTitle(s.env_title || parsed.title);
        setActiveTitle(s.title);
        setActiveMemory(s.character_memory || EMPTY_MEMORY);
        setMessages(
          (s.messages || []).map((m) => ({
            id: m.id,
            role: m.role,
            content: m.content,
            sources: m.sources || [],
          }))
        );
        setSessions((prev) => [s, ...prev.filter((item) => item.id !== s.id)]);
      }
    } catch (err) {
      setMobaError(err instanceof Error ? err.message : "Could not import build.");
    } finally {
      setMobaLoading(false);
    }
  };

  const attachElement = (el: AttachedBuildElement) => {
    setAttachedElements((prev) => {
      if (prev.some((x) => x.kind === el.kind && x.name === el.name)) return prev;
      return [...prev, el];
    });
    textareaRef.current?.focus();
  };

  const attachImageFiles = (files: File[]) => {
    const validFiles = files.filter((f) => f.type.startsWith("image/"));
    if (validFiles.length === 0) return;

    setImageNotice(null);
    const availableSlots = Math.max(0, MAX_ATTACHED_IMAGES - attachedImages.length);
    if (availableSlots === 0) {
      setImageNotice(`You can attach up to ${MAX_ATTACHED_IMAGES} screenshots per message.`);
      return;
    }
    if (validFiles.length > availableSlots) {
      setImageNotice(`Only the first ${availableSlots} screenshot(s) were added (max ${MAX_ATTACHED_IMAGES}).`);
    }

    validFiles.slice(0, availableSlots).forEach((file) => {
      const reader = new FileReader();
      reader.onload = () => {
        const dataUrl = String(reader.result || "");
        if (!dataUrl || !dataUrl.startsWith("data:image/")) return;
        if (dataUrl.length > MAX_IMAGE_DATA_URL_CHARS) {
          setImageNotice("Skipped an image larger than ~9MB.");
          return;
        }
        setAttachedImages((prev) =>
          prev.length < MAX_ATTACHED_IMAGES ? [...prev, dataUrl] : prev
        );
      };
      reader.readAsDataURL(file);
    });
    textareaRef.current?.focus();
  };

  const handleDragOver = (e: React.DragEvent) => {
    if (
      e.dataTransfer.types.includes(DRAG_MIME) ||
      e.dataTransfer.types.includes("Files")
    ) {
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
      if (!isDragOver) setIsDragOver(true);
    }
  };

  const handleDragLeave = () => {
    if (isDragOver) setIsDragOver(false);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setIsDragOver(false);
    const raw = e.dataTransfer.getData(DRAG_MIME);
    if (raw) {
      try {
        const el = JSON.parse(raw) as AttachedBuildElement;
        attachElement(el);
      } catch {
        // Ignore malformed drag payload
      }
      return;
    }
    const droppedImages = Array.from(e.dataTransfer.files || []).filter((f) =>
      f.type.startsWith("image/")
    );
    if (droppedImages.length > 0) {
      attachImageFiles(droppedImages);
    }
  };

  const handleStop = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setIsStreaming(false);
    setMessages((prev) =>
      prev.map((m) => (m.isStreaming ? { ...m, isStreaming: false } : m))
    );
  };

  const sendMessage = async (textOverride?: string) => {
    const rawContent = (textOverride ?? input).trim();
    if (
      (!rawContent && attachedElements.length === 0 && attachedImages.length === 0) ||
      isStreaming
    ) {
      return;
    }

    const currentImages = [...attachedImages];
    const currentAttached = [...attachedElements];
    const pastedAttached = currentAttached.filter((e) => e.data?.source === "pasted_item");
    const buildAttached = currentAttached.filter((e) => e.data?.source !== "pasted_item");
    const attachedNames = buildAttached.map((e) => `${e.name} (${e.subtitle})`).join(", ");

    let content = rawContent;
    if (!content) {
      if (pastedAttached.length > 0 && buildAttached.length === 0) {
        content =
          pastedAttached.length >= 2
            ? "Compare these Path of Exile 2 items and tell me which one is better for my build."
            : "Analyze this Path of Exile 2 item, save it to build memory, and compare it against my build.";
      } else if (buildAttached.length > 0) {
        content = `Why is ${attachedNames} used in this build, how does it synergize with the rest of the setup, and what are good budget or endgame alternatives?`;
      } else if (currentImages.length > 0) {
        content = "Analyze the attached screenshot(s) and help with what you see.";
      }
    }

    const displayContent =
      buildAttached.length > 0 && rawContent && pastedAttached.length === 0
        ? `[Selected: ${attachedNames}]\n${rawContent}`
        : content;

    let sid = activeSessionId;
    if (!sid) {
      try {
        const created = await createSession(
          "New Build Session",
          undefined,
          activeEnvKey,
          activeEnvTitle
        );
        sid = created.id;
        setActiveSessionId(created.id);
        setActiveTitle(created.title);
        setActiveMemory(created.character_memory || EMPTY_MEMORY);
        setSessions((prev) => [created, ...prev]);
      } catch {
        sid = null;
      }
    }

    const userMsg: UIMessage = {
      id: crypto.randomUUID(),
      role: "user",
      content: displayContent,
      attachedElements: currentAttached.length > 0 ? currentAttached : undefined,
      images: currentImages.length > 0 ? currentImages : undefined,
    };
    const assistantId = crypto.randomUUID();
    const assistantPlaceholder: UIMessage = {
      id: assistantId,
      role: "assistant",
      content: "",
      statuses: [],
      sources: [],
      isStreaming: true,
    };

    const nextHistory = [...messages, userMsg];
    setMessages([...nextHistory, assistantPlaceholder]);
    setInput("");
    setAttachedElements([]);
    setAttachedImages([]);
    setImageNotice(null);
    setIsStreaming(true);

    const activeVariant =
      loadedBuild?.variants?.[activeVariantIdx] || loadedBuild?.variants?.[0] || null;
    const loadedBuildContext =
      loadedBuild && activeVariant
        ? {
            title: loadedBuild.title,
            url: loadedBuild.url,
            tags: loadedBuild.tags,
            guide_notes: loadedBuild.guide_notes,
            pob_stats: loadedBuild.pob_stats,
            pob_config: loadedBuild.pob_config,
            active_variant_title: activeVariant.title,
            items: activeVariant.items,
            skills: activeVariant.skills,
            passives: activeVariant.passives,
          }
        : null;

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await streamChat(
        nextHistory.map((m) => ({ role: m.role, content: m.content })),
        mode,
        sourcesMode,
        (event) => {
          if (event.type === "session_updated") {
            const s = event.session;
            setActiveTitle(s.title);
            setActiveMemory(s.character_memory || EMPTY_MEMORY);
            setSessions((prev) => {
              const others = prev.filter((item) => item.id !== s.id);
              return [s, ...others];
            });
            return;
          }

          setMessages((prev) =>
            prev.map((msg) => {
              if (msg.id !== assistantId) return msg;

              if (event.type === "status") {
                const existing = msg.statuses || [];
                if (existing[existing.length - 1] === event.label) return msg;
                return { ...msg, statuses: [...existing, event.label] };
              }
              if (event.type === "token") {
                return { ...msg, content: msg.content + event.text };
              }
              if (event.type === "citations") {
                return { ...msg, sources: event.sources };
              }
              if (event.type === "done") {
                return { ...msg, isStreaming: false };
              }
              if (event.type === "error") {
                return { ...msg, isStreaming: false, error: event.message };
              }
              return msg;
            })
          );
        },
        controller.signal,
        sid,
        currentAttached,
        loadedBuildContext,
        currentImages
      );
    } catch (err) {
      if ((err as Error)?.name !== "AbortError") {
        setMessages((prev) =>
          prev.map((msg) =>
            msg.id === assistantId
              ? {
                  ...msg,
                  isStreaming: false,
                  error:
                    err instanceof Error
                      ? err.message
                      : "Could not reach the local server.",
                }
              : msg
          )
        );
      }
    } finally {
      setIsStreaming(false);
      abortRef.current = null;
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  };

  const attachPastedItemText = (rawItemText: string) => {
    const chunks = splitPoeItemChunks(rawItemText);
    if (chunks.length === 0) return;

    const newCards = chunks.map((chunk) => {
      const preview = quickParseItemPreview(chunk);
      const cardId = crypto.randomUUID();
      const subtitleParts = [preview.rarity, preview.base_type !== preview.name ? preview.base_type : preview.item_class].filter(Boolean);
      const card: AttachedBuildElement = {
        kind: "item",
        name: preview.name || preview.base_type || "PoE 2 Item",
        subtitle: subtitleParts.join(" • ") || "PoE 2 Item",
        data: {
          source: "pasted_item",
          card_id: cardId,
          raw_text: chunk,
          parsed: preview,
          parsing: true,
        },
      };
      return { cardId, chunk, card };
    });

    setAttachedElements((prev) => [...prev, ...newCards.map((c) => c.card)]);
    textareaRef.current?.focus();

    for (const { cardId, chunk } of newCards) {
      parsePoE2Items(chunk)
        .then((items) => {
          const parsed = items[0];
          if (!parsed) return;
          const subtitleParts = [
            parsed.rarity,
            parsed.base_type && parsed.base_type !== parsed.name
              ? parsed.base_type
              : parsed.item_class,
          ].filter(Boolean);
          setAttachedElements((prev) =>
            prev.map((el) =>
              el.data?.card_id === cardId
                ? {
                    ...el,
                    name: parsed.name || parsed.base_type || el.name,
                    subtitle: subtitleParts.join(" • ") || el.subtitle,
                    data: {
                      ...el.data,
                      parsed,
                      parsing: false,
                    },
                  }
                : el
            )
          );
        })
        .catch(() => {
          setAttachedElements((prev) =>
            prev.map((el) =>
              el.data?.card_id === cardId
                ? { ...el, data: { ...el.data, parsing: false } }
                : el
            )
          );
        });
    }
  };

  const handleTextareaPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const items = e.clipboardData?.items;
    const imageFiles = items
      ? Array.from(items)
          .filter((it) => it.kind === "file" && it.type.startsWith("image/"))
          .map((it) => it.getAsFile())
          .filter((f): f is File => Boolean(f))
      : [];

    if (imageFiles.length > 0) {
      e.preventDefault();
      attachImageFiles(imageFiles);
      return;
    }

    const pasted = e.clipboardData?.getData("text/plain") || "";
    if (isPoeItemText(pasted)) {
      e.preventDefault();
      attachPastedItemText(pasted);
    }
  };

  const handleInsertItem = (rawItemText: string) => {
    if (isPoeItemText(rawItemText)) {
      attachPastedItemText(rawItemText);
      return;
    }
    setInput((prev) => (prev.trim() ? `${prev.trim()}\n\n${rawItemText}` : rawItemText));
  };

  const memSummary = summarizeMemory(activeMemory);
  const activeVariant =
    loadedBuild?.variants?.[activeVariantIdx] || loadedBuild?.variants?.[0] || null;
  const isWideChat = chatWidth >= Math.min(540, computeMaxChatWidth(sidebarOpen) - 20);

  return (
    <div className="vaal-bg flex h-screen overflow-hidden">
      {/* Left Environments & Sessions Sidebar */}
      {sidebarOpen && (
        <aside className="flex w-60 shrink-0 flex-col border-r border-[#2a1618] bg-[#080506]/95">
          <div className="flex items-center justify-between border-b border-[#2a1618] px-3 py-3">
            <div className="flex items-center gap-1.5">
              <FolderKanban className="h-3.5 w-3.5 text-[#dfba78]" />
              <span className="font-display text-xs font-semibold text-[#dfba78]">
                Environments
              </span>
            </div>
            <button
              onClick={() => handleNewSessionInEnv("general", "General")}
              className="inline-flex items-center gap-1 rounded border border-[#4a2225] bg-[#190e10] px-2 py-1 text-[11px] font-medium text-[#f3e9dc] transition hover:border-[#9a2c2c]"
              title="Start a new chat in General"
            >
              <Plus className="h-3 w-3" />
              New chat
            </button>
          </div>

          <div className="flex-1 space-y-2.5 overflow-y-auto p-2">
            {envGroups.length === 0 ? (
              <div className="px-2 py-6 text-center text-xs text-[#7c6a66]">
                No sessions yet. Import a PoB2 or Mobalytics build above, or start chatting.
              </div>
            ) : (
              envGroups.map((group) => {
                const isCollapsed = Boolean(collapsedEnvs[group.envKey]);
                const isActiveEnv = group.envKey === activeEnvKey;
                return (
                  <div
                    key={group.envKey}
                    className={`rounded-md border ${
                      isActiveEnv
                        ? "border-[#4a2023] bg-[#100809]/90"
                        : "border-[#221113] bg-[#0b0708]/70"
                    }`}
                  >
                    {/* Environment Header */}
                    <div className="flex items-center justify-between gap-1 px-2 py-1.5">
                      <button
                        onClick={() =>
                          setCollapsedEnvs((prev) => ({
                            ...prev,
                            [group.envKey]: !prev[group.envKey],
                          }))
                        }
                        className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
                      >
                        {isCollapsed ? (
                          <ChevronRight className="h-3.5 w-3.5 shrink-0 text-[#8c6e70]" />
                        ) : (
                          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[#8c6e70]" />
                        )}
                        {group.isBuildEnv ? (
                          <Swords className="h-3.5 w-3.5 shrink-0 text-[#e05252]" />
                        ) : (
                          <Sparkles className="h-3.5 w-3.5 shrink-0 text-[#e2b66d]" />
                        )}
                        <span className="truncate text-[11px] font-semibold text-[#f0e5d8]">
                          {group.envTitle}
                        </span>
                      </button>
                      <button
                        onClick={() => handleNewSessionInEnv(group.envKey, group.envTitle)}
                        className="rounded p-1 text-[#9c8284] hover:bg-[#1f0e11] hover:text-[#e2b66d]"
                        title={`New chat in ${group.envTitle}`}
                      >
                        <Plus className="h-3.5 w-3.5" />
                      </button>
                    </div>

                    {/* Sessions inside this Environment */}
                    {!isCollapsed && (
                      <div className="space-y-0.5 border-t border-[#1e0f11] p-1">
                        {group.sessions.map((s) => {
                          const isActive = s.id === activeSessionId;
                          const badge = summarizeMemory(s.character_memory);
                          return (
                            <div
                              key={s.id}
                              onClick={() => loadSession(s.id)}
                              className={`group flex cursor-pointer items-start justify-between gap-1.5 rounded px-2 py-1.5 transition ${
                                isActive
                                  ? "bg-[#220e11] text-[#f5e7d3] ring-1 ring-[#7a282c]/70"
                                  : "text-[#b8a5a6] hover:bg-[#160b0d]"
                              }`}
                            >
                              <div className="min-w-0 flex-1">
                                <div className="flex items-center gap-1.5">
                                  <MessageSquare className="h-3 w-3 shrink-0 text-[#c89b54]" />
                                  <span className="truncate text-[11px] font-medium">
                                    {s.title}
                                  </span>
                                </div>
                                {badge && (
                                  <div className="mt-0.5 truncate pl-4 text-[10px] text-[#8c7375]">
                                    {badge}
                                  </div>
                                )}
                              </div>
                              <button
                                onClick={(e) => handleDeleteSession(e, s.id)}
                                className="rounded p-0.5 text-[#786062] opacity-0 hover:bg-[#2a0f12] hover:text-[#f2a7a7] group-hover:opacity-100"
                                title="Delete session"
                              >
                                <Trash2 className="h-3 w-3" />
                              </button>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </aside>
      )}

      {/* Main Visual Build Workspace (collapsible, chat-first by default) */}
      {buildStageOpen && (
        <div className="flex min-w-0 flex-1 flex-col">
          {/* Top Bar + Build Import */}
          <header className="border-b border-[#2a1618] bg-[#090607]/90 px-4 py-2.5 backdrop-blur-md">
            <div className="flex flex-wrap items-center gap-2.5">
              <button
                onClick={() => setSidebarOpen((v) => !v)}
                className="rounded border border-[#3a1e20] bg-[#130a0b] p-1.5 text-[#d1c5be] transition hover:border-[#7a2a2e]"
                title="Toggle environments sidebar"
              >
                <PanelLeft className="h-4 w-4" />
              </button>

              <div className="flex items-center gap-2">
                <div className="flex h-7 w-7 items-center justify-center rounded-sm border border-[#8f2c2c] bg-[#1b0b0c] font-display text-xs font-bold text-[#dfba78]">
                  II
                </div>
                <span className="hidden font-display text-sm font-semibold text-[#f3e9dc] lg:inline">
                  PoE 2 Assistant
                </span>
              </div>

              <form onSubmit={handleLoadMobalytics} className="flex min-w-[200px] flex-1 items-center gap-2">
                <div className="relative flex-1">
                  <Link2 className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[#806866]" />
                  <input
                    value={mobaUrl}
                    onChange={(e) => setMobaUrl(e.target.value)}
                    placeholder="Paste Mobalytics URL, pobb.in link, or PoB2 share code..."
                    className="w-full rounded border border-[#3a1e20] bg-[#0e0809] py-1.5 pl-8 pr-3 text-xs text-[#f3e9dc] placeholder:text-[#6e5a57] focus:border-[#9a2c2c] focus:outline-none"
                  />
                </div>
                <button
                  type="submit"
                  disabled={mobaLoading || !mobaUrl.trim()}
                  className="inline-flex shrink-0 items-center gap-1.5 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-3 py-1.5 text-xs font-semibold text-white transition hover:brightness-110 disabled:opacity-40"
                >
                  {mobaLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "Import"}
                </button>
              </form>

              <button
                onClick={handleSyncLocalPoB}
                disabled={mobaLoading}
                className="inline-flex items-center gap-1.5 rounded border border-[#4a2225] bg-[#190e10] px-2.5 py-1.5 text-xs font-medium text-[#f3dca4] transition hover:border-[#dfba78] disabled:opacity-50"
                title="Reload your latest local Path of Building 2 XML save (Ctrl+S)"
              >
                <RefreshCw className={`h-3.5 w-3.5 text-[#dfba78] ${mobaLoading ? "animate-spin" : ""}`} />
                <span className="hidden lg:inline">Refresh PoB2</span>
              </button>

              <button
                onClick={handleLaunchOverlay}
                disabled={overlayLaunching}
                className="inline-flex items-center gap-1.5 rounded border border-[#6e3a2b] bg-[#1f1011] px-2.5 py-1.5 text-xs font-medium text-[#f6d99a] transition hover:border-[#dfba78] hover:bg-[#291416] disabled:opacity-50"
                title='Launch ToS-safe In-Game Overlay over PoE 2 (toggle the drawer with " or the key you set in the overlay)'
              >
                {overlayLaunching ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-[#dfba78]" />
                ) : (
                  <Layers className="h-3.5 w-3.5 text-[#dfba78]" />
                )}
                <span className="hidden lg:inline">{overlayStatus || "Overlay"}</span>
              </button>

              <button
                onClick={() => setMemoryModalOpen(true)}
                className="inline-flex items-center gap-1.5 rounded border border-[#5c4527]/70 bg-[#18110a] px-2.5 py-1.5 text-xs font-medium text-[#dfba78] transition hover:border-[#c89b54]"
              >
                <BookmarkCheck className="h-3.5 w-3.5" />
                <span className="hidden xl:inline">
                  {memSummary ? `Memory: ${memSummary}` : "Memory"}
                </span>
              </button>

              <button
                onClick={() => setBuildStageOpen(false)}
                className="inline-flex items-center gap-1 rounded border border-[#3a1e20] bg-[#130a0b] px-2.5 py-1.5 text-xs text-[#d1c5be] transition hover:border-[#9a2c2c] hover:text-[#f3e9dc]"
                title="Hide visual build panel and expand chat"
              >
                <X className="h-3.5 w-3.5" />
                <span className="hidden xl:inline">Hide</span>
              </button>
            </div>

            {mobaError && (
              <div className="mt-2 rounded border border-[#8f2929]/60 bg-[#240d0f] px-3 py-1.5 text-xs text-[#f2a7a7]">
                {mobaError}
              </div>
            )}
          </header>

          {/* Workspace View Tabs (Equipment / Skills / Passive Tree) */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#2a1618] bg-[#0c0709]/85 px-4 py-2">
            <div className="flex items-center gap-1.5">
              <button
                onClick={() => setWorkspaceTab("equipment")}
                className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition ${
                  workspaceTab === "equipment"
                    ? "border border-[#7a5828] bg-[#1e130b] text-[#f3dca4]"
                    : "text-[#9c8985] hover:text-[#f3e9dc]"
                }`}
              >
                <Shield className="h-3.5 w-3.5" />
                Equipment {activeVariant ? `(${activeVariant.items.length})` : ""}
              </button>
              <button
                onClick={() => setWorkspaceTab("skills")}
                className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition ${
                  workspaceTab === "skills"
                    ? "border border-[#7a5828] bg-[#1e130b] text-[#f3dca4]"
                    : "text-[#9c8985] hover:text-[#f3e9dc]"
                }`}
              >
                <Swords className="h-3.5 w-3.5" />
                Skills {activeVariant ? `(${activeVariant.skills.length})` : ""}
              </button>
              <button
                onClick={() => setWorkspaceTab("tree")}
                className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition ${
                  workspaceTab === "tree"
                    ? "border border-[#7a5828] bg-[#1e130b] text-[#f3dca4]"
                    : "text-[#9c8985] hover:text-[#f3e9dc]"
                }`}
              >
                <Network className="h-3.5 w-3.5" />
                Passive Tree
              </button>
            </div>

            {loadedBuild && (
              <div className="flex flex-wrap items-center gap-2">
                {loadedBuild.variants.length > 1 && (
                  <div className="flex items-center gap-1">
                    {loadedBuild.variants.map((v, idx) => (
                      <button
                        key={v.id}
                        onClick={() => setActiveVariantIdx(idx)}
                        className={`rounded border px-2 py-1 text-[11px] transition ${
                          idx === activeVariantIdx
                            ? "border-[#e2b66d] bg-[#24170c] font-semibold text-[#f3dca4]"
                            : "border-[#2c1517] bg-[#11090a] text-[#9c8284] hover:text-[#dfd8cf]"
                        }`}
                      >
                        {v.title}
                      </button>
                    ))}
                  </div>
                )}
                <a
                  href={loadedBuild.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 rounded border border-[#3a1c1e] bg-[#140a0b] px-2 py-1 text-[11px] text-[#e2b66d] hover:border-[#8f2929]"
                >
                  <span className="max-w-[150px] truncate">{loadedBuild.title}</span>
                  <ExternalLink className="h-3 w-3 shrink-0" />
                </a>
              </div>
            )}
          </div>

          {/* PoB2 Authoritative Calculated Stats Strip */}
          {loadedBuild?.pob_stats && (loadedBuild.pob_stats.offence || loadedBuild.pob_stats.defence || loadedBuild.pob_stats.resistances) && (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 border-b border-[#2a1618] bg-[#0e0809]/95 px-4 py-2 text-[11px]">
              {loadedBuild.pob_stats.offence?.dps != null && (
                <div className="flex items-center gap-1.5" title={`Source: ${loadedBuild.pob_stats.offence.dps_source || "PoB2"}`}>
                  <span className="text-[#9c8985]">DPS</span>
                  <span className="font-semibold text-[#f3cf88]">
                    {Math.round(loadedBuild.pob_stats.offence.dps).toLocaleString()}
                  </span>
                </div>
              )}
              {loadedBuild.pob_stats.defence?.life != null && (
                <div className="flex items-center gap-1.5">
                  <span className="text-[#9c8985]">Life</span>
                  <span className="font-semibold text-[#ef8a8a]">
                    {Math.round(loadedBuild.pob_stats.defence.life).toLocaleString()}
                  </span>
                </div>
              )}
              {loadedBuild.pob_stats.defence?.energy_shield != null && loadedBuild.pob_stats.defence.energy_shield > 0 && (
                <div className="flex items-center gap-1.5">
                  <span className="text-[#9c8985]">ES</span>
                  <span className="font-semibold text-[#8fc7f8]">
                    {Math.round(loadedBuild.pob_stats.defence.energy_shield).toLocaleString()}
                  </span>
                </div>
              )}
              {loadedBuild.pob_stats.defence?.spirit != null && loadedBuild.pob_stats.defence.spirit > 0 && (
                <div className="flex items-center gap-1.5">
                  <span className="text-[#9c8985]">Spirit</span>
                  <span className="font-semibold text-[#d8b8ff]">
                    {Math.round(loadedBuild.pob_stats.defence.spirit)}
                  </span>
                </div>
              )}
              {loadedBuild.pob_stats.defence?.ehp != null && loadedBuild.pob_stats.defence.ehp > 0 && (
                <div className="flex items-center gap-1.5">
                  <span className="text-[#9c8985]">EHP</span>
                  <span className="font-semibold text-[#e6dfd7]">
                    {Math.round(loadedBuild.pob_stats.defence.ehp).toLocaleString()}
                  </span>
                </div>
              )}
              {loadedBuild.pob_stats.resistances && (
                <div className="flex items-center gap-2 border-l border-[#2c191b] pl-3">
                  {(
                    [
                      ["F", loadedBuild.pob_stats.resistances.fire, loadedBuild.pob_stats.resistances.fire_overcap, "text-[#f28c6b]"],
                      ["C", loadedBuild.pob_stats.resistances.cold, loadedBuild.pob_stats.resistances.cold_overcap, "text-[#7cc7f7]"],
                      ["L", loadedBuild.pob_stats.resistances.lightning, loadedBuild.pob_stats.resistances.lightning_overcap, "text-[#f5db73]"],
                      ["Ch", loadedBuild.pob_stats.resistances.chaos, loadedBuild.pob_stats.resistances.chaos_overcap, "text-[#d28cf5]"],
                    ] as const
                  )
                    .filter(([, val]) => val != null)
                    .map(([lbl, val, oc, cls]) => (
                      <span
                        key={lbl}
                        className="inline-flex items-center gap-0.5"
                        title={oc != null && oc > 0 ? `Overcap: +${oc}%` : undefined}
                      >
                        <span className={cls}>{lbl}</span>
                        <span className={lbl !== "Ch" && (val as number) < 75 ? "font-semibold text-[#ff6b6b]" : "font-medium text-[#e6dfd7]"}>
                          {val}%
                        </span>
                      </span>
                    ))}
                </div>
              )}
              {loadedBuild.pob_config && (loadedBuild.pob_config.resistance_penalty != null || loadedBuild.pob_config.enemy_is_boss) && (
                <div className="ml-auto flex items-center gap-1.5 text-[10px] text-[#9c8985]">
                  {loadedBuild.pob_config.resistance_penalty != null && (
                    <span className="rounded border border-[#321b1d] bg-[#160b0c] px-1.5 py-0.5">
                      Pen: {loadedBuild.pob_config.resistance_penalty}%
                    </span>
                  )}
                  {loadedBuild.pob_config.enemy_is_boss && (
                    <span className="rounded border border-[#321b1d] bg-[#160b0c] px-1.5 py-0.5">
                      {loadedBuild.pob_config.enemy_is_boss}
                    </span>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Görsel Build Sahnesi */}
          <div className="flex-1 overflow-y-auto px-4 py-3">
            {workspaceTab === "tree" ? (
              <PassiveTreeCanvas
                selectedIds={activeVariant?.passives?.selected_ids || []}
                onSelectElement={attachElement}
              />
            ) : !loadedBuild || !activeVariant ? (
              <div className="flex h-full flex-col items-center justify-center text-center">
                <div className="mb-3 flex h-14 w-14 items-center justify-center rounded-full border border-[#5a2428] bg-[#140a0b] text-[#e2b66d]">
                  <Sparkles className="h-6 w-6" />
                </div>
                <h2 className="font-display text-xl font-semibold text-[#f3e9dc]">
                  Import a PoB2 or Mobalytics Build
                </h2>
                <p className="mt-2 max-w-md text-xs leading-relaxed text-[#9c8985]">
                  Each imported build creates its own{" "}
                  <strong className="text-[#dfba78]">isolated environment</strong> on the left —
                  keeping gear, skills, passive paths, and chat history neatly separated.
                </p>
                <button
                  onClick={() => setWorkspaceTab("tree")}
                  className="mt-4 inline-flex items-center gap-1.5 rounded border border-[#5c4527] bg-[#18110a] px-3.5 py-2 text-xs font-medium text-[#dfba78] transition hover:border-[#dfba78]"
                >
                  <Network className="h-4 w-4" />
                  Open PoE 2 Passive Tree
                </button>
              </div>
            ) : workspaceTab === "equipment" ? (
              <EquipmentPaperdoll
                items={activeVariant.items}
                onSelectElement={attachElement}
              />
            ) : (
              <SkillsGrid
                skills={activeVariant.skills}
                gemRequirements={activeVariant.gem_requirements}
                onSelectElement={attachElement}
              />
            )}
          </div>
        </div>
      )}

      {/* SOLDAN SÜRÜKLENEBİLİR GENİŞLİK AYAR ÇUBUĞU (Sadece Build Paneli Açıkken) */}
      {buildStageOpen && (
        <div
          onMouseDown={() => setIsResizing(true)}
          className={`group relative z-20 w-1.5 shrink-0 cursor-col-resize transition ${
            isResizing ? "bg-[#e2b66d]" : "bg-[#241113] hover:bg-[#8f2929]"
          }`}
          title="Drag left or right to resize chat panel"
        >
          <div className="pointer-events-none absolute left-1/2 top-1/2 h-12 w-1 -translate-x-1/2 -translate-y-1/2 rounded-full bg-[#6e3a3e] group-hover:bg-[#e2b66d]" />
        </div>
      )}

      {/* SOHBET PANELİ (Build kapalıyken TAM GENİŞLİKTE önde, açıkken sağda sürüklenebilir!) */}
      <aside
        style={buildStageOpen ? { width: `${chatWidth}px` } : undefined}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={`flex flex-col bg-[#090607]/95 transition-colors ${
          buildStageOpen ? "shrink-0" : "min-w-0 flex-1"
        } ${isDragOver ? "ring-2 ring-inset ring-[#e2b66d] bg-[#140a0c]" : ""}`}
      >
        {/* Chat Header */}
        <div className="border-b border-[#2a1618] px-4 py-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              {!buildStageOpen && (
                <>
                  <button
                    onClick={() => setSidebarOpen((v) => !v)}
                    className="rounded border border-[#3a1e20] bg-[#130a0b] p-1.5 text-[#d1c5be] transition hover:border-[#7a2a2e]"
                    title="Toggle environments sidebar"
                  >
                    <PanelLeft className="h-4 w-4" />
                  </button>
                  <div className="flex h-7 w-7 items-center justify-center rounded-sm border border-[#8f2c2c] bg-[#1b0b0c] font-display text-xs font-bold text-[#dfba78]">
                    II
                  </div>
                </>
              )}
              <span className="font-display text-sm font-semibold text-[#f3e9dc]">
                {buildStageOpen ? "Assistant" : "PoE 2 Assistant"}
              </span>
              <span className="truncate rounded border border-[#2c1719] bg-[#140b0c] px-2 py-0.5 text-[11px] text-[#9c8985]">
                {activeEnvTitle}
              </span>
            </div>

            {/* Inline Build Import Bar when visual stage is hidden */}
            {!buildStageOpen && (
              <form
                onSubmit={handleLoadMobalytics}
                className="flex min-w-[220px] max-w-md flex-1 items-center gap-1.5"
              >
                <div className="relative flex-1">
                  <Link2 className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[#806866]" />
                  <input
                    value={mobaUrl}
                    onChange={(e) => setMobaUrl(e.target.value)}
                    placeholder="Mobalytics URL, pobb.in, or PoB2 code..."
                    className="w-full rounded border border-[#3a1e20] bg-[#0e0809] py-1.5 pl-8 pr-2.5 text-xs text-[#f3e9dc] placeholder:text-[#6e5a57] focus:border-[#9a2c2c] focus:outline-none"
                  />
                </div>
                <button
                  type="submit"
                  disabled={mobaLoading || !mobaUrl.trim()}
                  className="inline-flex shrink-0 items-center gap-1 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-2.5 py-1.5 text-xs font-semibold text-white transition hover:brightness-110 disabled:opacity-40"
                >
                  {mobaLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "Import"}
                </button>
              </form>
            )}

            <div className="flex shrink-0 items-center gap-1.5">
              {!buildStageOpen && (
                <>
                  <button
                    onClick={handleSyncLocalPoB}
                    disabled={mobaLoading}
                    className="inline-flex items-center gap-1 rounded border border-[#4a2225] bg-[#190e10] px-2.5 py-1 text-xs font-medium text-[#f3dca4] transition hover:border-[#dfba78] disabled:opacity-50"
                    title="Reload your latest local Path of Building 2 XML save (Ctrl+S)"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 text-[#dfba78] ${mobaLoading ? "animate-spin" : ""}`} />
                    <span className="hidden sm:inline">Refresh PoB2</span>
                  </button>
                  <button
                    onClick={handleLaunchOverlay}
                    disabled={overlayLaunching}
                    className="inline-flex items-center gap-1 rounded border border-[#6e3a2b] bg-[#1f1011] px-2.5 py-1 text-xs font-medium text-[#f6d99a] transition hover:border-[#dfba78] disabled:opacity-50"
                    title='Launch ToS-safe In-Game Overlay over PoE 2 (toggle the drawer with " or the key you set in the overlay)'
                  >
                    {overlayLaunching ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin text-[#dfba78]" />
                    ) : (
                      <Layers className="h-3.5 w-3.5 text-[#dfba78]" />
                    )}
                    <span className="hidden sm:inline">{overlayStatus || "Overlay"}</span>
                  </button>
                  <button
                    onClick={() => setBuildStageOpen(true)}
                    className="inline-flex items-center gap-1 rounded border border-[#4a2225] bg-[#190e10] px-2.5 py-1 text-xs font-medium text-[#f3dca4] transition hover:border-[#dfba78]"
                    title="Open visual Build & Passive Tree workspace"
                  >
                    <Swords className="h-3.5 w-3.5 text-[#dfba78]" />
                    <span className="hidden sm:inline">
                      {loadedBuild ? "Show build" : "Build panel"}
                    </span>
                  </button>
                  <button
                    onClick={() => setMemoryModalOpen(true)}
                    className="inline-flex items-center gap-1 rounded border border-[#5c4527]/70 bg-[#18110a] px-2 py-1 text-xs font-medium text-[#dfba78] transition hover:border-[#c89b54]"
                    title="Pinned Build Memory"
                  >
                    <BookmarkCheck className="h-3.5 w-3.5" />
                    <span className="hidden lg:inline">
                      {memSummary ? `Memory: ${memSummary}` : "Memory"}
                    </span>
                  </button>
                </>
              )}

              {buildStageOpen && (
                <button
                  onClick={() =>
                    setChatWidth(isWideChat ? 400 : computeMaxChatWidth(sidebarOpen))
                  }
                  className="rounded border border-[#3a1e20] bg-[#130a0b] p-1 text-[#d1c5be] transition hover:border-[#9a2c2c] hover:text-[#dfba78]"
                  title={isWideChat ? "Collapse chat width" : "Expand chat width"}
                >
                  {isWideChat ? (
                    <Minimize2 className="h-3.5 w-3.5" />
                  ) : (
                    <Maximize2 className="h-3.5 w-3.5" />
                  )}
                </button>
              )}
            </div>
          </div>

          {!buildStageOpen && mobaError && (
            <div className="mt-2 rounded border border-[#8f2929]/60 bg-[#240d0f] px-3 py-1.5 text-xs text-[#f2a7a7]">
              {mobaError}
            </div>
          )}
        </div>

        {/* Message List */}
        <div
          ref={messagesContainerRef}
          onScroll={handleMessagesScroll}
          className="flex-1 overflow-y-auto px-4 py-4"
        >
          <div className={`${buildStageOpen ? "" : "mx-auto max-w-3xl"} space-y-5`}>
            {visibleCount < messages.length && (
              <div className="pb-2 text-center text-xs text-[#766b63]">
                Loading older messages…
              </div>
            )}
            {messages.length === 0 ? (
              <div className="flex flex-col items-center justify-center px-4 py-16 text-center">
                <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-sm border border-[#7a5828]/80 bg-[#140b0c] font-display text-lg font-bold text-[#dfba78] shadow-[0_0_28px_rgba(154,44,44,0.22)]">
                  II
                </div>
                <h2 className="font-display text-2xl font-semibold tracking-wide text-[#f6ead9]">
                  PoE 2 Assistant
                </h2>
                <p className="mt-2.5 max-w-md text-sm leading-relaxed text-[#a3928c]">
                  Ask in any language about builds, gear upgrades, skills, or passive routing — or
                  import a PoB2 / Mobalytics build above.
                </p>

                <div className="mt-7 flex flex-wrap items-center justify-center gap-2.5">
                  <button
                    type="button"
                    onClick={() => setItemModalOpen(true)}
                    className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
                  >
                    <ClipboardPaste className="h-3.5 w-3.5 text-[#dfba78]" />
                    Paste Ctrl+C item
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setWorkspaceTab("tree");
                      setBuildStageOpen(true);
                    }}
                    className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
                  >
                    <Network className="h-3.5 w-3.5 text-[#dfba78]" />
                    Open Passive Tree
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      sendMessage(
                        "How many passive points does it take from Ranger start to reach Arcane Archery, and what key stats are along the shortest path?"
                      )
                    }
                    className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
                  >
                    <Sparkles className="h-3.5 w-3.5 text-[#dfba78]" />
                    Calculate Ranger → Arcane Archery path
                  </button>
                </div>
              </div>
            ) : (
              visibleMessages.map((msg) => (
                <div
                  key={msg.id}
                  className={`flex ${msg.role === "user" ? "justify-end" : "justify-start"}`}
                >
                  {msg.role === "user" ? (
                    <div className="max-w-[90%] space-y-2 rounded-lg border border-[#4a1f22] bg-[#160c0d] px-3.5 py-2.5 text-sm leading-relaxed text-[#efe5dc]">
                      {msg.images && msg.images.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {msg.images.map((dataUrl, idx) => (
                            <button
                              key={idx}
                              type="button"
                              onClick={() => setLightboxImage(dataUrl)}
                              className="group relative overflow-hidden rounded-md border border-[#4a2023] transition hover:border-[#dfba78]"
                              title="Click to enlarge screenshot"
                            >
                              <img
                                src={dataUrl}
                                alt={`Screenshot ${idx + 1}`}
                                className="h-20 w-20 object-cover transition group-hover:scale-105"
                              />
                            </button>
                          ))}
                        </div>
                      )}
                      {msg.attachedElements && msg.attachedElements.some((el) => el.data?.source === "pasted_item") && (
                        <div className="flex flex-wrap gap-1.5">
                          {msg.attachedElements
                            .filter((el) => el.data?.source === "pasted_item")
                            .map((el, idx) => {
                              const parsed = el.data?.parsed as ParsedPoEItem | undefined;
                              const theme = rarityTheme(parsed?.rarity);
                              const statBadge = formatPastedItemStatBadge(parsed);
                              return (
                                <div
                                  key={String(el.data?.card_id || `${el.name}-${idx}`)}
                                  title={(parsed?.mods || []).join("\n") || el.subtitle}
                                  className={`flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs ${theme.border} ${theme.bg}`}
                                >
                                  {parsed?.dps ? (
                                    <Swords className={`h-3.5 w-3.5 shrink-0 ${theme.title}`} />
                                  ) : (
                                    <Shield className={`h-3.5 w-3.5 shrink-0 ${theme.title}`} />
                                  )}
                                  <div className="min-w-0">
                                    <div className={`max-w-[180px] truncate font-semibold leading-tight ${theme.title}`}>
                                      {el.name}
                                    </div>
                                    <div className="flex items-center gap-1.5 text-[10px] text-[#9e8c88]">
                                      <span className="max-w-[130px] truncate">{el.subtitle}</span>
                                      {statBadge && (
                                        <span className={`rounded border px-1 py-0.2 font-mono text-[10px] ${theme.badge}`}>
                                          {statBadge}
                                        </span>
                                      )}
                                    </div>
                                  </div>
                                </div>
                              );
                            })}
                        </div>
                      )}
                      <div className="whitespace-pre-wrap">{msg.content}</div>
                    </div>
                  ) : (
                    <div className="w-full border-l-2 border-[#9e2b2b] pl-3.5">
                      {msg.statuses && msg.statuses.length > 0 && (
                        <div className="mb-2.5 space-y-1">
                          {msg.statuses.map((st, idx) => {
                            const isLatest = msg.isStreaming && idx === msg.statuses!.length - 1;
                            return (
                              <div
                                key={`${st}-${idx}`}
                                className="flex items-center gap-1.5 text-xs text-[#9e8688]"
                              >
                                {isLatest ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin text-[#e05252]" />
                                ) : (
                                  <BookOpen className="h-3.5 w-3.5 text-[#c89b54]" />
                                )}
                                <span className="truncate">{st}</span>
                              </div>
                            );
                          })}
                        </div>
                      )}

                      {msg.content ? (
                        <MarkdownRenderer content={msg.content} />
                      ) : msg.isStreaming ? (
                        <div className="flex items-center gap-2 text-xs text-[#9e8c88]">
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-[#e05252]" />
                          <span>Analyzing...</span>
                        </div>
                      ) : null}

                      {msg.error && (
                        <div className="mt-2.5 space-y-2 rounded-md border border-[#8f2929]/70 bg-[#220c0e] px-3.5 py-3 text-xs text-[#f3d4d4]">
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="space-y-1">
                              <div className="font-semibold text-[#f8c8c8]">
                                This chat ran into an issue
                              </div>
                              <p className="text-[11.5px] leading-relaxed text-[#d9b2b2]">
                                Long conversations can hit context limits or time out. Start a new
                                chat in this environment to continue cleanly — your imported build
                                and Build Memory stay intact.
                              </p>
                            </div>
                            <button
                              type="button"
                              onClick={() =>
                                handleNewSessionInEnv(activeEnvKey, activeEnvTitle)
                              }
                              className="inline-flex shrink-0 items-center gap-1.5 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-3 py-1.5 text-[11.5px] font-semibold text-white transition hover:brightness-110"
                            >
                              <Plus className="h-3.5 w-3.5" />
                              Start New Chat
                            </button>
                          </div>
                          <div className="border-t border-[#4f1d21] pt-1.5 font-mono text-[10.5px] text-[#c78f8f]">
                            {msg.error}
                          </div>
                        </div>
                      )}

                      {msg.sources && msg.sources.length > 0 && (
                        <div className="mt-3 flex flex-wrap gap-1.5 border-t border-[#261315] pt-2.5">
                          {msg.sources.map((src) => (
                            <a
                              key={src.url}
                              href={src.url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] ${domainBadgeClass(
                                src.domain
                              )}`}
                            >
                              <span className="max-w-[160px] truncate">{src.title}</span>
                              <ExternalLink className="h-2.5 w-2.5 shrink-0" />
                            </a>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ))
            )}
            <div ref={bottomRef} />
          </div>
        </div>

        {/* Composer */}
        <div className="p-3.5 pt-1">
          <div className={buildStageOpen ? "" : "mx-auto max-w-3xl"}>
            <div
              className={`rounded-lg border p-2 transition ${
                isDragOver
                  ? "border-2 border-dashed border-[#dfba78] bg-[#1e1012]"
                  : "border-[#452124] bg-[#0f090a] focus-within:border-[#9a2c2c]"
              }`}
            >
              {isDragOver && (
                <div className="mb-2 rounded border border-[#dfba78]/40 bg-[#23150b] px-2.5 py-1.5 text-center text-xs font-medium text-[#f3dca4]">
                  Drop here to attach a build element or screenshot
                </div>
              )}

              {attachedElements.length > 0 && (
                <div className="mb-2.5 flex flex-wrap gap-2">
                  {attachedElements.map((el, idx) => {
                    const isPastedItem = el.data?.source === "pasted_item";
                    const cardKey = String(el.data?.card_id || `${el.kind}-${el.name}-${idx}`);

                    if (isPastedItem) {
                      const parsed = el.data?.parsed as ParsedPoEItem | undefined;
                      const isParsing = Boolean(el.data?.parsing);
                      const theme = rarityTheme(parsed?.rarity);
                      const statBadge = formatPastedItemStatBadge(parsed);
                      const modPreview = (parsed?.mods || []).slice(0, 6).join("\n");

                      return (
                        <div
                          key={cardKey}
                          title={modPreview || el.subtitle}
                          className={`group relative flex min-w-[190px] max-w-[260px] items-center gap-2.5 rounded-lg border p-2 pr-7 shadow-[0_4px_14px_rgba(0,0,0,0.45)] transition ${theme.border} ${theme.bg}`}
                        >
                          <div
                            className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-md border ${theme.badge}`}
                          >
                            {isParsing ? (
                              <Loader2 className="h-4 w-4 animate-spin" />
                            ) : parsed?.dps ? (
                              <Swords className="h-4 w-4" />
                            ) : (
                              <Shield className="h-4 w-4" />
                            )}
                          </div>

                          <div className="min-w-0 flex-1">
                            <div className={`truncate text-xs font-semibold leading-snug ${theme.title}`}>
                              {el.name}
                            </div>
                            <div className="truncate text-[11px] text-[#9e8c88]">
                              {el.subtitle}
                            </div>
                            {statBadge && (
                              <div className="mt-0.5 flex items-center gap-1.5">
                                <span
                                  className={`inline-block rounded border px-1.5 py-0.5 font-mono text-[10px] leading-none ${theme.badge}`}
                                >
                                  {statBadge}
                                </span>
                                {parsed?.mods && parsed.mods.length > 0 && (
                                  <span className="text-[10px] text-[#7f6d6a]">
                                    {parsed.mods.length} mods
                                  </span>
                                )}
                              </div>
                            )}
                          </div>

                          <button
                            type="button"
                            onClick={() =>
                              setAttachedElements((prev) =>
                                prev.filter((x) => x.data?.card_id !== el.data?.card_id)
                              )
                            }
                            aria-label={`Remove ${el.name}`}
                            className="absolute right-1.5 top-1.5 rounded-full p-0.5 text-[#9c8985] transition hover:bg-black/40 hover:text-white"
                          >
                            <X className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      );
                    }

                    return (
                      <div
                        key={cardKey}
                        className="inline-flex items-center gap-1.5 rounded border border-[#7a5828]/70 bg-[#1a110a] py-1 pl-1.5 pr-2 text-xs text-[#f3dca4]"
                      >
                        {el.icon_url && (
                          <img
                            src={el.icon_url}
                            alt={el.name}
                            className="h-5 w-5 rounded border border-[#3a1c1e] bg-[#080506] object-contain"
                          />
                        )}
                        <span className="max-w-[150px] truncate font-medium">{el.name}</span>
                        <button
                          type="button"
                          onClick={() =>
                            setAttachedElements((prev) =>
                              prev.filter((x) => !(x.kind === el.kind && x.name === el.name))
                            )
                          }
                          className="text-[#a88e68] hover:text-white"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}

              {attachedImages.length > 0 && (
                <div className="mb-2.5 flex flex-wrap gap-2">
                  {attachedImages.map((dataUrl, idx) => (
                    <div key={idx} className="group relative">
                      <button
                        type="button"
                        onClick={() => setLightboxImage(dataUrl)}
                        className="block overflow-hidden rounded-md border border-[#4a2023] transition hover:border-[#dfba78]"
                        title="Click to preview screenshot"
                      >
                        <img
                          src={dataUrl}
                          alt={`Attached screenshot ${idx + 1}`}
                          className="h-14 w-14 object-cover"
                        />
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setAttachedImages((prev) => prev.filter((_, i) => i !== idx));
                          setImageNotice(null);
                        }}
                        aria-label="Remove screenshot"
                        className="absolute -right-1.5 -top-1.5 rounded-full border border-[#4a2023] bg-[#1b0e10] p-0.5 text-[#9c8985] transition hover:bg-black/80 hover:text-white"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </div>
                  ))}
                </div>
              )}

              {imageNotice && (
                <div className="mb-2 flex items-center justify-between rounded border border-[#7a5828]/50 bg-[#20140a] px-2.5 py-1 text-[11px] text-[#e7c587]">
                  <span>{imageNotice}</span>
                  <button
                    type="button"
                    onClick={() => setImageNotice(null)}
                    className="ml-2 text-[#b89760] hover:text-white"
                    aria-label="Dismiss notice"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </div>
              )}

              <div className="flex items-end gap-2">
                <input
                  ref={imageInputRef}
                  type="file"
                  accept="image/png,image/jpeg,image/webp,image/gif"
                  multiple
                  className="hidden"
                  onChange={(e) => {
                    const selected = Array.from(e.target.files || []);
                    if (selected.length > 0) attachImageFiles(selected);
                    e.target.value = "";
                  }}
                />
                <button
                  type="button"
                  onClick={() => setItemModalOpen(true)}
                  className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded border border-[#4a2023] bg-[#1b0e10] text-[#e2b66d] hover:border-[#8f2929]"
                  title="Paste PoE 2 item (Ctrl+C)"
                >
                  <ClipboardPaste className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  onClick={() => imageInputRef.current?.click()}
                  disabled={attachedImages.length >= MAX_ATTACHED_IMAGES}
                  className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded border border-[#4a2023] bg-[#1b0e10] text-[#e2b66d] hover:border-[#8f2929] disabled:opacity-40"
                  title="Attach screenshot (or Ctrl+V / drag & drop)"
                >
                  <ImagePlus className="h-4 w-4" />
                </button>

                <textarea
                  ref={textareaRef}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={handleKeyDown}
                  onPaste={handleTextareaPaste}
                  rows={1}
                  placeholder={
                    attachedImages.length > 0
                      ? "Ask about the attached screenshot(s), or press Enter to analyze..."
                      : attachedElements.length > 0
                      ? "Ask about the attached item(s), or press Enter to analyze..."
                      : buildStageOpen
                      ? "Ask a question, drag an item/screenshot, or Ctrl+V..."
                      : "Ask about PoE 2 builds, mechanics, passives, or Ctrl+V an item/screenshot..."
                  }
                  className="min-h-[40px] flex-1 resize-none overflow-hidden bg-transparent px-1.5 py-2.5 text-sm leading-5 text-[#f3e9dc] placeholder:text-[#7f6966] focus:outline-none"
                />

                {isStreaming ? (
                  <button
                    type="button"
                    onClick={handleStop}
                    className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded border border-[#9e2b2b] bg-[#2c1113] text-[#f5d4d4]"
                    title="Stop generating"
                  >
                    <Square className="h-3.5 w-3.5 fill-current" />
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={() => sendMessage()}
                    disabled={
                      !input.trim() &&
                      attachedElements.length === 0 &&
                      attachedImages.length === 0
                    }
                    className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] text-white shadow-[0_0_12px_rgba(181,53,53,0.3)] transition hover:brightness-110 disabled:opacity-40"
                    title="Send message"
                  >
                    <Send className="h-4 w-4" />
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      </aside>

      <ItemPasteModal
        isOpen={itemModalOpen}
        onClose={() => setItemModalOpen(false)}
        onInsert={handleInsertItem}
      />

      <BuildMemoryModal
        isOpen={memoryModalOpen}
        sessionTitle={activeTitle}
        memory={activeMemory}
        onClose={() => setMemoryModalOpen(false)}
        onSave={handleSaveMemory}
      />

      {lightboxImage && (
        <div
          role="dialog"
          aria-modal="true"
          onClick={() => setLightboxImage(null)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-6 backdrop-blur-sm"
        >
          <button
            type="button"
            onClick={() => setLightboxImage(null)}
            aria-label="Close screenshot preview"
            className="absolute right-5 top-5 rounded-full border border-[#4a2023] bg-[#1b0e10] p-2 text-[#e8dcd5] hover:border-[#dfba78] hover:text-white"
          >
            <X className="h-5 w-5" />
          </button>
          <img
            src={lightboxImage}
            alt="Enlarged screenshot"
            onClick={(e) => e.stopPropagation()}
            className="max-h-[90vh] max-w-[92vw] rounded-lg border border-[#4a2023] object-contain shadow-2xl"
          />
        </div>
      )}
    </div>
  );
}
