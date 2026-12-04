import { useEffect, useState } from "react";
import {
  Activity,
  CheckCircle2,
  ChevronDown,
  CircleDashed,
  Clock,
  FileText,
  Layers,
  Loader2,
  RefreshCw,
  Sparkles,
  XCircle,
} from "lucide-react";
import type {
  ChunkCounts,
  KnowledgeStats,
  RebuildTaskStatus,
} from "../../api/interview";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import type { TopicInfo } from "../../types/api";
import { formatAbsoluteTime, formatRelativeTime } from "./knowledgeUtils";

export function RebuildToolbarMenu({
  topics,
  selected,
  rebuildTasks,
  submitting,
  hasActiveTask,
  onRebuildCurrent,
  onRebuildAll,
}: {
  topics: Record<string, TopicInfo>;
  selected: string | null;
  rebuildTasks: RebuildTaskStatus[];
  submitting: boolean;
  hasActiveTask: boolean;
  onRebuildCurrent: () => void;
  onRebuildAll: () => void;
}) {
  const [open, setOpen] = useState(false);
  const topicKeys = Object.keys(topics);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open]);

  return (
    <div className="sig-workspace-toolbar ml-auto pr-1 relative flex items-center gap-2">
      {hasActiveTask && (
        <div className="hidden lg:flex items-center gap-2 text-xs text-dim px-3 py-1.5 rounded-md bg-primary/8 border border-primary/20 max-w-[280px]">
          <Loader2 size={14} className="animate-spin text-primary shrink-0" />
          <span className="truncate">
            {(() => {
              const active =
                rebuildTasks.find((t) => t.state === "running") ||
                rebuildTasks.find((t) => t.state === "pending");
              if (!active) return "构建中...";
              return `${active.label}：${active.message || active.state}`;
            })()}
          </span>
        </div>
      )}
      <Button
        variant="outline"
        size="sm"
        className="gap-1.5"
        aria-expanded={open}
        aria-haspopup="menu"
        onClick={() => setOpen((v) => !v)}
        disabled={topicKeys.length === 0 || submitting || hasActiveTask}
        title={hasActiveTask ? "已有构建任务在跑" : "重新向量化知识库"}
      >
        {submitting ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
        <span className="hidden sm:inline">{hasActiveTask ? "构建中..." : "初始化向量库"}</span>
        <ChevronDown size={12} />
      </Button>
      {open && (
        <>
          <div className="fixed inset-0 z-30" onClick={() => setOpen(false)} />
          <div className="absolute right-0 top-full mt-1 z-40 w-64 bg-card border border-border rounded-md shadow-lg overflow-hidden animate-fade-in">
            <button
              className="w-full px-4 py-2.5 text-sm text-left hover:bg-secondary/60 flex items-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
              onClick={() => {
                setOpen(false);
                onRebuildCurrent();
              }}
              disabled={!selected || hasActiveTask}
            >
              <RefreshCw size={14} className="text-primary" />
              <div className="flex-1">
                <div>重建当前模块（增量）</div>
                <div className="text-[11px] text-dim">
                  {selected ? `${topics[selected]?.name}，只嵌入变更文件` : "未选择"}
                </div>
              </div>
            </button>
            <div className="h-px bg-border" />
            <button
              className="w-full px-4 py-2.5 text-sm text-left hover:bg-secondary/60 flex items-center gap-2 disabled:opacity-50"
              onClick={() => {
                setOpen(false);
                onRebuildAll();
              }}
              disabled={hasActiveTask}
            >
              <Sparkles size={14} className="text-primary" />
              <div className="flex-1">
                <div>全量重建（所有模块）</div>
                <div className="text-[11px] text-dim">{topicKeys.length} 个领域，清空后全部重嵌入</div>
              </div>
            </button>
            <div className="h-px bg-border" />
            <div className="px-4 py-2 text-[11px] text-dim leading-relaxed bg-secondary/30">
              提交后任务在后台运行，关闭页面也不会中断；重新打开仍能看到进度。
            </div>
          </div>
        </>
      )}
    </div>
  );
}

