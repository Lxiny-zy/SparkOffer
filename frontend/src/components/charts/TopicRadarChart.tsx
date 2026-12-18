import { useEffect, useState } from "react";
import {
  ResponsiveContainer, RadarChart, Radar, PolarGrid,
  PolarAngleAxis, PolarRadiusAxis, Tooltip,
} from "recharts";
import { ArrowRight } from "lucide-react";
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

function useNarrowViewport(): boolean {
  const [narrow, setNarrow] = useState(
    () => typeof window !== "undefined" && Boolean(window.matchMedia?.("(max-width: 419px)").matches),
  );
  useEffect(() => {
    const mq = window.matchMedia?.("(max-width: 419px)");
    if (!mq) return;
    const onChange = () => setNarrow(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return narrow;
}

const FALLBACK_TOPIC_NAMES: Record<string, string> = {
  resume_gaps: "简历补充知识",
};

function resolveTopicLabel(topic: string, topicNames?: Record<string, string>): string {
  return topicNames?.[topic] || FALLBACK_TOPIC_NAMES[topic] || topic;
}

interface CustomTooltipProps {
  active?: boolean;
  payload?: any[];
}

function CustomTooltip({ active, payload }: CustomTooltipProps) {
  if (!active || !payload?.length) return null;
  const d = payload[0]?.payload;
  if (!d) return null;
  const current = d.score;
  const prev = d.prev;
  const diff = prev != null ? current - prev : null;
  return (
    <div className="bg-card border border-border rounded-[6px] px-3 py-2 shadow-lg text-sm">
      <div className="font-medium">{d.topic}</div>
      <div className="font-bold text-primary mt-0.5">
        {prev != null ? (
          <span className="inline-flex items-center gap-1">{prev} <ArrowRight size={12} aria-hidden="true" /> {current} <span className={diff! > 0 ? "text-green" : diff! < 0 ? "text-red" : "text-dim"}>({diff! > 0 ? "+" : ""}{diff})</span></span>
        ) : (
          <>{current}/100</>
        )}
      </div>
      {d.notes && <div className="text-xs text-dim mt-0.5">{d.notes}</div>}
    </div>
  );
}

interface TopicRadarChartProps {
  mastery: Record<string, TopicMastery> | undefined;
  previousMastery?: Record<string, TopicMastery>;
  topicNames?: Record<string, string>;
}

export default function TopicRadarChart({ mastery, previousMastery, topicNames }: TopicRadarChartProps) {
  const reducedMotion = useReducedMotion();
  const isNarrow = useNarrowViewport();
  if (!mastery || Object.keys(mastery).length === 0) return null;

  const data = Object.entries(mastery).map(([topicKey, info]) => ({
    key: topicKey,
    topic: resolveTopicLabel(topicKey, topicNames),
    score: info.score ?? (info.level ? info.level * 20 : 0),
    prev: previousMastery?.[topicKey]?.score ?? null,
    notes: info.notes || "",
  }));

  if (data.length < 3) {
    return (
      <div className="flex items-end gap-2 h-[200px] px-4">
        {data.map((d) => (
          <div key={d.key} className="flex-1 flex flex-col items-center gap-1 min-w-0">
            <div className="text-xs font-bold text-primary tabular-nums">{d.score}</div>
            <div
              className="w-full rounded-t-[4px] bg-gradient-to-t from-primary/60 to-primary transition-all duration-500"
              style={{ height: `${Math.max(d.score * 1.6, 8)}px` }}
            />
            <div className="text-xs text-dim text-center truncate w-full" title={d.topic}>{d.topic}</div>
          </div>
        ))}
      </div>
    );
  }

  const hasPrev = previousMastery && data.some((d) => d.prev != null);

  return (
    <ResponsiveContainer width="100%" height={isNarrow ? 250 : 280}>
      <RadarChart data={data} cx="50%" cy="50%" outerRadius={isNarrow ? "56%" : "72%"}>
        <defs>
          <linearGradient id="radarGradient" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--primary)" stopOpacity={0.4} />
            <stop offset="100%" stopColor="var(--primary)" stopOpacity={0.05} />
          </linearGradient>
        </defs>
        <PolarGrid stroke="var(--border)" />
        <PolarAngleAxis
          dataKey="topic"
          tick={{ fill: "var(--muted-foreground)", fontSize: isNarrow ? 11 : 12 }}
          tickFormatter={(v: string) => (isNarrow && v.length > 5 ? `${v.slice(0, 5)}…` : v)}
        />
        <PolarRadiusAxis
          angle={90}
          domain={[0, 100]}
          tick={false}
          axisLine={false}
        />
        <Tooltip content={<CustomTooltip />} />
        {hasPrev && (
          <Radar
            dataKey="prev"
            stroke="var(--muted-foreground)"
            fill="none"
            strokeWidth={1.5}
            strokeDasharray="4 3"
            isAnimationActive={!reducedMotion}
            animationDuration={600}
          />
        )}
        <Radar
          dataKey="score"
          stroke="var(--primary)"
          fill="url(#radarGradient)"
          strokeWidth={2.5}
          isAnimationActive={!reducedMotion}
          animationDuration={800}
          dot={{ r: 3, fill: "var(--primary)", stroke: "var(--card)", strokeWidth: 2 }}
        />
      </RadarChart>
    </ResponsiveContainer>
  );
}
