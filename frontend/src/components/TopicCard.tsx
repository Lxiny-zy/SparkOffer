import { getTopicIcon } from "../utils/topicIcons";
import { cn } from "@/lib/utils";

interface TopicCardProps {
  topicKey: string;
  name: string;
  icon?: string;
  onClick?: () => void;
  selected?: boolean;
  mastery?: number;
  dueCount?: number;
  lastAssessed?: string;
}

export default function TopicCard({ topicKey, name, icon, onClick, selected, mastery, dueCount, lastAssessed }: TopicCardProps) {
  const hasDue = (dueCount ?? 0) > 0;
  const masteryPct = mastery != null ? Math.max(0, Math.min(100, mastery)) : 0;

  return (
    <button
      type="button"
      data-spotlight={selected ? undefined : ""}
      aria-pressed={selected}
      aria-label={`${selected ? "已选择" : "选择"}领域 ${name}`}
      style={selected ? { borderColor: "var(--sig-accent)", background: "color-mix(in srgb, var(--sig-accent) 8%, transparent)" } : undefined}
      className={cn(
        "sig-card w-full flex flex-col gap-2.5 px-3 py-3 md:gap-3 md:px-4 md:py-4 cursor-pointer text-left relative overflow-hidden focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary",
        selected ? "border-l-2 border-l-primary" : "sig-hover-lift spotlight"
      )}
      onClick={onClick}
    >
      <div className="flex items-start justify-between gap-2 w-full">
        <div
          className={cn("w-8 h-8 md:w-9 md:h-9 flex items-center justify-center rounded-md shrink-0 transition-transform duration-200", selected && "scale-105")}
          style={{ background: "color-mix(in srgb, var(--sig-accent) 12%, transparent)", color: "var(--sig-accent)" }}
        >
          {getTopicIcon(icon, 20)}
        </div>
        <div className="flex items-center gap-1.5 flex-wrap justify-end min-w-0">
          {hasDue && (
            <span className="sig-badge sig-badge-warning">
              {dueCount} 项到期
            </span>
          )}
          {selected && (
            <span className="sig-badge sig-badge-accent">
              已选
            </span>
          )}
        </div>
      </div>

      <div className="min-w-0 w-full space-y-2">
        <div className="text-[14px] md:text-[15px] font-medium text-text truncate">{name}</div>
        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="text-dim">{mastery != null ? "掌握度" : "尚无评分"}</span>
            {mastery != null && (
              <span className="sig-num font-semibold text-text">{mastery}/100</span>
            )}
          </div>
          <div className="h-[3px] w-full bg-[color:var(--sig-line)] overflow-hidden">
            <div
              className="h-full transition-[width] duration-300"
              style={{
                width: `${masteryPct}%`,
                background: mastery != null ? "var(--sig-accent)" : "transparent",
              }}
            />
          </div>
        </div>
      </div>

      <div className="sig-kicker text-[10px] tracking-[0.14em] truncate w-full pt-0.5">
        {lastAssessed ? `最近评估 ${lastAssessed.slice(0, 10)}` : topicKey}
      </div>
    </button>
  );
}
