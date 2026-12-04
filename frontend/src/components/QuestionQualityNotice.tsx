import { AlertTriangle, CheckCircle2, Info } from "lucide-react";
import type { QuestionQuality } from "@/types/generation";

const CHECK_LABELS: Record<string, string> = {
  semantic_duplicate: "重复度",
  weak_point_coverage: "薄弱点覆盖",
  difficulty_distribution: "难度分布",
};

function formatPassedChecks(checks?: string[]): string {
  if (!Array.isArray(checks) || checks.length === 0) {
    return "已完成重复度、薄弱点覆盖和难度分布检查；评分仍需结合你的作答。";
  }
  const ranLabels: string[] = [];
  for (const entry of checks) {
    if (typeof entry !== "string" || entry.includes("=skipped")) continue;
    const key = entry.split("=")[0]?.trim() || "";
    const label = CHECK_LABELS[key];
    if (label && !ranLabels.includes(label)) ranLabels.push(label);
  }
  if (ranLabels.length === 0) {
    return "已完成题组质量检查；评分仍需结合你的作答。";
  }
  return `已完成${ranLabels.join("、")}检查；评分仍需结合你的作答。`;
}

function formatDegradedDetail(quality: QuestionQuality): string {
  if (quality.reason === "question_count_mismatch") {
    const countText =
      typeof quality.actual === "number" && typeof quality.requested === "number"
        ? `实际生成 ${quality.actual}/${quality.requested} 题（与目标题数不一致）`
        : "实际生成题数与目标题数不一致";
    return `${countText}；可以继续训练，并在复盘时结合实际回答判断。`;
  }
  if (quality.reason === "validation_timeout") {
    return "质量检查耗时超限，已保留当前题组；可以继续训练，遇到不合适的题目可跳过，并在复盘时结合实际回答判断。";
  }
  if (quality.reason === "validation_incomplete") {
    return "部分质量检查未完整执行；可以继续训练，遇到不合适的题目可跳过，并在复盘时结合实际回答判断。";
  }
  return "可以继续训练；遇到不合适的题目可跳过，并在复盘时结合实际回答判断。";
}

/** Only use for a persisted artifact, never to announce a preview as completed. */
export function QuestionQualityNotice({ quality }: { quality?: QuestionQuality | null }) {
  if (!quality) return null;
  const degraded = quality.status === "degraded";
  const passed = quality.status === "passed";
  const Icon = degraded ? AlertTriangle : passed ? CheckCircle2 : Info;
  const title = degraded ? "题组已保存，部分质量检查未通过" : passed ? "题组质量检查通过" : "首次训练：正在建立能力基线";
  const detail = degraded
    ? formatDegradedDetail(quality)
    : passed
      ? formatPassedChecks(quality.checks)
      : "目前还没有足够的训练记录，本轮未进行个性化质量检查。";
  return (
    <div role="status" className="flex gap-2.5 rounded-md border p-3 text-sm" style={{ borderColor: degraded ? "var(--sig-warning)" : "var(--sig-line)", background: "var(--sig-surface)" }}>
      <Icon size={17} className="mt-0.5 shrink-0" style={{ color: degraded ? "var(--sig-warning)" : passed ? "var(--sig-success)" : "var(--sig-dim)" }} />
      <div className="min-w-0"><p className="font-medium">{title}</p><p className="mt-1 text-xs leading-relaxed text-dim">{detail}</p></div>
    </div>
  );
}
