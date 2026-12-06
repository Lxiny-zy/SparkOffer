import type { RAGMetricsRecord } from "@/api/interview";
import type {
  RagEvalKind,
  RagRetrievalMode,
  RagEvalRun,
  RagEvalSummary,
  RagEvalManifest,
} from "@/api/ragEval";

/** newer-half mean − older-half mean. records arrive DESC (newest first),
 *  so slice(0, halfIdx) is the recent half. Skips non-finite readings and
 *  returns null when <2 valid readings exist. */
export function halfMeanDelta(
  records: RAGMetricsRecord[],
  pick: (r: RAGMetricsRecord) => number | null | undefined,
): number | null {
  const valid = records
    .map((r) => pick(r))
    .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  if (valid.length < 2) return null;
  const halfIdx = Math.floor(valid.length / 2);
  const newer = valid.slice(0, halfIdx);
  const older = valid.slice(halfIdx);
  if (!newer.length || !older.length) return null;
  const mean = (vs: number[]) => vs.reduce((s, v) => s + v, 0) / vs.length;
  return mean(newer) - mean(older);
}

const EVAL_KIND_LABEL: Record<RagEvalKind, string> = {
  frozen_retrieval: "固定回归",
  synthetic_e2e: "合成端到端",
};

const RETRIEVAL_MODE_LABEL: Record<RagRetrievalMode, string> = {
  atomic_dense: "原子向量",
  production_replay: "生产回放",
};

export function evalKindLabel(kind?: string): string {
  return kind && kind in EVAL_KIND_LABEL
    ? EVAL_KIND_LABEL[kind as RagEvalKind]
    : kind || "历史结果";
}

export function retrievalModeLabel(mode?: string): string {
  return mode && mode in RETRIEVAL_MODE_LABEL
    ? RETRIEVAL_MODE_LABEL[mode as RagRetrievalMode]
    : mode || "未知链路";
}

export function manifestDatasetHash(manifest?: RagEvalManifest | null): string {
  if (!manifest) return "";
  return manifest.dataset?.hash || (typeof manifest.dataset_hash === "string" ? manifest.dataset_hash : "");
}

export function manifestCorpusHash(manifest?: RagEvalManifest | null): string {
  if (!manifest) return "";
  return manifest.corpus?.hash || (typeof manifest.corpus_hash === "string" ? manifest.corpus_hash : "");
}

export function runDatasetHash(run: RagEvalRun): string {
  return run.dataset_hash || manifestDatasetHash(run.manifest) || "";
}

export function runCorpusHash(run: RagEvalRun): string {
  return run.corpus_hash || manifestCorpusHash(run.manifest) || "";
}

export function runEvalKind(run: Pick<RagEvalRun, "eval_kind" | "manifest">): string {
  return run.eval_kind || run.manifest?.eval_kind || "legacy";
}

export function runRetrievalMode(run: Pick<RagEvalRun, "retrieval_mode" | "manifest">): string {
  return run.retrieval_mode || run.manifest?.retrieval_mode || "legacy";
}

export function runComparisonSignature(run: Pick<RagEvalRun, "manifest">): string {
  const signature = run.manifest?.comparison_signature;
  return typeof signature === "string" ? signature.trim() : "";
}

export function runPipelineMeta(run: Pick<RagEvalRun, "manifest">): {
  sparseTopK: number | null;
  tokenizerVersion: string | null;
} {
  const manifest = run.manifest;
  const dims = (manifest?.comparison_dimensions ?? {}) as Record<string, any>;
  const lexical = (dims.lexical ?? manifest?.lexical ?? {}) as Record<string, any>;
  const retrievalCfg = (dims.retrieval_config ?? manifest?.retrieval_config ?? {}) as Record<string, any>;
  const sparseTopK =
    typeof lexical.sparse_top_k === "number"
      ? lexical.sparse_top_k
      : typeof retrievalCfg.sparse_top_k === "number"
        ? retrievalCfg.sparse_top_k
        : null;
  const tokenizerVersion =
    typeof lexical.tokenizer_version === "string" && lexical.tokenizer_version.trim()
      ? lexical.tokenizer_version.trim()
      : null;
  return { sparseTopK, tokenizerVersion };
}

/** Strict grouping key combining backend signature with sparse/tokenizer identity. */
export function runComparableGroupKey(run: Pick<RagEvalRun, "manifest">): string {
  const signature = runComparisonSignature(run);
  if (!signature) return "";
  const { sparseTopK, tokenizerVersion } = runPipelineMeta(run);
  if (sparseTopK == null && tokenizerVersion == null) return signature;
  return `${signature}|sparse=${sparseTopK ?? "na"}|tok=${tokenizerVersion ?? "na"}`;
}

