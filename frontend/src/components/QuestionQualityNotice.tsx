import { AlertTriangle, CheckCircle2, Info } from "lucide-react";
import type { QuestionQuality } from "@/types/generation";

/** Only use for a persisted artifact, never to announce a preview as completed. */
export function QuestionQualityNotice({ quality }: { quality?: QuestionQuality | null }) {
  if (!quality) return null;
  const degraded = quality.status === "degraded";
  const passed = quality.status === "passed";
  const Icon = degraded ? AlertTriangle : passed ? CheckCircle2 : Info;
  const title = degraded ? "题组已保存，部分质量检查未通过" : passed ? "题组质量检查通过" : "首次训练：正在建立能力基线";
  const detail = degraded
    ? "可以继续训练；遇到不合适的题目可跳过，并在复盘时结合实际回答判断。"
    : passed ? "已完成重复度、覆盖和难度分布检查；评分仍需结合你的作答。"
    : "目前还没有足够的训练记录，本轮未进行个性化质量检查。";
  return (
    <div role="status" className="flex gap-2.5 rounded-md border p-3 text-sm" style={{ borderColor: degraded ? "var(--sig-warning)" : "var(--sig-line)", background: "var(--sig-surface)" }}>
      <Icon size={17} className="mt-0.5 shrink-0" style={{ color: degraded ? "var(--sig-warning)" : passed ? "var(--sig-success)" : "var(--sig-dim)" }} />
      <div className="min-w-0"><p className="font-medium">{title}</p><p className="mt-1 text-xs leading-relaxed text-dim">{detail}</p></div>
    </div>
  );
}
