import { ReactNode } from "react";
import { cn } from "@/lib/utils";
import { formatQuestionLabel } from "@/lib/question";
import { getScoreBand } from "@/lib/badge-presets";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { getScoreLevel } from "./reviewUtils";

export function ScorePill({ score }: { score: number | null | undefined }) {
  if (score == null) return <Badge variant="secondary">--</Badge>;
  const sc = getScoreBand(score);
  return (
    <Badge
      variant="outline"
      className="sig-num min-w-[52px] justify-center font-semibold text-[13px]"
      style={{ background: sc.bg, borderColor: "transparent", color: sc.color }}
    >
      {score}/10
    </Badge>
  );
}

export interface HeroOverviewProps {
  eyebrow: string;
  title: string;
  subtitle?: string;
  summary?: string;
  avgScore: number | string;
  rightExtra?: ReactNode;
  icon?: ReactNode;
  accent?: "primary" | "tertiary";
}

export function HeroOverview({
  eyebrow,
  title,
  subtitle,
  summary,
  avgScore,
  rightExtra,
  icon,
  accent = "primary",
}: HeroOverviewProps) {
  const numScore = typeof avgScore === "number" ? avgScore : null;
  const level = numScore != null ? getScoreLevel(numScore) : null;
  const sc = getScoreBand(numScore);
  const accentVar = accent === "tertiary" ? "var(--tertiary)" : "var(--primary)";

  return (
    <Card className="mb-6 relative overflow-hidden animate-fade-in-up" hoverLift>
      <div className="h-[2px] w-full" style={{ background: numScore != null ? sc.color : accentVar }} />
      <div
        className="pointer-events-none absolute -right-12 -top-12 w-56 h-56 rounded-full opacity-55 blur-2xl"
        style={{ background: `radial-gradient(circle, color-mix(in srgb, ${numScore != null ? sc.color : accentVar} 22%, transparent), transparent 70%)` }}
        aria-hidden="true"
      />
      <CardContent className="p-6 md:p-8 relative">
        <div className="grid grid-cols-1 md:grid-cols-[1fr_auto] gap-6 items-start">
          <div className="min-w-0">
            <div className="flex items-center gap-2 mb-2">
              {icon}
              <span className="sig-kicker" style={{ color: accentVar }}>
                {eyebrow}
              </span>
            </div>
            <h2 className="text-2xl md:text-[26px] font-bold leading-tight mb-2 tracking-[-0.02em]">{title}</h2>
            {subtitle && <p className="text-sm text-dim leading-relaxed mb-3">{subtitle}</p>}
            {summary && <div className="text-[15px] leading-[1.85] text-text/90 mt-3">{summary}</div>}
          </div>

          <div className="flex md:flex-col items-center md:items-end gap-3 md:gap-2 shrink-0 md:border-l md:pl-6" style={{ borderColor: "var(--sig-line)" }}>
            <div className="flex items-baseline gap-1">
              <span className="sig-num text-5xl md:text-[60px] font-bold leading-none" style={{ color: sc.color }}>
                {avgScore}
              </span>
              {numScore != null && <span className="sig-mono text-sm text-dim">/10</span>}
            </div>
            {level && (
              <span
                className="sig-badge font-semibold"
                style={{ background: sc.bg, color: sc.color, borderColor: "transparent" }}
              >
                {level.label}
              </span>
            )}
          </div>
        </div>

        {rightExtra && <div className="mt-5">{rightExtra}</div>}
      </CardContent>
    </Card>
  );
}

export interface StatStripProps {
  items: { label: string; value: string | number; unit?: string; accent?: string }[];
}

export function StatStrip({ items }: StatStripProps) {
  return (
    <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
      {items.map((it, i) => (
        <div
          key={i}
          className="sig-card px-4 py-3 hover:border-[color:var(--sig-line-2)] transition-colors animate-fade-in-up"
          style={{ animationDelay: `${i * 0.04}s` }}
        >
          <div className="sig-kicker mb-1.5">{it.label}</div>
          <div className="flex items-baseline gap-1">
            <span className="sig-num text-2xl font-bold leading-none" style={{ color: it.accent || "var(--sig-fg)" }}>
              {it.value}
            </span>
            {it.unit && <span className="text-xs text-dim">{it.unit}</span>}
          </div>
        </div>
      ))}
    </div>
  );
}

export interface TimelineNodeProps {
  index: number | string;
  score: number | null | undefined;
  isSkipped?: boolean;
  isLast?: boolean;
  children: ReactNode;
}

export function TimelineNode({ index, score, isSkipped, isLast, children }: TimelineNodeProps) {
  const sc = score != null && !isSkipped ? getScoreBand(score) : getScoreBand(null);
  return (
    <div className="relative pl-14 md:pl-16 pb-6 last:pb-0">
      {!isLast && (
        <div
          className="absolute left-5 md:left-6 top-12 bottom-0 w-px"
          style={{ background: "var(--sig-line)" }}
        />
      )}
      <div
        className={cn(
          "sig-num absolute left-0 top-1 w-10 h-10 md:w-12 md:h-12 rounded-md border",
          "flex items-center justify-center font-bold text-base md:text-lg shrink-0",
          isSkipped && "opacity-50"
        )}
        style={{ background: sc.bg, color: sc.color, borderColor: "var(--sig-line)" }}
      >
        {isSkipped ? "—" : score ?? "—"}
      </div>
      <div className="absolute left-0 -bottom-1 w-10 md:w-12 text-center">
        <span className="text-[9px] font-mono text-dim/70 tracking-wider">{formatQuestionLabel(index, 2)}</span>
      </div>
      <div className={cn("rounded-md transition-colors", isSkipped ? "opacity-60" : "")}>{children}</div>
    </div>
  );
}

