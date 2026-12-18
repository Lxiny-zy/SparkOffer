import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import {
  PolarAngleAxis,
  PolarGrid,
  PolarRadiusAxis,
  Radar,
  RadarChart,
  ResponsiveContainer,
} from "recharts";
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  Database,
  FlaskConical,
  History,
  Loader2,
  RefreshCw,
} from "lucide-react";
import {
  getRagEvalRun,
  type RagEvalKind,
  type RagEvalQuestionDetail,
  type RagEvalRun,
  type RagEvalStatus,
  type RagEvalSummary,
  type RagRetrievalMode,
} from "@/api/ragEval";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { EvalProgress, MetricCard, MetricPill } from "./RagDashboardPrimitives";
import type { RagEvalStorageScope } from "./ragEvalStorage";
import {
  evalKindLabel,
  evalMetricValue,
  FROZEN_RESULT_METRICS,
  manifestCorpusHash,
  manifestDatasetHash,
  retrievalModeLabel,
  runComparableGroupKey,
  runComparisonSignature,
  runCorpusHash,
  runDatasetHash,
  runEvalKind,
  runExecutionProfile,
  runPipelineBadgeLabel,
  runRetrievalMode,
  shortHash,
  strictComparisonEligibility,
  SYNTHETIC_RESULT_METRICS,
} from "./ragEvalUtils";

export interface OfflineRagBenchmarkSectionProps {
  selectedTopic: string;
  topics: Record<string, any>;
  evalStorageScope: RagEvalStorageScope | null;
  evalKind: RagEvalKind;
  onEvalKindChange: (kind: RagEvalKind) => void;
  retrievalMode: RagRetrievalMode;
  onRetrievalModeChange: (mode: RagRetrievalMode) => void;
  judgeMode: "standard" | "full";
  onJudgeModeChange: (mode: "standard" | "full") => void;
  nQuestions: number;
  onNQuestionsChange: (count: number) => void;
  evalStatus: RagEvalStatus | null;
  evalRunning: boolean;
  evalError: string | null;
  evalRecoveryJobId: string | null;
  onRunEval: () => void;
  onRetryEvalPolling: () => void;
  onAbandonEvalPolling: () => void;
  evalRuns: RagEvalRun[];
  evalHistoryLoading: boolean;
  evalHistoryError: string | null;
}

