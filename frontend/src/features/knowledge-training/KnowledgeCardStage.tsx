import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Brain,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  Code2,
  Download,
  Eraser,
  Eye,
  EyeOff,
  FileText,
  Lightbulb,
  MessageSquareQuote,
  Quote,
  RefreshCw,
  RotateCcw,
  Target,
  Trash2,
  X,
  XCircle,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Markdown } from "@/components/ChatBubble";
import { VectorEmojiText } from "@/components/VectorEmoji";
import { cn } from "@/lib/utils";
import {
  RESUME_SUPPLEMENT_TOPIC,
  type Familiarity,
  type KnowledgeTrainingCard,
  type ResumePointPriority,
} from "@/api/knowledgeTraining";
import { parseCueSteps, parseDoDontPair, resolveCardMeta } from "./depthMeta";
import CardFollowUpPanel from "./CardFollowUpPanel";
import {
  countClozeTargets,
  estimateSpeakSeconds,
  familiarityClass,
  familiarityLabel,
  formatReviewStatus,
  parseLayeredAnswer,
  previewCardRating,
  type AnswerLayer,
} from "./sm2Preview";

function hasBlockMarkdown(text: string): boolean {
  return /\$\$|\\\[|~~~|```|^\s{0,3}(?:[-*+]\s+|\d+[.)、]\s+|#{1,6}\s+|>\s+|\|.+\|)/m.test(text);
}

function normalizeKnowledgeMarkdown(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return trimmed;
  if (hasBlockMarkdown(trimmed)) return trimmed;

  const lines = trimmed
    .split(/\n+/)
    .map((line) => line.replace(/^\s*(?:[-*+]\s+|\d+[.)、]\s+)/, "").trim())
    .filter(Boolean);
  return lines.length > 1 ? lines.map((line) => `- ${line}`).join("\n") : trimmed;
}

function CardMarkdown({ children, className }: { children: string; className?: string }) {
  return (
    <div className={cn("md-content kt-prose min-w-0 text-[15px] text-text/95", className)}>
      <Markdown>{children}</Markdown>
    </div>
  );
}

function priorityMeta(priority: ResumePointPriority): { label: string; className: string } {
  if (priority === "high") {
    return { label: "必问", className: "border-red/40 bg-red/10 text-red" };
  }
  if (priority === "medium") {
    return { label: "常问", className: "border-orange/40 bg-orange/10 text-orange" };
  }
  return { label: "可能", className: "border-border bg-secondary/40 text-dim" };
}

function layerRailStyles(kind: AnswerLayer["kind"]) {
  if (kind === "conclusion") {
    return {
      rail: "border-l-[color:var(--sig-accent)]",
      kicker: "text-primary",
    };
  }
  if (kind === "mechanism") {
    return {
      rail: "border-l-[color:var(--sig-info)]",
      kicker: "text-[color:var(--sig-info)]",
    };
  }
  if (kind === "followup") {
    return {
      rail: "border-l-violet-500",
      kicker: "text-violet-600 dark:text-violet-400",
    };
  }
  return {
    rail: "border-l-[color:var(--sig-warning)]",
    kicker: "text-[color:var(--sig-warning)]",
  };
}

export interface KnowledgeCardStageProps {
  card: KnowledgeTrainingCard;
  cardsCount: number;
  currentIndex: number;
  navDir: "next" | "prev";
  presentation: "learn" | "test";
  onPresentationChange: (mode: "learn" | "test") => void;
  showHints: boolean;
  hintsRevealed: boolean;
  onToggleHints: () => void;
  showAnswer: boolean;
  onToggleAnswer: () => void;
  currentFamiliarity?: Familiarity;
  reviewing: boolean;
  onRate: (value: Familiarity) => void;
  autoAdvance: boolean;
  onAutoAdvanceChange: (next: boolean) => void;
  onPrev: () => void;
  onNext: () => void;
  canPrev: boolean;
  canNext: boolean;
  isResume: boolean;
  studyMode: "new" | "review" | "saved";
  topicName?: string;
  generating: boolean;
  canStart: boolean;
  onShowResumeIndex?: () => void;
  onRefreshSession: () => void;
  roundComplete: boolean;
  markedStats: Record<Familiarity, number>;
  onRetryWeak?: () => void;
  isRetryWeak?: boolean;
  onExitRetryWeak?: () => void;
  onCardUpdated?: (updated: KnowledgeTrainingCard) => void;
  onDeleteCard?: (card: KnowledgeTrainingCard) => void;
  deletingCard?: boolean;
  onExportCard?: (card: KnowledgeTrainingCard) => void;
  refreshLabel?: string;
  onOpenDeck?: () => void;
  hasActiveFilter?: boolean;
}

export default function KnowledgeCardStage({
  card,
  cardsCount,
  currentIndex,
  navDir,
  presentation,
  onPresentationChange,
  showHints,
  hintsRevealed,
  onToggleHints,
  showAnswer,
  onToggleAnswer,
  currentFamiliarity,
  reviewing,
  onRate,
  autoAdvance,
  onAutoAdvanceChange,
  onPrev,
  onNext,
  canPrev,
  canNext,
  isResume,
  studyMode,
  topicName,
  generating,
  canStart,
  onShowResumeIndex,
  onRefreshSession,
  roundComplete,
  markedStats,
  onRetryWeak,
  isRetryWeak,
  onExitRetryWeak,
  onCardUpdated,
  onDeleteCard,
  deletingCard,
  onExportCard,
  refreshLabel,
  onOpenDeck,
  hasActiveFilter,
}: KnowledgeCardStageProps) {
  const [followupLayerOpenForId, setFollowupLayerOpenForId] = useState<string | null>(null);
  const [confirmDeleteForId, setConfirmDeleteForId] = useState<string | null>(null);
  const [clozeForCardId, setClozeForCardId] = useState<string | null>(null);
  const answerBodyRef = useRef<HTMLDivElement | null>(null);

  const { meta: depthMeta, isLegacy } = useMemo(() => resolveCardMeta(card), [card]);
  const parsedLayers = useMemo(() => parseLayeredAnswer(card.answer), [card.answer]);
  const mainLayers = useMemo(
    () => (parsedLayers ? parsedLayers.filter((layer) => layer.kind !== "followup") : null),
    [parsedLayers],
  );
  const followupLayers = useMemo(
    () => (parsedLayers ? parsedLayers.filter((layer) => layer.kind === "followup") : []),
    [parsedLayers],
  );
  const clozeCount = useMemo(() => countClozeTargets(card.answer), [card.answer]);
  const clozeActive = clozeCount > 0 && clozeForCardId === card.id;

  const getClozeElements = useCallback((): HTMLElement[] => {
    const root = answerBodyRef.current;
    if (!root) return [];
    const nodes = Array.from(
      root.querySelectorAll<HTMLElement>(".kt-prose strong, .kt-prose :not(pre) > code"),
    );
    // Avoid double-tagging a <code> nested directly inside a <strong> (e.g. **`tmpfs`**).
    return nodes.filter((el) => {
      if (el.closest("pre, .katex")) return false;
      if (el.tagName === "CODE" && el.parentElement?.closest("strong")) return false;
      return (el.textContent || "").trim().length > 0;
    });
  }, []);

  useEffect(() => {
    if (!showAnswer) return;
    const targets = getClozeElements();
    if (clozeActive) {
      for (const el of targets) {
        el.dataset.clozeTarget = "true";
        delete el.dataset.clozeOpen;
        el.setAttribute("role", "button");
        el.setAttribute("tabindex", "0");
        el.setAttribute("aria-label", "点击显示遮挡关键词");
        el.setAttribute("aria-pressed", "false");
      }
      return;
    }
    for (const el of targets) {
      delete el.dataset.clozeTarget;
      delete el.dataset.clozeOpen;
      el.removeAttribute("role");
      el.removeAttribute("tabindex");
      el.removeAttribute("aria-label");
      el.removeAttribute("aria-pressed");
    }
  }, [card.id, clozeActive, getClozeElements, showAnswer]);

  const toggleClozeElement = useCallback((el: HTMLElement | null) => {
    if (!el || el.dataset.clozeTarget !== "true") return;
    const nextOpen = el.dataset.clozeOpen !== "true";
    if (nextOpen) {
      el.dataset.clozeOpen = "true";
      el.setAttribute("aria-pressed", "true");
      el.setAttribute("aria-label", "点击重新遮挡关键词");
    } else {
      delete el.dataset.clozeOpen;
      el.setAttribute("aria-pressed", "false");
      el.setAttribute("aria-label", "点击显示遮挡关键词");
    }
  }, []);

  const resetAllCloze = useCallback(() => {
    for (const el of getClozeElements()) {
      delete el.dataset.clozeOpen;
      el.setAttribute("aria-pressed", "false");
      el.setAttribute("aria-label", "点击显示遮挡关键词");
    }
  }, [getClozeElements]);

  const cueSteps = useMemo(
    () => (!isLegacy && card.depth === "interview_expression" ? parseCueSteps(card.knowledge) : null),
    [card.depth, card.knowledge, isLegacy],
  );
  const doDontPair = useMemo(
    () => (!isLegacy && card.depth === "basic" ? parseDoDontPair(card.example) : null),
    [card.depth, card.example, isLegacy],
  );

  const reviewStatus = useMemo(() => formatReviewStatus(card), [card]);
  const speakSeconds = useMemo(
    () => (depthMeta.showSpeakDuration ? estimateSpeakSeconds(card.answer) : null),
    [card.answer, depthMeta.showSpeakDuration],
  );
  const progressPct = cardsCount > 0 ? Math.round(((currentIndex + 1) / cardsCount) * 100) : 0;
  const followupLayerOpen = followupLayerOpenForId === card.id;
  const confirmDelete = confirmDeleteForId === card.id;

  const knownPreview = useMemo(() => previewCardRating(card, "known"), [card]);
  const uncertainPreview = useMemo(() => previewCardRating(card, "uncertain"), [card]);
  const unknownPreview = useMemo(() => previewCardRating(card, "unknown"), [card]);

  const visibleTags = card.tags.slice(0, 5);
  const extraTagCount = Math.max(0, card.tags.length - visibleTags.length);
  const weakCount = markedStats.uncertain + markedStats.unknown;
  const resumePriority = card.resume_link ? priorityMeta(card.resume_link.priority) : null;

  const renderKnowledgeBlock = () => {
    if (cueSteps) {
      return (
        <div>
          <div className="mb-2.5 flex items-center gap-1.5 text-xs font-medium text-dim">
            <Brain size={13} className={depthMeta.accentTextClass} />
            <span>{depthMeta.knowledgeHeading}</span>
          </div>
          <div
            className={cn(
              "grid gap-2.5",
              cueSteps.length === 2 ? "sm:grid-cols-2" : cueSteps.length === 4 ? "sm:grid-cols-2" : "sm:grid-cols-3",
            )}
          >
            {cueSteps.map((step, idx) => (
              <div
                key={`${idx}-${step.label}`}
                className="rounded-md bg-card/85 px-3 py-2.5 ring-1 ring-border/50"
              >
                <div className={cn("mb-1 sig-mono text-[11px] font-semibold", depthMeta.accentTextClass)}>
                  {String(idx + 1).padStart(2, "0")} · {step.label}
                </div>
                <CardMarkdown className="text-[13.5px] leading-6">{step.text}</CardMarkdown>
              </div>
            ))}
          </div>
        </div>
      );
    }

    return (
      <div>
        <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-dim">
          <Brain size={13} className={depthMeta.accentTextClass} />
          <span>{depthMeta.knowledgeHeading}</span>
        </div>
        <CardMarkdown className="text-[14.5px]">{normalizeKnowledgeMarkdown(card.knowledge)}</CardMarkdown>
      </div>
    );
  };

  const renderExampleBlock = () => {
    if (doDontPair) {
      return (
        <div>
          <div className="mb-2 flex items-center gap-1.5 text-xs font-medium text-dim">
            <Code2 size={13} className={depthMeta.accentTextClass} />
            <span>{depthMeta.exampleHeading}</span>
          </div>
          <div className="grid gap-2.5 sm:grid-cols-2">
            <div className="rounded-md bg-emerald-500/[0.07] px-3.5 py-2.5 text-[13.5px] leading-6 text-text/95">
              <div className="mb-1 flex items-center gap-1 text-[11px] font-semibold text-emerald-700 dark:text-emerald-400">
                <Check size={12} />
                适合使用
              </div>
              <CardMarkdown className="text-[13.5px]">{doDontPair.good}</CardMarkdown>
            </div>
            <div className="rounded-md bg-rose-500/[0.07] px-3.5 py-2.5 text-[13.5px] leading-6 text-text/95">
              <div className="mb-1 flex items-center gap-1 text-[11px] font-semibold text-rose-700 dark:text-rose-400">
                <X size={12} />
                常见误用
              </div>
              <CardMarkdown className="text-[13.5px]">{doDontPair.bad}</CardMarkdown>
            </div>
          </div>
        </div>
      );
    }

    if (!isLegacy && card.depth === "interview_expression") {
      const cleanedExample = card.example.replace(
        /^\s*(?:\*\*(?:加分细节|加分补充|加分衔接句|工程取舍句)\s*[：:]?\*\*\s*[：:]?|(?:加分细节|加分补充|加分衔接句|工程取舍句)\s*[：:])\s*/,
        "",
      );
      return (
        <div className="flex items-start gap-2.5 text-[14px] leading-7 text-text/90">
          <Quote size={14} className="mt-1.5 shrink-0 text-violet-500/80" />
          <div className="min-w-0">
            <span className="mr-2 text-xs font-medium text-dim">{depthMeta.exampleHeading}</span>
            <CardMarkdown className="mt-0.5 text-[14px]">{cleanedExample}</CardMarkdown>
          </div>
        </div>
      );
    }

    return (
      <div>
        <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-dim">
          <Code2 size={13} className={depthMeta.exampleFirst ? "text-amber-600 dark:text-amber-400" : depthMeta.accentTextClass} />
          <span>{depthMeta.exampleHeading}</span>
        </div>
        <CardMarkdown className="text-[14.5px]">{card.example}</CardMarkdown>
      </div>
    );
  };

  return (
    <Card interactive={false} className="overflow-hidden shadow-xs">
      <div className="sig-progress" aria-hidden="true">
        <div className="sig-progress-fill" style={{ width: `${progressPct}%` }} />
      </div>
      <CardContent className="px-4 py-4 sm:px-8 sm:py-7">
        {/* Quiet top utility bar */}
        <div className="mb-5 flex flex-wrap items-center justify-between gap-2">
          <div role="group" aria-label="卡片学习方式" className="inline-flex rounded-md border border-border/70 p-0.5">
            <button
              type="button"
              aria-pressed={presentation === "test"}
              onClick={() => onPresentationChange("test")}
              className={cn(
                "rounded px-2.5 py-1 text-xs transition-colors cursor-pointer",
                presentation === "test"
                  ? "bg-primary text-primary-foreground font-medium"
                  : "text-dim hover:text-text",
              )}
            >
              先自测
            </button>
            <button
              type="button"
              aria-pressed={presentation === "learn"}
              onClick={() => onPresentationChange("learn")}
              className={cn(
                "rounded px-2.5 py-1 text-xs transition-colors cursor-pointer",
                presentation === "learn"
                  ? "bg-primary text-primary-foreground font-medium"
                  : "text-dim hover:text-text",
              )}
            >
              先学习
            </button>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-1.5">
            {isRetryWeak && onExitRetryWeak && (
              <Button variant="ghost" size="sm" onClick={onExitRetryWeak} className="h-8 text-xs text-dim hover:text-text">
                返回本轮全部卡片
              </Button>
            )}
            {isResume && studyMode === "new" && onShowResumeIndex && (
              <Button variant="ghost" size="sm" onClick={onShowResumeIndex} disabled={generating} className="h-8 text-xs">
                <Target size={13} />
                简历索引
              </Button>
            )}
            {onOpenDeck && (
              <Button variant="outline" size="sm" onClick={onOpenDeck} className="xl:hidden h-8 text-xs gap-1">
                目录 {currentIndex + 1}/{cardsCount}{hasActiveFilter ? " · 已筛选" : ""}
              </Button>
            )}
            <Button variant="outline" size="sm" onClick={onRefreshSession} disabled={generating || !canStart} className="h-8 text-xs">
              <RefreshCw size={13} />
              {refreshLabel || (studyMode === "review" ? "刷新到期" : studyMode === "saved" ? "刷新" : "换一组")}
            </Button>
          </div>
        </div>

        <div
          key={card.id}
          className={cn("space-y-6", navDir === "next" ? "sig-card-slide-next" : "sig-card-slide-prev")}
        >
          {/* FRONT · Question Hero (no outer box — reads like a clean sheet of paper) */}
          <header className="space-y-3">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="sig-num mr-1 text-xs font-medium text-dim">
                {String(currentIndex + 1).padStart(2, "0")} / {String(cardsCount).padStart(2, "0")}
              </span>
              {depthMeta.label && (
                <Badge variant="outline" className={cn("text-[10px] font-medium", depthMeta.badgeClass)}>
                  {depthMeta.label}
                </Badge>
              )}
              {isLegacy && (
                <Badge variant="outline" className="text-[10px] text-dim" title="升级前生成的旧版卡片格式，可按原样阅读或清空重抽">
                  旧版
                </Badge>
              )}
              <Badge variant="outline" className={cn("text-[10px]", familiarityClass(currentFamiliarity))}>
                {familiarityLabel(currentFamiliarity)}
              </Badge>
              <Badge
                variant={
                  reviewStatus.tone === "danger"
                    ? "destructive"
                    : reviewStatus.tone === "info"
                      ? "blue"
                      : "secondary"
                }
                className="text-[10px]"
              >
                {reviewStatus.label}
              </Badge>
              {(card.review_count ?? 0) > 0 && (
                <span className="sig-num text-[11px] text-dim">已复习 {card.review_count} 次</span>
              )}
              {speakSeconds !== null && (
                <span className="sig-num ml-auto inline-flex items-center gap-1 text-[11px] text-violet-600 dark:text-violet-400">
                  <Clock size={11} />
                  建议口述 ~{speakSeconds}s
                </span>
              )}
            </div>

            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span className={cn("text-xs font-semibold", depthMeta.accentTextClass)}>
                  {depthMeta.questionHeading}
                </span>
                <span className="text-border">·</span>
                <h2 className="text-xs font-medium text-dim break-words">
                  <VectorEmojiText text={card.title} />
                </h2>
              </div>

              <CardMarkdown className="text-[18px] font-semibold leading-[1.68] tracking-[-0.01em] text-text sm:text-[20px]">
                {card.question}
              </CardMarkdown>
            </div>

            {card.resume_link && (
              <div className="flex flex-wrap items-center gap-1.5 text-xs text-primary/90">
                <Target size={12} className="shrink-0" />
                <span className="min-w-0 break-words">
                  简历 · {card.resume_link.anchor_title} → {card.resume_link.point_name}
                </span>
                {resumePriority && (
                  <Badge variant="outline" className={cn("shrink-0 text-[10px]", resumePriority.className)}>
                    {resumePriority.label}
                  </Badge>
                )}
                {(card.resume_link.ai_supplement || card.topic === RESUME_SUPPLEMENT_TOPIC) && (
                  <Badge variant="outline" className="shrink-0 border-orange/40 text-[10px] text-orange">
                    AI 补写 · 建议核对
                  </Badge>
                )}
              </div>
            )}

            {presentation === "test" && (
              <div className="flex flex-wrap items-center gap-2 pt-0.5">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-8 text-xs"
                  aria-expanded={hintsRevealed}
                  onClick={onToggleHints}
                >
                  <Lightbulb size={13} className="text-amber-500" />
                  {hintsRevealed ? depthMeta.hintCollapseLabel : depthMeta.hintExpandLabel}
                </Button>
                {visibleTags.length > 0 && (
                  <div className="ml-auto hidden flex-wrap items-center gap-1.5 sm:flex">
                    {visibleTags.map((tag) => (
                      <span key={tag} className="text-[11px] text-dim/80">
                        #{tag}
                      </span>
                    ))}
                    {extraTagCount > 0 && <span className="text-[11px] text-dim/60">+{extraTagCount}</span>}
                  </div>
                )}
              </div>
            )}
          </header>

          {/* MIDDLE · Unified calm hint shelf (ONE subtle surface, zero nested boxes) */}
          {showHints && (
            <section className="space-y-4 rounded-lg bg-secondary/35 px-4 py-4 sm:px-5 sm:py-4.5 animate-fade-in">
              {card.mnemonic && (
                <div className="border-l-2 border-amber-500/75 pl-3.5">
                  <div className="mb-0.5 flex items-center gap-1 text-[11px] font-semibold text-amber-700 dark:text-amber-400">
                    <Lightbulb size={12} />
                    <span>记忆口诀</span>
                  </div>
                  <CardMarkdown className="text-[15px] font-medium leading-7 text-text">
                    {card.mnemonic}
                  </CardMarkdown>
                </div>
              )}

              {depthMeta.exampleFirst ? (
                <>
                  <div className={card.mnemonic ? "border-t border-border/50 pt-3.5" : ""}>
                    {renderExampleBlock()}
                  </div>
                  <div className="border-t border-border/50 pt-3.5">{renderKnowledgeBlock()}</div>
                </>
              ) : (
                <>
                  <div className={card.mnemonic ? "border-t border-border/50 pt-3.5" : ""}>
                    {renderKnowledgeBlock()}
                  </div>
                  <div className="border-t border-border/50 pt-3.5">{renderExampleBlock()}</div>
                </>
              )}
            </section>
          )}

          {/* BACK · Answer Area (editorial step-rail or continuous spoken prose, no nested boxes) */}
          <section className={cn(showAnswer && "border-t border-border/70 pt-5")}>
            {showAnswer ? (
              <div className="space-y-4 animate-fade-in">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-semibold text-text">{depthMeta.answerHeading}</span>
                    {speakSeconds !== null && (
                      <span className="sig-num text-[11px] text-dim">约 {speakSeconds} 秒</span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    {clozeActive && (
                      <button
                        type="button"
                        onClick={resetAllCloze}
                        className="rounded px-2 py-1 text-[11px] text-dim transition-colors hover:bg-secondary/60 hover:text-text cursor-pointer"
                      >
                        全部重遮
                      </button>
                    )}
                    {clozeCount > 0 && (
                      <Button
                        type="button"
                        variant={clozeActive ? "secondary" : "outline"}
                        size="xs"
                        aria-pressed={clozeActive}
                        onClick={() => setClozeForCardId(clozeActive ? null : card.id)}
                        className={cn(
                          "gap-1 px-2 text-[11px]",
                          clozeActive && "border border-primary/40 bg-primary/10 text-primary hover:bg-primary/15",
                        )}
                      >
                        <Eraser size={12} />
                        {clozeActive ? "退出挖空" : "挖空默背"}
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="h-7 px-2 text-xs text-dim hover:text-text"
                      onClick={onToggleAnswer}
                      aria-expanded={showAnswer}
                    >
                      <EyeOff size={13} />
                      隐藏答案
                    </Button>
                  </div>
                </div>

                {clozeActive && (
                  <p className="text-[11px] text-dim">
                    已遮挡关键术语与加粗词，点击色块可逐个翻开或重新遮挡。
                  </p>
                )}

                <div
                  ref={answerBodyRef}
                  className={cn(clozeActive && "kt-cloze-active")}
                  onClick={(e) => {
                    if (!clozeActive) return;
                    const hit = (e.target as HTMLElement | null)?.closest<HTMLElement>('[data-cloze-target="true"]');
                    if (hit && answerBodyRef.current?.contains(hit)) {
                      toggleClozeElement(hit);
                    }
                  }}
                  onKeyDown={(e) => {
                    if (!clozeActive || (e.key !== "Enter" && e.key !== " ")) return;
                    const hit = (e.target as HTMLElement | null)?.closest<HTMLElement>('[data-cloze-target="true"]');
                    if (hit && answerBodyRef.current?.contains(hit)) {
                      e.preventDefault();
                      toggleClozeElement(hit);
                    }
                  }}
                >
                  {mainLayers && mainLayers.length > 0 ? (
                    <div className="space-y-4">
                      {mainLayers.map((layer) => {
                        const styles = layerRailStyles(layer.kind);
                        return (
                          <div
                            key={`${layer.index}-${layer.label}`}
                            className={cn("border-l-2 pl-4", styles.rail)}
                          >
                            <div className={cn("mb-1 sig-mono text-[11px] font-semibold", styles.kicker)}>
                              {layer.index} {layer.label}
                            </div>
                            <CardMarkdown>{layer.content}</CardMarkdown>
                          </div>
                        );
                      })}
                    </div>
                  ) : followupLayers.length === 0 ? (
                    <CardMarkdown>{card.answer}</CardMarkdown>
                  ) : null}
                </div>

                {followupLayers.length > 0 && (
                  <div className="rounded-md border border-violet-500/20 bg-violet-500/[0.04]">
                    <button
                      type="button"
                      aria-expanded={followupLayerOpen}
                      onClick={() => setFollowupLayerOpenForId(followupLayerOpen ? null : card.id)}
                      className="flex w-full items-center justify-between gap-2 px-3.5 py-2 text-left text-xs font-medium text-violet-700 transition-colors hover:bg-violet-500/[0.08] dark:text-violet-300 cursor-pointer"
                    >
                      <span className="flex items-center gap-1.5">
                        <MessageSquareQuote size={13} />
                        二阶自测：面试官可能这样追问（点击{followupLayerOpen ? "收起" : "展开"}）
                      </span>
                      {followupLayerOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                    </button>
                    {followupLayerOpen && (
                      <div className="space-y-2 border-t border-violet-500/15 px-3.5 py-2.5 animate-fade-in">
                        {followupLayers.map((layer) => (
                          <CardMarkdown key={`${layer.index}-${layer.label}`} className="text-[14px]">
                            {layer.content}
                          </CardMarkdown>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {presentation === "test" && !showHints && (
                  <div className="pt-1">
                    <button
                      type="button"
                      onClick={onToggleHints}
                      className="inline-flex items-center gap-1.5 text-xs text-dim underline-offset-4 transition-colors hover:text-text hover:underline cursor-pointer"
                    >
                      <Lightbulb size={12} />
                      {depthMeta.hintAfterAnswerLabel}
                    </button>
                  </div>
                )}
              </div>
            ) : (
              <div
                role="button"
                tabIndex={0}
                aria-label="查看答案"
                onClick={onToggleAnswer}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onToggleAnswer();
                  }
                }}
                className="group flex cursor-pointer flex-col items-center justify-center rounded-lg border border-dashed border-border/80 bg-secondary/25 px-5 py-9 text-center transition-colors hover:border-primary/50 hover:bg-primary/[0.04]"
              >
                <div className={cn("text-sm font-semibold", depthMeta.accentTextClass)}>
                  {depthMeta.recallKicker}
                </div>
                <p className="mt-1.5 max-w-md text-xs leading-6 text-dim group-hover:text-text/90">
                  {depthMeta.recallHint}
                </p>
                <span className="mt-3.5 inline-flex items-center gap-1.5 rounded-md border border-border/80 bg-card px-3 py-1 text-xs font-medium text-text shadow-2xs transition-colors group-hover:border-primary/50 group-hover:text-primary">
                  <Eye size={13} />
                  查看答案
                </span>
              </div>
            )}
          </section>

          {/* BOTTOM · Seamless hairline-separated follow-up tutor */}
          {onCardUpdated && (
            <CardFollowUpPanel key={card.id} card={card} onCardUpdated={onCardUpdated} />
          )}

          {/* Quiet source & per-card actions footer */}
          <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-border/50 pt-3.5 text-xs text-dim">
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              <FileText size={12} className="shrink-0 opacity-70" />
              {isResume && topicName && (
                <Badge variant="outline" className="text-[10px]">
                  {topicName}
                </Badge>
              )}
              {card.source_refs && card.source_refs.length > 0 ? (
                card.source_refs.map((ref, idx) => {
                  const full = ref.header_path ? `${ref.filename} / ${ref.header_path}` : ref.filename;
                  return (
                    <span
                      key={`${ref.filename}-${ref.header_path || idx}`}
                      title={full}
                      className="max-w-full truncate text-[11px] text-dim/90"
                    >
                      {idx > 0 ? "· " : ""}{full}
                    </span>
                  );
                })
              ) : (
                <span className="text-[11px]">无来源</span>
              )}
              {!card.resume_link && card.topic === RESUME_SUPPLEMENT_TOPIC && (
                <Badge variant="outline" className="shrink-0 border-orange/40 text-[10px] text-orange">
                  AI 补写 · 建议核对
                </Badge>
              )}
            </div>
            {(onExportCard || onDeleteCard) && (
              <div className="flex shrink-0 items-center gap-2">
                {onExportCard && (
                  <button
                    type="button"
                    aria-label="导出此卡 Markdown"
                    title="导出此卡为 Markdown"
                    onClick={() => onExportCard(card)}
                    className="inline-flex min-h-[32px] items-center gap-1 px-1.5 -my-1 text-[11px] text-dim transition-colors hover:text-text cursor-pointer"
                  >
                    <Download size={11} />
                    导出此卡
                  </button>
                )}
                {onDeleteCard && (
                  confirmDelete ? (
                    <span className="inline-flex items-center gap-1.5">
                      <button
                        type="button"
                        disabled={deletingCard}
                        onClick={() => {
                          setConfirmDeleteForId(null);
                          onDeleteCard(card);
                        }}
                        className="inline-flex min-h-[32px] items-center rounded border border-red/50 bg-red/10 px-1.5 py-0.5 -my-1 text-[11px] text-red hover:bg-red/20 disabled:opacity-50 cursor-pointer"
                      >
                        确认删除
                      </button>
                      <button
                        type="button"
                        disabled={deletingCard}
                        onClick={() => setConfirmDeleteForId(null)}
                        className="inline-flex min-h-[32px] items-center px-1.5 -my-1 text-[11px] text-dim hover:text-text cursor-pointer"
                      >
                        取消
                      </button>
                    </span>
                  ) : (
                    <button
                      type="button"
                      aria-label="删除此卡片"
                      title="删除这张卡片"
                      disabled={deletingCard}
                      onClick={() => setConfirmDeleteForId(card.id)}
                      className="inline-flex min-h-[32px] items-center gap-1 px-1.5 -my-1 text-[11px] text-dim transition-colors hover:text-red disabled:opacity-50 cursor-pointer"
                    >
                      <Trash2 size={11} />
                      删除
                    </button>
                  )
                )}
              </div>
            )}
          </footer>
        </div>

        {roundComplete && (
          <div className="mt-5 flex flex-col gap-3 rounded-lg bg-primary/[0.06] px-4 py-3 ring-1 ring-primary/20 animate-fade-in sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0 text-xs leading-6">
              <div className="font-semibold text-text">本轮卡片已全部标记</div>
              <div className="text-dim">
                已掌握 {markedStats.known} · 模糊 {markedStats.uncertain} · 不会 {markedStats.unknown}
              </div>
            </div>
            <div className="flex shrink-0 flex-wrap gap-2">
              {weakCount > 0 && onRetryWeak && (
                <Button variant="outline" size="sm" onClick={onRetryWeak}>
                  <RotateCcw size={13} />
                  重练未掌握
                </Button>
              )}
              <Button variant="default" size="sm" onClick={onRefreshSession} disabled={generating || !canStart}>
                <RefreshCw size={13} />
                {studyMode === "review" ? "刷新到期" : studyMode === "saved" ? "刷新" : "换一组"}
              </Button>
            </div>
          </div>
        )}

        {/* Navigation & SM-2 self-rating bar */}
        <div
          data-card-footer-actions
          className="mt-6 flex flex-col gap-4 border-t border-border/70 pt-4 sm:flex-row sm:items-end sm:justify-between"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={onPrev} disabled={!canPrev} className="flex-1 sm:flex-none min-h-[38px]">
              <ChevronLeft /> 上一张
            </Button>
            <Button variant="outline" size="sm" onClick={onNext} disabled={!canNext} className="flex-1 sm:flex-none min-h-[38px]">
              下一张 <ChevronRight />
            </Button>
            <label className="basis-full sm:basis-auto ml-0 sm:ml-1 min-h-[32px] inline-flex cursor-pointer items-center gap-1.5 text-xs text-dim select-none hover:text-text">
              <input
                type="checkbox"
                checked={autoAdvance}
                onChange={(e) => onAutoAdvanceChange(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-border accent-[var(--sig-accent)]"
              />
              <span>标记后自动切下一张</span>
            </label>
          </div>

          <div className="flex flex-col gap-1.5 sm:items-end">
            <span className="text-[11px] text-dim">按你的掌握程度标记，系统自动排下次复习</span>
            <div className="grid grid-cols-3 gap-1.5 sm:flex sm:flex-wrap sm:gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => onRate("known")}
                disabled={reviewing}
                className={cn(
                  "h-auto min-h-[42px] sm:min-h-0 px-2 sm:px-3 py-1.5 gap-1 sm:gap-1.5 text-xs border-green/40 text-green hover:border-green hover:bg-green/10",
                  currentFamiliarity === "known" && "bg-green/15 border-green ring-1 ring-green/40",
                )}
              >
                <CheckCircle2 size={14} className="shrink-0" />
                <span>已掌握</span>
                <span className="sig-mono text-[10px] opacity-80">+{knownPreview.interval_days}天</span>
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => onRate("uncertain")}
                disabled={reviewing}
                className={cn(
                  "h-auto min-h-[42px] sm:min-h-0 px-2 sm:px-3 py-1.5 gap-1 sm:gap-1.5 text-xs border-orange/40 text-orange hover:border-orange hover:bg-orange/10",
                  currentFamiliarity === "uncertain" && "bg-orange/15 border-orange ring-1 ring-orange/40",
                )}
              >
                <AlertTriangle size={14} className="shrink-0" />
                <span>模糊</span>
                <span className="sig-mono text-[10px] opacity-80">+{uncertainPreview.interval_days}天</span>
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => onRate("unknown")}
                disabled={reviewing}
                className={cn(
                  "h-auto min-h-[42px] sm:min-h-0 px-2 sm:px-3 py-1.5 gap-1 sm:gap-1.5 text-xs border-red/40 text-red hover:border-red hover:bg-red/10",
                  currentFamiliarity === "unknown" && "bg-red/15 border-red ring-1 ring-red/40",
                )}
              >
                <XCircle size={14} className="shrink-0" />
                <span>不会</span>
                <span className="sig-mono text-[10px] opacity-80">+{unknownPreview.interval_days}天</span>
              </Button>
            </div>
          </div>
        </div>

        <div className="mt-4 hidden items-center justify-between border-t border-border/40 pt-3 text-[11px] text-dim md:flex">
          <div className="flex flex-wrap items-center gap-3 sig-mono">
            <span>
              <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">←</kbd>{" "}
              <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">→</kbd> 切卡
            </span>
            <span>
              <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">Space</kbd> 翻看答案
            </span>
            {presentation === "test" && (
              <span>
                <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">H</kbd> 提示
              </span>
            )}
            <span>
              <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">1</kbd>/
              <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">2</kbd>/
              <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">3</kbd> 标记
            </span>
          </div>
          <span className="text-[10px] text-dim/75">SM-2 遗忘曲线</span>
        </div>
      </CardContent>
    </Card>
  );
}
