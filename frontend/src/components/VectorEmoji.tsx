import React from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Award,
  BarChart3,
  Blocks,
  BookOpen,
  Bookmark,
  Bot,
  Brain,
  Check,
  CheckCircle2,
  CircleHelp,
  Clock,
  Code,
  Eye,
  FileText,
  Fish,
  Flag,
  Flame,
  FolderCode,
  Heart,
  Info,
  KeyRound,
  Layers,
  Lightbulb,
  Link,
  Lock,
  MessageSquare,
  Microscope,
  Monitor,
  Pencil,
  Pin,
  RefreshCw,
  Rocket,
  Search,
  Settings,
  Shield,
  Sparkles,
  Star,
  Target,
  ThumbsDown,
  ThumbsUp,
  TrendingDown,
  TrendingUp,
  Trophy,
  Wrench,
  X,
  XCircle,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { containsEmoji, splitEmojiTokens } from "@/lib/emojiTokens";

interface VectorIconEntry {
  Icon: LucideIcon;
  color?: string;
  kind: string;
}

const COLOR_DOT_MAP: Record<string, { color: string; square?: boolean; kind: string }> = {
  "1f534": { color: "var(--sig-danger)", kind: "dot-red" },
  "1f7e0": { color: "var(--sig-warning)", kind: "dot-orange" },
  "1f7e1": { color: "var(--sig-warning)", kind: "dot-yellow" },
  "1f7e2": { color: "var(--sig-success)", kind: "dot-green" },
  "1f535": { color: "var(--sig-info)", kind: "dot-blue" },
  "1f7e3": { color: "var(--sig-accent)", kind: "dot-purple" },
  "26aa":  { color: "var(--sig-dim)", kind: "dot-neutral" },
  "26ab":  { color: "var(--sig-fg)", kind: "dot-dark" },
  "1f7e5": { color: "var(--sig-danger)", square: true, kind: "sq-red" },
  "1f7e7": { color: "var(--sig-warning)", square: true, kind: "sq-orange" },
  "1f7e8": { color: "var(--sig-warning)", square: true, kind: "sq-yellow" },
  "1f7e9": { color: "var(--sig-success)", square: true, kind: "sq-green" },
  "1f7e6": { color: "var(--sig-info)", square: true, kind: "sq-blue" },
  "1f7ea": { color: "var(--sig-accent)", square: true, kind: "sq-purple" },
};

