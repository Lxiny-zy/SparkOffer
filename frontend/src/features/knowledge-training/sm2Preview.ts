import type { Familiarity, KnowledgeCardSrState, KnowledgeTrainingCard } from "@/api/knowledgeTraining";

/**
 * Mirrors backend/storage/knowledge_cards.py (`FAMILIARITY_SCORE`) and
 * backend/spaced_repetition.py (`sm2_update`) so rating buttons can preview
 * the next review interval deterministically before submitting.
 */
export const FAMILIARITY_SCORE: Record<Familiarity, number> = {
  known: 9,
  uncertain: 6,
  unknown: 2,
};

export interface Sm2PreviewResult {
  interval_days: number;
  ease_factor: number;
  repetitions: number;
  next_review: string;
  last_score: number;
}

export interface ReviewStatusBadge {
  label: string;
  isDue: boolean;
  daysUntilDue: number | null;
  tone: "danger" | "info" | "neutral";
}

export function getLocalTodayIso(now = new Date()): string {
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function diffDaysFromToday(targetIso: string, todayIso = getLocalTodayIso()): number | null {
  const [ty, tm, td] = targetIso.slice(0, 10).split("-").map(Number);
  const [cy, cm, cd] = todayIso.slice(0, 10).split("-").map(Number);
  if (!ty || !tm || !td || !cy || !cm || !cd) return null;
  const targetUtc = Date.UTC(ty, tm - 1, td);
  const todayUtc = Date.UTC(cy, cm - 1, cd);
  return Math.round((targetUtc - todayUtc) / 86_400_000);
}

function roundHalfToEven(value: number): number {
  const floor = Math.floor(value);
  const diff = value - floor;
  if (diff < 0.5) return floor;
  if (diff > 0.5) return floor + 1;
  return Math.abs(floor % 2) === 0 ? floor : floor + 1;
}

/**
 * Deterministic mirror of backend/spaced_repetition.py `sm2_update`.
 * Note: respects backend's same-day idempotency guard when repeating the
 * same rating on a card whose next_review is already in the future.
 */
export function previewSm2Update(
  srState: KnowledgeCardSrState | null | undefined,
  familiarity: Familiarity,
  today = new Date(),
): Sm2PreviewResult {
  const score = FAMILIARITY_SCORE[familiarity];
  const quality = Math.min(5, Math.floor(score / 2));
  let ef = typeof srState?.ease_factor === "number" ? srState.ease_factor : 2.5;
  let reps = typeof srState?.repetitions === "number" ? srState.repetitions : 0;
  let interval: number;

  if (quality >= 3) {
    if (reps === 0) {
      interval = 1;
    } else if (reps === 1) {
      // Backend schedules the second review at 3 days instead of 6.
      interval = 3;
    } else {
      const prevInterval = typeof srState?.interval_days === "number" ? srState.interval_days : 1;
      interval = Math.max(1, roundHalfToEven(prevInterval * ef));
    }
    reps += 1;
  } else {
    interval = 1;
    reps = 0;
  }

  ef = Math.max(1.3, ef + (0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)));
  const nextDate = new Date(today.getFullYear(), today.getMonth(), today.getDate() + interval);

  return {
    interval_days: interval,
    ease_factor: Math.round(ef * 100) / 100,
    repetitions: reps,
    next_review: getLocalTodayIso(nextDate),
    last_score: score,
  };
}

function wasReviewedTodayOrSession(
  card: Pick<KnowledgeTrainingCard, "last_reviewed_at" | "sr_state">,
  now = new Date(),
): boolean {
  const raw = card.last_reviewed_at || card.sr_state?.last_reviewed_at;
  if (!raw) return false;
  const parsed = new Date(raw);
  if (!Number.isNaN(parsed.getTime())) {
    const elapsedMs = now.getTime() - parsed.getTime();
    if (elapsedMs >= -3_600_000 && elapsedMs < 18 * 3_600_000) {
      return true;
    }
    return getLocalTodayIso(parsed) === getLocalTodayIso(now);
  }
  return raw.slice(0, 10) === getLocalTodayIso(now);
}

export function previewCardRating(
  card: Pick<KnowledgeTrainingCard, "familiarity" | "next_review" | "last_reviewed_at" | "sr_state">,
  targetFamiliarity: Familiarity,
  today = new Date(),
): Sm2PreviewResult {
  const todayIso = getLocalTodayIso(today);
  const reviewedToday = wasReviewedTodayOrSession(card, today);
  if (
    card.familiarity === targetFamiliarity &&
    ((card.next_review && card.next_review.slice(0, 10) > todayIso) || reviewedToday)
  ) {
    const rawExistingDays = card.next_review ? diffDaysFromToday(card.next_review, todayIso) : null;
    const effectiveDays = Math.max(1, card.sr_state?.interval_days ?? rawExistingDays ?? 1);
    if ((rawExistingDays !== null && rawExistingDays > 0) || reviewedToday) {
      const fallbackDate = new Date(today.getFullYear(), today.getMonth(), today.getDate() + effectiveDays);
      const nextReviewIso =
        rawExistingDays !== null && rawExistingDays > 0 && card.next_review
          ? card.next_review.slice(0, 10)
          : getLocalTodayIso(fallbackDate);
      return {
        interval_days: effectiveDays,
        ease_factor: card.sr_state?.ease_factor ?? 2.5,
        repetitions: card.sr_state?.repetitions ?? 1,
        next_review: nextReviewIso,
        last_score: card.sr_state?.last_score ?? FAMILIARITY_SCORE[targetFamiliarity],
      };
    }
  }
  return previewSm2Update(card.sr_state, targetFamiliarity, today);
}