export function OfflineRagBenchmarkSection({
  selectedTopic,
  topics,
  evalStorageScope,
  evalKind,
  onEvalKindChange,
  retrievalMode,
  onRetrievalModeChange,
  judgeMode,
  onJudgeModeChange,
  nQuestions,
  onNQuestionsChange,
  evalStatus,
  evalRunning,
  evalError,
  evalRecoveryJobId,
  onRunEval,
  onRetryEvalPolling,
  onAbandonEvalPolling,
  evalRuns,
  evalHistoryLoading,
  evalHistoryError,
}: OfflineRagBenchmarkSectionProps) {
  return (
    <>
      <Card>
        <CardContent className="p-4 space-y-4">
          <div className="flex items-start justify-between gap-3 flex-wrap">
            <div>
              <div className="flex items-center gap-2">
                <FlaskConical size={16} className="text-primary" />
                <span className="text-sm font-medium">离线 RAG 基准评测</span>
                <Badge variant="outline" className="text-[10px]">独立于在线监控</Badge>
              </div>
              <p className="text-[11px] text-muted-fg mt-1 max-w-xl">
                固定回归用于可复现的检索前后对比；合成端到端用于探索回答质量。评测类型、检索链路或数据集 hash
                不一致时，结果只可并列查看，不能直接计算升降。
              </p>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2.5 sm:flex sm:items-end sm:gap-3 sm:flex-wrap">
            <div className="space-y-1 min-w-0">
              <div className="text-[10px] text-muted-fg">评测集</div>
              <div
                className="inline-flex w-full sm:w-auto h-8 rounded-md border border-border bg-muted/40 p-0.5"
                role="tablist"
                aria-label="评测集类型"
              >
                {(["frozen_retrieval", "synthetic_e2e"] as const).map((kind) => (
                  <button
                    key={kind}
                    type="button"
                    role="tab"
                    aria-selected={evalKind === kind}
                    disabled={evalRunning}
                    onClick={() => onEvalKindChange(kind)}
                    className={cn(
                      "flex-1 sm:flex-initial h-7 px-1.5 sm:px-2.5 text-[11px] sm:text-xs rounded-sm transition-colors whitespace-nowrap disabled:opacity-50",
                      evalKind === kind
                        ? "bg-card text-foreground font-medium"
                        : "text-muted-fg hover:text-foreground",
                    )}
                  >
                    {kind === "frozen_retrieval" ? "固定回归" : "合成端到端"}
                  </button>
                ))}
              </div>
            </div>

            <div className="space-y-1 min-w-0">
              <div className="text-[10px] text-muted-fg">检索链路</div>
              <div
                className="inline-flex w-full sm:w-auto h-8 rounded-md border border-border bg-muted/40 p-0.5"
                role="tablist"
                aria-label="检索链路"
              >
                {(["atomic_dense", "production_replay"] as const).map((mode) => (
                  <button
                    key={mode}
                    type="button"
                    role="tab"
                    aria-selected={retrievalMode === mode}
                    disabled={evalRunning}
                    onClick={() => onRetrievalModeChange(mode)}
                    title={mode === "atomic_dense" ? "只评测基础向量召回" : "复放多查询、向量+关键词(BM25) 混合召回、RRF、语义去重与重排链路"}
                    className={cn(
                      "flex-1 sm:flex-initial h-7 px-1.5 sm:px-2.5 text-[11px] sm:text-xs rounded-sm transition-colors whitespace-nowrap disabled:opacity-50",
                      retrievalMode === mode
                        ? "bg-card text-foreground font-medium"
                        : "text-muted-fg hover:text-foreground",
                    )}
                  >
                    {mode === "atomic_dense" ? "原子向量" : "生产回放"}
                  </button>
                ))}
              </div>
            </div>

            {evalKind === "synthetic_e2e" && (
              <div className="space-y-1 min-w-0">
                <div className="text-[10px] text-muted-fg">LLM 评判</div>
                <div
                  className="inline-flex w-full sm:w-auto h-8 rounded-md border border-border bg-muted/40 p-0.5"
                  role="tablist"
                  aria-label="LLM 评判强度"
                >
                  {(["standard", "full"] as const).map((mode) => (
                    <button
                      key={mode}
                      type="button"
                      role="tab"
                      aria-selected={judgeMode === mode}
                      disabled={evalRunning}
                      onClick={() => onJudgeModeChange(mode)}
                      title={
                        mode === "standard"
                          ? "标准：检索指标嵌入锚定，生成侧 LLM 评判"
                          : "完整：Precision 也逐 chunk 由 LLM 判定，耗时与成本更高"
                      }
                      className={cn(
                        "flex-1 sm:flex-initial h-7 px-1.5 sm:px-2.5 text-[11px] sm:text-xs rounded-sm transition-colors whitespace-nowrap disabled:opacity-50",
                        judgeMode === mode
                          ? "bg-card text-foreground font-medium"
                          : "text-muted-fg hover:text-foreground",
                      )}
                    >
                      {mode === "standard" ? "标准" : "完整"}
                    </button>
                  ))}
                </div>
              </div>
            )}

            <div className="space-y-1 min-w-0">
              <div className="text-[10px] text-muted-fg">样本数</div>
              <select
                value={nQuestions}
                disabled={evalRunning}
                onChange={(e) => onNQuestionsChange(Number(e.target.value))}
                className="w-full sm:w-auto h-8 rounded-md border border-border bg-card px-2 text-base sm:text-xs text-foreground sig-num disabled:opacity-50"
                title="评测题量"
              >
                {[5, 10, 20, 30].map((n) => (
                  <option key={n} value={n}>{n} 题</option>
                ))}
              </select>
            </div>

            <Button
              size="sm"
              onClick={onRunEval}
              disabled={!evalStorageScope || evalRunning || !!evalRecoveryJobId || !selectedTopic}
              className="col-span-2 sm:col-span-1 w-full sm:w-auto justify-center h-9 sm:h-8 gap-1.5"
              title={
                !evalStorageScope
                  ? "当前认证用户尚未就绪"
                  : evalRecoveryJobId
                  ? "请先重试进度或停止跟踪当前任务"
                  : !selectedTopic
                  ? "请先选择一个具体 Topic"
                  : "运行 RAG 评测"
              }
            >
              {evalRunning ? <Loader2 size={14} className="animate-spin" /> : <FlaskConical size={14} />}
              运行评测
            </Button>
          </div>

          <div className="flex items-start gap-2 text-[11px] text-muted-fg rounded-md border border-border bg-muted/20 px-3 py-2">
            {evalKind === "frozen_retrieval" ? (
              <Database size={13} className="shrink-0 mt-0.5" />
            ) : (
              <FlaskConical size={13} className="shrink-0 mt-0.5" />
            )}
            <span>
              {evalKind === "frozen_retrieval"
                ? "固定版本查询集，不调用 LLM 裁判；适合回归门禁。"
                : "从当前知识库按 seed=42 合成 golden 集并调用 LLM 裁判；结果有模型随机性。"}
              {retrievalMode === "production_replay"
                ? " 当前复放多查询、向量+关键词(BM25) 混合召回、RRF、语义去重与重排链路。"
                : " 当前只检查单查询基础向量召回。"}
            </span>
          </div>

          {!selectedTopic && (
            <p className="text-[11px]" style={{ color: "var(--warning)" }}>
              请先在上方选择一个具体 Topic（非"全部"）再运行评测。
            </p>
          )}

          {evalRunning && evalStatus && <EvalProgress status={evalStatus} />}
          {evalRunning && !evalStatus && (
            <p className="text-xs text-muted-fg flex items-center gap-1.5">
              <Loader2 size={12} className="animate-spin" /> 正在启动评测…
            </p>
          )}

          {evalError && (
            <div
              className="flex items-start gap-2 text-xs rounded-md px-3 py-2"
              style={{
                color: "var(--sig-danger)",
                background: "color-mix(in srgb, var(--sig-danger) 10%, transparent)",
                border: "1px solid color-mix(in srgb, var(--sig-danger) 20%, transparent)",
              }}
            >
              <AlertTriangle size={14} className="shrink-0 mt-0.5" />
              <div className="flex-1 min-w-0 space-y-2">
                <div>{evalError}</div>
                {evalRecoveryJobId && (
                  <div className="flex items-center gap-2 flex-wrap">
                    <Button variant="outline" size="sm" className="h-7 gap-1.5" onClick={onRetryEvalPolling}>
                      <RefreshCw size={12} /> 重试进度
                    </Button>
                    <Button variant="ghost" size="sm" className="h-7" onClick={onAbandonEvalPolling}>
                      停止跟踪
                    </Button>
                  </div>
                )}
              </div>
            </div>
          )}

          {evalStatus?.status === "completed" && evalStatus.summary && (
            <RagEvalResultCard
              status={evalStatus}
              topicName={topics[evalStatus.topic]?.name || evalStatus.topic}
            />
          )}
        </CardContent>
      </Card>

      <RagEvalHistory
        runs={evalRuns}
        loading={evalHistoryLoading}
        error={evalHistoryError}
        topics={topics}
      />
    </>
  );
}