export function RebuildTasksCard({
  topics,
  rebuildTasks,
  hasActiveTask,
  nowSec,
  onRefresh,
}: {
  topics: Record<string, TopicInfo>;
  rebuildTasks: RebuildTaskStatus[];
  hasActiveTask: boolean;
  nowSec: number;
  onRefresh: () => void;
}) {
  if (rebuildTasks.length === 0) return null;

  return (
    <Card className="mb-4 border-primary/20">
      <CardContent className="p-3.5 md:p-4">
        <div className="flex items-center justify-between mb-2.5">
          <div className="flex items-center gap-2">
            <RefreshCw size={14} className={cn("text-primary", hasActiveTask && "animate-spin")} />
            <span className="text-[13px] font-semibold">向量索引重建任务</span>
            {hasActiveTask && (
              <Badge variant="outline" className="text-[10px] bg-primary/10 border-primary/30 text-primary">
                {rebuildTasks.filter((t) => t.state === "running").length} 运行 /{" "}
                {rebuildTasks.filter((t) => t.state === "pending").length} 等待
              </Badge>
            )}
          </div>
          <Button variant="ghost" size="sm" className="h-7 text-[11px] text-dim" onClick={onRefresh}>
            刷新
          </Button>
        </div>
        <div className="flex flex-col gap-1.5">
          {rebuildTasks.map((t) => {
            const icon =
              t.state === "completed" ? (
                <CheckCircle2 size={14} className="text-green" />
              ) : t.state === "failed" ? (
                <XCircle size={14} className="text-red" />
              ) : t.state === "running" ? (
                <Loader2 size={14} className="animate-spin text-primary" />
              ) : (
                <CircleDashed size={14} className="text-dim" />
              );
            const stateText = ({ pending: "等待", running: "运行中", completed: "已完成", failed: "失败" } as const)[
              t.state
            ];
            const dur =
              t.finished_at && t.started_at
                ? `${Math.max(1, Math.round(t.finished_at - t.started_at))}s`
                : t.started_at
                  ? `${Math.max(1, Math.round(nowSec - t.started_at))}s+`
                  : "";
            const showBar = t.state === "running" && t.progress_total > 0;
            const pct = showBar ? Math.min(100, Math.round((t.progress_done / t.progress_total) * 100)) : 0;
            return (
              <div key={t.task_id} className="flex flex-col gap-1 px-2 py-1.5 rounded-md bg-secondary/30">
                <div className="flex items-center gap-2 text-[12px]">
                  {icon}
                  <span className="font-mono text-dim shrink-0 w-16 truncate" title={t.topic}>
                    {topics[t.topic]?.name ?? t.topic}
                  </span>
                  <span className="flex-1 truncate text-text/80">{t.message || stateText}</span>
                  {t.retry_count > 0 && t.state !== "completed" && (
                    <span className="text-orange text-[11px] shrink-0">重试 {t.retry_count}/2</span>
                  )}
                  {t.file_count > 0 && <span className="text-dim text-[11px] shrink-0">{t.file_count} 文件</span>}
                  {dur && <span className="text-dim text-[11px] shrink-0 font-mono">{dur}</span>}
                  {t.error && (
                    <span className="text-red text-[11px] shrink-0 truncate max-w-[120px]" title={t.error}>
                      {t.error}
                    </span>
                  )}
                </div>
                {showBar && (
                  <div className="flex items-center gap-2 pl-[22px]">
                    <div className="flex-1 h-1.5 bg-secondary overflow-hidden">
                      <div className="h-full bg-primary transition-all duration-500" style={{ width: `${pct}%` }} />
                    </div>
                    <span className="text-dim text-[11px] shrink-0 font-mono w-24 text-right">
                      {t.progress_done}/{t.progress_total} ({pct}%)
                    </span>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </CardContent>
    </Card>
  );
}

export function KnowledgeEvolutionCard({
  stats,
  chunkCounts,
  onRefresh,
}: {
  stats: KnowledgeStats | null;
  chunkCounts: ChunkCounts | null;
  onRefresh: () => void;
}) {
  if (!stats) return null;
  return (
    <Card
      className="mb-4"
      style={{
        borderColor: "color-mix(in srgb, var(--sig-accent) 25%, transparent)",
        background: "color-mix(in srgb, var(--sig-accent) 4%, transparent)",
      }}
    >
      <CardContent className="p-3.5 md:p-4">
        <div className="flex items-start gap-3 flex-wrap">
          <div className="w-9 h-9 rounded-md bg-primary/10 text-primary flex items-center justify-center shrink-0">
            <Activity size={16} />
          </div>
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2 flex-wrap mb-1.5">
              <span className="text-[13px] font-semibold text-text">知识进化状态</span>
              {stats.evolution_count > 0 ? (
                <Badge variant="outline" className="text-[10px] bg-green/10 border-green/30 text-green">
                  已沉淀 {stats.evolution_count} 次
                </Badge>
              ) : (
                <Badge variant="outline" className="text-[10px] text-dim">
                  暂无自动沉淀
                </Badge>
              )}
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-1 text-[12px] text-dim">
              <div className="flex items-center gap-1.5" title={formatAbsoluteTime(stats.last_evolved_at)}>
                <Sparkles size={12} className="text-primary/70" />
                <span>最近自我进化：</span>
                <span className={cn("font-mono", stats.last_evolved_at ? "text-text" : "text-dim/60")}>
                  {stats.last_evolved_at ? formatRelativeTime(stats.last_evolved_at) : "—"}
                </span>
                {stats.last_evolved_file && (
                  <span className="text-dim/70 truncate">· {stats.last_evolved_file}</span>
                )}
              </div>
              <div className="flex items-center gap-1.5" title={formatAbsoluteTime(stats.last_any_update_at)}>
                <Clock size={12} className="text-tertiary/70" />
                <span>任意更新：</span>
                <span className={cn("font-mono", stats.last_any_update_at ? "text-text" : "text-dim/60")}>
                  {stats.last_any_update_at ? formatRelativeTime(stats.last_any_update_at) : "—"}
                </span>
              </div>
              <div className="flex items-center gap-1.5" title={formatAbsoluteTime(stats.last_high_freq_at)}>
                <FileText size={12} className="text-orange/80" />
                <span>高频题库更新：</span>
                <span className={cn("font-mono", stats.last_high_freq_at ? "text-text" : "text-dim/60")}>
                  {stats.last_high_freq_at ? formatRelativeTime(stats.last_high_freq_at) : "—"}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <FileText size={12} className="text-info/80" />
                <span>文件总数：</span>
                <span className="font-mono text-text">{stats.file_count}</span>
              </div>
              <div className="flex items-center gap-1.5" title="知识库所有文件的总字数">
                <FileText size={12} className="text-green/80" />
                <span>总字数：</span>
                <span className="font-mono text-text">
                  {stats.total_chars >= 10000
                    ? `${(stats.total_chars / 10000).toFixed(1)} 万字`
                    : `${stats.total_chars ?? 0} 字`}
                </span>
              </div>
              <div className="flex items-center gap-1.5" title="该模块向量化后的 chunk 数；括号内为全库总数">
                <Layers size={12} className="text-primary/70" />
                <span>向量块：</span>
                <span className="font-mono text-text">{stats.chunk_count ?? 0}</span>
                {chunkCounts && <span className="text-dim/70">（全库 {chunkCounts.total}）</span>}
              </div>
            </div>
          </div>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 text-[11px] text-dim shrink-0"
            onClick={onRefresh}
            title="刷新统计"
          >
            刷新
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
