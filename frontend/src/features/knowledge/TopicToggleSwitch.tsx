import React from "react";
import { Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";

export interface TopicToggleSwitchProps {
  checked: boolean;
  disabled?: boolean;
  loading?: boolean;
  ariaLabel: string;
  onChange: (next: boolean) => void;
}

/** Crisp SIG-styled accessible switch for toggling a knowledge topic's training participation. */
export function TopicToggleSwitch({
  checked,
  disabled = false,
  loading = false,
  ariaLabel,
  onChange,
}: TopicToggleSwitchProps) {
  const isDisabled = disabled || loading;

  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-busy={loading || undefined}
      aria-label={ariaLabel}
      disabled={isDisabled}
      onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
        e.stopPropagation();
        if (!isDisabled) onChange(!checked);
      }}
      onKeyDown={(e: React.KeyboardEvent<HTMLButtonElement>) => {
        if (e.key === "Enter" || e.key === " ") {
          e.stopPropagation();
        }
      }}
      className={cn(
        "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-all duration-200 cursor-pointer after:content-[''] after:absolute after:-inset-2",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50 focus-visible:ring-offset-1 focus-visible:ring-offset-bg",
        checked
          ? "bg-primary border-primary hover:brightness-110"
          : "bg-secondary border-border hover:border-primary/50 hover:bg-secondary/80",
        loading && "ring-2 ring-primary/35 ring-offset-1 ring-offset-bg",
        isDisabled && "opacity-60 cursor-not-allowed",
      )}
    >
      <span
        className={cn(
          "pointer-events-none flex h-3.5 w-3.5 items-center justify-center rounded-full shadow-xs transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]",
          checked
            ? "translate-x-[17px] bg-primary-foreground text-primary"
            : "translate-x-[2px] bg-text/75 text-bg",
        )}
      >
        {loading && <Loader2 size={9} className="animate-spin" />}
      </span>
    </button>
  );
}
