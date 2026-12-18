import React, { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Clock,
  FileText,
  Layers,
  Loader2,
  PauseCircle,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import type {
  ChunkCounts,
  KnowledgeOverviewResponse,
  KnowledgeTopicOverview,
  RebuildTaskStatus,
} from "../../api/interview";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import CountUp from "@/components/CountUp";
import { getTopicIcon } from "../../utils/topicIcons";
import type { TopicInfo } from "../../types/api";
import {
  formatAbsoluteTime,
  formatCharCount,
  formatRelativeTime,
  getIndexStateBadgeInfo,
  resolveTopicLastUpdated,
  type TopicIndexState,
} from "./knowledgeUtils";
import { RebuildTasksCard, RebuildToolbarMenu } from "./IndexRebuildBar";
import { TopicToggleSwitch } from "./TopicToggleSwitch";

type FilterMode = "all" | "enabled" | "disabled";
type SortMode = "default" | "updated" | "files" | "enabled";

export interface KnowledgeOverviewGridProps {
  topics: Record<string, TopicInfo>;
  overview: KnowledgeOverviewResponse | null;
  overviewLoading: boolean;
  chunkCounts: ChunkCounts | null;
  topicsLoadError: string | null;
  rebuildTasks: RebuildTaskStatus[];
  submitting: boolean;
  hasActiveTask: boolean;
  isSharedSeed?: boolean;
  nowSec: number;
  togglingTopics: Record<string, boolean>;
  batchToggling: boolean;
  deletingTopic: string | null;
  onRetryLoad: () => void;
  onSelectTopic: (key: string) => void;
  onOpenCreateModal: () => void;
  onEditTopic: (topic: { key: string; name: string; icon: string }) => void;
  onToggleTopic: (key: string, enabled: boolean) => void;
  onBatchToggle: (enabled: boolean) => void;
  onDeleteTopic: (key: string) => void;
  onRebuildTopic: (key: string, name: string) => void;
  onRebuildAll: () => void;
  onRefreshRebuildStatus: () => void;
}

export function KnowledgeOverviewGrid({
  topics,
  overview,
  overviewLoading,
  chunkCounts,
  topicsLoadError,
  rebuildTasks,
  submitting,
  hasActiveTask,
  isSharedSeed: isSharedSeedProp,
  nowSec,
  togglingTopics,
  batchToggling,
  deletingTopic,
  onRetryLoad,
  onSelectTopic,
  onOpenCreateModal,
  onEditTopic,
  onToggleTopic,
  onBatchToggle,
  onDeleteTopic,
  onRebuildTopic,
  onRebuildAll,
  onRefreshRebuildStatus,
}: KnowledgeOverviewGridProps) {
  const [filter, setFilter] = useState<FilterMode>("all");
  const [sortBy, setSortBy] = useState<SortMode>("default");
  const [query, setQuery] = useState("");

  const isSharedSeed = Boolean(
    isSharedSeedProp ||
      overview?.is_shared_seed ||
      Object.values(overview?.topics ?? {}).some((t) => t.is_shared_seed === true),
  );

  const entries = useMemo(() => {
    const keys = Object.keys(topics);
    return keys.map((key) => {
      const info = topics[key];
      const stats: KnowledgeTopicOverview | undefined = overview?.topics?.[key];
      const enabled = info?.enabled !== false;
      return {
        key,
        name: info?.name || key,
        icon: info?.icon,
        enabled,
        fileCount: stats?.file_count ?? null,
        totalChars: stats?.total_chars ?? null,
        chunkCount: stats?.chunk_count ?? chunkCounts?.counts?.[key] ?? null,
        evolutionCount: stats?.evolution_count ?? null,
        lastUpdated: resolveTopicLastUpdated(stats),
        builtinUpdatedAt: stats?.builtin_updated_at ?? 0,
        highFreqSize: stats?.high_freq_size ?? 0,
        indexState: stats?.index_state,
        queuePosition: stats?.queue_position ?? null,
        lastErrorRequestId: stats?.last_error_request_id ?? null,
        isInitialSeedBuild: Boolean(stats?.is_initial_seed_build),
      };
    });
  }, [topics, overview, chunkCounts]);

  const totalCount = entries.length;
  const enabledCount = entries.filter((e) => e.enabled).length;
  const disabledCount = totalCount - enabledCount;
  const activeRatio = totalCount > 0 ? Math.round((enabledCount / totalCount) * 100) : 0;

  const summary = overview?.summary;
  const totalFiles = summary?.total_files ?? null;
  const totalChars = summary?.total_chars ?? null;
  const totalChunks = summary?.total_chunks ?? chunkCounts?.total ?? null;
  const totalEvolutions = summary?.total_evolutions ?? null;

  const filteredEntries = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = entries.filter((item) => {
      if (filter === "enabled" && !item.enabled) return false;
      if (filter === "disabled" && item.enabled) return false;
      if (q && !item.name.toLowerCase().includes(q) && !item.key.toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
    if (sortBy === "updated") {
      return [...list].sort((a, b) => b.lastUpdated - a.lastUpdated);
    }
    if (sortBy === "files") {
      return [...list].sort((a, b) => (b.fileCount ?? -1) - (a.fileCount ?? -1));
    }
    if (sortBy === "enabled") {
      return [...list].sort((a, b) => Number(b.enabled) - Number(a.enabled));
    }
    return list;
  }, [entries, filter, query, sortBy]);

  const activeTaskByTopic = useMemo(() => {
    const map = new Set<string>();
    for (const t of rebuildTasks) {
      if (t.state === "running" || t.state === "pending") map.add(t.topic);
    }
    return map;
  }, [rebuildTasks]);

  return (
    <div className="sig-page flex-1 min-h-0 overflow-y-auto">
      <div className="max-w-6xl mx-auto px-4 pt-5 pb-24 md:px-8 md:py-7 space-y-5">
        {/* Editorial Header */}
        <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between border-b border-border pb-5">
          <div className="min-w-0">
            <div className="sig-kicker mb-1.5">PERSONAL KNOWLEDGE BASE</div>
            <h1 className="sig-display text-2xl md:text-3xl tracking-tight text-text">
              自有知识库<span className="text-primary">.</span>
            </h1>
            <p className="text-xs md:text-[13px] text-dim mt-2 max-w-2xl leading-relaxed">
              每个领域对应独立的知识库文档与高频题库。打开「参与训练」开关，即可控制哪些领域的知识进入模拟面试、JD 备面、专项刷题、记忆卡片与每日计划；停用后文档与历史记录完整保留。
            </p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <RebuildToolbarMenu
              topics={topics}
              selected={null}
              rebuildTasks={rebuildTasks}
              submitting={submitting}
              hasActiveTask={hasActiveTask}
              isSharedSeed={isSharedSeed}
              onRebuildAll={onRebuildAll}
            />
            <Button variant="cta" size="sm" onClick={onOpenCreateModal}>
              <Plus size={14} /> 新建领域
            </Button>
          </div>
        </header>

        {topicsLoadError && (
          <div className="flex items-center gap-2 border border-red/30 bg-red/10 px-3.5 py-2.5 text-sm text-red rounded-md">
            <AlertCircle size={15} className="shrink-0" />
            <span className="min-w-0 flex-1">知识领域加载失败：{topicsLoadError}</span>
            <Button variant="outline" size="sm" className="shrink-0" onClick={onRetryLoad}>
              <RefreshCw size={13} /> 重试
            </Button>
          </div>
        )}

        {/* 4-cell KPI Strip */}
        <section
          aria-label="知识库总览指标"
          className="grid grid-cols-2 lg:grid-cols-4 gap-px bg-border border border-border rounded-[6px] overflow-hidden"
        >
          <div className="bg-card px-4 py-3.5">
            <div className="sig-kicker text-[10px]">参与训练领域</div>
            <div className="mt-1.5 flex items-baseline gap-1.5 font-mono tabular-nums">
              <span className="text-xl font-bold text-text">
                <CountUp value={enabledCount} />
              </span>
              <span className="text-xs text-dim">/ {totalCount}</span>
            </div>
            <div className="mt-1.5 h-1 w-full rounded-full bg-secondary overflow-hidden">
              <div
                className="h-full bg-primary transition-[width] duration-300"
                style={{ width: `${activeRatio}%` }}
              />
            </div>
            <div className="mt-1 text-[11px] text-dim">
              {disabledCount > 0 ? `${disabledCount} 个已暂停参与` : "全部领域参与训练"}
            </div>
          </div>

          <div className="bg-card px-4 py-3.5">
            <div className="sig-kicker text-[10px]">核心文档</div>
            {overviewLoading && totalFiles === null ? (
              <div className="mt-2 space-y-2">
                <Skeleton className="h-6 w-16" />
                <Skeleton className="h-3 w-20" />
              </div>
            ) : (
              <>
                <div className="mt-1.5 flex items-baseline gap-1.5 font-mono tabular-nums">
                  <span className="text-xl font-bold text-text">
                    {totalFiles !== null ? <CountUp value={totalFiles} /> : "—"}
                  </span>
                  <span className="text-xs text-dim">篇</span>
                </div>
                <div className="mt-1 text-[11px] text-dim font-mono tabular-nums">
                  {totalChars !== null ? formatCharCount(totalChars) : "暂无字数统计"}
                </div>
              </>
            )}
          </div>

          <div className="bg-card px-4 py-3.5">
            <div className="sig-kicker text-[10px]">向量切片</div>
            {overviewLoading && totalChunks === null ? (
              <div className="mt-2 space-y-2">
                <Skeleton className="h-6 w-16" />
                <Skeleton className="h-3 w-28" />
              </div>
            ) : (
              <>
                <div className="mt-1.5 flex items-baseline gap-1.5 font-mono tabular-nums">
                  <span className="text-xl font-bold text-text">
                    {totalChunks !== null ? <CountUp value={totalChunks} /> : "—"}
                  </span>
                  <span className="text-xs text-dim">chunks</span>
                </div>
                <div className="mt-1 text-[11px] text-dim">用于 RAG 语义检索与出题</div>
              </>
            )}
          </div>

          <div className="bg-card px-4 py-3.5">
            <div className="sig-kicker text-[10px]">训练自动沉淀</div>
            {overviewLoading && totalEvolutions === null ? (
              <div className="mt-2 space-y-2">
                <Skeleton className="h-6 w-16" />
                <Skeleton className="h-3 w-24" />
              </div>
            ) : (
              <>
                <div className="mt-1.5 flex items-baseline gap-1.5 font-mono tabular-nums">
                  <span className="text-xl font-bold text-text">
                    {totalEvolutions !== null ? <CountUp value={totalEvolutions} /> : "—"}
                  </span>
                  <span className="text-xs text-dim">次</span>
                </div>
                <div className="mt-1 text-[11px] text-dim">面试错题与问答自动回流</div>
              </>
            )}
          </div>
        </section>

        <RebuildTasksCard
          topics={topics}
          rebuildTasks={rebuildTasks}
          hasActiveTask={hasActiveTask}
          nowSec={nowSec}
          onRefresh={onRefreshRebuildStatus}
        />

        {/* Filter & Batch Bar */}
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex flex-wrap items-center gap-2">
            <div
              role="group"
              aria-label="筛选知识领域状态"
              className="grid grid-cols-3 w-full sm:w-auto sm:inline-flex rounded-[4px] border border-border bg-card p-0.5"
            >
              {(
                [
                  { id: "all", label: `全部 (${totalCount})` },
                  { id: "enabled", label: `已启用 (${enabledCount})` },
                  { id: "disabled", label: `未启用 (${disabledCount})` },
                ] as const
              ).map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setFilter(item.id)}
                  className={cn(
                    "min-h-9 sm:min-h-0 px-2.5 py-1.5 sm:py-1 text-xs rounded-[3px] transition-colors cursor-pointer text-center",
                    filter === item.id
                      ? "bg-primary text-primary-foreground font-medium"
                      : "text-dim hover:text-text",
                  )}
                >
                  {item.label}
                </button>
              ))}
            </div>

            <div className="relative w-full sm:w-56">
              <Search
                size={13}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-dim"
              />
              <Input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索领域名称..."
                className={cn("h-9 sm:h-8 py-0 pl-8 text-base sm:text-xs", query && "pr-8 sm:pr-7")}
                aria-label="搜索知识领域"
              />
              {query && (
                <button
                  type="button"
                  onClick={() => setQuery("")}
                  aria-label="清空搜索"
                  title="清空搜索"
                  className="absolute right-1 top-1/2 -translate-y-1/2 p-2 rounded text-dim hover:text-text transition-colors cursor-pointer"
                >
                  <X size={12} />
                </button>
              )}
            </div>

            <select
              aria-label="排序方式"
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value as SortMode)}
              className="h-9 sm:h-8 rounded-[4px] border border-border bg-card px-2.5 text-xs text-dim focus:outline-none focus:border-primary cursor-pointer"
            >
              <option value="default">默认排序</option>
              <option value="updated">最近更新</option>
              <option value="files">文档最多</option>
              <option value="enabled">已启用优先</option>
            </select>
          </div>

          {totalCount > 0 && (
            <div className="flex items-center gap-2 shrink-0">
              <Button
                variant="outline"
                size="sm"
                className="h-9 sm:h-8 text-xs"
                disabled={batchToggling || enabledCount === totalCount}
                onClick={() => onBatchToggle(true)}
              >
                <CheckCircle2 size={13} /> 全部启用
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-9 sm:h-8 text-xs"
                disabled={batchToggling || enabledCount === 0}
                onClick={() => onBatchToggle(false)}
              >
                <PauseCircle size={13} /> 全部停用
              </Button>
            </div>
          )}
        </div>

        {totalCount > 0 && enabledCount === 0 && (
          <div
            role="status"
            className="flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-orange/35 bg-orange/10 px-4 py-2.5 text-xs text-text"
          >
            <div className="flex items-center gap-2">
              <PauseCircle size={15} className="text-orange shrink-0" />
              <span>
                当前所有知识领域均已停用训练：专项刷题、知识卡片、模拟面试与每日计划暂不会引用这些领域，但你的文档和历史记录都安全保留。
              </span>
            </div>
            <Button
              size="sm"
              variant="outline"
              className="h-7 text-xs shrink-0"
              disabled={batchToggling}
              onClick={() => onBatchToggle(true)}
            >
              一键全部启用
            </Button>
          </div>
        )}

        {/* Large Card Grid */}
        {totalCount === 0 ? (
          <Card interactive={false} className="border-dashed">
            <CardContent className="py-14 px-6 text-center flex flex-col items-center gap-3">
              <div className="w-11 h-11 rounded-[6px] bg-primary/10 text-primary flex items-center justify-center">
                <Layers size={20} />
              </div>
              <div>
                <div className="text-base font-semibold text-text">还没有任何知识领域</div>
                <p className="text-xs text-dim mt-1 max-w-md">
                  创建你的第一个知识领域，上传 Markdown 笔记或让 AI 生成基础内容，即可用于模拟面试和知识卡片训练。
                </p>
              </div>
              <Button variant="cta" size="sm" className="mt-1" onClick={onOpenCreateModal}>
                <Plus size={14} /> 创建首个知识领域
              </Button>
            </CardContent>
          </Card>
        ) : filteredEntries.length === 0 ? (
          <Card interactive={false} className="border-dashed">
            <CardContent className="py-10 px-6 text-center flex flex-col items-center gap-3 text-sm text-dim">
              <span>没有匹配当前筛选条件的知识领域</span>
              <Button
                variant="outline"
                size="sm"
                className="h-8 text-xs"
                onClick={() => {
                  setFilter("all");
                  setQuery("");
                }}
              >
                重置筛选
              </Button>
            </CardContent>
          </Card>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4 md:gap-5 stagger-children">
            {filteredEntries.map((item) => {
              const topicTask = rebuildTasks.find((t) => t.topic === item.key);
              const isRebuilding = activeTaskByTopic.has(item.key);
              const isToggling = Boolean(togglingTopics[item.key]);
              const isDeleting = deletingTopic === item.key;
              const latestUpdate = item.lastUpdated;
              const isGapTopic = item.key === "resume_gaps";

              const effectiveState: TopicIndexState | undefined =
                topicTask?.state === "running"
                  ? "building"
                  : topicTask?.state === "pending"
                    ? "queued"
                    : item.indexState ?? (topicTask?.state === "failed" ? "failed" : undefined);
              const effectiveQueuePos =
                topicTask?.state === "pending"
                  ? (topicTask.queue_position ?? item.queuePosition)
                  : item.queuePosition;
              const errorRequestId =
                (topicTask?.state === "failed"
                  ? topicTask.origin_request_id || topicTask.request_id
                  : null) || item.lastErrorRequestId;
              const isInitialSeedBuild = Boolean(
                ((topicTask?.state === "pending" || topicTask?.state === "running") &&
                  topicTask.is_initial_seed_build) ||
                  (item.isInitialSeedBuild &&
                    (effectiveState === "building" || effectiveState === "queued")),
              );

              const badgeInfo =
                effectiveState !== undefined
                  ? getIndexStateBadgeInfo(effectiveState, effectiveQueuePos)
                  : null;

              const needsLegacyIndex =
                effectiveState === undefined && (item.fileCount ?? 0) > 0 && item.chunkCount === 0;
              const chunkStatusText =
                badgeInfo !== null
                  ? effectiveState === "ready"
                    ? item.chunkCount === null
                      ? "统计中"
                      : item.fileCount === 0 && item.chunkCount === 0
                        ? "暂无文档"
                        : "可检索"
                    : effectiveState === "building"
                      ? isInitialSeedBuild
                        ? "首次构建内置索引"
                        : "正在更新索引…"
                      : effectiveState === "queued"
                        ? badgeInfo.detail
                        : "索引失败"
                  : item.chunkCount === null
                    ? "统计中"
                    : item.fileCount === 0
                      ? "暂无文档"
                      : item.chunkCount === 0
                        ? "待构建索引"
                        : "已嵌入检索";
              const readinessBar =
                effectiveState !== undefined
                  ? effectiveState === "ready"
                    ? {
                        width: item.fileCount === 0 && item.chunkCount === 0 ? "0%" : "100%",
                        cls: item.enabled ? "bg-green" : "bg-dim/45",
                      }
                    : effectiveState === "building"
                      ? { width: "60%", cls: "bg-primary animate-pulse" }
                      : effectiveState === "queued"
                        ? { width: "36%", cls: "bg-orange" }
                        : { width: "100%", cls: "bg-red" }
                  : item.chunkCount === null
                    ? { width: "28%", cls: "bg-dim/30 animate-pulse" }
                    : item.fileCount === 0
                      ? { width: "0%", cls: "bg-transparent" }
                      : item.chunkCount === 0
                        ? { width: "36%", cls: "bg-orange" }
                        : { width: "100%", cls: item.enabled ? "bg-green" : "bg-dim/45" };

              return (
                <Card
                  key={item.key}
                  hoverLift={item.enabled}
                  onClick={(e: React.MouseEvent<HTMLDivElement>) => {
                    if ((e.target as HTMLElement).closest("button,a,input,textarea,select,[role='switch']")) {
                      return;
                    }
                    onSelectTopic(item.key);
                  }}
                  className={cn(
                    "group relative flex flex-col justify-between cursor-pointer text-left transition-all overflow-hidden",
                    item.enabled
                      ? "border-t-2 border-t-primary bg-card"
                      : "border-t-2 border-t-border/60 border-dashed border-border/80 bg-secondary/20 opacity-90",
                  )}
                >
                  <div className="h-[2.5px] w-full bg-border/40 overflow-hidden" aria-hidden="true">
                    <div
                      className={cn("h-full transition-[width,background-color] duration-300", readinessBar.cls)}
                      style={{ width: readinessBar.width }}
                    />
                  </div>
                  <CardContent className="p-5 flex flex-col flex-1 justify-between">
                    {/* Card Header */}
                    <div>
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-start gap-3 min-w-0 flex-1">
                          <div
                            className={cn(
                              "w-10 h-10 rounded-[6px] border flex items-center justify-center shrink-0 transition-colors",
                              item.enabled
                                ? "bg-primary/10 border-primary/25 text-primary"
                                : "bg-secondary border-border text-dim",
                            )}
                          >
                            {getTopicIcon(item.icon, 18)}
                          </div>
                          <div className="min-w-0 flex-1">
                            <h2
                              className={cn(
                                "text-[15px] font-semibold leading-snug truncate",
                                item.enabled ? "text-text" : "text-dim",
                              )}
                              title={item.name}
                            >
                              <button
                                type="button"
                                onClick={() => onSelectTopic(item.key)}
                                className="block w-full truncate text-left hover:text-primary transition-colors rounded-[2px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 cursor-pointer"
                              >
                                {item.name}
                              </button>
                            </h2>
                            <div className="flex flex-wrap items-center gap-1.5 mt-1.5">
                              {item.enabled ? (
                                <Badge
                                  variant="outline"
                                  className="text-[10px] bg-green/10 border-green/30 text-green"
                                >
                                  参与训练
                                </Badge>
                              ) : (
                                <Badge variant="secondary" className="text-[10px] text-dim">
                                  已停用
                                </Badge>
                              )}
                              {badgeInfo !== null ? (
                                <Badge
                                  variant={badgeInfo.variant}
                                  title={badgeInfo.detail}
                                  className="text-[10px] gap-1"
                                >
                                  {effectiveState === "building" && (
                                    <Loader2 size={9} className="animate-spin" />
                                  )}
                                  {badgeInfo.label}
                                </Badge>
                              ) : (
                                <>
                                  {needsLegacyIndex && (
                                    <Badge
                                      variant="outline"
                                      className="text-[10px] bg-orange/10 border-orange/35 text-orange"
                                    >
                                      待建索引
                                    </Badge>
                                  )}
                                  {isRebuilding && (
                                    <Badge
                                      variant="outline"
                                      className="text-[10px] bg-primary/10 border-primary/30 text-primary gap-1"
                                    >
                                      <Loader2 size={9} className="animate-spin" /> 准备中
                                    </Badge>
                                  )}
                                </>
                              )}
                              {isGapTopic && (
                                <Badge
                                  variant="outline"
                                  className="text-[10px] bg-primary/10 border-primary/25 text-primary"
                                >
                                  简历补写
                                </Badge>
                              )}
                            </div>
                          </div>
                        </div>

                        <div
                          className="flex flex-col items-end gap-1 shrink-0"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <TopicToggleSwitch
                            checked={item.enabled}
                            loading={isToggling}
                            disabled={batchToggling || isDeleting}
                            ariaLabel={`切换「${item.name}」参与训练状态`}
                            onChange={(next) => onToggleTopic(item.key, next)}
                          />
                        </div>
                      </div>

                      {/* 3-Column Metrics Band */}
                      <div className="grid grid-cols-3 gap-2 py-3.5 my-4 border-y border-border/70">
                        <div className="min-w-0">
                          <div className="text-[11px] text-dim flex items-center gap-1">
                            <FileText size={11} className="shrink-0" /> 核心文档
                          </div>
                          <div
                            className={cn(
                              "mt-1 font-mono tabular-nums text-sm font-semibold",
                              item.enabled ? "text-text" : "text-dim",
                            )}
                          >
                            {item.fileCount !== null ? `${item.fileCount} 篇` : "—"}
                          </div>
                          <div className="text-[10px] text-dim font-mono tabular-nums truncate">
                            {item.totalChars !== null ? formatCharCount(item.totalChars) : "—"}
                          </div>
                        </div>

                        <div className="min-w-0">
                          <div className="text-[11px] text-dim flex items-center gap-1">
                            <Layers size={11} className="shrink-0" /> 向量切片
                          </div>
                          <div
                            className={cn(
                              "mt-1 font-mono tabular-nums text-sm font-semibold",
                              item.enabled ? "text-text" : "text-dim",
                            )}
                          >
                            {item.chunkCount !== null ? item.chunkCount : "—"}
                          </div>
                          <div
                            className={cn(
                              "text-[10px] truncate",
                              needsLegacyIndex || effectiveState === "queued"
                                ? "text-orange font-medium"
                                : effectiveState === "failed"
                                  ? "text-red font-medium"
                                  : "text-dim",
                            )}
                            title={chunkStatusText}
                          >
                            {chunkStatusText}
                          </div>
                        </div>

                        <div className="min-w-0">
                          <div className="text-[11px] text-dim flex items-center gap-1">
                            <Sparkles size={11} className="shrink-0" /> 自动沉淀
                          </div>
                          <div
                            className={cn(
                              "mt-1 font-mono tabular-nums text-sm font-semibold",
                              item.enabled ? "text-text" : "text-dim",
                            )}
                          >
                            {item.evolutionCount !== null ? `${item.evolutionCount} 次` : "—"}
                          </div>
                          <div className="text-[10px] text-dim truncate">
                            {item.highFreqSize > 0 ? "含高频题库" : "暂无高频题"}
                          </div>
                        </div>
                      </div>

                      {isInitialSeedBuild && (
                        <div className="mb-3 rounded-[4px] border border-primary/25 bg-primary/8 px-2.5 py-1.5 text-[11px] text-primary">
                          首次构建内置知识库索引，约需数分钟
                        </div>
                      )}
                      {effectiveState === "failed" && errorRequestId && (
                        <div className="mb-3 flex items-center gap-1.5 text-[11px] text-red">
                          <span>索引构建失败</span>
                          <Link
                            to={`/diagnostics?request_id=${encodeURIComponent(errorRequestId)}`}
                            onClick={(e) => e.stopPropagation()}
                            className="font-mono text-primary underline underline-offset-2 hover:text-primary/80"
                          >
                            诊断号 {errorRequestId}
                          </Link>
                        </div>
                      )}
                    </div>

                    {/* Card Footer */}
                    <div className="flex items-center justify-between gap-2 pt-0.5">
                      <div
                        className="flex items-center gap-1.5 text-[11px] text-dim min-w-0"
                        title={
                          latestUpdate
                            ? formatAbsoluteTime(latestUpdate)
                            : item.builtinUpdatedAt
                              ? `内置内容更新于 ${formatAbsoluteTime(item.builtinUpdatedAt)}`
                              : "尚未更新"
                        }
                      >
                        <Clock size={11} className="shrink-0" />
                        <span className="truncate">
                          {latestUpdate ? `更新于 ${formatRelativeTime(latestUpdate)}` : "尚未更新"}
                        </span>
                      </div>

                      <div className="flex items-center gap-1 md:gap-0.5 shrink-0">
                        <button
                          type="button"
                          disabled={isDeleting}
                          title={`编辑「${item.name}」名称与图标`}
                          aria-label={`编辑「${item.name}」`}
                          className="p-2 md:p-1.5 min-w-9 min-h-9 md:min-w-0 md:min-h-0 inline-flex items-center justify-center rounded text-dim hover:text-primary hover:bg-secondary/80 transition-colors cursor-pointer disabled:opacity-40 disabled:pointer-events-none"
                          onClick={(e) => {
                            e.stopPropagation();
                            onEditTopic({
                              key: item.key,
                              name: item.name,
                              icon: item.icon || "FileText",
                            });
                          }}
                        >
                          <Pencil size={13} />
                        </button>
                        <button
                          type="button"
                          disabled={submitting || isRebuilding || isDeleting}
                          title={
                            isRebuilding
                              ? `「${item.name}」正在构建，完成后可再次提交`
                              : isSharedSeed
                                ? `重建「${item.name}」个人索引`
                                : `增量重建「${item.name}」索引`
                          }
                          aria-label={`重建「${item.name}」索引`}
                          className="p-2 md:p-1.5 min-w-9 min-h-9 md:min-w-0 md:min-h-0 inline-flex items-center justify-center rounded text-dim hover:text-primary hover:bg-secondary/80 transition-colors cursor-pointer disabled:opacity-40 disabled:pointer-events-none"
                          onClick={(e) => {
                            e.stopPropagation();
                            onRebuildTopic(item.key, item.name);
                          }}
                        >
                          <RefreshCw size={13} className={cn(isRebuilding && "animate-spin")} />
                        </button>
                        <button
                          type="button"
                          disabled={isDeleting}
                          title={`删除「${item.name}」`}
                          aria-label={`删除「${item.name}」`}
                          className="p-2 md:p-1.5 min-w-9 min-h-9 md:min-w-0 md:min-h-0 inline-flex items-center justify-center rounded text-dim hover:text-red hover:bg-secondary/80 transition-colors cursor-pointer disabled:opacity-40 disabled:pointer-events-none"
                          onClick={(e) => {
                            e.stopPropagation();
                            onDeleteTopic(item.key);
                          }}
                        >
                          {isDeleting ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />}
                        </button>
                        <span className="inline-flex items-center gap-1 pl-1.5 text-xs font-medium text-primary group-hover:translate-x-0.5 transition-transform">
                          管理 <ArrowRight size={13} />
                        </span>
                      </div>
                    </div>
                  </CardContent>
                </Card>
              );
            })}

            {filter === "all" && !query.trim() && (
              <button
                type="button"
                onClick={onOpenCreateModal}
                className="min-h-[210px] rounded-[6px] border border-dashed border-border hover:border-primary/60 bg-transparent hover:bg-primary/[0.03] transition-colors flex flex-col items-center justify-center gap-2 p-6 text-dim hover:text-text cursor-pointer"
              >
                <div className="w-10 h-10 rounded-[6px] border border-dashed border-border flex items-center justify-center text-primary">
                  <Plus size={18} />
                </div>
                <div className="text-sm font-medium text-text">新增知识领域</div>
                <div className="text-xs text-dim text-center max-w-[220px]">
                  自定义专属技术方向，独立管理文档并控制是否参与训练
                </div>
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