// Hex codepoint lookup (zero raw emoji literals in source code)
const ICON_BY_CODEPOINT: Record<string, VectorIconEntry> = {
  // Status & checkmarks
  "2705": { Icon: CheckCircle2, color: "var(--sig-success)", kind: "check-circle" },
  "2611": { Icon: CheckCircle2, color: "var(--sig-success)", kind: "check-box" },
  "2714": { Icon: Check, color: "var(--sig-success)", kind: "check" },
  "274c": { Icon: XCircle, color: "var(--sig-danger)", kind: "x-circle" },
  "274e": { Icon: XCircle, color: "var(--sig-danger)", kind: "x-box" },
  "2716": { Icon: X, color: "var(--sig-danger)", kind: "x" },
  "26a0": { Icon: AlertTriangle, color: "var(--sig-warning)", kind: "warning" },
  "1f6a8": { Icon: AlertTriangle, color: "var(--sig-danger)", kind: "alert" },
  "26d4": { Icon: XCircle, color: "var(--sig-danger)", kind: "forbidden" },
  "1f6ab": { Icon: XCircle, color: "var(--sig-danger)", kind: "prohibited" },
  "2139": { Icon: Info, color: "var(--sig-info)", kind: "info" },
  "1f530": { Icon: Shield, color: "var(--sig-success)", kind: "beginner-shield" },

  // Knowledge, engineering & callouts
  "1f4a1": { Icon: Lightbulb, color: "var(--sig-warning)", kind: "lightbulb" },
  "1f3af": { Icon: Target, color: "var(--sig-accent)", kind: "target" },
  "1f4cc": { Icon: Pin, color: "var(--sig-accent)", kind: "pin" },
  "1f4cd": { Icon: Pin, color: "var(--sig-accent)", kind: "map-pin" },
  "1f516": { Icon: Bookmark, color: "var(--sig-accent)", kind: "bookmark" },
  "1f525": { Icon: Flame, color: "var(--sig-warning)", kind: "flame" },
  "26a1": { Icon: Zap, color: "var(--sig-warning)", kind: "zap" },
  "1f680": { Icon: Rocket, color: "var(--sig-accent)", kind: "rocket" },
  "1f512": { Icon: Lock, color: "var(--sig-dim)", kind: "lock" },
  "1f513": { Icon: Lock, color: "var(--sig-info)", kind: "unlock" },
  "1f510": { Icon: Lock, color: "var(--sig-accent)", kind: "secure-lock" },
  "1f511": { Icon: KeyRound, color: "var(--sig-warning)", kind: "key" },
  "1f6e1": { Icon: Shield, color: "var(--sig-info)", kind: "shield" },
  "2699": { Icon: Settings, color: "var(--sig-dim)", kind: "settings" },
  "1f527": { Icon: Wrench, color: "var(--sig-dim)", kind: "wrench" },
  "1f6e0": { Icon: Wrench, color: "var(--sig-dim)", kind: "tools" },
  "1f528": { Icon: Wrench, color: "var(--sig-dim)", kind: "hammer" },
  "1f4ca": { Icon: BarChart3, color: "var(--sig-accent)", kind: "bar-chart" },
  "1f4c8": { Icon: TrendingUp, color: "var(--sig-success)", kind: "trend-up" },
  "1f4c9": { Icon: TrendingDown, color: "var(--sig-danger)", kind: "trend-down" },
  "1f9e0": { Icon: Brain, color: "var(--sig-accent)", kind: "brain" },
  "1f916": { Icon: Bot, color: "var(--sig-accent)", kind: "bot" },
  "1f4da": { Icon: BookOpen, color: "var(--sig-accent)", kind: "books" },
  "1f4d6": { Icon: BookOpen, color: "var(--sig-info)", kind: "book" },
  "1f4d5": { Icon: BookOpen, color: "var(--sig-danger)", kind: "book-red" },
  "1f4d7": { Icon: BookOpen, color: "var(--sig-success)", kind: "book-green" },
  "1f4d8": { Icon: BookOpen, color: "var(--sig-info)", kind: "book-blue" },
  "1f4d9": { Icon: BookOpen, color: "var(--sig-warning)", kind: "book-orange" },
  "1f4dd": { Icon: FileText, color: "var(--sig-dim)", kind: "memo" },
  "1f4c4": { Icon: FileText, color: "var(--sig-dim)", kind: "file" },
  "1f4cb": { Icon: FileText, color: "var(--sig-dim)", kind: "clipboard" },
  "270f": { Icon: Pencil, color: "var(--sig-dim)", kind: "pencil" },
  "1f4bb": { Icon: Code, color: "var(--sig-accent)", kind: "laptop-code" },
  "1f5a5": { Icon: Monitor, color: "var(--sig-dim)", kind: "monitor" },
  "1f50d": { Icon: Search, color: "var(--sig-info)", kind: "search" },
  "1f50e": { Icon: Search, color: "var(--sig-info)", kind: "search-right" },
  "1f52c": { Icon: Microscope, color: "var(--sig-accent)", kind: "microscope" },
  "1f3d7": { Icon: Blocks, color: "var(--sig-warning)", kind: "architecture" },
  "1f9f1": { Icon: Blocks, color: "var(--sig-dim)", kind: "bricks" },
  "1f4e6": { Icon: Layers, color: "var(--sig-dim)", kind: "package" },
  "1f504": { Icon: RefreshCw, color: "var(--sig-info)", kind: "refresh" },
  "1f501": { Icon: RefreshCw, color: "var(--sig-info)", kind: "repeat" },
  "1f441": { Icon: Eye, color: "var(--sig-dim)", kind: "eye" },
  "1f440": { Icon: Eye, color: "var(--sig-dim)", kind: "eyes" },
  "23f1": { Icon: Clock, color: "var(--sig-dim)", kind: "stopwatch" },
  "23f0": { Icon: Clock, color: "var(--sig-dim)", kind: "alarm" },
  "23f3": { Icon: Clock, color: "var(--sig-warning)", kind: "hourglass" },
  "1f517": { Icon: Link, color: "var(--sig-info)", kind: "link" },
  "1f4c1": { Icon: FolderCode, color: "var(--sig-dim)", kind: "folder" },
  "1f4c2": { Icon: FolderCode, color: "var(--sig-dim)", kind: "folder-open" },

  // Companion, encouragement & feedback
  "1f41f": { Icon: Fish, color: "var(--sig-accent)", kind: "fish" },
  "1f420": { Icon: Fish, color: "var(--sig-accent)", kind: "fish" },
  "2728": { Icon: Sparkles, color: "var(--sig-warning)", kind: "sparkles" },
  "1f31f": { Icon: Sparkles, color: "var(--sig-warning)", kind: "glow-star" },
  "2b50": { Icon: Star, color: "var(--sig-warning)", kind: "star" },
  "2605": { Icon: Star, color: "var(--sig-warning)", kind: "star-solid" },
  "1f338": { Icon: Sparkles, color: "var(--sig-accent)", kind: "blossom" },
  "1f380": { Icon: Sparkles, color: "var(--sig-accent)", kind: "ribbon" },
  "1f495": { Icon: Heart, color: "var(--sig-accent)", kind: "hearts" },
  "2764": { Icon: Heart, color: "var(--sig-danger)", kind: "heart" },
  "1f496": { Icon: Heart, color: "var(--sig-accent)", kind: "sparkle-heart" },
  "1f4aa": { Icon: Award, color: "var(--sig-accent)", kind: "strength" },
  "1f3c6": { Icon: Trophy, color: "var(--sig-warning)", kind: "trophy" },
  "1f947": { Icon: Trophy, color: "var(--sig-warning)", kind: "medal" },
  "1f389": { Icon: Sparkles, color: "var(--sig-accent)", kind: "celebrate" },
  "1f44d": { Icon: ThumbsUp, color: "var(--sig-success)", kind: "thumbs-up" },
  "1f44f": { Icon: ThumbsUp, color: "var(--sig-success)", kind: "applause" },
  "1f44e": { Icon: ThumbsDown, color: "var(--sig-danger)", kind: "thumbs-down" },
  "1f914": { Icon: CircleHelp, color: "var(--sig-info)", kind: "thinking" },
  "2753": { Icon: CircleHelp, color: "var(--sig-danger)", kind: "question" },
  "2754": { Icon: CircleHelp, color: "var(--sig-dim)", kind: "question-outline" },
  "1f4ac": { Icon: MessageSquare, color: "var(--sig-dim)", kind: "speech" },
  "1f4ad": { Icon: MessageSquare, color: "var(--sig-dim)", kind: "thought" },
  "1f449": { Icon: ArrowRight, color: "var(--sig-accent)", kind: "point-right" },
  "27a1": { Icon: ArrowRight, color: "var(--sig-dim)", kind: "arrow-right" },
  "1f448": { Icon: ArrowLeft, color: "var(--sig-dim)", kind: "point-left" },
  "2b05": { Icon: ArrowLeft, color: "var(--sig-dim)", kind: "arrow-left" },
  "1f446": { Icon: ArrowUp, color: "var(--sig-dim)", kind: "point-up" },
  "2b06": { Icon: ArrowUp, color: "var(--sig-dim)", kind: "arrow-up" },
  "1f447": { Icon: ArrowDown, color: "var(--sig-dim)", kind: "point-down" },
  "2b07": { Icon: ArrowDown, color: "var(--sig-dim)", kind: "arrow-down" },
};

