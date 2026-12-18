import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  CheckCircle2,
  ChevronDown,
  CircleDashed,
  Copy,
  Layers,
  Loader2,
  RefreshCw,
  Sparkles,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import {
  extractTopicNameMap,
  resolveTopicDisplayName,
  type RebuildTaskStatus,
} from "../../api/interview";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import type { TopicInfo } from "../../types/api";
import { translateRebuildMessage } from "./knowledgeUtils";

function formatEtaText(startedAt: number, nowSec: number, done: number, total: number): string {
  if (total <= 0 || done <= 0 || done >= total || startedAt <= 0) return "";
  if (done / total < 0.05) return "";
  const elapsed = Math.max(1, nowSec - startedAt);
  const remSec = Math.max(1, Math.round((elapsed / done) * (total - done)));
  if (remSec >= 60) return `预计剩余约 ${Math.ceil(remSec / 60)} 分钟`;
  return `预计剩余约 ${remSec} 秒`;
}

export function RebuildToolbarMenu({
  topics,
  selected,
  rebuildTasks,
  submitting,
  hasActiveTask,
  isSharedSeed = false,
  onRebuildCurrent,
  onForceRebuildCurrent,
  onRebuildAll,
}: {
  topics: Record<string, TopicInfo>;
  selected: string | null;
  rebuildTasks: RebuildTaskStatus[];
  submitting: boolean;
  hasActiveTask: boolean;
  isSharedSeed?: boolean;
  onRebuildCurrent?: () => void;
  onForceRebuildCurrent?: () => void;
  onRebuildAll: () => void;
}) {
  const [open, setOpen] = useState(false);
  const topicKeys = Object.keys(topics);
  const topicNames = useMemo(() => extractTopicNameMap(topics), [topics]);

  const selectedIsRebuilding = Boolean(
    selected &&
      rebuildTasks.some(
        (t) => t.topic === selected && (t.state === "pending" || t.state === "running"),
      ),
  );
  const selectedName = selected ? resolveTopicDisplayName(selected, undefined, topicNames) : "";

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open]);

  return (
    <div className="relative flex items-center gap-2">
      {hasActiveTask && (
        <div className="hidden lg:flex items-center gap-2 text-xs text-dim px-3 py-1.5 rounded-md bg-primary/8 border border-primary/20 max-w-[280px]">
          <Loader2 size={14} className="animate-spin text-primary shrink-0" />
          <span className="truncate">
            {(() => {
              const active =
                rebuildTasks.find((t) => t.state === "running") ||
                rebuildTasks.find((t) => t.state === "pending");
              if (!active) return "正在更新索引…";
              const name = resolveTopicDisplayName(active.topic, active.topic_name, topicNames);
              const msg = translateRebuildMessage(active.message);
              return `${name}：${msg || (active.state === "running" ? "正在更新索引…" : "排队中")}`;
            })()}
          </span>
        </div>
      )}
      <div className="relative">
        <Button
          variant="outline"
          size="sm"
          className="gap-1.5"
          aria-expanded={open}
          aria-haspopup="menu"
          onClick={() => setOpen((v) => !v)}
          disabled={topicKeys.length === 0 || submitting || (selected === null && hasActiveTask)}
          title={
            selected !== null && selectedIsRebuilding
              ? `「${selectedName}」正在构建，完成后可再次提交`
              : selected === null && hasActiveTask
                ? "已有全量构建任务在跑"
                : "管理向量索引"
          }
        >
          {submitting ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
          <span className="text-xs">
            {selectedIsRebuilding || (selected === null && hasActiveTask) ? "构建中..." : "向量索引"}
          </span>
          <ChevronDown size={12} />
        </Button>
        {open && (
          <>
            <div className="fixed inset-0 z-30" onClick={() => setOpen(false)} />
            <div className="fixed inset-x-3 top-auto mt-1 z-40 sm:absolute sm:inset-x-auto sm:right-0 sm:top-full sm:w-72 bg-card border border-border rounded-md shadow-lg overflow-hidden animate-fade-in">
            {selected && onRebuildCurrent && (
              <>
                <button
                  type="button"
                  className="w-full px-4 py-2.5 text-sm text-left hover:bg-secondary/60 flex items-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
                  onClick={() => {
                    setOpen(false);
                    onRebuildCurrent();
                  }}
                  disabled={selectedIsRebuilding}
                  title={
                    selectedIsRebuilding
                      ? `「${selectedName}」正在构建，完成后可再次提交`
                      : undefined
                  }
                >
                  <RefreshCw size={14} className="text-primary shrink-0" />
                  <div className="flex-1 min-w-0">
                    <div>{isSharedSeed ? "重建我的改动索引（增量）" : "重建当前领域（增量）"}</div>
                    <div className="text-[11px] text-dim truncate">
                      {selectedIsRebuilding
                        ? `「${selectedName}」正在构建，完成后可再次提交`
                        : isSharedSeed
                          ? "只重建我的修改与新增，内置部分由系统维护"
                          : `${selectedName}，只嵌入变更文件`}
                    </div>
                  </div>
                </button>
                {onForceRebuildCurrent && (
                  <>
                    <div className="h-px bg-border" />
                    <button
                      type="button"
                      className="w-full px-4 py-2.5 text-sm text-left hover:bg-secondary/60 flex items-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
                      onClick={() => {
                        setOpen(false);
                        onForceRebuildCurrent();
                      }}
                      disabled={selectedIsRebuilding}
                      title={
                        selectedIsRebuilding
                          ? `「${selectedName}」正在构建，完成后可再次提交`
                          : undefined
                      }
                    >
                      <Layers size={14} className="text-primary shrink-0" />
                      <div className="flex-1 min-w-0">
                        <div>{isSharedSeed ? "重建我的改动索引（全量）" : "强制全量重建当前领域"}</div>
                        <div className="text-[11px] text-dim truncate">
                          {isSharedSeed
                            ? "只重建我的修改与新增，内置部分由系统维护"
                            : "清空该领域向量并全部重嵌入"}
                        </div>
                      </div>
                    </button>
                  </>
                )}
                <div className="h-px bg-border" />
              </>
            )}
            <button
              type="button"
              className="w-full px-4 py-2.5 text-sm text-left hover:bg-secondary/60 flex items-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
              onClick={() => {
                setOpen(false);
                onRebuildAll();
              }}
              disabled={hasActiveTask}
            >
              <Sparkles size={14} className="text-primary shrink-0" />
              <div className="flex-1 min-w-0">
                <div>{isSharedSeed ? "重建我的改动索引（所有领域）" : "全量重建（所有领域）"}</div>
                <div className="text-[11px] text-dim">
                  {isSharedSeed
                    ? `${topicKeys.length} 个领域 · 只重建我的修改与新增，内置部分由系统维护`
                    : `${topicKeys.length} 个领域，清空后全部重嵌入`}
                </div>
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
  const topicNames = useMemo(() => extractTopicNameMap(topics), [topics]);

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
                {rebuildTasks.filter((t) => t.state === "running").length} 准备中 /{" "}
                {rebuildTasks.filter((t) => t.state === "pending").length} 排队中
              </Badge>
            )}
          </div>
          <Button variant="ghost" size="sm" className="h-7 text-[11px] text-dim" onClick={onRefresh}>
            刷新
          </Button>
        </div>
        <div className="flex flex-col gap-1.5">
          {rebuildTasks.map((t) => {
            const displayName = resolveTopicDisplayName(t.topic, t.topic_name, topicNames);
            const icon =
              t.state === "completed" ? (
                <CheckCircle2 size={14} className="text-green shrink-0" />
              ) : t.state === "failed" ? (
                <XCircle size={14} className="text-red shrink-0" />
              ) : t.state === "running" ? (
                <Loader2 size={14} className="animate-spin text-primary shrink-0" />
              ) : (
                <CircleDashed size={14} className="text-dim shrink-0" />
              );
            const stateText = (
              { pending: "排队中", running: "准备中", completed: "可检索", failed: "失败" } as const
            )[t.state];
            const queueText =
              t.state === "pending" && t.queue_position != null
                ? t.queue_position > 1
                  ? `排队中（前面还有 ${t.queue_position - 1} 个任务）`
                  : "排队中（队列第 1 位，即将开始）"
                : "";
            const translatedMessage = translateRebuildMessage(t.message);
            const primaryText =
              queueText ||
              translatedMessage ||
              (t.state === "running" ? "正在更新索引…" : stateText);
            const dur =
              t.finished_at && t.started_at
                ? `${Math.max(1, Math.round(t.finished_at - t.started_at))}s`
                : t.started_at
                  ? `${Math.max(1, Math.round(nowSec - t.started_at))}s+`
                  : "";
            const showBar = t.state === "running" && t.progress_total > 0;
            const pct = showBar ? Math.min(100, Math.round((t.progress_done / t.progress_total) * 100)) : 0;
            const etaText = showBar
              ? formatEtaText(t.started_at, nowSec, t.progress_done, t.progress_total)
              : "";
            const maxRetries = t.max_retries ?? 2;
            const requestId = t.origin_request_id || t.request_id || "";

            return (
              <div key={t.task_id} className="flex flex-col gap-1 px-2.5 py-2 rounded-md bg-secondary/30">
                <div className="flex flex-wrap items-center gap-2 text-[12px]">
                  {icon}
                  <span className="font-medium text-text shrink-0 max-w-[140px] truncate" title={displayName}>
                    {displayName}
                  </span>
                  <span className="flex-1 min-w-[120px] truncate text-text/80">{primaryText}</span>
                  {t.is_initial_seed_build && (t.state === "pending" || t.state === "running") && (
                    <Badge
                      variant="outline"
                      className="text-[10px] px-1.5 py-0 bg-primary/8 border-primary/25 text-primary shrink-0"
                    >
                      首次构建内置知识库索引，约需数分钟
                    </Badge>
                  )}
                  {t.retry_count > 0 && t.state !== "completed" && (
                    <span className="text-orange text-[11px] shrink-0">
                      重试 {t.retry_count}/{maxRetries}
                    </span>
                  )}
                  {t.file_count > 0 && <span className="text-dim text-[11px] shrink-0">{t.file_count} 文件</span>}
                  {dur && <span className="text-dim text-[11px] shrink-0 font-mono">{dur}</span>}
                  {t.error && (
                    <span className="text-red text-[11px] shrink-0 truncate max-w-[180px]" title={t.error}>
                      {translateRebuildMessage(t.error)}
                    </span>
                  )}
                </div>
                {showBar && (
                  <div className="flex items-center gap-2 pl-[22px]">
                    <div className="flex-1 h-1.5 bg-secondary overflow-hidden rounded-full">
                      <div className="h-full bg-primary transition-all duration-500" style={{ width: `${pct}%` }} />
                    </div>
                    <span className="text-dim text-[11px] shrink-0 font-mono text-right">
                      {t.progress_done}/{t.progress_total} ({pct}%)
                      {etaText ? ` · ${etaText}` : ""}
                    </span>
                  </div>
                )}
                {t.state === "failed" && requestId && (
                  <div className="flex flex-wrap items-center gap-2 pl-[22px] text-[11px] text-dim">
                    <span>诊断号：</span>
                    <Link
                      to={`/diagnostics?request_id=${encodeURIComponent(requestId)}`}
                      className="font-mono text-primary underline underline-offset-2 hover:text-primary/80"
                    >
                      {requestId}
                    </Link>
                    <button
                      type="button"
                      className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-border bg-bg hover:bg-secondary/60 text-dim hover:text-text cursor-pointer"
                      onClick={async () => {
                        try {
                          await navigator.clipboard.writeText(requestId);
                          toast.success("已复制诊断号");
                        } catch {
                          toast.error("复制失败，请手动选择");
                        }
                      }}
                    >
                      <Copy size={10} /> 复制
                    </button>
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