export function runPipelineBadgeLabel(run: Pick<RagEvalRun, "manifest">): string | null {
  const { sparseTopK, tokenizerVersion } = runPipelineMeta(run);
  if (sparseTopK === 0 || tokenizerVersion === "none") return "纯向量";
  if (tokenizerVersion || (sparseTopK != null && sparseTopK > 0)) {
    const parts = ["向量+BM25"];
    if (tokenizerVersion) parts.push(tokenizerVersion);
    if (sparseTopK != null) parts.push(`k=${sparseTopK}`);
    return parts.join(" · ");
  }
  return null;
}

export function runExecutionProfile(run: Pick<RagEvalRun, "manifest">): string {
  const profile = run.manifest?.comparison_dimensions?.execution_profile;
  return typeof profile === "string" ? profile : "";
}

export function strictComparisonEligibility(run: RagEvalRun): { eligible: boolean; reason: string } {
  const signature = runComparisonSignature(run);
  if (!signature) return { eligible: false, reason: "旧记录缺少后端严格比较签名" };
  if (run.status !== "completed") return { eligible: false, reason: "评测未成功完成" };
  if (run.success_rate == null || run.success_rate < 0.95) {
    return { eligible: false, reason: "有效测量率低于 95%" };
  }
  if (run.manifest?.state_stable !== true) {
    return { eligible: false, reason: "运行前后配置或索引状态未确认稳定" };
  }
  if (runExecutionProfile(run) !== "healthy") {
    return { eligible: false, reason: "检索链路存在降级或基础设施失败" };
  }
  return { eligible: true, reason: "" };
}

export function shortHash(hash: string): string {
  if (!hash) return "无 hash";
  return hash.length > 12 ? `${hash.slice(0, 8)}…${hash.slice(-4)}` : hash;
}

export function evalMetricValue(summary: RagEvalSummary, key: keyof RagEvalSummary): number | null {
  const value = summary[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export const EVAL_PHASE_LABEL: Record<string, string> = {
  pending: "排队中",
  loading_dataset: "加载固定评测集",
  preflight: "检查索引与配置",
  retrieving: "执行检索回放",
  synthesizing: "合成评测集",
  evaluating: "评测中",
  aggregating: "汇总结果",
  completed: "完成",
  failed: "失败",
};

export interface EvalMetricDef {
  key: keyof RagEvalSummary;
  label: string;
  metricKey?: string;
  operational?: boolean;
}

export const FROZEN_RESULT_METRICS: EvalMetricDef[] = [
  { key: "hit_at_k", label: "Hit@K", metricKey: "hit_at_k" },
  { key: "mrr", label: "MRR", metricKey: "mrr" },
  { key: "ndcg_at_k", label: "nDCG@K", metricKey: "ndcg_at_k" },
  { key: "context_precision", label: "Keyword Precision", metricKey: "context_precision" },
  { key: "context_recall", label: "Keyword Recall", metricKey: "context_recall" },
  { key: "success_rate", label: "有效测量率", metricKey: "success_rate", operational: true },
  { key: "fully_healthy_rate", label: "完整链路率", metricKey: "success_rate", operational: true },
];

export const SYNTHETIC_RESULT_METRICS: EvalMetricDef[] = [
  { key: "hit_at_k_strict", label: "泛化命中(留一)", metricKey: "hit_at_k_strict" },
  { key: "mrr", label: "MRR", metricKey: "mrr" },
  { key: "context_precision", label: "Precision", metricKey: "context_precision" },
  { key: "context_recall", label: "Recall", metricKey: "context_recall" },
  { key: "faithfulness", label: "Faithfulness", metricKey: "faithfulness" },
  { key: "answer_relevancy", label: "Relevancy", metricKey: "answer_relevancy" },
  { key: "answer_correctness", label: "Correctness", metricKey: "answer_correctness" },
  { key: "success_rate", label: "有效测量率", metricKey: "success_rate", operational: true },
  { key: "fully_healthy_rate", label: "完整检索率", metricKey: "success_rate", operational: true },
  { key: "generation_success_rate", label: "答案生成成功率", metricKey: "success_rate", operational: true },
  { key: "judge_observed_rate", label: "Judge 观测率", metricKey: "success_rate", operational: true },
  { key: "metric_observation_rate", label: "指标观测率", metricKey: "success_rate", operational: true },
];
