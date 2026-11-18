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
  return (
    <button
      type="button"
      data-spotlight={selected ? undefined : ""}
      aria-pressed={selected}
      aria-label={`${selected ? "已选择" : "选择"}领域 ${name}`}
      style={selected ? { borderColor: "var(--sig-accent)", background: "color-mix(in srgb, var(--sig-accent) 8%, transparent)" } : undefined}
      className={cn(
        "sig-card w-full flex items-center gap-3 px-5 py-4 cursor-pointer text-left active:scale-[0.98] relative overflow-hidden focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary",
        selected ? "" : "sig-hover-lift spotlight"
      )}
      onClick={onClick}
    >
      <div className={cn("w-10 h-10 flex items-center justify-center rounded-md transition-transform duration-200", selected && "scale-105")} style={{ background: "color-mix(in srgb, var(--sig-accent) 12%, transparent)", color: "var(--sig-accent)" }}>
        {getTopicIcon(icon, 22)}
      </div>
      <div className="min-w-0">
        <div className="text-[15px] font-medium text-text">{name}</div>
        <div className="text-xs text-dim mt-1">{mastery != null ? `掌握度 ${mastery}/100` : "尚无评分"}{dueCount ? ` · ${dueCount} 项到期` : ""}</div>
        <div className="text-[11px] text-dim mt-1">{lastAssessed ? `最近评估 ${lastAssessed.slice(0, 10)}` : topicKey}</div>
      </div>
    </button>
  );
}