export function formatIntervalDays(days: number): string {
  return `${Math.max(1, days)} 天后`;
}

export function isCardDue(
  card: Pick<KnowledgeTrainingCard, "next_review" | "last_reviewed_at" | "sr_state">,
  todayIso = getLocalTodayIso(),
): boolean {
  if (!card.next_review) return false;
  const diff = diffDaysFromToday(card.next_review, todayIso);
  if (diff === null) return false;
  if (diff <= 0 && wasReviewedTodayOrSession(card) && (card.sr_state?.interval_days ?? 1) >= 1) {
    return false;
  }
  return diff <= 0;
}

export function formatReviewStatus(
  card: Pick<KnowledgeTrainingCard, "next_review" | "review_count" | "familiarity" | "last_reviewed_at" | "sr_state">,
  todayIso = getLocalTodayIso(),
): ReviewStatusBadge {
  if (!card.next_review) {
    return {
      label: "新卡",
      isDue: false,
      daysUntilDue: null,
      tone: "neutral",
    };
  }
  const diff = diffDaysFromToday(card.next_review, todayIso);
  if (diff !== null && diff <= 0 && wasReviewedTodayOrSession(card) && (card.sr_state?.interval_days ?? 1) >= 1) {
    const guardedDays = Math.max(1, card.sr_state?.interval_days ?? 1);
    return {
      label: `${guardedDays} 天后复习`,
      isDue: false,
      daysUntilDue: guardedDays,
      tone: "info",
    };
  }
  if (diff === null || diff <= 0) {
    return {
      label: "今日到期",
      isDue: true,
      daysUntilDue: diff,
      tone: "danger",
    };
  }
  return {
    label: `${diff} 天后复习`,
    isDue: false,
    daysUntilDue: diff,
    tone: "info",
  };
}

export function formatReviewToast(
  familiarity: Familiarity,
  updatedCard: KnowledgeTrainingCard | undefined,
  fallbackPreview: Sm2PreviewResult,
): string {
  const label =
    familiarity === "known" ? "已掌握" : familiarity === "uncertain" ? "模糊" : "不会";
  const serverNext = updatedCard?.next_review?.slice(0, 10);
  const serverDiff = serverNext ? diffDaysFromToday(serverNext) : null;
  const rawDays =
    updatedCard?.sr_state?.interval_days ??
    (serverDiff !== null && serverDiff > 0 ? serverDiff : fallbackPreview.interval_days);
  const intervalDays = Math.max(1, rawDays);
  const effectiveNext =
    serverNext && serverDiff !== null && serverDiff > 0
      ? serverNext
      : fallbackPreview.next_review;
  const shortDate = effectiveNext.slice(5);
  return `已标记「${label}」· 下次复习：${intervalDays} 天后（${shortDate}）`;
}

export function familiarityLabel(value?: Familiarity | ""): string {
  if (value === "known") return "已掌握";
  if (value === "uncertain") return "模糊";
  if (value === "unknown") return "不会";
  return "未标记";
}

export function familiarityClass(value?: Familiarity | ""): string {
  if (value === "known") return "border-green/40 bg-green/10 text-green";
  if (value === "uncertain") return "border-orange/40 bg-orange/10 text-orange";
  if (value === "unknown") return "border-red/40 bg-red/10 text-red";
  return "border-border bg-secondary/40 text-dim";
}

export interface AnswerLayer {
  index: string;
  label: string;
  kind: "conclusion" | "mechanism" | "pitfall" | "followup";
  content: string;
}

const LAYER_MARKER_RE =
  /(^|[\s。！？；.!?;）)`])\s*(?:(?:[-*+]\s+|#{1,6}\s+)?\d+(?:[.)]\s+|、\s*)|[-*+]\s+|#{1,6}\s+)?\*\*(一句话定义|开场定调|推演过程|反例与边界|关键区分|记忆要点|展开阐述|取舍与踩坑|工程取舍|常见踩坑|追问预判|易混点|易错点|定义|结论|机制|原理|推导|推演|反例|边界)\s*[:：]?\*\*\s*[:：]?/g;

function findFencedRanges(text: string): Array<[number, number]> {
  const ranges: Array<[number, number]> = [];
  const fenceRe = /(`{3,}|~{3,})[\s\S]*?\1/g;
  let match: RegExpExecArray | null;
  while ((match = fenceRe.exec(text)) !== null) {
    ranges.push([match.index, match.index + match[0].length]);
  }
  return ranges;
}

