import { useEffect, useState } from "react";
import {
  ResponsiveContainer, LineChart, Line, XAxis, YAxis,
  CartesianGrid, Tooltip,
} from "recharts";
import { ScoreHistoryEntry } from "../../types/api";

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

const DIMENSIONS: Record<string, { label: string; color: string }> = {
  technical_depth: { label: "技术深度", color: "var(--sig-chart-1)" },
  communication: { label: "沟通表达", color: "var(--sig-chart-3)" },
  problem_solving: { label: "解题思路", color: "var(--sig-chart-4)" },
  project_articulation: { label: "项目表达", color: "var(--sig-chart-5)" },
  role_fit: { label: "岗位匹配", color: "var(--sig-chart-6)" },
  engineering_quality: { label: "工程质量", color: "var(--sig-chart-2)" },
  project_relevance: { label: "项目相关", color: "var(--sig-warning)" },
};

interface DimensionTrendChartProps {
  history: ScoreHistoryEntry[] | undefined;
}

export default function DimensionTrendChart({ history }: DimensionTrendChartProps) {
  const entries = (history || []).filter((h) => h.dimension_scores && Object.keys(h.dimension_scores).length > 0);
  const allDims = new Set<string>();
  entries.forEach((e) => {
    Object.keys(e.dimension_scores!).forEach((k) => allDims.add(k));
  });
  const dims = [...allDims].filter((d) => DIMENSIONS[d]);
  // Store opt-outs so dimensions that arrive after the first render are
  // visible by default without synchronizing derived state in an effect.
  const [hidden, setHidden] = useState<Set<string>>(() => new Set());
  const reducedMotion = useReducedMotion();

  if (entries.length < 2) return null;

  const data = entries.map((e, i) => ({
    index: i,
    label: e.date?.slice(5, 10) || `#${i + 1}`,
    ...e.dimension_scores,
  }));

  const toggle = (dim: string) => {
    setHidden((prev) => {
      const next = new Set(prev);
      if (next.has(dim)) next.delete(dim);
      else next.add(dim);
      return next;
    });
  };

  return (
    <div>
      <div className="flex flex-wrap gap-1.5 sm:gap-2 mb-3">
        {dims.map((dim) => {
          const info = DIMENSIONS[dim];
          const active = !hidden.has(dim);
          return (
            <button
              key={dim}
              type="button"
              aria-pressed={active}
              onClick={() => toggle(dim)}
              className={`inline-flex items-center gap-1.5 px-2 py-1 text-[11px] sm:text-xs sm:px-2.5 rounded border transition-all cursor-pointer ${
                active
                  ? "text-foreground font-medium"
                  : "border-border text-dim bg-transparent opacity-55 hover:opacity-80"
              }`}
              style={
                active
                  ? {
                      borderColor: `color-mix(in srgb, ${info.color} 55%, transparent)`,
                      backgroundColor: `color-mix(in srgb, ${info.color} 14%, var(--card))`,
                    }
                  : undefined
              }
            >
              <span
                className="w-2 h-2 rounded-full shrink-0"
                style={{ backgroundColor: info.color }}
                aria-hidden="true"
              />
              {info.label}
            </button>
          );
        })}
      </div>
      <ResponsiveContainer width="100%" height={220}>
        <LineChart data={data} margin={{ top: 8, right: 8, bottom: 4, left: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
          <XAxis
            dataKey="label"
            tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
            tickLine={false}
            axisLine={{ stroke: "var(--border)" }}
            minTickGap={16}
          />
          <YAxis
            width={26}
            domain={[0, 10]}
            tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
            tickLine={false}
            axisLine={{ stroke: "var(--border)" }}
          />
          <Tooltip
            contentStyle={{
              backgroundColor: "var(--card)",
              color: "var(--foreground)",
              border: "1px solid var(--border)",
              borderRadius: "8px",
              fontSize: "12px",
            }}
            labelStyle={{ color: "var(--muted-foreground)" }}
            formatter={(value: number, name: string) => [
              value,
              DIMENSIONS[name]?.label || name,
            ]}
          />
          {dims
            .filter((d) => !hidden.has(d))
            .map((dim) => (
              <Line
                key={dim}
                type="monotone"
                dataKey={dim}
                stroke={DIMENSIONS[dim].color}
                strokeWidth={2}
                dot={{ r: 3, fill: DIMENSIONS[dim].color, stroke: "var(--card)", strokeWidth: 2 }}
                activeDot={{ r: 5 }}
                connectNulls
                isAnimationActive={!reducedMotion}
                animationDuration={600}
              />
            ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
