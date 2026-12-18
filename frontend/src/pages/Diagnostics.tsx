import AssessmentExperiments from "../components/AssessmentExperiments";
import { useState, useEffect, useCallback, useRef } from "react";
import { createPortal } from "react-dom";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import {
  Activity, AlertTriangle, RefreshCw, Search, Trash2, Wrench,
  Database, HardDrive, Cpu, Copy, ChevronDown, ChevronUp, Layers, Coins, ServerCog,
} from "lucide-react";
import {
  fetchDiagnosticsSummary, fetchDiagnosticsErrors, clearDiagnosticsErrors,
  fetchRebuilds, runMaintenance, optimizeVectorStore, rebuildSharedSeed, fetchVersion,
  type DiagnosticsSummary, type DiagnosticsErrorItem, type DiagnosticsErrorStats,
  type LlmUsageSummary,
  type RebuildItem,
} from "../api/diagnostics";
import { useAuth } from "../contexts/AuthContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";

function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "—";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null) return "—";
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d) return `${d}天 ${h}小时`;
  if (h) return `${h}小时 ${m}分`;
  return `${m}分`;
}

/** A metric tile. `tone` marks a value that needs attention rather than decorating. */
function Stat({
  label, value, hint, tone = "normal",
}: {
  label: string;
  value: React.ReactNode;
  hint?: string;
  tone?: "normal" | "warn" | "danger";
}) {
  const color =
    tone === "danger" ? "var(--sig-danger)"
    : tone === "warn" ? "var(--sig-accent)"
    : undefined;
  return (
    <div className="sig-card p-3">
      <div className="sig-kicker text-[10px] mb-1">{label}</div>
      <div className="text-lg font-bold tabular-nums" style={color ? { color } : undefined}>
        {value}
      </div>
      {hint && <div className="text-[11px] text-dim mt-0.5 leading-snug break-words line-clamp-2">{hint}</div>}
    </div>
  );
}

function SectionError({ error }: { error: string }) {
  return (
    <div className="sig-card p-3 text-xs" style={{ color: "var(--sig-danger)" }}>
      本节采集失败：{error}
    </div>
  );
}

function CopyButton({ text, label = "复制" }: { text: string; label?: string }) {
  return (
    <button
      className="sig-btn sig-btn-ghost text-[11px] px-1.5 py-0.5 gap-1"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          toast.success("已复制");
        } catch {
          toast.error("复制失败，请手动选择");
        }
      }}
    >
      <Copy size={11} />{label}
    </button>
  );
}

