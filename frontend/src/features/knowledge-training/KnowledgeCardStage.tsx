import { useMemo, useState } from "react";
import {
  AlertTriangle,
  Brain,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  Code2,
  Download,
  Eye,
  EyeOff,
  FileText,
  HelpCircle,
  Lightbulb,
  MessageSquareQuote,
  RefreshCw,
  RotateCcw,
  Target,
  Trash2,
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
import { resolveDepthMeta } from "./depthMeta";
import CardFollowUpPanel from "./CardFollowUpPanel";
import {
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
    <div className={cn("md-content min-w-0 text-sm leading-7 text-text/90", className)}>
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

function layerAccentStyles(kind: AnswerLayer["kind"]) {
  if (kind === "conclusion") {
    return {
      border: "border-l-[color:var(--sig-accent)] bg-primary/[0.03]",
      kicker: "text-primary",
    };
  }
  if (kind === "mechanism") {
    return {
      border: "border-l-[color:var(--sig-info)] bg-secondary/20",
      kicker: "text-[color:var(--sig-info)]",
    };
  }
  if (kind === "followup") {
    return {
      border: "border-l-violet-500 bg-violet-500/[0.04]",
      kicker: "text-violet-600 dark:text-violet-400",
    };
  }
  return {
    border: "border-l-[color:var(--sig-warning)] bg-secondary/25",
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
}: KnowledgeCardStageProps) {
  const [followupLayerOpenForId, setFollowupLayerOpenForId] = useState<string | null>(null);
  const [confirmDeleteForId, setConfirmDeleteForId] = useState<string | null>(null);
  const parsedLayers = useMemo(() => parseLayeredAnswer(card.answer), [card.answer]);
  const mainLayers = useMemo(
    () => (parsedLayers ? parsedLayers.filter((layer) => layer.kind !== "followup") : null),
    [parsedLayers],
  );
  const followupLayers = useMemo(
    () => (parsedLayers ? parsedLayers.filter((layer) => layer.kind === "followup") : []),
    [parsedLayers],
  );
  const reviewStatus = useMemo(() => formatReviewStatus(card), [card]);
  const depthMeta = resolveDepthMeta(card.depth);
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

  const visibleTags = card.tags.slice(0, 6);
  const extraTagCount = Math.max(0, card.tags.length - visibleTags.length);
  const weakCount = markedStats.uncertain + markedStats.unknown;
  const resumePriority = card.resume_link ? priorityMeta(card.resume_link.priority) : null;

  return (
    <Card interactive={false} className="overflow-hidden">
      <div className="sig-progress" aria-hidden="true">
        <div className="sig-progress-fill" style={{ width: `${progressPct}%` }} />
      </div>
      <CardContent className="p-4 md:p-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div role="group" aria-label="卡片学习方式" className="flex gap-2">
            <Button
              size="sm"
              variant={presentation === "test" ? "default" : "outline"}
              aria-pressed={presentation === "test"}
              onClick={() => onPresentationChange("test")}
            >
              先自测
            </Button>
            <Button
              size="sm"
              variant={presentation === "learn" ? "default" : "outline"}
              aria-pressed={presentation === "learn"}
              onClick={() => onPresentationChange("learn")}
            >
              先学习
            </Button>
          </div>
          <div className="flex shrink-0 flex-wrap gap-2">
            {isRetryWeak && onExitRetryWeak && (
              <Button variant="ghost" size="sm" onClick={onExitRetryWeak} className="text-dim hover:text-text">
                返回本轮全部卡片
              </Button>
            )}
            {isResume && studyMode === "new" && onShowResumeIndex && (
              <Button variant="outline" size="sm" onClick={onShowResumeIndex} disabled={generating}>
                <Target />
                简历索引
              </Button>
            )}
            <Button variant="outline" size="sm" onClick={onRefreshSession} disabled={generating || !canStart}>
              <RefreshCw />
              {refreshLabel || (studyMode === "review" ? "刷新到期" : studyMode === "saved" ? "刷新" : "换一组")}
            </Button>
          </div>
        </div>

        <div
          key={card.id}
          className={navDir === "next" ? "sig-card-slide-next" : "sig-card-slide-prev"}
        >
          <div className="mb-5 border-b border-border pb-4">
            <div className="mb-2.5 flex flex-wrap items-center gap-1.5">
              <Badge variant="outline" className="sig-num text-[10px]">
                {String(currentIndex + 1).padStart(2, "0")} / {String(cardsCount).padStart(2, "0")}
              </Badge>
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
                <Badge variant="outline" className="sig-num text-[10px] text-dim">
                  已复习 {card.review_count} 次
                </Badge>
              )}
              {depthMeta.label && (
                <Badge variant="outline" className={cn("text-[10px] font-medium", depthMeta.badgeClass)}>
                  {depthMeta.label}
                </Badge>
              )}
              {speakSeconds !== null && (
                <Badge variant="outline" className="sig-num gap-1 border-violet-500/30 bg-violet-500/[0.06] text-[10px] text-violet-600 dark:text-violet-400">
                  <Clock size={10} />
                  建议口述 ~{speakSeconds}s
                </Badge>
              )}
              {visibleTags.map((tag) => (
                <Badge key={tag} variant="blue" className="text-[10px]">
                  {tag}
                </Badge>
              ))}
              {extraTagCount > 0 && (
                <Badge variant="outline" className="text-[10px] text-dim">
                  +{extraTagCount}
                </Badge>
              )}
            </div>

            <h2 className="text-xl font-semibold leading-snug tracking-tight text-text break-words">
              <VectorEmojiText text={card.title} />
            </h2>

            {card.resume_link && (
              <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-xs text-primary">
                <Target size={13} className="shrink-0" />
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
                    AI 补写知识 · 建议核对
                  </Badge>
                )}
              </div>
            )}
          </div>

          <div className="space-y-4">
            <section className={cn("rounded-md border border-border/70 border-l-2 p-3.5 md:p-4", depthMeta.questionAccentClass)}>
              <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-primary">
                <HelpCircle size={14} />
                {depthMeta.questionHeading}
              </div>
              <CardMarkdown className="text-[15px] leading-7 text-text">{card.question}</CardMarkdown>
              {presentation === "test" && (
                <Button
                  variant="outline"
                  size="sm"
                  className="mt-3"
                  aria-expanded={hintsRevealed}
                  onClick={onToggleHints}
                >
                  {hintsRevealed ? depthMeta.hintCollapseLabel : depthMeta.hintExpandLabel}
                </Button>
              )}
            </section>

            {showHints && (
              <div className="space-y-4 animate-fade-in">
                {card.mnemonic && (
                  <section className="rounded-md border border-border/70 border-l-2 border-l-[color:var(--sig-warning)] bg-secondary/40 px-3.5 py-3">
                    <div className="mb-1.5 flex items-center gap-1.5 sig-kicker text-[10px] text-[color:var(--sig-warning)]">
                      <Lightbulb size={13} />
                      <span>// 记忆口诀</span>
                    </div>
                    <CardMarkdown className="text-sm leading-6 text-text">{card.mnemonic}</CardMarkdown>
                  </section>
                )}

                {(() => {
                  const knowledgeEl = (
                    <section key="knowledge" className="rounded-md border border-border/70 bg-secondary/20 p-3.5">
                      <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-dim">
                        <Brain size={14} className="text-primary" />
                        {depthMeta.knowledgeHeading}
                      </div>
                      <CardMarkdown>{normalizeKnowledgeMarkdown(card.knowledge)}</CardMarkdown>
                    </section>
                  );
                  const exampleEl = (
                    <section
                      key="example"
                      className={cn(
                        "rounded-md border p-3.5",
                        depthMeta.exampleFirst
                          ? "border-amber-500/35 border-l-2 border-l-amber-500 bg-amber-500/[0.04]"
                          : "border-border/70 bg-secondary/20",
                      )}
                    >
                      <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-dim">
                        <Code2 size={14} className={depthMeta.exampleFirst ? "text-amber-600 dark:text-amber-400" : "text-primary"} />
                        {depthMeta.exampleHeading}
                      </div>
                      <CardMarkdown>{card.example}</CardMarkdown>
                    </section>
                  );
                  return depthMeta.exampleFirst ? [exampleEl, knowledgeEl] : [knowledgeEl, exampleEl];
                })()}
              </div>
            )}

            <section className="rounded-md border border-border/80 bg-card p-3.5 md:p-4">
              <div className="mb-3 flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-dim">
                  <span>{depthMeta.answerHeading}</span>
                  {speakSeconds !== null && showAnswer && (
                    <span className="sig-mono text-[10px] font-normal text-dim">~{speakSeconds}s</span>
                  )}
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={onToggleAnswer}
                  aria-expanded={showAnswer}
                >
                  {showAnswer ? <EyeOff /> : <Eye />}
                  {showAnswer ? "隐藏答案" : "查看答案"}
                </Button>
              </div>

              {showAnswer ? (
                <div className="animate-fade-in">
                  {mainLayers && mainLayers.length > 0 ? (
                    <div className="space-y-3">
                      {mainLayers.map((layer) => {
                        const styles = layerAccentStyles(layer.kind);
                        return (
                          <div
                            key={`${layer.index}-${layer.label}`}
                            className={cn(
                              "rounded-r-md border border-border/60 border-l-2 px-3.5 py-2.5",
                              styles.border,
                            )}
                          >
                            <div className={cn("mb-1.5 sig-mono text-[11px] font-semibold tracking-wider", styles.kicker)}>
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

                  {followupLayers.length > 0 && (
                    <div className="mt-3 rounded-md border border-violet-500/35 bg-violet-500/[0.04]">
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
                        <div className="space-y-2 border-t border-violet-500/20 px-3.5 py-2.5 animate-fade-in">
                          {followupLayers.map((layer) => (
                            <CardMarkdown key={`${layer.index}-${layer.label}`}>{layer.content}</CardMarkdown>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  {presentation === "test" && !showHints && (
                    <div className="mt-3 border-t border-border/60 pt-2.5">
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
                  aria-label="揭晓参考答案"
                  onClick={onToggleAnswer}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onToggleAnswer();
                    }
                  }}
                  className="group cursor-pointer rounded-md border border-dashed border-[color:var(--sig-line-2)] bg-secondary/30 px-4 py-6 text-center transition-colors hover:border-[color:var(--sig-accent)] hover:bg-primary/[0.04]"
                >
                  <div className="sig-mono text-[11px] tracking-widest text-dim group-hover:text-primary">
                    {depthMeta.recallKicker}
                  </div>
                  <div className="mt-1 text-sm text-dim group-hover:text-text">
                    {depthMeta.recallHint}
                  </div>
                </div>
              )}
            </section>

            {onCardUpdated && (
              <CardFollowUpPanel key={card.id} card={card} onCardUpdated={onCardUpdated} />
            )}
          </div>

          <footer className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-3 text-xs text-dim">
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              <FileText size={13} className="shrink-0" />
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
                      className="inline-flex max-w-full items-center truncate rounded border border-border/70 bg-secondary/30 px-2 py-0.5 text-[11px] text-dim"
                    >
                      {full}
                    </span>
                  );
                })
              ) : (
                <span>无来源</span>
              )}
              {!card.resume_link && card.topic === RESUME_SUPPLEMENT_TOPIC && (
                <Badge variant="outline" className="shrink-0 border-orange/40 text-[10px] text-orange">
                  AI 补写知识 · 建议核对
                </Badge>
              )}
            </div>
            {(onExportCard || onDeleteCard) && (
              <div className="flex shrink-0 items-center gap-1.5">
                {onExportCard && (
                  <button
                    type="button"
                    aria-label="导出此卡 Markdown"
                    title="导出此卡为 Markdown"
                    onClick={() => onExportCard(card)}
                    className="inline-flex items-center gap-1 rounded border border-border/70 px-2 py-0.5 text-[11px] text-dim transition-colors hover:border-primary/40 hover:text-text cursor-pointer"
                  >
                    <Download size={11} />
                    导出此卡
                  </button>
                )}
                {onDeleteCard && (
                  confirmDelete ? (
                    <span className="inline-flex items-center gap-1">
                      <button
                        type="button"
                        disabled={deletingCard}
                        onClick={() => {
                          setConfirmDeleteForId(null);
                          onDeleteCard(card);
                        }}
                        className="rounded border border-red/50 bg-red/10 px-2 py-0.5 text-[11px] text-red hover:bg-red/20 disabled:opacity-50 cursor-pointer"
                      >
                        确认删除
                      </button>
                      <button
                        type="button"
                        disabled={deletingCard}
                        onClick={() => setConfirmDeleteForId(null)}
                        className="rounded border border-border px-2 py-0.5 text-[11px] text-dim hover:text-text cursor-pointer"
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
                      className="inline-flex items-center gap-1 rounded border border-border/70 px-2 py-0.5 text-[11px] text-dim transition-colors hover:border-red/40 hover:text-red disabled:opacity-50 cursor-pointer"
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
          <div className="mt-5 flex flex-col gap-3 rounded-md border border-primary/30 bg-primary/[0.05] px-4 py-3 animate-fade-in sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0 text-xs leading-6">
              <div className="font-semibold text-text">本轮卡片已全部标记</div>
              <div className="text-dim">
                已掌握 {markedStats.known} · 模糊 {markedStats.uncertain} · 不会 {markedStats.unknown}
              </div>
            </div>
            <div className="flex shrink-0 flex-wrap gap-2">
              {weakCount > 0 && onRetryWeak && (
                <Button variant="outline" size="sm" onClick={onRetryWeak}>
                  <RotateCcw />
                  重练未掌握
                </Button>
              )}
              <Button variant="default" size="sm" onClick={onRefreshSession} disabled={generating || !canStart}>
                <RefreshCw />
                {studyMode === "review" ? "刷新到期" : studyMode === "saved" ? "刷新" : "换一组"}
              </Button>
            </div>
          </div>
        )}

        <div
          data-card-footer-actions
          className="mt-6 flex flex-col gap-4 border-t border-border pt-4 lg:flex-row lg:items-end lg:justify-between"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={onPrev} disabled={!canPrev}>
              <ChevronLeft /> 上一张
            </Button>
            <Button variant="outline" size="sm" onClick={onNext} disabled={!canNext}>
              下一张 <ChevronRight />
            </Button>
            <label className="ml-1 inline-flex cursor-pointer items-center gap-1.5 text-xs text-dim select-none hover:text-text">
              <input
                type="checkbox"
                checked={autoAdvance}
                onChange={(e) => onAutoAdvanceChange(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-border accent-[var(--sig-accent)]"
              />
              <span>标记后自动切下一张</span>
            </label>
          </div>

          <div className="flex flex-col gap-2 lg:items-end">
            <span className="text-xs text-dim">本次熟悉度为自评，用于安排知识卡复习</span>
            <div className="flex flex-wrap gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => onRate("known")}
                disabled={reviewing}
                className={cn(
                  "h-auto py-1.5 border-green/40 text-green hover:border-green hover:bg-green/10",
                  currentFamiliarity === "known" && "bg-green/15 border-green ring-1 ring-green/40",
                )}
              >
                <CheckCircle2 />
                <span>已掌握</span>
                <span className="sig-mono text-[10px] opacity-80">+{knownPreview.interval_days}天</span>
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => onRate("uncertain")}
                disabled={reviewing}
                className={cn(
                  "h-auto py-1.5 border-orange/40 text-orange hover:border-orange hover:bg-orange/10",
                  currentFamiliarity === "uncertain" && "bg-orange/15 border-orange ring-1 ring-orange/40",
                )}
              >
                <AlertTriangle />
                <span>模糊</span>
                <span className="sig-mono text-[10px] opacity-80">+{uncertainPreview.interval_days}天</span>
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => onRate("unknown")}
                disabled={reviewing}
                className={cn(
                  "h-auto py-1.5 border-red/40 text-red hover:border-red hover:bg-red/10",
                  currentFamiliarity === "unknown" && "bg-red/15 border-red ring-1 ring-red/40",
                )}
              >
                <XCircle />
                <span>不会</span>
                <span className="sig-mono text-[10px] opacity-80">+{unknownPreview.interval_days}天</span>
              </Button>
            </div>
          </div>
        </div>

        <div className="mt-4 hidden items-center justify-between border-t border-border/50 pt-3 text-[11px] text-dim md:flex">
          <div className="flex flex-wrap items-center gap-3 sig-mono">
            <span>
              <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">←</kbd>{" "}
              <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">→</kbd> 切卡
            </span>
            <span>
              <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px]">Space</kbd> 答案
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
          <span className="sig-mono text-[10px] text-dim/80">SM-2 SPACED REPETITION</span>
        </div>
      </CardContent>
    </Card>
  );
}
