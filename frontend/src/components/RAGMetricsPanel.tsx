import { useState } from "react";
import { ChevronDown, ChevronUp, FileText } from "lucide-react";
import { cn } from "@/lib/utils";
import { fmtPct01, metricColorClass, metricBarClass, metricTierLabel, metricBarPct } from "@/lib/metrics";
import { MetricInfoTooltip } from "@/components/MetricInfoTooltip";
import type { RAGRetrievalMetrics, SparseRetrievalStatus } from "@/types/generation";

interface RAGMetricsPanelProps {
  metrics: RAGRetrievalMetrics & { from_cache?: boolean };
}

const METRIC_KEYS: (keyof Pick<RAGRetrievalMetrics, "relevance" | "coverage" | "diversity">)[] = [
  "relevance",
  "coverage",
  "diversity",
];

const METRIC_LABEL: Record<string, string> = {
  relevance: "相关度",
  coverage: "覆盖度",
  diversity: "多样性",
};

function formatScoreNum(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return value.toFixed(3);
}

export function RAGMetricsPanel({ metrics }: RAGMetricsPanelProps) {
  const [expanded, setExpanded] = useState(false);
  const chunks = metrics.chunk_details ?? [];
  const detail = (metrics.detail ?? {}) as Record<string, any>;
  const denseChunks = metrics.dense_chunks ?? (typeof detail.dense_chunks === "number" ? detail.dense_chunks : undefined);
  const sparseChunks = metrics.sparse_chunks ?? (typeof detail.sparse_chunks === "number" ? detail.sparse_chunks : undefined);
  const sparseOnlyChunks =
    metrics.sparse_only_chunks ?? (typeof detail.sparse_only_chunks === "number" ? detail.sparse_only_chunks : undefined);
  const sparseStatus = (metrics.sparse_status ?? detail.sparse_status) as SparseRetrievalStatus | undefined;
  const sparseFailures = (metrics.sparse_failures ?? detail.sparse_failures) as string[] | undefined;
  const denseUnavailable = Boolean(
    metrics.dense_unavailable ??
    metrics.dense_index_not_ready ??
    detail.dense_unavailable ??
    detail.dense_index_not_ready ??
    (denseChunks === 0 && (sparseChunks ?? 0) > 0 && (metrics.failed_queries ?? 0) > 0),
  );
  const hasComposition = denseChunks != null || sparseChunks != null;

  return (
    <div className="rounded-md border border-border/60 bg-muted/30 p-3 space-y-2">
      <div className="flex items-center justify-between gap-2 flex-wrap text-xs">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="font-medium text-muted-fg">RAG 检索质量</span>
          {metrics.from_cache && (
            <span
              className="sig-badge text-[10px] py-0.5 px-1.5"
              title="本次检索命中上下文缓存，指标沿用缓存源检索结果"
            >
              缓存复用
            </span>
          )}
          {hasComposition && (
            <span className="sig-badge text-[10px] py-0.5 px-1.5 font-mono">
              向量 {denseChunks ?? 0} 条 · 关键词 {sparseChunks ?? 0} 条
              {(sparseOnlyChunks ?? 0) > 0 ? ` · 仅关键词 +${sparseOnlyChunks}` : ""}
            </span>
          )}
          {sparseStatus === "degraded" && (
            <span
              className="sig-badge sig-badge-warning text-[10px] py-0.5 px-1.5"
              title={sparseFailures?.length ? sparseFailures.join("；") : "BM25 关键词检索降级"}
            >
              关键词检索已降级
            </span>
          )}
          {denseUnavailable && (
            <span
              className="sig-badge sig-badge-warning text-[10px] py-0.5 px-1.5"
              title="向量索引重建中或暂不可用，本轮仅使用关键词检索"
            >
              索引重建中
            </span>
          )}
        </div>
        {chunks.length > 0 && (
          <button
            onClick={() => setExpanded(!expanded)}
            className="flex items-center gap-1 text-[11px] text-muted-fg hover:text-foreground transition-colors"
          >
            {chunks.length} 个片段
            {expanded ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
          </button>
        )}
      </div>

      <div className="grid grid-cols-3 gap-2">
        {METRIC_KEYS.map((key) => {
          const val = metrics[key];
          return (
            <MetricInfoTooltip key={key} metricKey={key}>
              <div className="rounded-lg bg-card/60 border border-border/40 px-2 py-2 sm:px-3">
                <div className="text-[11px] text-muted-fg mb-1">{METRIC_LABEL[key]}</div>
                <div className="flex flex-wrap items-baseline gap-x-1 gap-y-0.5 sm:gap-1.5">
                  <span className={cn("text-base sm:text-lg font-semibold font-mono tabular-nums", val != null ? metricColorClass(val, key) : "text-muted-fg")}>
                    {fmtPct01(val)}
                  </span>
                  {val != null && (
                    <span className={cn("text-[11px] font-medium", metricColorClass(val, key))}>
                      {metricTierLabel(val, key)}
                    </span>
                  )}
                </div>
                <div className="mt-1 h-1 rounded-full bg-muted overflow-hidden">
                  {val != null && (
                    <div
                      className={cn("h-full rounded-full transition-all duration-500", metricBarClass(val, key))}
                      style={{ width: metricBarPct(val, key) }}
                    />
                  )}
                </div>
              </div>
            </MetricInfoTooltip>
          );
        })}
      </div>

      {expanded && chunks.length > 0 && (
        <div className="space-y-1 pt-1">
          {chunks.map((chunk, i) => {
            const hasSplitScores = chunk.dense_score !== undefined || chunk.sparse_score !== undefined;
            return (
              <div
                key={i}
                className="flex flex-wrap sm:flex-nowrap items-center gap-x-2 gap-y-1 sm:gap-2 text-[11px] px-2 py-1 rounded bg-card/40 border border-border/30"
              >
                <span className={cn("font-mono tabular-nums shrink-0 w-12 text-right", metricColorClass(chunk.score, "relevance"))}>
                  {fmtPct01(chunk.score)}
                </span>
                <FileText size={11} className="text-muted-fg shrink-0" />
                <span className="truncate text-muted-fg flex-1 min-w-0" title={chunk.source}>
                  {chunk.source || "unknown"}
                </span>
                {hasSplitScores && (
                  <span className="font-mono tabular-nums text-[10px] text-muted-fg shrink-0 basis-full pl-14 sm:basis-auto sm:pl-0">
                    向量 {formatScoreNum(chunk.dense_score)} · 关键词 {formatScoreNum(chunk.sparse_score)}
                  </span>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