function RagEvalHistory({
  runs,
  loading,
  error,
  topics,
}: {
  runs: RagEvalRun[];
  loading: boolean;
  error: string | null;
  topics: Record<string, any>;
}) {
  const [expandedRunId, setExpandedRunId] = useState<number | null>(null);
  const [expandedRun, setExpandedRun] = useState<RagEvalRun | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const detailGenerationRef = useRef(0);

  useEffect(() => () => {
    detailGenerationRef.current += 1;
  }, []);

  const toggleRunDetail = async (runId: number) => {
    const generation = ++detailGenerationRef.current;
    if (expandedRunId === runId) {
      setExpandedRunId(null);
      setExpandedRun(null);
      setDetailError(null);
      return;
    }
    setExpandedRunId(runId);
    setExpandedRun(null);
    setDetailError(null);
    setDetailLoading(true);
    try {
      const detail = await getRagEvalRun(runId);
      if (generation === detailGenerationRef.current) setExpandedRun(detail);
    } catch (detailLoadError: any) {
      if (generation === detailGenerationRef.current) {
        setDetailError(detailLoadError?.message || "加载评测详情失败");
      }
    } finally {
      if (generation === detailGenerationRef.current) setDetailLoading(false);
    }
  };

  const groupCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const run of runs) {
      const groupKey = runComparableGroupKey(run);
      if (groupKey && strictComparisonEligibility(run).eligible) {
        counts.set(groupKey, (counts.get(groupKey) || 0) + 1);
      }
    }
    return counts;
  }, [runs]);

  const groupIds = useMemo(() => {
    const ids = new Map<string, number>();
    for (const run of runs) {
      const groupKey = runComparableGroupKey(run);
      if (groupKey && (groupCounts.get(groupKey) || 0) > 1 && !ids.has(groupKey)) {
        ids.set(groupKey, ids.size + 1);
      }
    }
    return ids;
  }, [runs, groupCounts]);

  const comparableGroupCount = useMemo(
    () => [...groupCounts.values()].filter((count) => count > 1).length,
    [groupCounts],
  );

  const formatRunMetric = (value: number | null | undefined, unit: "ratio" | "ms" = "ratio") => {
    if (value == null || !Number.isFinite(value)) return "--";
    return unit === "ms" ? `${Math.round(value)} ms` : `${Math.round(value * 100)}%`;
  };

  return (
    <Card>
      <CardContent className="p-4 space-y-3">
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div className="flex items-center gap-2">
            <History size={15} className="text-primary" />
            <span className="text-sm font-medium">离线评测历史</span>
          </div>
          {runs.length > 0 && (
            <span className="sig-num text-[11px] text-muted-fg">最近 {runs.length} 次</span>
          )}
        </div>

        <div className="rounded-md border border-border bg-muted/20 px-3 py-2 text-[11px] text-muted-fg">
          严格签名由后端综合 Topic、评测类型、检索链路、检索流水线标识（含 sparse 配置与分词器版本）、数据集与 case、语料和索引 revision、K / 裁判模式、检索配置、模型/provider、向量后端、切片参数、prompt、评测协议、依赖版本及指标语义生成。当前有 {comparableGroupCount} 组可比基线；旧记录无签名、流水线版本不同、运行期状态变化或降级结果均不进入严格比较组。
        </div>

        {error && <div className="text-[11px]" style={{ color: "var(--sig-danger)" }}>{error}</div>}
        {loading ? (
          <div className="py-6 text-center text-sm text-muted-fg flex items-center justify-center gap-2">
            <Loader2 size={14} className="animate-spin" /> 加载离线评测历史…
          </div>
        ) : runs.length === 0 ? (
          <div className="py-6 text-center text-sm text-muted-fg">暂无离线评测记录</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-[11px] min-w-[760px]">
              <thead>
                <tr className="border-b border-border text-muted-fg">
                  <th className="text-left py-2 px-2 font-medium">时间 / Topic</th>
                  <th className="text-left py-2 px-2 font-medium">评测签名</th>
                  <th className="text-center py-2 px-2 font-medium">Hit@K</th>
                  <th className="text-center py-2 px-2 font-medium">nDCG</th>
                  <th className="text-center py-2 px-2 font-medium">有效测量率</th>
                  <th className="text-center py-2 px-2 font-medium">P95</th>
                  <th className="text-center py-2 px-2 font-medium">可比性</th>
                  <th className="py-2 px-2"><span className="sr-only">详情</span></th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => {
                  const signature = runComparisonSignature(run);
                  const groupKey = runComparableGroupKey(run);
                  const groupId = groupIds.get(groupKey) || 0;
                  const datasetHash = runDatasetHash(run);
                  const corpusHash = runCorpusHash(run);
                  const eligibility = strictComparisonEligibility(run);
                  const sameGroupRuns = groupKey ? (groupCounts.get(groupKey) || 0) : 0;
                  const comparable = eligibility.eligible && sameGroupRuns > 1;
                  const comparisonReason = comparable
                    ? `严格签名组 ${groupId}，共 ${sameGroupRuns} 次健康运行`
                    : eligibility.reason || "没有另一条相同严格签名的健康基线";
                  const comparisonLabel = comparable
                    ? `严格签名组 ${groupId}`
                    : signature
                    ? "不可严格比较"
                    : "legacy / 不可严格比较";
                  const kind = runEvalKind(run);
                  const mode = runRetrievalMode(run);
                  const pipelineBadge = runPipelineBadgeLabel(run);
                  const isExpanded = expandedRunId === run.id;
                  const detailQuestions = expandedRun?.detail?.questions || [];
                  return (
                    <Fragment key={run.id}>
                      <tr className="border-b border-border/50 hover:bg-muted/30 transition-colors">
                        <td className="py-2 px-2">
                          <div className="sig-num font-medium">
                            {(run.created_at || "").slice(0, 16).replace("T", " ") || "--"}
                          </div>
                          <div className="text-[10px] text-muted-fg flex items-center gap-1.5 flex-wrap">
                            <span>{topics[run.topic]?.name || run.topic}</span>
                            <Badge variant="outline" className="text-[9px]">{run.status}</Badge>
                          </div>
                        </td>
                        <td className="py-2 px-2">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            <Badge variant="outline" className="text-[10px]">{evalKindLabel(kind)}</Badge>
                            <Badge variant="outline" className="text-[10px]">{retrievalModeLabel(mode)}</Badge>
                            {pipelineBadge && (
                              <Badge variant="outline" className="text-[10px] font-mono">{pipelineBadge}</Badge>
                            )}
                            <Badge variant="outline" className="text-[10px]">
                              K={run.k}{kind === "synthetic_e2e" ? ` · ${run.judge_mode}` : ""}
                            </Badge>
                          </div>
                          <div
                            className="text-[10px] text-muted-fg mt-1 sig-num"
                            title={`${datasetHash || "无 dataset hash"} / ${corpusHash || "无 corpus hash"}`}
                          >
                            数据集 {shortHash(datasetHash)} · 语料 {shortHash(corpusHash)}
                          </div>
                        </td>
                        <td className="py-2 px-2 text-center">
                          <MetricPill value={run.hit_at_k} metricKey="hit_at_k" />
                        </td>
                        <td className="py-2 px-2 text-center">
                          <MetricPill value={run.ndcg_at_k} metricKey="ndcg_at_k" />
                        </td>
                        <td className="py-2 px-2 text-center">
                          <MetricPill value={run.success_rate} metricKey="success_rate" />
                        </td>
                        <td className="py-2 px-2 text-center sig-num">
                          {formatRunMetric(run.latency_p95_ms, "ms")}
                        </td>
                        <td className="py-2 px-2 text-center">
                          <span
                            className={cn("text-[10px]", comparable ? "text-green" : "text-muted-fg")}
                            title={comparisonReason}
                          >
                            {comparisonLabel}
                          </span>
                        </td>
                        <td className="py-2 px-2 text-right">
                          <Button
                            variant="ghost"
                            size="icon"
                            className="h-7 w-7"
                            onClick={() => { void toggleRunDetail(run.id); }}
                            title={isExpanded ? "收起评测详情" : "查看评测详情"}
                          >
                            {isExpanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                          </Button>
                        </td>
                      </tr>
                      {isExpanded && (
                        <tr className="border-b border-border bg-muted/20">
                          <td colSpan={8} className="px-3 py-3">
                            <div className="sticky left-0 max-w-[calc(100vw-4.5rem)] sm:static sm:max-w-none">
                              {detailLoading ? (
                                <div className="flex items-center gap-2 text-muted-fg">
                                  <Loader2 size={13} className="animate-spin" />加载评测详情…
                                </div>
                              ) : detailError ? (
                                <div style={{ color: "var(--sig-danger)" }}>{detailError}</div>
                              ) : expandedRun ? (
                                <div className="space-y-2">
                                  <div className="flex items-center gap-3 flex-wrap text-muted-fg sig-num">
                                    <span>execution: {runExecutionProfile(expandedRun) || "legacy"}</span>
                                    <span>signature: {shortHash(runComparisonSignature(expandedRun))}</span>
                                    <span>逐题: {detailQuestions.length}</span>
                                  </div>
                                  {expandedRun.error && (
                                    <div
                                      className="rounded-sm border px-2 py-1.5 break-words"
                                      style={{
                                        color: "var(--sig-danger)",
                                        borderColor: "color-mix(in srgb, var(--sig-danger) 30%, transparent)",
                                      }}
                                    >
                                      {expandedRun.error}
                                    </div>
                                  )}
                                  {detailQuestions.length > 0 && (
                                    <div className="max-h-64 overflow-auto border-t border-border">
                                      {detailQuestions.map((question, index) => {
                                        const outcome = question.outcome || question.retrieval_status || "unknown";
                                        const latency = question.latency_ms ?? question.retrieval_latency_ms;
                                        return (
                                          <div
                                            key={question.id || `${run.id}-${index}`}
                                            className="border-b border-border/50 py-1.5 space-y-1"
                                          >
                                            <div className="grid grid-cols-[minmax(0,1fr)_auto_auto] sm:grid-cols-[minmax(0,1fr)_90px_70px] gap-2">
                                              <span className="truncate" title={question.question}>
                                                {question.question}
                                              </span>
                                              <span className="text-muted-fg">{outcome}</span>
                                              <span className="text-right sig-num">
                                                {latency == null ? "--" : `${Math.round(latency)} ms`}
                                              </span>
                                            </div>
                                            {Array.isArray(question.chunk_details) && question.chunk_details.length > 0 && (
                                              <div className="pl-2 space-y-0.5 text-[10px] text-muted-fg">
                                                {question.chunk_details.map((c, ci) => (
                                                  <div key={ci} className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 font-mono">
                                                    <span className="truncate min-w-0">{c.source || `chunk-${ci + 1}`}</span>
                                                    <span className="tabular-nums">
                                                      向量 {c.dense_score != null ? c.dense_score.toFixed(3) : "—"} · 关键词 {c.sparse_score != null ? c.sparse_score.toFixed(3) : "—"}
                                                    </span>
                                                  </div>
                                                ))}
                                              </div>
                                            )}
                                          </div>
                                        );
                                      })}
                                    </div>
                                  )}
                                </div>
                              ) : null}
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function RagEvalResultCard({ status, topicName }: { status: RagEvalStatus; topicName: string }) {
  const [showDetail, setShowDetail] = useState(false);
  const s = status.summary!;
  const questions: RagEvalQuestionDetail[] = status.detail?.questions ?? [];
  const evalKind = status.eval_kind || status.detail?.eval_kind || "synthetic_e2e";
  const retrievalMode = status.retrieval_mode || status.detail?.retrieval_mode || "atomic_dense";
  const isSynthetic = evalKind === "synthetic_e2e";
  const metrics = isSynthetic ? SYNTHETIC_RESULT_METRICS : FROZEN_RESULT_METRICS;
  const manifest = status.manifest || status.detail?.manifest;
  const datasetHash = status.detail?.dataset_hash || manifestDatasetHash(manifest);
  const corpusHash = status.detail?.corpus_hash || manifestCorpusHash(manifest);
  const seed = status.seed ?? status.detail?.seed ?? manifest?.seed;

  // Older runs predate hit_at_k_strict — fall back to hit_at_k so they still render.
  const metricValue = (key: keyof RagEvalSummary): number | null => {
    if (key === "hit_at_k_strict" && s.hit_at_k_strict == null) return s.hit_at_k ?? null;
    return evalMetricValue(s, key);
  };

  const radarData = metrics
    .filter(({ operational }) => !operational)
    .map(({ key, label }) => ({ metric: label, raw: metricValue(key) }))
    .filter((item) => item.raw != null)
    .map((item) => ({ metric: item.metric, value: Math.round((item.raw as number) * 100) }));

  const evaluated = s.evaluated_questions ?? (
    s.error_count != null ? Math.max(0, s.n_questions - s.error_count) : null
  );

  return (
    <div className="rounded-md border border-border bg-muted/20 p-4 space-y-4">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-sm font-medium">本次评测结果 · {topicName}</span>
          <Badge variant="outline" className="text-[10px]">{evalKindLabel(evalKind)}</Badge>
          <Badge variant="outline" className="text-[10px]">{retrievalModeLabel(retrievalMode)}</Badge>
        </div>
        <span className="sig-num text-[11px] text-muted-fg">
          {evaluated == null ? "--" : evaluated}/{s.n_questions} 有效
          {s.error_count != null && s.error_count > 0 ? ` · ${s.error_count} 题失败` : ""}
          {isSynthetic ? ` · ${status.judge_mode === "full" ? "完整评判" : "标准评判"}` : ""}
        </span>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        {metrics.map(({ key, label, metricKey }) => (
          <MetricCard key={key} label={label} value={metricValue(key)} metricKey={metricKey} />
        ))}
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-[11px]">
        <div className="rounded-md border border-border bg-card px-3 py-2">
          <div className="text-muted-fg">P50 检索延迟</div>
          <div className="sig-num mt-0.5">
            {s.latency_p50_ms == null ? "--" : `${Math.round(s.latency_p50_ms)} ms`}
          </div>
        </div>
        <div className="rounded-md border border-border bg-card px-3 py-2">
          <div className="text-muted-fg">P95 检索延迟</div>
          <div className="sig-num mt-0.5">
            {s.latency_p95_ms == null ? "--" : `${Math.round(s.latency_p95_ms)} ms`}
          </div>
        </div>
        <div className="rounded-md border border-border bg-card px-3 py-2">
          <div className="text-muted-fg">数据集 hash</div>
          <div className="sig-num mt-0.5 truncate" title={datasetHash || "无 hash"}>
            {shortHash(datasetHash)}
          </div>
        </div>
        <div className="rounded-md border border-border bg-card px-3 py-2">
          <div className="text-muted-fg">语料 hash / seed</div>
          <div className="sig-num mt-0.5 truncate" title={corpusHash || "无 hash"}>
            {shortHash(corpusHash)}{seed != null ? ` · ${seed}` : ""}
          </div>
        </div>
      </div>

      {s.valid === false && (
        <div
          className="flex items-start gap-2 rounded-md border px-3 py-2 text-[11px]"
          style={{
            color: "var(--warning)",
            borderColor: "color-mix(in srgb, var(--warning) 30%, transparent)",
          }}
        >
          <AlertTriangle size={13} className="shrink-0 mt-0.5" />
          有效测量率低于门槛，本次结果不应作为回归结论。
        </div>
      )}

      {s.valid !== false && s.comparable === false && (
        <div
          className="flex items-start gap-2 rounded-md border px-3 py-2 text-[11px]"
          style={{
            color: "var(--warning)",
            borderColor: "color-mix(in srgb, var(--warning) 30%, transparent)",
          }}
        >
          <AlertTriangle size={13} className="shrink-0 mt-0.5" />
          有效测量率达标，但运行存在检索降级、生成/Judge 缺测或状态变化，不能作为严格回归基线。
        </div>
      )}

      {radarData.length >= 3 && (
        <ResponsiveContainer width="100%" height={240}>
          <RadarChart data={radarData} cx="50%" cy="50%" outerRadius="70%">
            <PolarGrid stroke="var(--border)" />
            <PolarAngleAxis
              dataKey="metric"
              tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
              tickFormatter={(v: string) => (v.length > 6 ? `${v.slice(0, 6)}…` : v)}
            />
            <PolarRadiusAxis domain={[0, 100]} tick={{ fontSize: 9, fill: "var(--muted-foreground)" }} />
            <Radar dataKey="value" stroke="var(--primary)" fill="var(--primary)" fillOpacity={0.2} strokeWidth={2} />
          </RadarChart>
        </ResponsiveContainer>
      )}

      <p className="text-[11px] text-muted-fg">
        {isSynthetic ? (
          <>
            合成端到端评测从当前语料生成 golden 问答并由 LLM 评判；不同 golden hash 的运行不可直接比较。
            {retrievalMode === "production_replay"
              ? "检索使用生产形态的多查询、向量+关键词(BM25) 混合召回、RRF、语义去重与重排。"
              : "检索只使用单查询基础向量召回。"}
          </>
        ) : (
          <>
            固定回归使用版本化 keyword qrel，Hit@K、MRR、nDCG 与 Keyword Precision / Recall 用于检索回归；
            不调用答案生成或 LLM 裁判，因此生成质量项不适用。只有评测类型、检索链路、数据集 hash 与语料 hash 全部一致的运行才可直接比较。
          </>
        )}
      </p>

      {questions.length > 0 && (
        <div>
          <button
            type="button"
            onClick={() => setShowDetail((v) => !v)}
            className="flex items-center gap-1 text-[11px] text-muted-fg hover:text-foreground transition-colors"
          >
            {showDetail ? <ChevronUp size={12} /> : <ChevronDown size={12} />} 逐题明细（{questions.length}）
          </button>
          {showDetail && (
            <div className="mt-2 overflow-x-auto">
              <table className="w-full text-[11px] min-w-[680px]">
                <thead>
                  <tr className="border-b border-border text-muted-fg">
                    <th className="text-left py-1.5 px-2 font-medium">问题 / 来源</th>
                    <th className="text-center py-1.5 px-2 font-medium">状态</th>
                    <th className="text-center py-1.5 px-2 font-medium">Rank</th>
                    {!isSynthetic && <th className="text-center py-1.5 px-2 font-medium">nDCG</th>}
                    <th className="text-center py-1.5 px-2 font-medium">Prec</th>
                    <th className="text-center py-1.5 px-2 font-medium">Recall</th>
                    {isSynthetic && <th className="text-center py-1.5 px-2 font-medium">Faith</th>}
                    {isSynthetic && <th className="text-center py-1.5 px-2 font-medium">Relv</th>}
                    {isSynthetic && <th className="text-center py-1.5 px-2 font-medium">Corr</th>}
                    <th className="text-center py-1.5 px-2 font-medium">延迟</th>
                  </tr>
                </thead>
                <tbody>
                  {questions.map((q, i) => {
                    const outcome = q.outcome || q.retrieval_status || (q.error_code ? "error" : "ok");
                    const latency = q.latency_ms ?? q.retrieval_latency_ms;
                    return (
                      <tr key={q.id || i} className="border-b border-border/50 align-top">
                        <td className="py-1.5 px-2 max-w-[16rem]">
                          <div className="truncate" title={q.question}>{q.question}</div>
                          <div className="text-[10px] text-muted-fg truncate" title={q.gold_source || q.bundle_id}>
                            {q.gold_source || q.bundle_id || [q.difficulty, q.type].filter(Boolean).join(" · ") || "—"}
                          </div>
                        </td>
                        <td className="py-1.5 px-2 text-center">
                          <span
                            className={cn(
                              "text-[10px]",
                              outcome === "ok"
                                ? "text-green"
                                : ["empty", "degraded"].includes(outcome)
                                ? "text-orange"
                                : "text-red",
                            )}
                            title={q.error || q.retrieval_error || q.error_code || outcome}
                          >
                            {outcome}
                          </span>
                        </td>
                        <td className="py-1.5 px-2 text-center sig-num">
                          {q.rank ?? "—"}
                          {q.trivial_hit ? (
                            <span
                              title="题面与源文高度重合（词面泄漏），仅供参考"
                              className="ml-0.5 text-[9px]"
                              style={{ color: "var(--warning)" }}
                            >
                              *
                            </span>
                          ) : null}
                        </td>
                        {!isSynthetic && (
                          <td className="py-1.5 px-2 text-center">
                            <MetricPill value={q.ndcg_at_k} metricKey="ndcg_at_k" />
                          </td>
                        )}
                        <td className="py-1.5 px-2 text-center">
                          <MetricPill value={q.context_precision} metricKey="context_precision" />
                        </td>
                        <td className="py-1.5 px-2 text-center">
                          <MetricPill value={q.context_recall} metricKey="context_recall" />
                        </td>
                        {isSynthetic && (
                          <td className="py-1.5 px-2 text-center">
                            <MetricPill value={q.faithfulness} metricKey="faithfulness" />
                          </td>
                        )}
                        {isSynthetic && (
                          <td className="py-1.5 px-2 text-center">
                            <MetricPill value={q.answer_relevancy} metricKey="answer_relevancy" />
                          </td>
                        )}
                        {isSynthetic && (
                          <td className="py-1.5 px-2 text-center">
                            <MetricPill value={q.answer_correctness} metricKey="answer_correctness" />
                          </td>
                        )}
                        <td className="py-1.5 px-2 text-center sig-num">
                          {latency == null ? "--" : `${Math.round(latency)} ms`}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
