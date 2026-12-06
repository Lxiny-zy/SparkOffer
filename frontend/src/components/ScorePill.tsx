import { getScoreBand } from "@/lib/badge-presets";
import { cn } from "@/lib/utils";

export interface ScorePillProps {
  score: number | null | undefined;
  suffix?: string;
  className?: string;
}

export function ScorePill({ score, suffix = "/10", className }: ScorePillProps) {
  const num = Number(score);
  const valid = score != null && Number.isFinite(num);
  const band = getScoreBand(valid ? num : null);
  const text = valid ? `${num.toFixed(1)}${suffix}` : band.label;

  return (
    <span
      className={cn(
        "inline-flex items-center px-2 py-0.5 rounded-[3px] text-[11px] font-mono font-semibold tabular-nums border",
        className,
      )}
      style={{
        background: band.bg,
        color: band.color,
        borderColor: `color-mix(in srgb, ${band.color} 28%, transparent)`,
      }}
      title={valid ? `${band.label} · ${text}` : undefined}
    >
      {text}
    </span>
  );
}