function isInsideRanges(index: number, ranges: Array<[number, number]>): boolean {
  return ranges.some(([start, end]) => index >= start && index < end);
}

function classifyLayerKind(label: string): AnswerLayer["kind"] {
  if (label === "追问预判") return "followup";
  if (label === "结论" || label === "一句话定义" || label === "定义" || label === "开场定调") {
    return "conclusion";
  }
  if (
    label === "机制" ||
    label === "原理" ||
    label === "推导" ||
    label === "推演" ||
    label === "推演过程" ||
    label === "关键区分" ||
    label === "记忆要点" ||
    label === "展开阐述"
  ) {
    return "mechanism";
  }
  return "pitfall";
}

/**
 * Rough spoken duration estimate (seconds) for interview-expression cards.
 * Excludes the optional ``追问预判`` block, counts CJK chars at ~220/min and
 * each English identifier/word as ~1.5 CJK chars (instead of per-letter).
 */
export function estimateSpeakSeconds(answer: string): number {
  const withoutFollowup = answer.split(/\*\*追问预判\s*[:：]?\*\*/)[0] || answer;
  const plain = withoutFollowup
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/\*\*(?:开场定调|展开阐述|取舍与踩坑|工程取舍|常见踩坑|结论|机制|原理|推导|推演|反例与边界|反例|边界|易错点)\s*[:：]?\*\*\s*[:：]?/g, " ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/[#>*_|~[\]()]/g, " ");
  const cjkCount = (plain.match(/[\u4e00-\u9fff\u3400-\u4dbf]/g) || []).length;
  const asciiWords = (plain.match(/[A-Za-z0-9]+/g) || []).length;
  const units = cjkCount + asciiWords * 1.5;
  if (units === 0) return 30;
  const raw = Math.round((units / 220) * 60);
  const rounded = Math.round(raw / 5) * 5;
  return Math.max(15, Math.min(180, rounded));
}

/**
 * Counts maskable inline-code and bold keyword spans in the main answer body
 * (excluding fenced code blocks, layer headers, and the optional follow-up section)
 * so the 「挖空默背」 toggle is only shown when there is at least one target to hide.
 */
export function countClozeTargets(answer: string): number {
  const withoutFollowup = answer.split(/\*\*追问预判\s*[:：]?\*\*/)[0] || answer;
  const cleaned = withoutFollowup
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/~~~[\s\S]*?~~~/g, " ")
    .replace(LAYER_MARKER_RE, "$1 ");
  let count = 0;
  const tokenRe = /\*\*(?:`[^`\n]+`|[^*\n])+\*\*|`[^`\n]+`/g;
  while (tokenRe.exec(cleaned) !== null) {
    count += 1;
  }
  return count;
}

/**
 * Parses structured card answers marked with **结论** / **机制** (or **推导**) /
 * **易错点** (or **边界**), even when inline in one paragraph.
 * Returns null when no layer markers exist so callers render raw Markdown verbatim.
 */
export function parseLayeredAnswer(answer: string): AnswerLayer[] | null {
  const trimmed = answer.trim();
  if (!trimmed) return null;

  const fencedRanges = findFencedRanges(trimmed);
  const matches: Array<{
    label: string;
    contentStart: number;
    sectionEnd: number;
  }> = [];

  LAYER_MARKER_RE.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = LAYER_MARKER_RE.exec(trimmed)) !== null) {
    const leadingSep = match[1] ?? "";
    const markerPos = match.index + leadingSep.length;
    if (isInsideRanges(markerPos, fencedRanges)) continue;
    matches.push({
      label: match[2],
      contentStart: match.index + match[0].length,
      sectionEnd: markerPos,
    });
  }

  if (matches.length === 0) return null;

  const preamble = trimmed.slice(0, matches[0].sectionEnd).trim();
  // Avoid splitting normal prose that happens to contain a single bold phrase mid-paragraph.
  if (matches.length === 1 && preamble.length > 0) return null;

  const layers: AnswerLayer[] = [];
  for (let i = 0; i < matches.length; i += 1) {
    const curr = matches[i];
    const nextEnd = i + 1 < matches.length ? matches[i + 1].sectionEnd : trimmed.length;
    let slice = trimmed.slice(curr.contentStart, nextEnd).trim();
    if (i === 0 && preamble.length > 0) {
      slice = `${preamble}\n\n${slice}`.trim();
    }
    if (!slice) continue;
    layers.push({
      index: String(layers.length + 1).padStart(2, "0"),
      label: curr.label,
      kind: classifyLayerKind(curr.label),
      content: slice,
    });
  }

  return layers.length > 0 ? layers : null;
}