function extractNormalizedCodepoints(glyph: string): number[] {
  const cps: number[] = [];
  for (const ch of glyph) {
    const cp = ch.codePointAt(0);
    if (cp == null) continue;
    // Strip variation selectors and Fitzpatrick skin-tone modifiers
    if (cp === 0xfe0f || cp === 0xfe0e || (cp >= 0x1f3fb && cp <= 0x1f3ff)) continue;
    cps.push(cp);
  }
  return cps;
}

export function VectorEmoji({ glyph, className }: { glyph: string; className?: string }) {
  const cps = extractNormalizedCodepoints(glyph);

  // 1. Keycap badges: 0-9, #, * + U+20E3, or U+1F51F (10)
  if ((cps.length === 2 && cps[1] === 0x20e3) || (cps.length === 1 && cps[0] === 0x1f51f)) {
    const label = cps[0] === 0x1f51f ? "10" : String.fromCodePoint(cps[0]);
    return (
      <svg
        viewBox="0 0 18 18"
        aria-hidden="true"
        data-vector-emoji={`keycap-${label}`}
        className={cn("sig-vector-emoji inline-block align-[-0.16em] shrink-0 mx-[0.06em]", className)}
        style={{ width: "1.06em", height: "1.06em", color: "var(--sig-accent)" }}
      >
        <rect
          x="1.25"
          y="1.25"
          width="15.5"
          height="15.5"
          rx="3.5"
          fill="color-mix(in srgb, var(--sig-accent) 12%, transparent)"
          stroke="currentColor"
          strokeWidth="1.4"
        />
        <text
          x="9"
          y="12.6"
          textAnchor="middle"
          fontSize={label.length > 1 ? "8.2" : "10"}
          fontFamily="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
          fontWeight="700"
          fill="currentColor"
        >
          {label}
        </text>
      </svg>
    );
  }

  // 2. Regional indicator flags
  if (
    cps.length === 2 &&
    cps[0] >= 0x1f1e6 &&
    cps[0] <= 0x1f1ff &&
    cps[1] >= 0x1f1e6 &&
    cps[1] <= 0x1f1ff
  ) {
    return (
      <Flag
        aria-hidden="true"
        data-vector-emoji="flag"
        className={cn("sig-vector-emoji inline-block align-[-0.15em] shrink-0 mx-[0.06em]", className)}
        style={{ width: "1em", height: "1em", color: "var(--sig-dim)" }}
        strokeWidth={2}
      />
    );
  }

  const primaryHex = cps.length > 0 ? cps[0].toString(16).toLowerCase() : "";

  // 3. Geometric status circles / squares
  const dotSpec = COLOR_DOT_MAP[primaryHex];
  if (dotSpec) {
    return (
      <svg
        viewBox="0 0 16 16"
        aria-hidden="true"
        data-vector-emoji={dotSpec.kind}
        className={cn("sig-vector-emoji inline-block align-[-0.14em] shrink-0 mx-[0.06em]", className)}
        style={{ width: "0.92em", height: "0.92em", color: dotSpec.color }}
      >
        {dotSpec.square ? (
          <rect x="2.5" y="2.5" width="11" height="11" rx="2.2" fill="currentColor" />
        ) : (
          <circle cx="8" cy="8" r="5.2" fill="currentColor" />
        )}
      </svg>
    );
  }

  // 4. Semantic Lucide vector icon lookup (try primary, else any component codepoint in ZWJ sequence, e.g. U+1F468 ZWJ U+1F4BB -> U+1F4BB)
  let entry = ICON_BY_CODEPOINT[primaryHex];
  if (!entry && cps.length > 1) {
    for (const cp of cps) {
      const candidate = ICON_BY_CODEPOINT[cp.toString(16).toLowerCase()];
      if (candidate) {
        entry = candidate;
        break;
      }
    }
  }

  const ResolvedIcon = entry?.Icon ?? Sparkles;
  const resolvedColor = entry?.color ?? "var(--sig-accent)";
  const resolvedKind = entry?.kind ?? "sparkle-fallback";

  return (
    <ResolvedIcon
      aria-hidden="true"
      data-vector-emoji={resolvedKind}
      className={cn("sig-vector-emoji inline-block align-[-0.15em] shrink-0 mx-[0.06em]", className)}
      style={{ width: "1em", height: "1em", color: resolvedColor }}
      strokeWidth={2}
    />
  );
}

export function VectorEmojiText({
  text,
  iconClassName,
}: {
  text: string | null | undefined;
  iconClassName?: string;
}) {
  if (!text) return null;
  if (!containsEmoji(text)) return <>{text}</>;
  const segments = splitEmojiTokens(text);
  return (
    <>
      {segments.map((seg, idx) =>
        seg.emoji ? (
          <VectorEmoji key={idx} glyph={seg.value} className={iconClassName} />
        ) : (
          <React.Fragment key={idx}>{seg.value}</React.Fragment>
        ),
      )}
    </>
  );
}
