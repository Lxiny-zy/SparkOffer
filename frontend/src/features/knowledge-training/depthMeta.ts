import type { KnowledgeTrainingCard, KnowledgeTrainingDepth } from "@/api/knowledgeTraining";

export interface DepthPresentationMeta {
  label: string;
  shortTag: string;
  summary: string;
  pace: string;
  badgeClass: string;
  accentTextClass: string;
  accentBarClass: string;
  questionHeading: string;
  hintExpandLabel: string;
  hintCollapseLabel: string;
  hintAfterAnswerLabel: string;
  knowledgeHeading: string;
  exampleHeading: string;
  exampleFirst: boolean;
  answerHeading: string;
  recallKicker: string;
  recallHint: string;
  showSpeakDuration: boolean;
}

export const DEPTH_META: Record<KnowledgeTrainingDepth, DepthPresentationMeta> = {
  basic: {
    label: "基础记忆",
    shortTag: "速记",
    summary: "15–30 秒快刷：大白话定义 + 对比表 + 口诀 + 正误速查",
    pace: "15–30s / 张",
    badgeClass: "border-sky-500/35 bg-sky-500/10 text-sky-700 dark:text-sky-300",
    accentTextClass: "text-sky-700 dark:text-sky-300",
    accentBarClass: "border-sky-500/60",
    questionHeading: "速记提问",
    hintExpandLabel: "展开记忆提示",
    hintCollapseLabel: "收起记忆提示",
    hintAfterAnswerLabel: "展开核心要点与正误速查",
    knowledgeHeading: "核心要点 & 易混辨析",
    exampleHeading: "正误速查",
    exampleFirst: false,
    answerHeading: "精炼答案",
    recallKicker: "先想一想",
    recallHint: "在脑子里抓出大白话定义和易混区别，点这里或按 Space 翻看",
    showSpeakDuration: false,
  },
  understand: {
    label: "例子理解",
    shortTag: "推演",
    summary: "费曼式吃透原理：生活类比 + 因果链条 + 带数字/代码/反例的推演",
    pace: "40–60s / 张",
    badgeClass: "border-amber-500/35 bg-amber-500/10 text-amber-700 dark:text-amber-300",
    accentTextClass: "text-amber-700 dark:text-amber-300",
    accentBarClass: "border-amber-500/60",
    questionHeading: "场景推演题",
    hintExpandLabel: "展开场景与原理",
    hintCollapseLabel: "收起场景与原理",
    hintAfterAnswerLabel: "展开场景推演与原理链条",
    knowledgeHeading: "原理链条",
    exampleHeading: "场景与推演",
    exampleFirst: true,
    answerHeading: "推演答案",
    recallKicker: "试着推一遍",
    recallHint: "想想为什么会这样、换个条件会出什么事，点这里或按 Space 翻看",
    showSpeakDuration: false,
  },
  interview_expression: {
    label: "面试表达",
    shortTag: "口述",
    summary: "45–90 秒自然口述：横向 3 步提词 + 顺口回答 + 追问预判",
    pace: "45–90s / 张",
    badgeClass: "border-violet-500/35 bg-violet-500/10 text-violet-700 dark:text-violet-300",
    accentTextClass: "text-violet-700 dark:text-violet-300",
    accentBarClass: "border-violet-500/60",
    questionHeading: "面试官提问",
    hintExpandLabel: "查看 3 步提词卡",
    hintCollapseLabel: "收起 3 步提词卡",
    hintAfterAnswerLabel: "展开 3 步提词骨架与衔接句",
    knowledgeHeading: "3 步提词骨架",
    exampleHeading: "加分衔接句",
    exampleFirst: false,
    answerHeading: "口述参考",
    recallKicker: "开口讲讲看",
    recallHint: "试着用自己的话顺一遍（卡壳就先看 3 步提词卡），点这里或按 Space 对照",
    showSpeakDuration: true,
  },
};

const LEGACY_CARD_META: DepthPresentationMeta = {
  label: "",
  shortTag: "",
  summary: "",
  pace: "",
  badgeClass: "text-dim",
  accentTextClass: "text-primary",
  accentBarClass: "border-primary/60",
  questionHeading: "自测问题",
  hintExpandLabel: "展开知识提示",
  hintCollapseLabel: "收起知识提示",
  hintAfterAnswerLabel: "展开核心知识与例子",
  knowledgeHeading: "核心知识",
  exampleHeading: "例子",
  exampleFirst: false,
  answerHeading: "参考答案",
  recallKicker: "先回忆一下",
  recallHint: "在脑中复述一遍，点这里或按 Space 翻看答案",
  showSpeakDuration: false,
};

export function resolveDepthMeta(depth?: KnowledgeTrainingDepth): DepthPresentationMeta {
  if (depth && depth in DEPTH_META) {
    return DEPTH_META[depth];
  }
  return LEGACY_CARD_META;
}

const HAS_NEW_INTERVIEW_MARKER = /\*\*(?:开场定调|展开阐述|取舍与踩坑|工程取舍|常见踩坑|追问预判)\s*[:：]?\*\*/;
const HAS_NEW_BASIC_MARKER = /\*\*(?:一句话定义|关键区分|易混点|记忆要点)\s*[:：]?\*\*/;
const HAS_LEGACY_TRIPLE_MARKER = /\*\*(?:结论)\s*[:：]?\*\*[\s\S]*\*\*(?:机制|推导|易错点|边界)\s*[:：]?\*\*/;

