import { useState, useEffect, useCallback, useRef } from "react";
import { createPortal } from "react-dom";
import {
  Plus, Trash2, ChevronDown, ChevronRight, FlaskConical,
  ArrowUp, ArrowDown, Eye, EyeOff, Loader2, CheckCircle2,
  XCircle, Lock, AlertTriangle, KeyRound, Sparkles,
} from "lucide-react";
import { toast } from "sonner";
import { cn, safeStorageGet, safeStorageSet } from "@/lib/utils";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  getChannels,
  probeChannelReasoning,
  saveChannelSection,
  testChannel,
  type ReasoningProbeResult,
} from "@/api/settings";
import type { ChannelHealth } from "@/types/channels";

type ChannelData = Record<string, any>;

const MASKED_KEY_RE = /^\*{8}(?:#\d{1,4})?$/;

function embeddingIdentitySnapshot(list: ChannelData[]): string {
  return JSON.stringify(
    list.map((c) => ({
      backend: String(c.backend || "api").trim(),
      api_base: String(c.api_base || "").trim(),
      api_model: String(c.api_model || "").trim(),
      local_model: String(c.local_model || "").trim(),
      local_path: String(c.local_path || "").trim(),
    })),
  );
}

interface ChannelManagerProps {
  section: "llm" | "embedding" | "reranker";
  onDirty?: (dirty: boolean) => void;
  onSaved?: () => void;
}

const SECTION_DEFAULTS: Record<string, () => ChannelData> = {
  llm: () => ({ id: "", name: "", api_base: "", keys: [""], model: "", temperature: null, reasoning_effort: "", max_output_tokens: 128000, context_window: 1000000, priority: 1, enabled: true, proxy: "" }),
  embedding: () => ({ id: "", name: "", backend: "api", api_base: "", keys: [""], api_model: "", local_model: "", local_path: "", priority: 1, enabled: true, proxy: "" }),
  reranker: () => ({ id: "", name: "", api_base: "", keys: [""], api_model: "", priority: 1, enabled: true, proxy: "" }),
};

function SecretInput({ value, onChange, placeholder, id, ariaLabel = "API key" }: { value: string; onChange: (v: string) => void; placeholder?: string; id?: string; ariaLabel?: string }) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="relative">
      <Input
        id={id}
        aria-label={ariaLabel}
        type={visible ? "text" : "password"}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className="pr-9"
      />
      <button
        type="button"
        className="absolute right-2 top-1/2 -translate-y-1/2 text-dim hover:text-text"
        onClick={() => setVisible(!visible)}
        aria-label={`${visible ? "Hide" : "Show"} ${ariaLabel}`}
        aria-pressed={visible}
      >
        {visible ? <EyeOff size={15} /> : <Eye size={15} />}
      </button>
    </div>
  );
}

function HealthDot({ health }: { health?: ChannelHealth }) {
  if (!health) return <span className="w-2.5 h-2.5 rounded-full bg-dim/30" />;
  if (health.probing || (!health.healthy && health.available)) return <span className="w-2.5 h-2.5 rounded-full bg-orange" title={health.probing ? "正在探测恢复" : "等待恢复探测"} />;
  if (!health.healthy) return <span className="w-2.5 h-2.5 rounded-full bg-red animate-pulse" title="Cooldown" />;
  if (health.error_count > 0) return <span className="w-2.5 h-2.5 rounded-full bg-orange" title={`${health.error_count} errors`} />;
  return <span className="w-2.5 h-2.5 rounded-full bg-green" title="Healthy" />;
}

function getReasoningProbeDisplay(result: ReasoningProbeResult): { label: string; className: string } {
  switch (result.status) {
    case "supported":
      return {
        label: `支持: ${result.values.join(" / ")}`,
        className: "border-green/40 bg-green/10 text-green",
      };
    case "unsupported":
      return {
        label: "不支持",
        className: "border-border bg-muted/40 text-dim",
      };
    case "unknown":
      return {
        label: "静默忽略/无法识别",
        className: "border-orange/40 bg-orange/10 text-orange",
      };
    case "failed":
    default:
      return {
        label: "探测失败",
        className: "border-red/40 bg-red/10 text-red",
      };
  }
}

