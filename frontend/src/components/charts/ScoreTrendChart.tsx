import {
  ResponsiveContainer, LineChart, Line, XAxis, YAxis,
  CartesianGrid, Tooltip, Legend,
} from "recharts";
import { ScoreHistoryEntry } from "../../types/api";

const MODE_COLORS: Record<string, string> = {
  resume: "var(--sig-chart-1)",
  topic_drill: "var(--sig-chart-3)",
  jd_prep: "var(--sig-chart-2)",
  recording: "var(--sig-chart-6)",
};

const MODE_LABELS: Record<string, string> = {
  resume: "简历面试",
  topic_drill: "专项训练",
  jd_prep: "JD 备面",
  recording: "录音复盘",
};

const FALLBACK_TOPIC_NAMES: Record<string, string> = {
  resume_gaps: "简历补充知识",
};

interface CustomTooltipProps {
  active?: boolean;
  payload?: any[];
  topicNames?: Record<string, string>;
}

function CustomTooltip({ active, payload, topicNames }: CustomTooltipProps) {
  if (!active || !payload?.length) return null;
  const entry = payload.find((item) => item?.value != null) || payload[0];
  const d = entry?.payload;
  if (!d) return null;
  const mode = (entry?.dataKey as string) || d.mode;
  const score = entry?.value ?? d.avg_score;
  const topicLabel = d.topic ? (topicNames?.[d.topic] || FALLBACK_TOPIC_NAMES[d.topic] || d.topic) : "";
  const formattedDate = d.date && d.date.length > 10 ? d.date.slice(0, 16).replace("T", " ") : d.date?.slice(0, 10);
  return (
    <div className="bg-card border border-border rounded-[6px] px-3 py-2 shadow-lg text-sm">
      <div className="font-medium font-mono text-xs">{formattedDate}</div>
      <div className="text-dim text-xs mt-0.5">
        {MODE_LABELS[mode] || mode}{topicLabel ? ` · ${topicLabel}` : ""}
      </div>
      <div className="font-bold mt-1 tabular-nums" style={{ color: MODE_COLORS[mode] || "var(--primary)" }}>
        {score}/10
      </div>
    </div>
  );
}

interface ScoreTrendChartProps {
  history: ScoreHistoryEntry[] | undefined;
  topicNames?: Record<string, string>;
}

export default function ScoreTrendChart({ history, topicNames }: ScoreTrendChartProps) {
  if (!history || history.length < 2) return null;

  const scored = history.filter((h) => h.avg_score != null && Number.isFinite(Number(h.avg_score)));
  if (scored.length < 2) return null;

  const sorted = scored
    .map((entry, originalIndex) => ({
      entry,
      originalIndex,
      ts: entry.date ? Date.parse(entry.date) : Number.NaN,
    }))
    .sort((a, b) => {
      const aValid = Number.isFinite(a.ts);
      const bValid = Number.isFinite(b.ts);
      if (aValid && bValid && a.ts !== b.ts) return a.ts - b.ts;
      if (aValid !== bValid) return aValid ? -1 : 1;
      const dateCmp = (a.entry.date || "").localeCompare(b.entry.date || "");
      if (dateCmp !== 0) return dateCmp;
      return a.originalIndex - b.originalIndex;
    })
    .map((item) => item.entry);

  const rows = sorted.map((h, i) => ({
    index: i,
    label: h.date?.slice(5, 10) || `#${i + 1}`,
    date: h.date || "",
    mode: h.mode,
    topic: h.topic,
    avg_score: h.avg_score,
    [h.mode]: h.avg_score,
  }));

  const modes = [...new Set(sorted.map((d) => d.mode))];

  return (
    <ResponsiveContainer width="100%" height={220}>
      <LineChart data={rows} margin={{ top: 8, right: 8, bottom: 4, left: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
        <XAxis
          dataKey="index"
          tickFormatter={(i: number) => rows[i]?.label ?? ""}
          tick={{ fill: "var(--muted-foreground)", fontSize: 12 }}
          tickLine={false}
          axisLine={{ stroke: "var(--border)" }}
          minTickGap={16}
        />
        <YAxis
          width={26}
          domain={[0, 10]}
          tick={{ fill: "var(--muted-foreground)", fontSize: 12 }}
          tickLine={false}
          axisLine={{ stroke: "var(--border)" }}
        />
        <Tooltip content={<CustomTooltip topicNames={topicNames} />} />
        {modes.length > 1 && (
          <Legend
            formatter={(value: string) => MODE_LABELS[value] || value}
            wrapperStyle={{ fontSize: 12 }}
          />
        )}
        {modes.map((mode) => (
          <Line
            key={mode}
            type="monotone"
            dataKey={mode}
            stroke={MODE_COLORS[mode] || "var(--primary)"}
            strokeWidth={2.5}
            dot={{ r: 4, fill: MODE_COLORS[mode] || "var(--primary)", strokeWidth: 2, stroke: "var(--card)" }}
            activeDot={{ r: 6 }}
            name={mode}
            connectNulls
          />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}