/**
 * Detects cards generated before the 3-mode prompt split so old cards (which
 * share ``结论 / 机制 / 易错点`` and full code blocks) never get mislabeled as
 * ``3 步提词骨架`` or ``加分衔接句``.
 */
export function isLegacyCardSchema(
  card: Pick<KnowledgeTrainingCard, "depth" | "answer">,
): boolean {
  if (!card.depth) return false;
  const answer = card.answer || "";
  if (card.depth === "interview_expression") {
    return HAS_LEGACY_TRIPLE_MARKER.test(answer) && !HAS_NEW_INTERVIEW_MARKER.test(answer);
  }
  if (card.depth === "basic") {
    return HAS_LEGACY_TRIPLE_MARKER.test(answer) && !HAS_NEW_BASIC_MARKER.test(answer);
  }
  return false;
}

export function resolveCardMeta(
  card: Pick<KnowledgeTrainingCard, "depth" | "answer">,
): { meta: DepthPresentationMeta; isLegacy: boolean } {
  if (!card.depth || !(card.depth in DEPTH_META)) {
    return { meta: LEGACY_CARD_META, isLegacy: false };
  }
  const base = DEPTH_META[card.depth];
  if (!isLegacyCardSchema(card)) {
    return { meta: base, isLegacy: false };
  }
  return {
    isLegacy: true,
    meta: {
      ...LEGACY_CARD_META,
      label: base.label,
      shortTag: base.shortTag,
      badgeClass: base.badgeClass,
      accentTextClass: base.accentTextClass,
      accentBarClass: base.accentBarClass,
    },
  };
}

export interface CueStep {
  label: string;
  text: string;
}

/**
 * Extracts 2–4 concise cue steps from an interview_expression card's ``knowledge``
 * so they can render as a balanced horizontal strip instead of lonely stacked lines.
 */
export function parseCueSteps(knowledge: string): CueStep[] | null {
  if (!knowledge || /```|\|.+\|/.test(knowledge)) return null;
  const rawLines = knowledge
    .split(/\n+/)
    .map((line) => line.replace(/^\s*(?:[-*+]\s+|\d+[.)、]\s*)+/, "").trim())
    .filter(Boolean);
  if (rawLines.length < 2 || rawLines.length > 4) return null;
  if (rawLines.some((line) => line.length > 64)) return null;

  return rawLines.map((line, idx) => {
    const cleaned = line.replace(/^\*\*([^*]+)\*\*\s*[:：]?\s*/, "$1：");
    const match = cleaned.match(/^([^：:]{2,10})\s*[：:]\s*(.+)$/);
    if (match) {
      return { label: match[1].trim(), text: match[2].trim() };
    }
    return { label: `第 ${idx + 1} 步`, text: line };
  });
}

export interface DoDontPair {
  good: string;
  bad: string;
}

const DO_GOOD_PREFIX_RE =
  /^(?:\*\*\s*✅\s*适合(?:使用)?\s*[：:]?\s*\*\*\s*[：:]?|\*\*\s*✅\s*\*\*\s*(?:\*\*\s*适合(?:使用)?\s*[：:]?\s*\*\*\s*[：:]?|适合(?:使用)?\s*[：:]|[：:])?|✅\s*(?:\*\*\s*适合(?:使用)?\s*[：:]?\s*\*\*\s*[：:]?|适合(?:使用)?\s*[：:])?)\s*/;
const DO_BAD_PREFIX_RE =
  /^(?:\*\*\s*❌\s*(?:常见)?误用\s*[：:]?\s*\*\*\s*[：:]?|\*\*\s*❌\s*\*\*\s*(?:\*\*\s*(?:常见)?误用\s*[：:]?\s*\*\*\s*[：:]?|(?:常见)?误用\s*[：:]|[：:])?|❌\s*(?:\*\*\s*(?:常见)?误用\s*[：:]?\s*\*\*\s*[：:]?|(?:常见)?误用\s*[：:])?)\s*/;

/**
 * Extracts side-by-side ``✅`` / ``❌`` quick contrast items from a ``basic`` card's ``example``.
 */
export function parseDoDontPair(example: string): DoDontPair | null {
  if (!example || /```/.test(example)) return null;
  const lines = example
    .split(/\n+/)
    .map((l) => l.replace(/^\s*[-*+]\s+/, "").trim())
    .filter(Boolean);
  const goodLines = lines
    .filter((l) => DO_GOOD_PREFIX_RE.test(l))
    .map((l) => l.replace(DO_GOOD_PREFIX_RE, "").trim())
    .filter(Boolean);
  const badLines = lines
    .filter((l) => DO_BAD_PREFIX_RE.test(l))
    .map((l) => l.replace(DO_BAD_PREFIX_RE, "").trim())
    .filter(Boolean);
  if (goodLines.length === 0 || badLines.length === 0) return null;
  if (goodLines.length + badLines.length !== lines.length) return null;
  return { good: goodLines.join("\n"), bad: badLines.join("\n") };
}

export const FOLLOWUP_QUICK_PROMPTS = [
  "用更通俗的大白话重讲一遍",
  "打个日常生活中的比方帮我理解",
  "里面最难懂的术语分别是什么意思？",
  "帮我举个反例或容易踩的坑",
  "怎么一句话记住、不跟相近概念搞混？",
] as const;