export default function ChannelManager({ section, onDirty, onSaved }: ChannelManagerProps) {
  const [channels, setChannels] = useState<ChannelData[]>([]);
  const modelDefaults = useRef<ChannelData>({ context_window: 1000000, max_output_tokens: 128000 });
  const [healthMap, setHealthMap] = useState<Record<string, ChannelHealth>>({});
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [testing, setTesting] = useState<Record<string, "loading" | "ok" | "error" | null>>({});
  const [probingReasoning, setProbingReasoning] = useState<Record<string, boolean>>({});
  const [reasoningProbes, setReasoningProbes] = useState<Record<string, ReasoningProbeResult | null>>({});
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [confirmEmbeddingOpen, setConfirmEmbeddingOpen] = useState(false);
  const savingRef = useRef(false);
  const loadedEmbeddingIdentityRef = useRef<string | null>(null);
  const mountedRef = useRef(false);
  const testTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  const testGenRef = useRef<Record<string, number>>({});
  const testInFlightRef = useRef<Set<string>>(new Set());
  const probeGenRef = useRef<Record<string, number>>({});
  const probeInFlightRef = useRef<Set<string>>(new Set());
  const editGenerationRef = useRef(0);
  const loadGenerationRef = useRef(0);
  const lastEditedKey = `channels:lastEdited:${section}`;
  const lastEditedRef = useRef<string | null>(
    safeStorageGet(lastEditedKey)
  );

  useEffect(() => {
    mountedRef.current = true;
    const timers = testTimersRef.current;
    return () => {
      mountedRef.current = false;
      timers.forEach((timer) => clearTimeout(timer));
      timers.clear();
    };
  }, []);

  const load = useCallback(async () => {
    const requestGeneration = ++loadGenerationRef.current;
    try {
      const data = await getChannels();
      if (requestGeneration !== loadGenerationRef.current) return;
      const sec = data[section] || {};
      if (section === "llm" && sec.defaults) modelDefaults.current = sec.defaults;
      const loadedChannels = Array.isArray(sec.channels) ? sec.channels : [];
      const normalized = loadedChannels.map((ch: ChannelData, index: number) => ({
        ...ch,
        keys: Array.isArray(ch.keys) ? ch.keys : [],
        priority: Number.isFinite(ch.priority) ? ch.priority : index + 1,
      }));
      if (section === "embedding") {
        loadedEmbeddingIdentityRef.current = embeddingIdentitySnapshot(normalized);
      }
      setChannels(normalized);
      const hm: Record<string, ChannelHealth> = {};
      for (const h of sec.health || []) hm[h.id] = h;
      setHealthMap(hm);
      setLoadError(null);
    } catch (e: any) {
      if (requestGeneration !== loadGenerationRef.current) return;
      setLoadError(e?.message || "Unable to load channels");
      toast.error("Failed to load channels: " + (e?.message || "Unknown error"));
    } finally {
      if (requestGeneration === loadGenerationRef.current) setLoading(false);
    }
  }, [section]);

  useEffect(() => { load(); }, [load]);

  const markEdited = () => {
    editGenerationRef.current += 1;
    onDirty?.(true);
  };

  const updateChannel = (idx: number, patch: Partial<ChannelData>) => {
    setChannels((prev) => prev.map((ch, i) => i === idx ? { ...ch, ...patch } : ch));
    const ch = channels[idx];
    const chId = ch?.id || `idx-${idx}`;
    if (section === "llm" && ("api_base" in patch || "model" in patch || "proxy" in patch || "keys" in patch)) {
      probeGenRef.current[chId] = (probeGenRef.current[chId] || 0) + 1;
      probeInFlightRef.current.delete(chId);
      setProbingReasoning((prev) => {
        if (!prev[chId]) return prev;
        return { ...prev, [chId]: false };
      });
      setReasoningProbes((prev) => {
        if (!(chId in prev)) return prev;
        const next = { ...prev };
        delete next[chId];
        return next;
      });
    }
    if (ch?.id) {
      lastEditedRef.current = ch.id;
      safeStorageSet(lastEditedKey, ch.id);
    }
    markEdited();
  };

  const addChannel = () => {
    const ch = { ...SECTION_DEFAULTS[section](), ...(section === "llm" ? modelDefaults.current : {}) };
    const localId = typeof crypto !== "undefined" && crypto.randomUUID
      ? `new-${crypto.randomUUID()}`
      : `new-${Date.now()}-${Math.random().toString(16).slice(2)}`;
    ch.id = localId;
    ch.priority = channels.length + 1;
    ch.name = `Channel ${channels.length + 1}`;
    if (section === "embedding") {
      ch.api_model = channels.find((item) => item.api_model)?.api_model || "";
    }
    setChannels((prev) => [...prev, ch].map((item, index) => ({ ...item, priority: index + 1 })));
    setExpanded((prev) => ({ ...prev, [localId]: true }));
    markEdited();
  };

  const removeChannel = (idx: number) => {
    const ch = channels[idx];
    const chId = ch?.id || `idx-${idx}`;
    if (
      testInFlightRef.current.has(chId) ||
      testing[chId] === "loading" ||
      probeInFlightRef.current.has(chId) ||
      probingReasoning[chId]
    ) return;
    const prevTimer = testTimersRef.current.get(chId);
    if (prevTimer) {
      clearTimeout(prevTimer);
      testTimersRef.current.delete(chId);
    }
    testGenRef.current[chId] = (testGenRef.current[chId] || 0) + 1;
    probeGenRef.current[chId] = (probeGenRef.current[chId] || 0) + 1;
    setTesting((prev) => {
      if (!(chId in prev)) return prev;
      const next = { ...prev };
      delete next[chId];
      return next;
    });
    setProbingReasoning((prev) => {
      if (!(chId in prev)) return prev;
      const next = { ...prev };
      delete next[chId];
      return next;
    });
    setReasoningProbes((prev) => {
      if (!(chId in prev)) return prev;
      const next = { ...prev };
      delete next[chId];
      return next;
    });
    setChannels((prev) => prev.filter((_, i) => i !== idx).map((item, i) => ({ ...item, priority: i + 1 })));
    markEdited();
  };

  const movePriority = (idx: number, dir: -1 | 1) => {
    const target = idx + dir;
    if (target < 0 || target >= channels.length) return;
    setChannels((prev) => {
      const next = [...prev];
      [next[idx], next[target]] = [next[target], next[idx]];
      return next.map((ch, i) => ({ ...ch, priority: i + 1 }));
    });
    markEdited();
  };

  const handleKeyChange = (chIdx: number, keyIdx: number, value: string) => {
    const ch = channels[chIdx];
    const keys = [...(ch.keys || [])];
    keys[keyIdx] = value;
    updateChannel(chIdx, { keys });
  };

  const addKey = (chIdx: number) => {
    const ch = channels[chIdx];
    updateChannel(chIdx, { keys: [...(ch.keys || []), ""] });
  };

  const removeKey = (chIdx: number, keyIdx: number) => {
    const ch = channels[chIdx];
    const keys = (ch.keys || []).filter((_: any, i: number) => i !== keyIdx);
    updateChannel(chIdx, { keys: keys.length ? keys : [""] });
  };

  const anyTesting = Object.values(testing).some((s) => s === "loading");
  const anyProbing = Object.values(probingReasoning).some(Boolean);

  const handleProbeReasoning = async (idx: number) => {
    const ch = channels[idx];
    if (!ch || section !== "llm") return;
    const chId = ch.id || `idx-${idx}`;
    if (probeInFlightRef.current.has(chId)) return;
    const gen = (probeGenRef.current[chId] || 0) + 1;
    probeGenRef.current[chId] = gen;
    probeInFlightRef.current.add(chId);
    setProbingReasoning((prev) => ({ ...prev, [chId]: true }));
    try {
      const testKeys = (ch.keys || []).map((k: string) => k.trim()).filter(Boolean);
      const testKey = testKeys.find((k: string) => !MASKED_KEY_RE.test(k)) ?? testKeys[0] ?? "";
      const res = await probeChannelReasoning({
        section: "llm",
        channel_id: ch.id || "",
        api_base: ch.api_base || "",
        api_key: testKey,
        keys: testKeys,
        api_model: ch.model || "",
        proxy: ch.proxy || "",
      });
      if (!mountedRef.current || probeGenRef.current[chId] !== gen) return;
      setReasoningProbes((prev) => ({ ...prev, [chId]: res }));
    } catch (e: any) {
      if (!mountedRef.current || probeGenRef.current[chId] !== gen) return;
      const detail = e?.message || "思考强度探测失败";
      setReasoningProbes((prev) => ({
        ...prev,
        [chId]: { status: "failed", values: [], requests: 0, detail },
      }));
      toast.error(detail);
    } finally {
      if (probeGenRef.current[chId] === gen) {
        probeInFlightRef.current.delete(chId);
        if (mountedRef.current) {
          setProbingReasoning((prev) => ({ ...prev, [chId]: false }));
        }
      }
    }
  };

  const handleTest = async (idx: number) => {
    const ch = channels[idx];
    if (!ch) return;
    const chId = ch.id || `idx-${idx}`;
    if (testInFlightRef.current.has(chId)) return;
    const prevTimer = testTimersRef.current.get(chId);
    if (prevTimer) {
      clearTimeout(prevTimer);
      testTimersRef.current.delete(chId);
    }
    const gen = (testGenRef.current[chId] || 0) + 1;
    testGenRef.current[chId] = gen;
    testInFlightRef.current.add(chId);
    setTesting((prev) => ({ ...prev, [chId]: "loading" }));
    try {
      const testKeys = (ch.keys || []).map((k: string) => k.trim()).filter(Boolean);
      const testKey = testKeys.find((k: string) => !MASKED_KEY_RE.test(k)) ?? testKeys[0] ?? "";
      const payload: any = { ...ch, api_key: testKey };
      const res = await testChannel(section, payload);
      if (!mountedRef.current || testGenRef.current[chId] !== gen) return;
      setTesting((prev) => ({ ...prev, [chId]: res.ok ? "ok" : "error" }));
      if (res.ok) {
        toast.success(res.message || `连接正常（维度: ${res.dimensions || "OK"}）`);
      } else {
        toast.error(res.error || "渠道探测失败");
      }
    } catch (e: any) {
      if (!mountedRef.current || testGenRef.current[chId] !== gen) return;
      setTesting((prev) => ({ ...prev, [chId]: "error" }));
      toast.error(e.message || "渠道探测失败");
    } finally {
      testInFlightRef.current.delete(chId);
    }
    if (!mountedRef.current || testGenRef.current[chId] !== gen) return;
    const timer = setTimeout(() => {
      testTimersRef.current.delete(chId);
      if (mountedRef.current && testGenRef.current[chId] === gen) {
        setTesting((prev) => ({ ...prev, [chId]: null }));
      }
    }, 3000);
    testTimersRef.current.set(chId, timer);
  };

  const performSave = async (snapshot: ChannelData[], saveGeneration: number, identityChanged: boolean) => {
    if (savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    try {
      const cleanChannels = snapshot.map((ch, index) => {
        const cleaned = { ...ch };
        cleaned.keys = (Array.isArray(cleaned.keys) ? cleaned.keys : [])
          .filter((k: unknown): k is string => typeof k === "string")
          .map((k: string) => k.trim())
          .filter(Boolean);
        cleaned.priority = index + 1;
        if (section === "llm") {
          if (cleaned.temperature === "") cleaned.temperature = null;
          const cw = cleaned.context_window === "" || cleaned.context_window == null ? Number.NaN : Number(cleaned.context_window);
          cleaned.context_window = Number.isFinite(cw) && cw > 0
            ? Math.trunc(cw)
            : Number(modelDefaults.current.context_window) || 1000000;
          const mot = cleaned.max_output_tokens === "" || cleaned.max_output_tokens == null ? Number.NaN : Number(cleaned.max_output_tokens);
          cleaned.max_output_tokens = Number.isFinite(mot) && mot > 0
            ? Math.trunc(mot)
            : Number(modelDefaults.current.max_output_tokens) || 128000;
        }
        if (cleaned.temperature !== "" && cleaned.temperature != null) {
          const temperature = Number(cleaned.temperature);
          cleaned.temperature = Number.isFinite(temperature) ? temperature : null;
        }
        return cleaned;
      });
      await saveChannelSection(section, cleanChannels);
      // A future server snapshot must never overwrite edits made while the
      // request was in flight. (The fieldset is disabled for normal UI edits,
      // but this also protects against parent-driven updates and hot reloads.)
      if (editGenerationRef.current !== saveGeneration) return;
      toast.success(
        identityChanged
          ? "渠道配置已保存，所有向量索引（含内置知识库）将在后台失效重建"
          : "渠道配置已保存",
      );
      onDirty?.(false);
      await load();
      onSaved?.();
    } catch (e: any) {
      toast.error("保存失败: " + e.message);
    } finally {
      savingRef.current = false;
      if (mountedRef.current) setSaving(false);
    }
  };

  const handleSave = async () => {
    if (
      loadError ||
      saving ||
      savingRef.current ||
      anyTesting ||
      anyProbing ||
      testInFlightRef.current.size > 0 ||
      probeInFlightRef.current.size > 0
    ) return;
    const saveGeneration = editGenerationRef.current;
    const snapshot = channels;
    const embeddingIdentityChanged =
      section === "embedding" &&
      loadedEmbeddingIdentityRef.current !== null &&
      embeddingIdentitySnapshot(snapshot) !== loadedEmbeddingIdentityRef.current;
    if (embeddingIdentityChanged) {
      setConfirmEmbeddingOpen(true);
      return;
    }
    await performSave(snapshot, saveGeneration, false);
  };

  const embeddingModel = section === "embedding" ? (channels.find((c) => c.api_model)?.api_model || "") : "";

  if (loading) {
    return <div className="p-6 text-center text-dim"><Loader2 className="animate-spin inline mr-2" size={16} />Loading channels...</div>;
  }

  if (loadError) {
    return (
      <div className="p-6 text-center text-dim text-sm">
        <p className="mb-3">Unable to load channel settings.</p>
        <Button variant="outline" size="sm" onClick={() => { setLoading(true); void load(); }}>
          <Loader2 size={13} className="mr-1" /> Retry
        </Button>
      </div>
    );
  }

  return (
    <fieldset disabled={saving} className="space-y-3 min-w-0">
      {section === "llm" && <p className="text-xs text-dim">所有训练使用同一模型配置。按顺序选择主模型与可兼容的备用渠道；完整内容在发送前检查容量，不按任务预先截短。</p>}
      {channels.length === 0 && (
        <div className="text-center py-6 text-dim text-sm">
          No channels configured. Add one to get started.
        </div>
      )}

      {channels.map((ch, idx) => {
        const chId = ch.id || `idx-${idx}`;
        const health = healthMap[ch.id];
        const isUnhealthy = !!(health && (!health.healthy || (health.error_count ?? 0) > 0));
        const isLastEdited = lastEditedRef.current === ch.id;
        // Smart default-expand: single channel / unhealthy / recently edited
        const autoOpen = channels.length === 1 || isUnhealthy || isLastEdited;
        const isOpen = expanded[chId] ?? autoOpen;
        const testState = testing[chId];
        const isProbingReasoning = !!probingReasoning[chId];
        const probeResult = reasoningProbes[chId] ?? null;
        const probeDisplay = probeResult ? getReasoningProbeDisplay(probeResult) : null;
        const fieldId = (name: string, keyIndex?: number) =>
          `channel-${section}-${idx}-${name}${keyIndex == null ? "" : `-${keyIndex}`}`;
        const nonEmptyKeyCount = (ch.keys || []).filter(
          (k: unknown): k is string => typeof k === "string" && k.trim().length > 0,
        ).length;

        return (
          <Card
            key={chId}
            className={cn(
              "transition-all duration-300",
              !ch.enabled && "opacity-50",
              isUnhealthy && "border-orange/40 shadow-[0_0_0_1px_rgba(253,203,110,0.15)]"
            )}
          >
            <div
              className="flex flex-wrap sm:flex-nowrap items-center gap-2 sm:gap-3 px-4 py-3 cursor-pointer select-none hover:bg-muted/30"
              onClick={() => !saving && setExpanded((prev) => ({ ...prev, [chId]: !isOpen }))}
              role="button"
              tabIndex={0}
              aria-expanded={isOpen}
              aria-label={`${isOpen ? "Collapse" : "Expand"} ${ch.name || `Channel ${idx + 1}`}`}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  if (!saving) setExpanded((prev) => ({ ...prev, [chId]: !isOpen }));
                }
              }}
            >
              {isOpen ? <ChevronDown size={14} className="text-dim shrink-0" /> : <ChevronRight size={14} className="text-dim shrink-0" />}
              <HealthDot health={health} />
              <span className="font-medium text-sm flex-1 min-w-0 truncate">{ch.name || `Channel ${idx + 1}`}</span>
              {(ch.model || ch.api_model) && <Badge variant="secondary" className="text-[10px] max-w-[150px] sm:max-w-[220px] truncate">{ch.model || ch.api_model}</Badge>}
              <Badge variant="outline" className="text-[10px] shrink-0">P{ch.priority}</Badge>
              <span className="text-[10px] text-dim shrink-0">{nonEmptyKeyCount} key{nonEmptyKeyCount !== 1 ? "s" : ""}</span>
            </div>

            {isOpen && (
              <CardContent className="px-4 sm:px-6 pt-0 pb-4 space-y-3">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                      <Label htmlFor={fieldId("name")} className="text-xs">Name</Label>
                      <Input id={fieldId("name")} name={fieldId("name")} autoComplete="off" value={ch.name} onChange={(e) => updateChannel(idx, { name: e.target.value })} placeholder="My Channel" className="h-8 text-sm" />
                  </div>
                  <div className="flex items-end gap-1">
                    <div className="flex-1">
                      <Label className="text-xs">Enabled</Label>
                      <Button
                        variant={ch.enabled ? "default" : "outline"}
                        size="sm"
                        className="w-full h-8 text-xs"
                        onClick={() => updateChannel(idx, { enabled: !ch.enabled })}
                        aria-pressed={!!ch.enabled}
                      >
                        {ch.enabled ? "Enabled" : "Disabled"}
                      </Button>
                    </div>
                    <div className="flex gap-0.5">
                      <Button aria-label="Move channel up" variant="ghost" size="sm" className="h-8 w-8 p-0" onClick={(e) => { e.stopPropagation(); movePriority(idx, -1); }} disabled={idx === 0}>
                        <ArrowUp size={14} />
                        <span className="sr-only">Move channel up</span>
                      </Button>
                      <Button aria-label="Move channel down" variant="ghost" size="sm" className="h-8 w-8 p-0" onClick={(e) => { e.stopPropagation(); movePriority(idx, 1); }} disabled={idx === channels.length - 1}>
                        <ArrowDown size={14} />
                        <span className="sr-only">Move channel down</span>
                      </Button>
                    </div>
                  </div>
                </div>

                <div>
                  <Label htmlFor={fieldId("api-base")} className="text-xs">API Base URL</Label>
                  <Input id={fieldId("api-base")} name={fieldId("api-base")} type="url" inputMode="url" value={ch.api_base || ""} onChange={(e) => updateChannel(idx, { api_base: e.target.value })} placeholder="https://api.openai.com/v1" className="h-8 text-sm" />
                </div>

                <div>
                  <Label htmlFor={fieldId("proxy")} className="text-xs">Proxy URL <span className="text-dim font-normal">(optional)</span></Label>
                  <Input id={fieldId("proxy")} name={fieldId("proxy")} type="url" inputMode="url" value={ch.proxy || ""} onChange={(e) => updateChannel(idx, { proxy: e.target.value })} placeholder="http://127.0.0.1:7890 or http://user:pass@host:port" className="h-8 text-sm" />
                </div>

                <div>
                  <div className="flex items-center justify-between mb-1">
                    <Label className="text-xs flex items-center gap-1"><KeyRound size={12} /> API Keys</Label>
                    <Button variant="ghost" size="sm" className="h-6 text-xs px-2" onClick={() => addKey(idx)}>
                      <Plus size={12} className="mr-1" /> Add Key
                    </Button>
                  </div>
                  <div className="space-y-1.5">
                    {(ch.keys || [""]).map((key: string, ki: number) => (
                      <div key={ki} className="flex gap-1.5">
                        <div className="flex-1">
                          <SecretInput
                            id={fieldId("api-key", ki)}
                            ariaLabel={`API key ${ki + 1}`}
                            value={key}
                            onChange={(v) => handleKeyChange(idx, ki, v)}
                            placeholder="sk-..."
                          />
                        </div>
                        {(ch.keys || []).length > 1 && (
                          <Button aria-label={`Remove API key ${ki + 1}`} variant="ghost" size="sm" className="h-9 w-9 p-0 text-dim hover:text-red" onClick={() => removeKey(idx, ki)}>
                            <Trash2 size={14} />
                            <span className="sr-only">Remove API key {ki + 1}</span>
                          </Button>
                        )}
                      </div>
                    ))}
                  </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  {section === "embedding" ? (
                    <div>
                      <Label htmlFor={fieldId("model")} className="text-xs flex items-center gap-1">
                        Model
                        {idx > 0 && embeddingModel && <Lock size={10} className="text-dim" />}
                      </Label>
                      {idx === 0 ? (
                        <Input
                          value={ch.api_model || ""}
                          onChange={(e) => {
                            const model = e.target.value;
                            setChannels((prev) => prev.map((c) => ({
                              ...c,
                              api_model: model,
                            })));
                            markEdited();
                          }}
                          placeholder="Qwen3-Embedding-8B"
                          id={fieldId("model")}
                          name={fieldId("model")}
                          className="h-8 text-sm"
                        />
                      ) : (
                        <Input id={fieldId("model")} name={fieldId("model")} value={embeddingModel} disabled className="h-8 text-sm opacity-60" />
                      )}
                      {idx === 0 && channels.length > 1 && (
                        <p className="text-[10px] text-dim mt-1 flex items-center gap-1">
                          <AlertTriangle size={10} /> Model synced across all channels
                        </p>
                      )}
                      {ch.backend !== "local" && <details className="mt-2 space-y-2">
                        <summary className="cursor-pointer text-xs text-dim">跨端点镜像（可选）</summary>
                        <p className="text-xs text-dim">默认只在同一端点、同一模型间切换。只有确认模型版本及向量生成方式相同，才为主备端点填写同一空间标识和预期维度；同名或同维并不代表兼容。</p>
                        <Label htmlFor={fieldId("vector-space")}>向量空间标识</Label>
                        <Input id={fieldId("vector-space")} maxLength={128} value={ch.vector_space || ""} onChange={e => updateChannel(idx, { vector_space: e.target.value })} />
                        <Label htmlFor={fieldId("expected-dimensions")}>预期向量维度</Label>
                        <Input id={fieldId("expected-dimensions")} type="number" min={1} step={1} value={ch.expected_dimensions ?? ""} onChange={e => updateChannel(idx, { expected_dimensions: e.target.value === "" ? null : Number(e.target.value) })} />
                      </details>}
                    </div>
                  ) : section === "reranker" ? (
                    <div>
                      <Label htmlFor={fieldId("model")} className="text-xs">Model</Label>
                      <Input id={fieldId("model")} name={fieldId("model")} value={ch.api_model || ""} onChange={(e) => updateChannel(idx, { api_model: e.target.value })} placeholder="Qwen3-Reranker-8B" className="h-8 text-sm" />
                    </div>
                  ) : (
                    <div>
                      <Label htmlFor={fieldId("model")} className="text-xs">Model</Label>
                      <Input id={fieldId("model")} name={fieldId("model")} value={ch.model || ""} onChange={(e) => updateChannel(idx, { model: e.target.value })} placeholder="gpt-4o" className="h-8 text-sm" />
                    </div>
                  )}
                </div>

                {section === "llm" && <>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                      <Label htmlFor={fieldId("context-window")} className="text-xs">上下文容量（tokens）</Label>
                      <Input
                        id={fieldId("context-window")}
                        type="number"
                        min={1}
                        step={1000}
                        value={ch.context_window === "" ? "" : (ch.context_window ?? modelDefaults.current.context_window)}
                        onChange={event =>
                          updateChannel(idx, {
                            context_window: event.target.value === "" ? "" : Number(event.target.value),
                          })
                        }
                        className="h-8 text-sm"
                      />
                    </div>
                    <div>
                      <Label htmlFor={fieldId("max-output")} className="text-xs">最大输出（tokens）</Label>
                      <Input
                        id={fieldId("max-output")}
                        type="number"
                        min={1}
                        step={1000}
                        value={ch.max_output_tokens === "" ? "" : (ch.max_output_tokens ?? modelDefaults.current.max_output_tokens)}
                        onChange={event =>
                          updateChannel(idx, {
                            max_output_tokens: event.target.value === "" ? "" : Number(event.target.value),
                          })
                        }
                        className="h-8 text-sm"
                      />
                    </div>
                  </div>
                  <p className="text-[11px] text-dim">新模型默认 1M / 128K，按供应商实际能力填写。这两个容量用于本地预算，不作为请求参数发送。</p>
                  <Button type="button" variant="outline" size="sm" onClick={() => updateChannel(idx, { context_window: modelDefaults.current.context_window, max_output_tokens: modelDefaults.current.max_output_tokens })}>采用 1M / 128K 能力配置</Button>
                  <details className="space-y-3">
                    <summary className="cursor-pointer text-xs text-dim">供应商可选参数与能力</summary>
                    <div className="mt-3">
                      <Label htmlFor={fieldId("provider-max-tokens")} className="text-xs">发送给供应商的输出上限（tokens，可留空）</Label>
                      <Input id={fieldId("provider-max-tokens")} type="number" min={1} max={typeof ch.max_output_tokens === "number" ? ch.max_output_tokens : undefined} value={ch.provider_max_tokens ?? ""} placeholder="留空使用供应商默认值" onChange={event => updateChannel(idx, { provider_max_tokens: event.target.value === "" ? null : Number(event.target.value) })} className="h-8 text-sm" />
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3">
                      <div>
                        <Label htmlFor={fieldId("temperature")} className="text-xs">Temperature（可留空）</Label>
                        <Input id={fieldId("temperature")} type="number" min={0} max={2} step={0.1} value={ch.temperature ?? ""} placeholder="供应商默认" onChange={event => updateChannel(idx, { temperature: event.target.value === "" ? null : Number(event.target.value) })} className="h-8 text-sm" />
                      </div>
                      <div>
                        <Label htmlFor={fieldId("reasoning-effort")} className="text-xs">Reasoning effort（可留空）</Label>
                        <Input id={fieldId("reasoning-effort")} value={ch.reasoning_effort || ""} placeholder="供应商支持的值" onChange={event => updateChannel(idx, { reasoning_effort: event.target.value })} className="h-8 text-sm" />
                      </div>
                    </div>
                    <p className="text-[10px] text-dim mt-1">留空不发送额外参数；按供应商文档填写，不对任务强制指定思考档位。</p>
                    <fieldset className="mt-3 space-y-2">
                      <legend className="text-xs">渠道能力（由管理员确认）</legend>
                      <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={ch.capabilities != null} onChange={event => updateChannel(idx, { capabilities: event.target.checked ? ["text"] : null })} />按已确认能力筛选</label>
                      {ch.capabilities != null && <div className="flex flex-wrap gap-3">{[["tools", "工具调用"], ["vision", "图片输入"], ["json_schema", "结构化输出"]].map(([value, label]) => <label key={value} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={ch.capabilities.includes(value)} onChange={event => updateChannel(idx, { capabilities: event.target.checked ? [...ch.capabilities, value] : ch.capabilities.filter((item: string) => item !== value) })} />{label}</label>)}</div>}
                    </fieldset>
                  </details>
                </>}

                <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-border/50">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="text-xs text-red hover:bg-red/10"
                    onClick={() => removeChannel(idx)}
                    disabled={testState === "loading" || isProbingReasoning}
                  >
                    <Trash2 size={13} className="mr-1" /> Remove
                  </Button>
                  <div className="flex items-center gap-1.5">
                    {section === "llm" && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        className="text-xs h-7"
                        onClick={() => handleProbeReasoning(idx)}
                        disabled={isProbingReasoning}
                        title="通过负对照探测网关是否真实支持 reasoning_effort"
                      >
                        {isProbingReasoning ? (
                          <Loader2 size={13} className="mr-1 animate-spin" />
                        ) : (
                          <Sparkles size={13} className="mr-1" />
                        )}
                        探测思考
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="text-xs h-7"
                      onClick={() => handleTest(idx)}
                      disabled={testState === "loading"}
                    >
                      {testState === "loading" ? <Loader2 size={13} className="mr-1 animate-spin" /> :
                       testState === "ok" ? <CheckCircle2 size={13} className="mr-1 text-green" /> :
                       testState === "error" ? <XCircle size={13} className="mr-1 text-red" /> :
                       <FlaskConical size={13} className="mr-1" />}
                      Test
                    </Button>
                  </div>
                </div>
                {section === "llm" && probeResult && probeDisplay && (
                  <div className="flex flex-wrap items-center gap-2 text-[11px] pt-1">
                    <Badge variant="outline" className={cn("text-[10px] font-medium", probeDisplay.className)}>
                      {probeDisplay.label}
                    </Badge>
                    <span className="text-dim break-all">
                      {probeResult.detail}
                      {probeResult.requests > 0 ? `（${probeResult.requests} 次请求）` : ""}
                    </span>
                  </div>
                )}
              </CardContent>
            )}
          </Card>
        );
      })}

      <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
        <Button variant="outline" size="sm" className="text-xs" onClick={addChannel}>
          <Plus size={14} className="mr-1" /> Add Channel
        </Button>
        <Button size="sm" className="text-xs" onClick={handleSave} disabled={saving || anyTesting || anyProbing}>
          {saving ? <Loader2 size={13} className="mr-1 animate-spin" /> : null}
          Save {section.toUpperCase()} Channels
        </Button>
      </div>

      {confirmEmbeddingOpen && typeof document !== "undefined" && createPortal(
        <div
          className="sig-root fixed inset-0 z-[100] flex items-center justify-center p-4"
          style={{ background: "var(--sig-overlay)" }}
          onClick={() => { if (!saving) setConfirmEmbeddingOpen(false); }}
        >
          <Card
            role="dialog"
            aria-modal="true"
            aria-labelledby="embedding-confirm-title"
            className="w-full max-w-md animate-fade-in"
            onClick={(e) => e.stopPropagation()}
          >
            <CardContent className="p-5 space-y-4">
              <div className="flex items-start gap-2.5">
                <AlertTriangle size={18} className="text-orange shrink-0 mt-0.5" />
                <div className="space-y-1.5">
                  <h3 id="embedding-confirm-title" className="text-sm font-semibold">
                    确认更改 Embedding 渠道配置？
                  </h3>
                  <p className="text-xs text-dim leading-relaxed">
                    切换 Embedding 模型、接口地址或后端会使所有向量索引失效并触发重建（包括所有用户共用的内置知识库），期间检索会暂时降级为关键词检索。确定继续保存？
                  </p>
                </div>
              </div>
              <div className="flex justify-end gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={saving}
                  onClick={() => setConfirmEmbeddingOpen(false)}
                >
                  取消
                </Button>
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  disabled={saving}
                  onClick={() => {
                    const saveGeneration = editGenerationRef.current;
                    const snapshot = channels;
                    setConfirmEmbeddingOpen(false);
                    void performSave(snapshot, saveGeneration, true);
                  }}
                >
                  确认保存
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>,
        document.body,
      )}
    </fieldset>
  );
}
