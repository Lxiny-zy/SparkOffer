import { CheckCircle2, Circle, Loader2, XCircle, AlertTriangle } from "lucide-react";
import { useMemo } from "react";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { VectorEmojiText } from "./VectorEmoji";

import type { PipelineStageEvent, RAGRetrievalMetrics, SparseRetrievalStatus } from "@/types/generation";

/**
 * 5 known stages — order matters for rendering. Keep in sync with
 * backend/graphs/drill_pipeline.py: STAGE_NAMES.
 */
const STAGE_ORDER = ["prepare", "retrieve", "generate", "validate", "finalize"] as const;
type StageKey = (typeof STAGE_ORDER)[number];

const STAGE_LABELS: Record<StageKey, string> = {
  prepare: "准备上下文",
  retrieve: "检索知识库",
  generate: "AI 生成题目",
  validate: "校验",
  finalize: "持久化",
};

export interface PipelineStageState {
  status: "pending" | "running" | "ok" | "error";
  duration_ms?: number;
  detail?: string;
  startedAt?: number;
  rag_metrics?: RAGRetrievalMetrics;
  dense_chunks?: number;
  sparse_chunks?: number;
  sparse_only_chunks?: number;
  sparse_status?: SparseRetrievalStatus;
  sparse_failures?: string[];
  dense_unavailable?: boolean;
  index_not_ready?: boolean;
}

export type PipelineStages = Record<string, PipelineStageState>;

interface PipelineTimelineProps {
  stages: PipelineStages;
  /** A saved snapshot can lack events; never portray absent stages as waiting. */
  historical?: boolean;
  /** When true, totals and bottleneck highlight are computed across all done stages. */
  totalHighlight?: boolean;
}

/**
 * Stack the 5 known pipeline stages with per-stage timing.
 * - Stages without events yet show "等待中..."
 * - Currently running stage shows a spinner
 * - The slowest finished stage is highlighted as the bottleneck so the user
 *   can spot where to optimize next.
 */
export function PipelineTimeline({ stages, totalHighlight = true, historical = false }: PipelineTimelineProps) {
  const { totalMs, slowestStage } = useMemo(() => {
    let total = 0;
    let slowest: StageKey | null = null;
    let slowestMs = -1;
    for (const key of STAGE_ORDER) {
      const s = stages[key];
      if (s?.status === "ok" && typeof s.duration_ms === "number") {
        total += s.duration_ms;
        if (s.duration_ms > slowestMs) {
          slowestMs = s.duration_ms;
          slowest = key;
        }
      }
    }
    return { totalMs: total, slowestStage: slowest };
  }, [stages]);

  return (
    <div className="rounded-md border border-border/60 bg-muted/30 p-3 space-y-2">
      <div className="flex items-center justify-between text-xs">
        <span className="font-medium text-muted-fg">{historical ? "已记录阶段 · 耗时" : "出题流水线 · 阶段耗时"}</span>
        {totalHighlight && totalMs > 0 && (
          <Badge variant="outline" className="font-mono">
            总计 {formatMs(totalMs)}
          </Badge>
        )}
      </div>

      <ol className="space-y-1.5">
        {STAGE_ORDER.map((key) => {
          const state = stages[key];
          if (historical && !state) return null;
          const isBottleneck =
            !historical && slowestStage === key && state?.status === "ok" && totalMs > 0 && (state.duration_ms ?? 0) > totalMs * 0.4;
          return (
            <StageRow
              key={key}
              label={STAGE_LABELS[key]}
              state={state ?? { status: "pending" }}
              bottleneck={isBottleneck}
              historical={historical}
            />
          );
        })}
      </ol>
    </div>
  );
}

interface StageRowProps {
  label: string;
  state: PipelineStageState;
  bottleneck: boolean;
  historical: boolean;
}