function ErrorRow({ item }: { item: DiagnosticsErrorItem }) {
  const [open, setOpen] = useState(false);
  const isError = item.level === "ERROR" || item.level === "CRITICAL";
  return (
    <div className="sig-card overflow-hidden">
      <button
        className="w-full text-left p-3 flex items-start gap-3 hover:bg-[color-mix(in_srgb,var(--sig-fg)_4%,transparent)]"
        onClick={() => setOpen((v) => !v)}
      >
        <span
          className="mt-0.5 shrink-0 text-[10px] font-bold px-1.5 py-0.5 rounded"
          style={{
            color: isError ? "var(--sig-danger)" : "var(--sig-accent)",
            background: `color-mix(in srgb, ${isError ? "var(--sig-danger)" : "var(--sig-accent)"} 12%, transparent)`,
          }}
        >
          {item.level}
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-xs break-words">{item.message}</div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 mt-1.5 text-[11px] text-dim">
            <span className="tabular-nums">{item.ts_iso}</span>
            {item.request_id && (
              <span className="font-mono">id {item.request_id}</span>
            )}
            {item.route && <span className="truncate max-w-[240px]">{item.method} {item.route}</span>}
            {item.stage && <Badge variant="outline" className="text-[10px] py-0">{item.stage}</Badge>}
            {item.error_type && <span>{item.error_type}</span>}
            {item.status != null && <span>HTTP {item.status}</span>}
          </div>
        </div>
        <span className="shrink-0 text-dim mt-0.5">
          {open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
        </span>
      </button>
      {open && (
        <div className="border-t border-border p-3 space-y-2">
          <div className="flex items-center gap-2 flex-wrap">
            {item.request_id && <CopyButton text={item.request_id} label="复制诊断号" />}
            {item.traceback_tail && (
              <CopyButton text={item.traceback_tail} label="复制堆栈" />
            )}
            {item.logger_name && (
              <span className="text-[11px] text-dim">logger: {item.logger_name}</span>
            )}
            {item.user_id && (
              <span className="text-[11px] text-dim">user: {item.user_id}</span>
            )}
          </div>
          {item.traceback_tail ? (
            <pre className="text-[11px] leading-relaxed overflow-x-auto p-2 rounded bg-[color-mix(in_srgb,var(--sig-fg)_5%,transparent)] whitespace-pre">
              {item.traceback_tail}
            </pre>
          ) : (
            <div className="text-[11px] text-dim">
              这条记录没有堆栈（来自一条 warning 日志，而非未捕获异常）。
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default function Diagnostics() {
  const { user } = useAuth();
  const isOwner = !!user?.is_owner;
  const [searchParams, setSearchParams] = useSearchParams();
  const urlRequestId = (searchParams.get("request_id") ?? "").trim();
  const [summary, setSummary] = useState<DiagnosticsSummary | null>(null);
  const [errors, setErrors] = useState<DiagnosticsErrorItem[]>([]);
  const [rebuilds, setRebuilds] = useState<RebuildItem[]>([]);
  const [build, setBuild] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [requestIdQuery, setRequestIdQuery] = useState(urlRequestId);
  const [levelFilter, setLevelFilter] = useState("");
  const [appliedFilters, setAppliedFilters] = useState({ requestId: urlRequestId, level: "" });
  const [searching, setSearching] = useState(false);
  const [selectedSeedTopic, setSelectedSeedTopic] = useState("");
  const [confirmSeedOpen, setConfirmSeedOpen] = useState(false);
  // Keep draft controls independent from the filters used by the last query.
  // Typing in either control must not reload the whole diagnostics page.
  const appliedFiltersRef = useRef({ requestId: urlRequestId, level: "" });
  const loadGenerationRef = useRef(0);
  const errorGenerationRef = useRef(0);
  const errorsSectionRef = useRef<HTMLDivElement | null>(null);
  const lastHandledUrlRequestIdRef = useRef(urlRequestId);

  const loadAll = useCallback(async () => {
    const loadGeneration = ++loadGenerationRef.current;
    const errorGeneration = ++errorGenerationRef.current;
    const { requestId, level } = appliedFiltersRef.current;
    setLoading(true);
    setSearching(false);
    // Settled rather than all: a single failing section must not blank the page —
    // the operator opens this precisely when something is broken.
    const [s, e, r] = await Promise.allSettled([
      fetchDiagnosticsSummary(),
      fetchDiagnosticsErrors({ requestId: requestId || undefined, level: level || undefined, limit: 50 }),
      fetchRebuilds(),
    ]);
    // A later full refresh owns the page-level state. An error-only search may
    // supersede just the errors response while this refresh is still running.
    if (loadGeneration !== loadGenerationRef.current) return;
    if (s.status === "fulfilled") setSummary(s.value);
    else toast.error(`健康快照加载失败：${(s.reason as Error)?.message ?? s.reason}`);
    if (errorGeneration === errorGenerationRef.current && e.status === "fulfilled") {
      setErrors(e.value.items);
    }
    if (r.status === "fulfilled") setRebuilds(r.value.items);
    setLoading(false);
  }, []);

  // /version needs no auth and answers even when the owner-only summary does not,
  // so it is the more reliable source for "which build am I actually looking at".
  useEffect(() => {
    let cancelled = false;
    fetchVersion()
      .then((v) => { if (!cancelled) setBuild(v.git_sha); })
      .catch(() => { /* the summary's git_sha is the fallback */ });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (isOwner) loadAll();
    else setLoading(false);
  }, [loadAll, isOwner]);

  const searchErrors = useCallback(async (filters?: { requestId?: string; level?: string }) => {
    const nextFilters = {
      requestId: filters?.requestId ?? requestIdQuery,
      level: filters?.level ?? levelFilter,
    };
    appliedFiltersRef.current = nextFilters;
    setAppliedFilters(nextFilters);
    const generation = ++errorGenerationRef.current;
    setSearching(true);
    try {
      const data = await fetchDiagnosticsErrors({
        requestId: nextFilters.requestId || undefined,
        level: nextFilters.level || undefined,
        limit: 50,
      });
      if (generation !== errorGenerationRef.current) return;
      setErrors(data.items);
      if (nextFilters.requestId && data.items.length === 0) {
        toast.info("该诊断号没有对应的后端错误记录（可能是前端错误，或已被环形缓冲淘汰）");
      }
    } catch (err) {
      if (generation === errorGenerationRef.current) {
        toast.error((err as Error).message);
      }
    } finally {
      if (generation === errorGenerationRef.current) setSearching(false);
    }
  }, [requestIdQuery, levelFilter]);

  const clearFilters = useCallback(() => {
    setRequestIdQuery("");
    setLevelFilter("");
    if (searchParams.has("request_id")) {
      const next = new URLSearchParams(searchParams);
      next.delete("request_id");
      setSearchParams(next, { replace: true });
    }
    void searchErrors({ requestId: "", level: "" });
  }, [searchErrors, searchParams, setSearchParams]);

  useEffect(() => {
    if (!isOwner) return;
    if (urlRequestId === lastHandledUrlRequestIdRef.current) return;
    lastHandledUrlRequestIdRef.current = urlRequestId;
    setRequestIdQuery(urlRequestId);
    setLevelFilter("");
    void searchErrors({ requestId: urlRequestId, level: "" });
  }, [isOwner, searchErrors, urlRequestId]);

  useEffect(() => {
    if (!loading && urlRequestId && errorsSectionRef.current) {
      errorsSectionRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [loading, urlRequestId]);

  const act = useCallback(async (name: string, fn: () => Promise<any>, done: (r: any) => string) => {
    setBusy(name);
    try {
      toast.success(done(await fn()));
      await loadAll();
    } catch (err) {
      toast.error((err as Error).message);
    } finally {
      setBusy("");
    }
  }, [loadAll]);

  const proc = summary?.process ?? {};
  const mem = proc.memory ?? {};
  const disk = summary?.disk ?? {};
  const db = summary?.database ?? {};
  const queue = summary?.embedding_queue ?? {};
  const cache = summary?.cache ?? {};
  const vector = summary?.vector_store ?? {};
  const usage = (summary?.llm_usage ?? {}) as Partial<LlmUsageSummary> & { error?: string };
  const errStats = (summary?.errors ?? {}) as Partial<DiagnosticsErrorStats> & { error?: string };
  const sharedSeed = summary?.shared_seed;
  const lexicalCache = summary?.lexical_cache;
  const embeddingRuntime = summary?.embedding_runtime;
  const indexCache = summary?.index_cache;
  const aiRuntime = summary?.ai_runtime;
  const hasRetrievalHealth = Boolean(sharedSeed || lexicalCache || embeddingRuntime || indexCache);
  const needsOptimization: string[] = vector.needs_optimization ?? [];
  const failedRebuilds = rebuilds.filter((r) => r.status === "failed");
  const gitSha = build || proc.git_sha;

  // Every endpoint on this page is require_owner, so a non-owner would only
  // collect 403 toasts. The route is reachable directly (and ErrorBoundary links
  // here whenever it has a request id), so say so instead of firing the requests.
  if (!isOwner) {
    return (
      <div className="sig-page flex-1 overflow-y-auto min-h-0 px-4 py-5 pb-28 md:px-6 md:py-10 md:pb-10 max-w-5xl mx-auto w-full">
        <div className="sig-kicker mb-2">// 运维诊断 / DIAGNOSTICS</div>
        <h1 className="sig-display text-2xl md:text-[28px] mb-5">
          运维诊断<span className="sig-accent-c">.</span>
        </h1>
        <div className="sig-card p-6 text-sm text-dim space-y-2">
          <div className="text-text font-bold">此页面仅站点所有者可见</div>
          <p>
            运维诊断会暴露渠道拓扑、断路器状态与后端错误堆栈，因此后端接口全部限定
            owner 账号。如果你是从报错卡片跳转过来的，请把「诊断号」发给站点所有者，
            由其代为查询对应的后端堆栈。
          </p>
          <div className="pt-2">
            <Link to="/" className="text-primary hover:underline">返回首页</Link>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="sig-page flex-1 overflow-y-auto min-h-0 px-4 py-5 pb-28 md:px-6 md:py-10 md:pb-10 max-w-5xl mx-auto w-full">
      <div className="sig-kicker mb-2">// 运维诊断 / DIAGNOSTICS</div>
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <h1 className="sig-display text-2xl md:text-[28px]">
          运维诊断<span className="sig-accent-c">.</span>
        </h1>
        <div className="flex items-center gap-2">
          <span className="text-[11px] text-dim font-mono">
            {gitSha ? `build ${String(gitSha).slice(0, 8)}` : ""}
          </span>
          <Button variant="outline" size="sm" onClick={loadAll} disabled={loading}>
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
            刷新
          </Button>
        </div>
      </div>
      <div className="sig-hr my-5" />

      <AssessmentExperiments />
      {/* ── 需要关注 ── */}
      {(failedRebuilds.length > 0 || needsOptimization.length > 0) && (
        <div className="mb-6 space-y-2">
          {failedRebuilds.length > 0 && (
            <div className="sig-card p-3 flex items-start gap-2 text-xs"
                 style={{ borderColor: "color-mix(in srgb, var(--sig-danger) 45%, transparent)" }}>
              <AlertTriangle size={14} className="mt-0.5 shrink-0" style={{ color: "var(--sig-danger)" }} />
              <div>
                <b>{failedRebuilds.length} 个知识库索引重建已达重试上限</b>
                <div className="text-dim mt-1">
                  这些 topic 检索会返回空上下文。展开下方「索引重建」查看失败原因。
                </div>
              </div>
            </div>
          )}
          {needsOptimization.length > 0 && (
            <div className="sig-card p-3 flex flex-wrap sm:flex-nowrap items-start gap-2 text-xs">
              <Layers size={14} className="mt-0.5 shrink-0" style={{ color: "var(--sig-accent)" }} />
              <div className="flex-1 min-w-0 basis-[calc(100%-24px)] sm:basis-auto">
                <b>{needsOptimization.length} 个 Qdrant collection 仍是 RAM 常驻</b>
                <div className="text-dim mt-1">
                  这些 collection 建于低内存画像启用之前，向量与 HNSW 图仍占内存。
                  点右侧按钮下发 on_disk + int8 量化（Qdrant 会在后台重整分片，占用 CPU）。
                </div>
              </div>
              <Button
                variant="outline" size="sm" disabled={busy !== ""}
                className="ml-auto sm:ml-0"
                onClick={() => act("optimize", optimizeVectorStore,
                  (r) => `已优化 ${r.changed} 个 collection`)}
              >
                优化
              </Button>
            </div>
          )}
        </div>
      )}

      {/* ── 概览 ── */}
      <div className="flex items-center gap-2 mb-3">
        <Activity size={15} />
        <h2 className="font-bold text-sm">运行概览</h2>
      </div>
      {loading && !summary ? (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
          {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-[72px]" />)}
        </div>
      ) : (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
          <Stat label="运行时长" value={formatDuration(proc.uptime_seconds)}
                hint={`env ${proc.app_env ?? "—"} · 日志 ${proc.log_format ?? "—"}`} />
          <Stat
            label="进程内存"
            value={mem.rss_mb != null ? `${mem.rss_mb} MB` : "—"}
            hint={mem.limit_mb != null ? `上限 ${mem.limit_mb} MB · ${mem.used_pct}%` : "非 Linux 环境不可读"}
            tone={mem.used_pct != null && mem.used_pct > 85 ? "danger" : mem.used_pct != null && mem.used_pct > 70 ? "warn" : "normal"}
          />
          <Stat
            label="磁盘剩余"
            value={formatBytes(disk.free_bytes)}
            hint={disk.used_pct != null ? `已用 ${disk.used_pct}%` : undefined}
            tone={disk.used_pct != null && disk.used_pct > 90 ? "danger" : disk.used_pct != null && disk.used_pct > 80 ? "warn" : "normal"}
          />
          <Stat
            label="1 小时内错误"
            value={errStats.in_window ?? 0}
            hint={`缓冲 ${errStats.buffered ?? 0}/${errStats.capacity ?? 0} · 累计 ${errStats.observed_total ?? 0}`}
            tone={(errStats.in_window ?? 0) > 20 ? "danger" : (errStats.in_window ?? 0) > 0 ? "warn" : "normal"}
          />
          <Stat
            label="embedding 队列"
            value={queue.pending ?? queue.queue_size ?? 0}
            hint={`完成 ${queue.completed ?? 0} · 失败 ${queue.failed ?? 0}`}
            tone={(queue.failed ?? 0) > 0 ? "warn" : "normal"}
          />
          <Stat label="缓存后端" value={cache.backend ?? "—"}
                hint={`命中 ${cache.hits ?? 0} · 未命中 ${cache.misses ?? 0}`} />
          <Stat
            label="向量后端"
            value={vector.backend ?? "—"}
            hint={vector.backend === "qdrant"
              ? (vector.reachable ? `${(vector.collections ?? []).length} collections` : "连接失败")
              : "本地 numpy"}
            tone={vector.backend === "qdrant" && vector.reachable === false ? "danger" : "normal"}
          />
          <Stat
            label="索引重建待办"
            value={summary?.rebuilds?.pending ?? 0}
            hint={`失败 ${summary?.rebuilds?.failed ?? 0}`}
            tone={(summary?.rebuilds?.failed ?? 0) > 0 ? "danger" : "normal"}
          />
        </div>
      )}

      {/* ── 检索与共享种子健康 ── */}
      {hasRetrievalHealth && (
        <section aria-label="检索与共享种子健康" className="mb-8 space-y-4">
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <div className="flex items-center gap-2">
              <ServerCog size={15} />
              <h2 className="font-bold text-sm">检索与共享种子健康</h2>
            </div>
            {sharedSeed && !sharedSeed.error && (
              <div className="flex items-center gap-2 flex-wrap w-full sm:w-auto">
                {(sharedSeed.collections ?? []).length > 0 && (
                  <select
                    aria-label="选择要重建的内置领域"
                    className="sig-input py-0 w-full sm:w-auto text-base sm:text-xs h-9 sm:h-8 px-2.5"
                    value={selectedSeedTopic}
                    onChange={(e) => setSelectedSeedTopic(e.target.value)}
                    disabled={busy !== ""}
                  >
                    <option value="">全部内置领域</option>
                    {(sharedSeed.collections ?? []).map((col) => (
                      <option key={col.name} value={col.topic_dir}>
                        {col.topic_dir} ({col.points})
                      </option>
                    ))}
                  </select>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy !== ""}
                  onClick={() => setConfirmSeedOpen(true)}
                >
                  <RefreshCw size={13} className={busy === "rebuild-seed" ? "animate-spin" : ""} />
                  重建内置知识库索引
                </Button>
              </div>
            )}
          </div>

          {sharedSeed && (
            sharedSeed.error ? <SectionError error={sharedSeed.error} /> : (
              <div className="space-y-2">
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <Stat
                    label="共享用户 / 老用户"
                    value={`${sharedSeed.shared_users ?? 0} / ${sharedSeed.legacy_users ?? 0}`}
                    hint="共享种子租户与私有副本租户"
                  />
                  <Stat
                    label="共享内置集合"
                    value={(sharedSeed.collections ?? []).length}
                    hint="Qdrant kb_seed_* 集合"
                  />
                  <Stat
                    label="共享语料缓存"
                    value={formatBytes(sharedSeed.corpus_cache_bytes)}
                    hint="共享语料常驻内存估算"
                  />
                  <Stat
                    label="进程内索引缓存"
                    value={indexCache?.error ? "异常" : (indexCache?.cached ?? "—")}
                    hint={aiRuntime && !aiRuntime.error
                      ? `LLM 活跃 ${aiRuntime.active_model_calls ?? 0}/${aiRuntime.model_limit ?? "—"}`
                      : "LlamaIndex LRU"}
                    tone={indexCache?.error ? "warn" : "normal"}
                  />
                </div>
                {(sharedSeed.collections ?? []).length > 0 && (
                  <div className="sig-card p-3">
                    <div className="sig-kicker text-[10px] mb-2">共享种子集合明细</div>
                    <div className="space-y-1.5">
                      {(sharedSeed.collections ?? []).map((col) => (
                        <div key={col.name} className="flex flex-wrap sm:flex-nowrap items-center justify-between gap-x-3 gap-y-1 text-xs">
                          <div className="flex items-center gap-2 min-w-0">
                            <Badge variant="outline" className="text-[10px] py-0 shrink-0">共享内置</Badge>
                            <span className="font-medium shrink-0">{col.topic_dir}</span>
                            <span className="font-mono text-[11px] text-dim truncate">{col.name}</span>
                          </div>
                          <span className="tabular-nums text-dim shrink-0">
                            {(col.points ?? 0).toLocaleString()} 点
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )
          )}

          {indexCache?.error && <SectionError error={indexCache.error} />}

          {lexicalCache && (
            lexicalCache.error ? <SectionError error={lexicalCache.error} /> : (() => {
              const hits = lexicalCache.hits ?? 0;
              const misses = lexicalCache.misses ?? 0;
              const totalLookups = hits + misses;
              const hitRate = totalLookups > 0 ? `${((hits / totalLookups) * 100).toFixed(1)}%` : "—";
              const degradedSkips = (lexicalCache.busy_skips ?? 0) + (lexicalCache.corpus_limit_skips ?? 0);
              return (
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <Stat
                    label="BM25 缓存条目"
                    value={lexicalCache.entries ?? 0}
                    hint={`含共享种子 ${lexicalCache.seed_entries ?? 0}`}
                  />
                  <Stat
                    label="BM25 估算内存"
                    value={formatBytes(lexicalCache.estimated_bytes)}
                    hint={`${(lexicalCache.total_chars ?? 0).toLocaleString()} 字符`}
                  />
                  <Stat
                    label="BM25 命中率"
                    value={hitRate}
                    hint={`命中 ${hits} · 未命中 ${misses}`}
                  />
                  <Stat
                    label="BM25 降级跳过"
                    value={degradedSkips}
                    hint={`锁忙 ${lexicalCache.busy_skips ?? 0} · 语料超限 ${lexicalCache.corpus_limit_skips ?? 0}`}
                    tone={degradedSkips > 0 ? "warn" : "normal"}
                  />
                </div>
              );
            })()
          )}

          {embeddingRuntime && (
            embeddingRuntime.error ? <SectionError error={embeddingRuntime.error} /> : (
              <div className="space-y-3">
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <Stat
                    label="有效索引 Worker"
                    value={embeddingRuntime.effective_index_workers ?? "—"}
                    hint={`配置 workers ${embeddingRuntime.embed_num_workers ?? "—"} · batch ${embeddingRuntime.embed_batch_size ?? "—"}`}
                  />
                  <Stat
                    label="Embedding 并发"
                    value={`${embeddingRuntime.active ?? 0} / ${embeddingRuntime.concurrency ?? "—"}`}
                    hint={`后台 ${embeddingRuntime.background_active ?? 0}/${embeddingRuntime.background_concurrency ?? "—"} · 排队 ${embeddingRuntime.waiters ?? 0}`}
                    tone={(embeddingRuntime.waiters ?? 0) > 0 ? "warn" : "normal"}
                  />
                  <Stat
                    label="渠道 / 用户并发上限"
                    value={`${embeddingRuntime.channel_concurrency ?? "—"} / ${embeddingRuntime.user_concurrency ?? "—"}`}
                    hint="单渠道与单用户准入配额"
                  />
                  <Stat
                    label="近期构建记录"
                    value={(embeddingRuntime.recent_builds ?? []).length}
                    hint="最近索引嵌入批次统计"
                  />
                </div>
                {(embeddingRuntime.recent_builds ?? []).length > 0 && (
                  <div className="sig-card p-3 overflow-x-auto">
                    <div className="sig-kicker text-[10px] mb-2">近期索引嵌入耗时（recent_builds）</div>
                    <table className="w-full text-[11px] min-w-[680px]">
                      <thead>
                        <tr className="border-b border-border text-dim">
                          <th className="text-left py-1.5 px-2 font-medium">范围 / Topic</th>
                          <th className="text-right py-1.5 px-2 font-medium">Chunks</th>
                          <th className="text-right py-1.5 px-2 font-medium">批次 (大小)</th>
                          <th className="text-right py-1.5 px-2 font-medium">Workers</th>
                          <th className="text-right py-1.5 px-2 font-medium">耗时</th>
                          <th className="text-right py-1.5 px-2 font-medium">重试 / 429</th>
                          <th className="text-left py-1.5 px-2 font-medium">渠道</th>
                          <th className="text-left py-1.5 px-2 font-medium">时间</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(embeddingRuntime.recent_builds ?? []).map((b: Record<string, any>, idx: number) => (
                          <tr key={String(b.id ?? idx)} className="border-b border-border/50">
                            <td className="py-1.5 px-2">
                              <span className="font-medium">{String(b.topic ?? "—")}</span>
                              {b.scope && <span className="ml-1.5 text-dim">({String(b.scope)})</span>}
                            </td>
                            <td className="py-1.5 px-2 text-right tabular-nums">{b.chunks ?? "—"}</td>
                            <td className="py-1.5 px-2 text-right tabular-nums">
                              {b.batches ?? "—"} ({b.batch_size ?? "—"})
                            </td>
                            <td className="py-1.5 px-2 text-right tabular-nums">{b.workers ?? "—"}</td>
                            <td className="py-1.5 px-2 text-right tabular-nums">
                              {b.elapsed_ms != null ? `${Math.round(Number(b.elapsed_ms))} ms` : "—"}
                            </td>
                            <td className="py-1.5 px-2 text-right tabular-nums">
                              {b.retries ?? 0} / {b.rate_limited_429 ?? 0}
                            </td>
                            <td className="py-1.5 px-2 truncate max-w-[140px]">{String(b.channel ?? "—")}</td>
                            <td className="py-1.5 px-2 text-dim tabular-nums">
                              {b.created_at ? String(b.created_at).slice(0, 19).replace("T", " ") : "—"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )
          )}
        </section>
      )}

      {/* ── 错误查询：这一节是「前端报错 → 后端堆栈」的入口 ── */}
      <div ref={errorsSectionRef} id="diagnostics-errors" className="flex items-center gap-2 mb-2">
        <AlertTriangle size={15} />
        <h2 className="font-bold text-sm">错误日志</h2>
        <span className="text-[11px] text-dim">
          把报错提示里的「诊断号」粘进来，直接定位后端堆栈
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-2 mb-3">
        <Input
          value={requestIdQuery}
          onChange={(e) => setRequestIdQuery(e.target.value.trim())}
          placeholder="诊断号，例如 649c1b2812bc4510"
          className="w-full sm:max-w-[280px] font-mono text-xs"
          onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing && !searching) void searchErrors(); }}
        />
        <select
          className="sig-input py-0 w-full sm:w-auto text-base sm:text-xs h-9 sm:h-8 px-2.5"
          value={levelFilter}
          onChange={(e) => setLevelFilter(e.target.value)}
        >
          <option value="">全部级别</option>
          <option value="WARNING">WARNING</option>
          <option value="ERROR">ERROR</option>
        </select>
        <Button variant="outline" size="sm" onClick={() => void searchErrors()} disabled={searching}>
          <Search size={14} />查询
        </Button>
        {Boolean(requestIdQuery || levelFilter || appliedFilters.requestId || appliedFilters.level) && (
          <Button variant="ghost" size="sm" onClick={clearFilters} disabled={searching}>
            清除筛选
          </Button>
        )}
        <Button
          variant="ghost" size="sm" disabled={busy !== ""}
          onClick={() => act("clear", clearDiagnosticsErrors, (r) => `已清空 ${r.cleared} 条`)}
        >
          <Trash2 size={14} />清空缓冲
        </Button>
      </div>
      {summary?.errors?.error && <SectionError error={summary.errors.error} />}
      <div className="space-y-2 mb-6">
        {errors.length === 0 ? (
          <div className="sig-card p-6 text-center text-xs text-dim">
            {appliedFilters.requestId
              ? "没有匹配该诊断号的记录。可能是纯前端错误，或已被环形缓冲淘汰（重启也会清空）。"
              : "暂无错误记录。"}
          </div>
        ) : (
          errors.map((item) => <ErrorRow key={item.seq} item={item} />)
        )}
      </div>

      {/* ── 索引重建债务 ── */}
      <div className="flex items-center gap-2 mb-3">
        <Layers size={15} />
        <h2 className="font-bold text-sm">索引重建</h2>
        <span className="text-[11px] text-dim">重启后未完成的重建会自动重新入队</span>
      </div>
      <div className="space-y-2 mb-6">
        {rebuilds.length === 0 ? (
          <div className="sig-card p-4 text-center text-xs text-dim">没有待办重建。</div>
        ) : (
          rebuilds.map((item) => {
            const rebuildReqId = item.origin_request_id || item.request_id;
            return (
            <div key={`${item.user_id}:${item.topic}`} className="sig-card p-3 text-xs">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <span className="font-bold">{item.topic}</span>
                <div className="flex items-center gap-2">
                  <Badge
                    variant="outline"
                    className="text-[10px] py-0"
                    style={item.status === "failed"
                      ? { color: "var(--sig-danger)", borderColor: "var(--sig-danger)" }
                      : undefined}
                  >
                    {item.status === "failed" ? "已放弃" : "待重建"}
                  </Badge>
                  <span className="text-dim tabular-nums">
                    尝试 {item.attempts}/{summary?.rebuilds?.max_attempts ?? 5}
                  </span>
                </div>
              </div>
              <div className="text-dim mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                <span>{item.updated_at_iso}</span>
                <span>user {item.user_id}</span>
                {item.reason && <span>来源 {item.reason}</span>}
                {rebuildReqId && (
                  <span className="inline-flex items-center gap-1 font-mono">
                    诊断号 {rebuildReqId}
                    <CopyButton text={rebuildReqId} label="复制" />
                    <button
                      type="button"
                      className="text-primary hover:underline"
                      onClick={() => {
                        setRequestIdQuery(rebuildReqId);
                        setLevelFilter("");
                        void searchErrors({ requestId: rebuildReqId, level: "" });
                        errorsSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
                      }}
                    >
                      查看堆栈
                    </button>
                  </span>
                )}
              </div>
              {item.last_error && (
                <div className="mt-1.5 break-words" style={{ color: "var(--sig-danger)" }}>
                  {item.last_error}
                </div>
              )}
            </div>
            );
          })
        )}
      </div>

      {/* ── LLM token 成本 ──
          前缀缓存的命中率必须区分「网关没报」和「真的 0%」：把未上报显示成 0%
          会凭空造出一个「缓存没生效」的结论，而那恰好是这张表要排除的误判。 */}
      <div className="flex items-center gap-2 mb-3">
        <Coins size={15} />
        <h2 className="font-bold text-sm">LLM token 成本</h2>
        <span className="text-[11px] text-dim">近 {usage.window_hours ?? 24} 小时</span>
      </div>
      {usage.error ? <SectionError error={usage.error} /> : usage.available === false ? (
        <div className="sig-card p-3 text-xs text-dim mb-10">账本尚未建表或不可读。</div>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
            <Stat label="用量账本记录" value={(usage.calls ?? 0).toLocaleString()}
                  hint="并非全部请求；失败及无用量调用见执行记录" />
            <Stat label="输入 token" value={(usage.tokens?.input ?? 0).toLocaleString()}
                  hint={`输出 ${(usage.tokens?.output ?? 0).toLocaleString()}`} />
            <Stat
              label="前缀缓存命中"
              value={
                usage.prefix_cache?.token_hit_rate == null
                  ? "未上报"
                  : `${(usage.prefix_cache.token_hit_rate * 100).toFixed(1)}%`
              }
              tone={usage.prefix_cache?.token_hit_rate == null ? "warn" : "normal"}
              hint={
                usage.prefix_cache?.token_hit_rate == null
                  ? "网关未返回 cached_tokens，无法测量（≠ 0%）"
                  : `${(usage.prefix_cache.cache_read_tokens ?? 0).toLocaleString()} / ${(usage.prefix_cache.reported_input_tokens ?? 0).toLocaleString()} 已上报输入 token`
              }
            />
            <Stat
              label="可测量调用"
              value={`${usage.prefix_cache?.calls_reported ?? 0} / ${usage.prefix_cache?.calls_total ?? 0}`}
              hint="命中率只以已上报的调用为分母"
            />
          </div>
          {(usage.by_stage ?? []).length > 0 && (
            <div className="sig-card p-3 mb-10">
              <div className="sig-kicker text-[10px] mb-2">按阶段（token 消耗降序）</div>
              <div className="space-y-1">
                {(usage.by_stage ?? []).map((row: any) => (
                  <div key={row.stage} className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-0.5 sm:gap-3 py-1 sm:py-0 border-b border-border/30 last:border-0 sm:border-0 text-[11px]">
                    <span className="font-mono truncate">{row.stage}</span>
                    <span className="text-dim tabular-nums sm:shrink-0">
                      {row.calls} 次 · 入 {row.input_tokens.toLocaleString()} · 出 {row.output_tokens.toLocaleString()}
                      {row.cache_read_tokens > 0 && ` · 缓存 ${row.cache_read_tokens.toLocaleString()}`}
                      {row.avg_latency_ms != null && ` · 平均 ${row.avg_latency_ms}ms`}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
          {(usage.calls ?? 0) === 0 && (
            <div className="sig-card p-3 text-xs text-dim mb-10">
              窗口内没有 LLM 调用记录。
            </div>
          )}
        </>
      )}

      {/* ── 存储 ── */}
      {summary?.llm_attempts && !summary.llm_attempts.error && <section className="mb-8" aria-label="模型执行记录">
        <h2 className="font-bold text-sm mb-3">模型执行记录</h2>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
          <Stat label="逻辑调用 / 尝试" value={`${summary.llm_attempts.calls ?? 0} / ${summary.llm_attempts.attempts ?? 0}`} hint="重试仍归属于同一调用" />
          <Stat label="失败 / 未结束" value={`${summary.llm_attempts.failed ?? 0} / ${summary.llm_attempts.unfinished ?? 0}`} hint="未结束可能正在运行或曾中断" />
          <Stat label="延迟 p50 / p95" value={summary.llm_attempts.p50_ms == null ? "暂无样本" : `${Math.round(summary.llm_attempts.p50_ms)} / ${Math.round(summary.llm_attempts.p95_ms)} ms`} hint="有完成耗时的尝试；nearest rank 分位数" />
          <Stat label="用量可观测" value={`${summary.llm_attempts.usage_reported ?? 0} / ${summary.llm_attempts.attempts ?? 0}`} hint="未上报保持未知，不视为零费用" />
        </div>
        <div className="sig-card p-3 space-y-2 text-xs overflow-x-auto">
          {(summary.llm_attempts.recent ?? []).map((attempt: any) => <details key={attempt.attempt_id}>
            <summary className="cursor-pointer flex flex-wrap gap-2"><span>{attempt.stage || "未标记阶段"}</span><span>{attempt.model || attempt.channel}</span><span className="text-dim">{attempt.status} · {attempt.latency_ms == null ? "尚未结束" : `${Math.round(attempt.latency_ms)} ms`}</span></summary>
            <dl className="mt-2 space-y-1 text-dim break-all"><div>任务：{attempt.run_id}</div><div>会话：{attempt.session_id || "未关联"}</div><div>调用：{attempt.call_id} · 第 {attempt.attempt_number} 次尝试</div><div>诊断号：{attempt.request_id || "后台调用"}</div><div>排队：{attempt.queue_ms == null ? "未知" : `${Math.round(attempt.queue_ms)} ms`} · 首次输出：{attempt.first_output_ms == null ? "无输出" : `${Math.round(attempt.first_output_ms)} ms`}</div></dl>
            <p className="mt-2 text-dim break-all">版本指纹 · 提示词代码 {attempt.prompt_version || "未知"} · 产物结构 {attempt.schema_version || "未知"} · 检索策略 {attempt.retrieval_version || "未知"} · 渠道策略 {attempt.channel_policy_version || "未知"}</p>
          </details>)}
        </div>
      </section>}
      <div className="flex items-center gap-2 mb-3">
        <Database size={15} />
        <h2 className="font-bold text-sm">存储与维护</h2>
      </div>
      {db.error ? <SectionError error={db.error} /> : (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
          {Object.entries(db.files ?? {}).map(([name, info]: [string, any]) => (
            <Stat
              key={name}
              label={name}
              value={formatBytes(info.total_bytes)}
              hint={`主 ${formatBytes(info.bytes)} · WAL ${formatBytes(info.wal_bytes)}`}
              tone={info.wal_bytes > 64 * 1024 * 1024 ? "warn" : "normal"}
            />
          ))}
          <Stat label="可回收空间" value={formatBytes(db.reclaimable_bytes)}
                hint="VACUUM 可释放" />
          <Stat
            label="上次维护"
            value={summary?.maintenance?.last_run
              ? `清理 ${summary.maintenance.last_run.deleted_total} 行`
              : "尚未运行"}
            hint={summary?.maintenance?.last_run?.started_at_iso
              ?? `每 ${summary?.maintenance?.interval_hours ?? 6} 小时一次`}
          />
        </div>
      )}
      {db.rows && (
        <div className="sig-card p-3 mb-3">
          <div className="sig-kicker text-[10px] mb-2">表行数（训练历史永不自动删除）</div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px]">
            {Object.entries(db.rows).map(([table, count]) => (
              <span key={table} className="text-dim">
                {table} <b className="text-text tabular-nums">{count as number}</b>
              </span>
            ))}
          </div>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2 mb-10">
        <Button
          variant="outline" size="sm" disabled={busy !== ""}
          onClick={() => act("maint", () => runMaintenance(false),
            (r) => `维护完成：清理 ${r.maintenance.deleted_total} 行，剪除 ${r.maintenance.checkpoints_pruned} 个孤儿 checkpoint`)}
        >
          <Wrench size={14} />立即维护
        </Button>
        <Button
          variant="outline" size="sm" disabled={busy !== ""}
          onClick={() => {
            if (!confirm(
              "VACUUM 会重写整个数据库：期间持有排它锁，且需要与库等大的空闲磁盘。\n"
              + "确认现在执行？",
            )) return;
            act("vacuum", () => runMaintenance(true), (r) =>
              r.vacuum?.ok
                ? `VACUUM 完成，释放 ${formatBytes(r.vacuum.reclaimed_bytes)}`
                : `VACUUM 失败：${r.vacuum?.error ?? "未知原因"}`);
          }}
        >
          <HardDrive size={14} />维护 + VACUUM
        </Button>
        <span className="text-[11px] text-dim">
          自动维护只清理遥测表（rag_metrics / audit_logs / 幂等账本）与孤儿 checkpoint
        </span>
      </div>

      {/* ── 渠道与断路器 ── */}
      <div className="flex items-center gap-2 mb-3">
        <Cpu size={15} />
        <h2 className="font-bold text-sm">渠道与断路器</h2>
      </div>
      <div className="grid gap-3 md:grid-cols-2 mb-10">
        {summary?.channels?.error ? <SectionError error={summary.channels.error} /> : (
          Object.entries(summary?.channels ?? {}).map(([section, info]: [string, any]) => (
            <div key={section} className="sig-card p-3">
              <div className="sig-kicker text-[10px] mb-2">{section}</div>
              {info.error ? (
                <div className="text-xs" style={{ color: "var(--sig-danger)" }}>{info.error}</div>
              ) : (
                <>
                  <div className="text-xs mb-2">
                    共 {info.total} 个 ·{" "}
                    <span style={info.unhealthy > 0 ? { color: "var(--sig-danger)" } : undefined}>
                      异常 {info.unhealthy}
                    </span>{" "}
                    · 冷却中 {info.cooling_down}
                  </div>
                  <div className="space-y-1">
                    {(info.channels ?? []).map((ch: any) => (
                      <div key={ch.id} className="flex items-center justify-between text-[11px]">
                        <span className="truncate">{ch.name || ch.id}</span>
                        <span className="text-dim shrink-0 ml-2">
                          {ch.healthy ? "正常" : "冷却"} · 错误 {ch.error_count}
                        </span>
                      </div>
                    ))}
                  </div>
                </>
              )}
            </div>
          ))
        )}
        <div className="sig-card p-3">
          <div className="sig-kicker text-[10px] mb-2">断路器</div>
          {Object.entries(summary?.circuit_breakers ?? {}).map(([name, info]: [string, any]) => (
            <div key={name} className="flex items-center justify-between text-xs mb-1">
              <span>{name}</span>
              <span
                className="text-dim"
                style={info.state && info.state !== "closed" ? { color: "var(--sig-danger)" } : undefined}
              >
                {info.state ?? info.error} ({info.failure_count ?? 0}/{info.threshold ?? "—"})
              </span>
            </div>
          ))}
        </div>
      </div>
      {confirmSeedOpen && typeof document !== "undefined" && createPortal(
        <div
          className="sig-root fixed inset-0 z-[100] flex items-center justify-center p-4"
          style={{ background: "var(--sig-overlay)" }}
          onClick={() => { if (busy === "") setConfirmSeedOpen(false); }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="rebuild-seed-dialog-title"
            className="sig-card w-full max-w-md p-5 space-y-4 bg-card border border-border rounded-lg shadow-lg"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start gap-2.5">
              <AlertTriangle size={18} className="shrink-0 mt-0.5" style={{ color: "var(--sig-accent)" }} />
              <div className="space-y-1.5">
                <h3 id="rebuild-seed-dialog-title" className="text-sm font-bold">
                  确认重建内置知识库索引？
                </h3>
                <p className="text-xs text-dim leading-relaxed">
                  将对{selectedSeedTopic ? `内置领域「${selectedSeedTopic}」` : "全部共享内置领域"}重新嵌入并构建共享向量集合。
                  这会影响所有使用内置知识库的用户，重建期间相关向量检索可能暂时降级为关键词检索。
                </p>
              </div>
            </div>
            <div className="flex justify-end gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={busy !== ""}
                onClick={() => setConfirmSeedOpen(false)}
              >
                取消
              </Button>
              <Button
                variant="destructive"
                size="sm"
                disabled={busy !== ""}
                onClick={() => {
                  const target = selectedSeedTopic || null;
                  setConfirmSeedOpen(false);
                  void act(
                    "rebuild-seed",
                    () => rebuildSharedSeed(target),
                    (r) => `已提交共享内置索引重建：${(r?.topics ?? []).join("、") || "全部内置领域"}`,
                  );
                }}
              >
                确认重建
              </Button>
            </div>
          </div>
        </div>,
        document.body,
      )}
    </div>
  );
}
