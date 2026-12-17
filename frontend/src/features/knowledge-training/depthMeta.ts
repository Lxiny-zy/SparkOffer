import type { KnowledgeTrainingDepth } from "@/api/knowledgeTraining";

export interface DepthPresentationMeta {
  label: string;
  shortTag: string;
  summary: string;
  pace: string;
  badgeClass: string;
  questionAccentClass: string;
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
    summary: "15–30 秒快刷：大白话定义 + 关键词对比表 + 口诀 + 正误速查",
    pace: "15–30s / 张",
    badgeClass: "border-sky-500/40 bg-sky-500/10 text-sky-600 dark:text-sky-400",
    questionAccentClass: "border-l-sky-500 bg-sky-500/[0.04]",
    questionHeading: "速记提问",
    hintExpandLabel: "展开记忆提示",
    hintCollapseLabel: "收起记忆提示",
    hintAfterAnswerLabel: "展开核心要点与正误速查",
    knowledgeHeading: "核心要点 & 易混辨析",
    exampleHeading: "正误速查",
    exampleFirst: false,
    answerHeading: "精炼答案",
    recallKicker: "// QUICK RECALL",
    recallHint: "先在脑中抓出大白话定义、关键词和易混区分，再点击揭晓",
    showSpeakDuration: false,
  },
  understand: {
    label: "例子理解",
    shortTag: "推演",
    summary: "费曼式吃透原理：生活类比 + 因果链条 + 带数字/代码/反例的场景推演",
    pace: "40–60s / 张",
    badgeClass: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400",
    questionAccentClass: "border-l-amber-500 bg-amber-500/[0.04]",
    questionHeading: "场景推演题",
    hintExpandLabel: "展开场景与原理",
    hintCollapseLabel: "收起场景与原理",
    hintAfterAnswerLabel: "展开场景推演与原理链条",
    knowledgeHeading: "原理链条",
    exampleHeading: "场景与推演",
    exampleFirst: true,
    answerHeading: "推演答案",
    recallKicker: "// CONCEPT CHECK",
    recallHint: "试着先推演“为什么成立、换个条件会怎样”，再点击揭晓",
    showSpeakDuration: false,
  },
  interview_expression: {
    label: "面试表达",
    shortTag: "口述",
    summary: "45–90 秒模拟口述：3 步提词骨架 + 自然口语展开 + 取舍 + 折叠追问预判",
    pace: "45–90s / 张",
    badgeClass: "border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-400",
    questionAccentClass: "border-l-violet-500 bg-violet-500/[0.05]",
    questionHeading: "面试官提问",
    hintExpandLabel: "查看 3 步提词卡",
    hintCollapseLabel: "收起 3 步提词卡",
    hintAfterAnswerLabel: "展开 3 步提词骨架与取舍句",
    knowledgeHeading: "3 步提词骨架",
    exampleHeading: "工程取舍句",
    exampleFirst: false,
    answerHeading: "口述参考",
    recallKicker: "// MOCK SPEAK CHECK",
    recallHint: "先试着开口完整讲 45–60 秒（可先瞄一眼 3 步提词卡），再对照参考回答",
    showSpeakDuration: true,
  },
};

const LEGACY_CARD_META: DepthPresentationMeta = {
  label: "",
  shortTag: "",
  summary: "",
  pace: "",
  badgeClass: "text-dim",
  questionAccentClass: "border-l-primary bg-primary/[0.04]",
  questionHeading: "自测问题",
  hintExpandLabel: "展开知识提示",
  hintCollapseLabel: "收起知识提示",
  hintAfterAnswerLabel: "展开核心知识与例子",
  knowledgeHeading: "核心知识",
  exampleHeading: "例子",
  exampleFirst: false,
  answerHeading: "参考答案",
  recallKicker: "// RECALL CHECK",
  recallHint: "答案已隐藏，先在脑中复述后再点击揭晓",
  showSpeakDuration: false,
};

export function resolveDepthMeta(depth?: KnowledgeTrainingDepth): DepthPresentationMeta {
  if (depth && depth in DEPTH_META) {
    return DEPTH_META[depth];
  }
  return LEGACY_CARD_META;
}

export const FOLLOWUP_QUICK_PROMPTS = [
  "用更通俗的大白话重讲一遍",
  "打个日常生活中的比方帮我理解",
  "里面最难懂的术语分别是什么意思？",
  "帮我举个反例或容易踩的坑",
  "怎么一句话记住、不跟相近概念搞混？",
] as const;