function StageRow({ label, state, bottleneck, historical }: StageRowProps) {
  const isError = state.status === "error";
  const isRunning = state.status === "running";
  const isOk = state.status === "ok";
  const isPending = state.status === "pending";
  const rm = state.rag_metrics;
  const denseChunks = state.dense_chunks ?? rm?.dense_chunks;
  const sparseChunks = state.sparse_chunks ?? rm?.sparse_chunks;
  const sparseOnlyChunks = state.sparse_only_chunks ?? rm?.sparse_only_chunks;
  const sparseStatus = state.sparse_status ?? rm?.sparse_status;
  const sparseFailures = state.sparse_failures ?? rm?.sparse_failures;
  const denseUnavailable = Boolean(
    state.dense_unavailable ??
    state.index_not_ready ??
    rm?.dense_unavailable ??
    rm?.dense_index_not_ready ??
    (state.detail?.includes("向量索引准备中") || state.detail?.includes("索引重建中")),
  );
  const hasComposition = denseChunks != null || sparseChunks != null;

  return (
    <li
      className={cn(
        "flex flex-col gap-1 rounded-md px-2 py-1.5 text-[13px] transition-colors",
        isRunning && "bg-primary/8",
        bottleneck && "border border-orange/40 bg-orange/5",
      )}
    >
      <div className="flex flex-wrap sm:flex-nowrap items-center gap-x-2.5 gap-y-0.5 sm:gap-2.5">
        <span className="shrink-0">
          {isPending && <Circle size={14} className="text-muted-fg/60" />}
          {isRunning && (historical ? <Circle size={14} className="text-muted-fg" /> : <Loader2 size={14} className="text-primary animate-spin" />)}
          {isOk && <CheckCircle2 size={14} className="text-green" />}
          {isError && <XCircle size={14} className="text-red" />}
        </span>

        <span
          className={cn(
            "shrink-0 font-medium",
            isPending && "text-muted-fg/70",
            isError && "text-red",
          )}
        >
          {label}
        </span>

        {state.detail && (
          <span className="order-last basis-full pl-6 pt-0.5 whitespace-normal break-words text-[11px] text-muted-fg sm:order-none sm:basis-auto sm:pl-0 sm:pt-0 sm:truncate sm:flex-1 min-w-0">
            <VectorEmojiText text={state.detail} />
          </span>
        )}
        <span className={cn("flex-1", state.detail && "sm:hidden")} />

        {bottleneck && (
          <Badge variant="outline" className="border-orange/50 text-orange gap-1 text-[10px] font-mono">
            <AlertTriangle size={10} /> 瓶颈
          </Badge>
        )}

        {typeof state.duration_ms === "number" && (
          <span
            className={cn(
              "shrink-0 font-mono text-[11px] tabular-nums",
              isError ? "text-red" : "text-muted-fg",
              bottleneck && "text-orange font-semibold",
            )}
          >
            {formatMs(state.duration_ms)}
          </span>
        )}
        {isRunning && !state.duration_ms && (
          <span className="shrink-0 font-mono text-[11px] tabular-nums text-primary/80">{historical ? "未记录完成" : "运行中…"}</span>
        )}
        {isPending && (
          <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted-fg/60">等待中</span>
        )}
      </div>

      {(hasComposition || sparseStatus === "degraded" || denseUnavailable) && (
        <div className="flex flex-wrap items-center gap-1.5 pl-6 text-[10px]">
          {hasComposition && (
            <span className="sig-badge py-0 px-1.5 font-mono text-[10px]">
              向量 {denseChunks ?? 0} 条 · 关键词 {sparseChunks ?? 0} 条
              {(sparseOnlyChunks ?? 0) > 0 ? ` · 仅关键词 +${sparseOnlyChunks}` : ""}
            </span>
          )}
          {sparseStatus === "degraded" && (
            <span
              className="sig-badge sig-badge-warning py-0 px-1.5 text-[10px]"
              title={sparseFailures?.length ? sparseFailures.join("；") : "BM25 关键词检索降级"}
            >
              关键词检索已降级
            </span>
          )}
          {denseUnavailable && (
            <span
              className="sig-badge sig-badge-warning py-0 px-1.5 text-[10px]"
              title="向量索引重建中，本轮向量检索未就绪"
            >
              索引重建中
            </span>
          )}
        </div>
      )}
    </li>
  );
}

function formatMs(ms: number): string {
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`;
  return `${Math.round(ms)}ms`;
}

/** Reducer-style helper: apply a server pipeline_stage event to a stages map. */
export function applyStageEvent(prev: PipelineStages, evt: PipelineStageEvent): PipelineStages {
  const next: PipelineStages = { ...prev };
  const current = next[evt.stage] ?? { status: "pending" };
  const retrieval = evt.retrieval ?? {};
  const denseChunks = evt.rag_metrics?.dense_chunks ?? evt.dense_chunks ?? retrieval.dense_chunks;
  const sparseChunks = evt.rag_metrics?.sparse_chunks ?? evt.sparse_chunks ?? retrieval.sparse_chunks;
  const sparseOnlyChunks = evt.rag_metrics?.sparse_only_chunks ?? evt.sparse_only_chunks ?? retrieval.sparse_only_chunks;
  const sparseStatus = evt.rag_metrics?.sparse_status ?? evt.sparse_status ?? retrieval.sparse_status;
  const sparseFailures = evt.rag_metrics?.sparse_failures ?? evt.sparse_failures ?? retrieval.sparse_failures;
  const denseUnavailable =
    evt.rag_metrics?.dense_unavailable ??
    evt.rag_metrics?.dense_index_not_ready ??
    evt.dense_unavailable ??
    evt.dense_index_not_ready ??
    retrieval.dense_unavailable ??
    retrieval.dense_index_not_ready;
  const enrichedRagMetrics = evt.rag_metrics
    ? {
        ...evt.rag_metrics,
        ...(denseChunks !== undefined ? { dense_chunks: denseChunks } : {}),
        ...(sparseChunks !== undefined ? { sparse_chunks: sparseChunks } : {}),
        ...(sparseOnlyChunks !== undefined ? { sparse_only_chunks: sparseOnlyChunks } : {}),
        ...(sparseStatus !== undefined ? { sparse_status: sparseStatus } : {}),
        ...(sparseFailures !== undefined ? { sparse_failures: sparseFailures } : {}),
        ...(denseUnavailable !== undefined ? { dense_unavailable: denseUnavailable, dense_index_not_ready: denseUnavailable } : {}),
      }
    : undefined;
  if (evt.status === "start") {
    next[evt.stage] = { ...current, status: "running", startedAt: evt.ts };
  } else if (evt.status === "ok") {
    next[evt.stage] = {
      ...current,
      status: "ok",
      duration_ms: evt.duration_ms,
      detail: evt.detail,
      rag_metrics: enrichedRagMetrics,
      dense_chunks: denseChunks,
      sparse_chunks: sparseChunks,
      sparse_only_chunks: sparseOnlyChunks,
      sparse_status: sparseStatus,
      sparse_failures: sparseFailures,
      dense_unavailable: denseUnavailable,
      index_not_ready: evt.index_not_ready,
    };
  } else if (evt.status === "error") {
    next[evt.stage] = {
      ...current,
      status: "error",
      duration_ms: evt.duration_ms,
      detail: evt.detail,
    };
  }
  return next;
}

export const PIPELINE_STAGE_ORDER = STAGE_ORDER;
