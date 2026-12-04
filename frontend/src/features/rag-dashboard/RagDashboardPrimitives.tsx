import { Loader2 } from "lucide-react";
import type { RagEvalStatus } from "@/api/ragEval";
import { cn } from "@/lib/utils";
import { fmtPct01, metricColorVar } from "@/lib/metrics";
import { MetricInfoTooltip } from "@/components/MetricInfoTooltip";
import { EVAL_PHASE_LABEL } from "./ragEvalUtils";

export function MetricCard({
  label,
  value,
  delta,
  metricKey,
}: {
  label: string;
  value: number | null;
  delta?: number | null;
  metricKey?: string;
}) {
  if (value == null || !Number.isFinite(value)) {
    return (
      <div className="rounded-md border border-border bg-card px-4 py-3 text-center">
        <div className="text-[11px] text-muted-fg mb-1">{label}</div>
        <div className="sig-num text-2xl font-bold text-muted-fg">--</div>
      </div>
    );
  }
  const p = Math.round(value * 100);
  const color = metricColorVar(value, metricKey);
  const deltaPct = delta != null && Number.isFinite(delta) ? Math.round(delta * 100) : null;
  const card = (
    <div data-spotlight className="spotlight rounded-md border border-border bg-card px-4 py-3 text-center sig-hover-lift">
      <div className="text-[11px] text-muted-fg mb-1">{label}</div>
      <div className="sig-num text-2xl font-bold" style={{ color }}>{p}%</div>
      {deltaPct != null && deltaPct !== 0 && (
        <div className={cn("text-[11px] font-mono tabular-nums", deltaPct > 0 ? "text-green" : "text-red")}>
          {deltaPct > 0 ? "+" : ""}{deltaPct}%
        </div>
      )}
    </div>
  );
  return metricKey ? <MetricInfoTooltip metricKey={metricKey} label={label}>{card}</MetricInfoTooltip> : card;
}

export function MetricPill({
  value,
  metricKey,
}: {
  value: number | null | undefined;
  metricKey?: string;
}) {
  if (value == null || !Number.isFinite(value)) return <span className="text-muted-fg">--</span>;
  const p = Math.round(value * 100);
  const pill = (
    <span className="font-mono tabular-nums font-medium" style={{ color: metricColorVar(value, metricKey) }}>
      {p}%
    </span>
  );
  return metricKey ? <MetricInfoTooltip metricKey={metricKey}>{pill}</MetricInfoTooltip> : pill;
}

export function RetrievalTrendTooltip({ active, payload }: { active?: boolean; payload?: any[] }) {
  if (!active || !payload?.length) return null;
  const d = payload[0].payload;
  return (
    <div className="bg-card border border-border rounded-md px-3 py-2 text-xs">
      <div className="font-mono font-medium">{d.date}</div>
      <div className="text-dim">{d.topic}</div>
      <div className="mt-1 space-y-0.5 font-mono tabular-nums">
        {d.relevance != null && <div style={{ color: "var(--primary)" }}>相关度: {fmtPct01(d.relevance)}</div>}
        {d.coverage != null && <div style={{ color: "var(--green)" }}>覆盖度: {fmtPct01(d.coverage)}</div>}
        {d.diversity != null && <div style={{ color: "var(--warning)" }}>多样性: {fmtPct01(d.diversity)}</div>}
      </div>
    </div>
  );
}

export function GenTrendTooltip({ active, payload }: { active?: boolean; payload?: any[] }) {
  if (!active || !payload?.length) return null;
  const d = payload[0].payload;
  return (
    <div className="bg-card border border-border rounded-md px-3 py-2 text-xs">
      <div className="font-mono font-medium">{d.date}</div>
      <div className="text-dim">{d.topic}</div>
      <div className="mt-1 space-y-0.5 font-mono tabular-nums">
        {d.faithfulness != null && <div style={{ color: "var(--sig-chart-2)" }}>依据一致性: {fmtPct01(d.faithfulness)}</div>}
        {d.answer_relevance != null && <div style={{ color: "var(--sig-chart-1)" }}>切题度: {fmtPct01(d.answer_relevance)}</div>}
        {d.correctness != null && <div style={{ color: "var(--sig-chart-3)" }}>综合依据质量: {fmtPct01(d.correctness)}</div>}
      </div>
    </div>
  );
}

export function EvalProgress({ status }: { status: RagEvalStatus }) {
  const { phase, done, total } = status;
  const pct = total > 0
    ? Math.round((done / total) * 100)
    : ["loading_dataset", "preflight", "synthesizing"].includes(phase)
      ? 5
      : 0;
  const showCount = total > 0 && ["retrieving", "evaluating"].includes(phase);
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between text-[11px] text-muted-fg">
        <span className="flex items-center gap-1.5">
          <Loader2 size={12} className="animate-spin" />
          {EVAL_PHASE_LABEL[phase] || phase}
          {showCount ? ` · ${done}/${total}` : ""}
        </span>
        <span className="font-mono tabular-nums">{pct}%</span>
      </div>
      <div className="sig-progress">
        <div className="sig-progress-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}
