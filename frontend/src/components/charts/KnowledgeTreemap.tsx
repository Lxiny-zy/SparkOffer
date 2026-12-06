import { useEffect, useState } from "react";
import { ResponsiveContainer, Treemap, Tooltip } from "recharts";
import { TopicMastery } from "../../types/api";

function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(
    () => typeof window !== "undefined" && Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches),
  );
  useEffect(() => {
    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!mq) return;
    const onChange = () => setReduced(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return reduced;
}

function scoreToColor(score: number): string {
  // sig status tokens instead of hardcoded hex — follows the active theme.
  if (score >= 70) return "var(--green)";
  if (score >= 50) return "var(--info)";
  if (score >= 30) return "var(--warning)";
  return "var(--red)";
}

const FALLBACK_TOPIC_NAMES: Record<string, string> = {
  resume_gaps: "简历补充知识",
};

function resolveTopicLabel(topic: string, topicNames?: Record<string, string>): string {
  return topicNames?.[topic] || FALLBACK_TOPIC_NAMES[topic] || topic;
}

function charWidthPx(ch: string): number {
  const code = ch.codePointAt(0) ?? 0;
  return code > 0x7f ? 13 : 7.5;
}

function estimateTextWidthPx(text: string): number {
  let total = 0;
  for (const ch of text) total += charWidthPx(ch);
  return total;
}

function truncateLabelToCell(text: string, innerW: number): string {
  const usable = Math.max(0, innerW - 12);
  if (usable < 16) return "";
  if (estimateTextWidthPx(text) <= usable) return text;
  const ellipsisW = 10;
  let acc = 0;
  let out = "";
  for (const ch of text) {
    const w = charWidthPx(ch);
    if (acc + w + ellipsisW > usable) break;
    out += ch;
    acc += w;
  }
  return out ? `${out}…` : "";
}

interface TreemapCellProps {
  x: number;
  y: number;
  width: number;
  height: number;
  name: string;
  score: number;
  depth?: number;
}

function CustomCell({ x, y, width, height, name, score, depth }: TreemapCellProps) {
  if (depth === 0 || !name || width < 6 || height < 6) return null;
  const color = scoreToColor(score);
  const inset = 2;
  const innerW = Math.max(0, width - inset * 2);
  const innerH = Math.max(0, height - inset * 2);
  const showText = innerW > 42 && innerH > 26;
  const fittedName = showText ? truncateLabelToCell(name, innerW) : "";
  const showScore = Boolean(fittedName) && innerW > 46 && innerH > 44;

  return (
    <g>
      <rect
        x={x + inset}
        y={y + inset}
        width={innerW}
        height={innerH}
        rx={4}
        fill={`color-mix(in srgb, ${color} 18%, var(--card))`}
        stroke={`color-mix(in srgb, ${color} 62%, transparent)`}
        strokeWidth={1.25}
      />
      {fittedName && (
        <text
          x={x + width / 2}
          y={y + height / 2 - (showScore ? 7 : 0)}
          textAnchor="middle"
          dominantBaseline="central"
          fill="var(--foreground)"
          fontSize={12}
          fontWeight={600}
        >
          {fittedName}
        </text>
      )}
      {showScore && (
        <text
          x={x + width / 2}
          y={y + height / 2 + 11}
          textAnchor="middle"
          dominantBaseline="central"
          fill="var(--muted-foreground)"
          fontSize={11}
          fontWeight={500}
        >
          {score}分
        </text>
      )}
    </g>
  );
}

interface CustomTooltipProps {
  active?: boolean;
  payload?: any[];
}

function TreemapTooltip({ active, payload }: CustomTooltipProps) {
  if (!active || !payload?.length) return null;
  const d = payload[0]?.payload;
  if (!d) return null;
  return (
    <div className="bg-card border border-border rounded-[6px] px-3 py-2 shadow-lg text-sm">
      <div className="font-medium">{d.name}</div>
      <div className="flex items-center gap-2 mt-1">
        <div
          className="w-2.5 h-2.5 rounded-sm"
          style={{ backgroundColor: scoreToColor(d.score) }}
        />
        <span className="font-bold tabular-nums">{d.score}/100</span>
      </div>
      {d.notes && <div className="text-xs text-dim mt-1">{d.notes}</div>}
    </div>
  );
}

interface KnowledgeTreemapProps {
  mastery: Record<string, TopicMastery> | undefined;
  topicNames?: Record<string, string>;
}

export default function KnowledgeTreemap({ mastery, topicNames }: KnowledgeTreemapProps) {
  const reducedMotion = useReducedMotion();
  if (!mastery || Object.keys(mastery).length === 0) return null;

  const data = Object.entries(mastery).map(([key, info]) => ({
    key,
    name: resolveTopicLabel(key, topicNames),
    size: Math.max(info.score ?? (info.level ? info.level * 20 : 10), 10),
    score: info.score ?? (info.level ? info.level * 20 : 0),
    notes: info.notes || "",
  }));

  if (data.length < 2) return null;

  return (
    <div>
      <ResponsiveContainer width="100%" height={200}>
        <Treemap
          data={data}
          dataKey="size"
          aspectRatio={4 / 3}
          content={<CustomCell x={0} y={0} width={0} height={0} name="" score={0} />}
          isAnimationActive={!reducedMotion}
          animationDuration={600}
        >
          <Tooltip content={<TreemapTooltip />} />
        </Treemap>
      </ResponsiveContainer>
      <div className="flex items-center gap-2 mt-2 text-[10px] text-dim justify-end">
        <span>低</span>
        {[10, 30, 50, 70].map((s) => {
          const c = scoreToColor(s);
          return (
            <div
              key={s}
              className="w-3 h-3 rounded-sm border"
              style={{
                backgroundColor: `color-mix(in srgb, ${c} 20%, var(--card))`,
                borderColor: `color-mix(in srgb, ${c} 65%, transparent)`,
              }}
            />
          );
        })}
        <span>高</span>
      </div>
    </div>
  );
}