export function QMetaRow({ parts, trailing }: { parts: (string | undefined | null)[]; trailing?: ReactNode }) {
  const valid = parts.filter(Boolean) as string[];
  if (!valid.length && !trailing) return null;
  return (
    <div className="flex items-center justify-between gap-2 mb-2 text-xs text-dim">
      <div className="flex items-center gap-1.5 flex-wrap min-w-0">
        {valid.map((p, i) => (
          <span key={i} className="flex items-center gap-1.5">
            {i > 0 && <span className="opacity-40">/</span>}
            <span className="truncate">{p}</span>
          </span>
        ))}
      </div>
      {trailing && <div className="shrink-0">{trailing}</div>}
    </div>
  );
}

export interface DimensionScoresProps {
  dimensionScores: Record<string, number> | undefined;
  avgScore: number | undefined | null;
  labels: Record<string, string>;
}

export function DimensionScores({ dimensionScores, avgScore, labels }: DimensionScoresProps) {
  if (!dimensionScores) return null;
  const entries = Object.entries(labels || {}).filter(([k]) => dimensionScores[k] != null);
  if (!entries.length) return null;

  return (
    <Card className="mb-6" hoverLift>
      <CardContent className="p-5 md:p-7">
        <div className="flex items-center justify-between gap-2 mb-4 pb-2.5 border-b" style={{ borderColor: "var(--sig-line)" }}>
          <span className="text-base font-semibold">维度评分</span>
          {avgScore != null && (
            <span className="text-sm font-normal text-dim flex items-center gap-2">
              综合 <ScorePill score={avgScore} />
            </span>
          )}
        </div>
        {entries.map(([key, label], idx) => {
          const score = dimensionScores[key];
          const color = getScoreBand(score).color;
          return (
            <div key={key} className="flex items-center gap-3 mb-2.5 animate-fade-in-up" style={{ animationDelay: `${idx * 0.06}s` }}>
              <div className="w-[90px] md:w-[110px] text-[13px] text-dim text-right shrink-0">{label}</div>
              <div className="flex-1 h-2 bg-muted overflow-hidden relative">
                <div className="h-full transition-[width] duration-500 ease-out" style={{ width: `${score * 10}%`, background: color }} />
              </div>
              <div className="sig-num w-9 text-sm font-semibold text-right shrink-0" style={{ color }}>
                {score}
              </div>
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}

export interface PointListProps {
  title: string;
  items: unknown[] | undefined;
  tone?: "red" | "green" | "blue";
  eyebrow?: string;
}

export function PointList({ title, items, tone = "red", eyebrow }: PointListProps) {
  if (!items?.length) return null;
  const palette =
    tone === "green"
      ? { bg: "bg-green/8", border: "border-green/20", num: "bg-green/15 text-green", line: "bg-green", label: "var(--green)" }
      : tone === "blue"
        ? { bg: "bg-tertiary/8", border: "border-tertiary/20", num: "bg-tertiary/15 text-tertiary", line: "bg-tertiary", label: "var(--tertiary)" }
        : { bg: "bg-red/8", border: "border-red/20", num: "bg-red/15 text-red", line: "bg-red", label: "var(--red)" };

  const defaultEyebrow = tone === "green" ? "STRENGTHS" : tone === "blue" ? "INSIGHTS" : "WEAKNESSES";

  return (
    <div className="mb-6 animate-fade-in-up">
      <div className="flex items-center gap-3 mb-3">
        <div className="flex items-center gap-2">
          <div className={`w-0.5 h-3.5 ${palette.line}`} />
          <span className="sig-kicker" style={{ color: palette.label }}>
            {eyebrow || defaultEyebrow}
          </span>
        </div>
        <div className="text-base font-semibold text-text">{title}</div>
        <span className={`ml-auto text-xs font-mono px-2 py-0.5 rounded ${palette.num}`}>{items.length}</span>
      </div>
      <div className="flex flex-col gap-2">
        {items.map((item, i) => {
          const text =
            typeof item === "string"
              ? item
              : typeof item === "object" && item !== null && "point" in item && typeof (item as { point: unknown }).point === "string"
                ? (item as { point: string }).point
                : JSON.stringify(item);
          return (
            <div
              key={i}
              className={`flex gap-3 px-3.5 py-2.5 rounded-md text-[14px] text-text border animate-fade-in ${palette.bg} ${palette.border}`}
              style={{ animationDelay: `${i * 0.03}s` }}
            >
              <span className={`${palette.num} text-[10px] font-mono font-semibold w-5 h-5 rounded flex items-center justify-center shrink-0 mt-0.5`}>
                {String(i + 1).padStart(2, "0")}
              </span>
              <span className="leading-relaxed flex-1">{text}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function SectionHeading({
  eyebrow,
  title,
  count,
  accent = "var(--primary)",
}: {
  eyebrow: string;
  title: string;
  count?: number;
  accent?: string;
}) {
  return (
    <div className="flex items-center gap-3 mb-4 mt-2">
      <div className="flex items-center gap-2">
        <div className="w-0.5 h-3.5" style={{ background: accent }} />
        <span className="sig-kicker" style={{ color: accent }}>
          {eyebrow}
        </span>
      </div>
      <h3 className="text-base font-semibold text-text">{title}</h3>
      {count != null && <span className="ml-auto text-xs text-dim font-mono">{count} 项</span>}
    </div>
  );
}
