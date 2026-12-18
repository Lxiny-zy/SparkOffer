import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { AlertTriangle, Check, ChevronDown, ChevronUp, Eye, Lightbulb, Loader2, Minus, RefreshCw, Star } from "lucide-react";
import { Markdown } from "../../components/ChatBubble";
import { QuestionQualityNotice } from "../../components/QuestionQualityNotice";
import { formatQuestionLabel } from "@/lib/question";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import type { Question } from "../../types/api";
import type { QuestionQuality } from "../../types/generation";
import type { HintState } from "./interviewStorage";
import type { SaveStatus } from "./useBatchDraftSync";

export function SaveIndicator({
  status,
  lastSavedAt,
}: {
  status: SaveStatus;
  lastSavedAt: number | null;
}) {
  if (status === "idle") return null;
  if (status === "saving") {
    return (
      <span className="text-[11px] text-dim flex items-center gap-1 whitespace-nowrap shrink-0">
        <Loader2 size={11} className="animate-spin" />
        保存中
      </span>
    );
  }
  if (status === "saved") {
    const title = lastSavedAt ? `保存于 ${new Date(lastSavedAt).toLocaleTimeString()}` : "";
    return (
      <span className="text-[11px] text-green flex items-center gap-1 whitespace-nowrap shrink-0" title={title}>
        <Check size={11} />
        已保存
      </span>
    );
  }
  return (
    <span
      className="text-[11px] text-orange flex items-center gap-1 whitespace-nowrap shrink-0"
      title="本地已缓存，云端连接恢复后会自动同步"
    >
      <AlertTriangle size={11} aria-hidden="true" /> 云端失败
    </span>
  );
}

export interface BatchInterviewStageProps {
  modeBadge: { text: string; variant: string };
  isJobPrep: boolean;
  company?: string;
  position?: string;
  topic?: string;
  topicName?: string;
  questions: Question[];
  currentIndex: number;
  answers: Record<string | number, string>;
  drillInput: string;
  hints: Record<string | number, HintState>;
  hintLoading: boolean;
  submitting: boolean;
  finished: boolean;
  restoring: boolean;
  evalProgress: string;
  evalError: string | null;
  quality?: QuestionQuality | null;
  saveStatus: SaveStatus;
  lastSavedAt: number | null;
  onDrillInputChange: (v: string) => void;
  onSubmitAnswer: () => void;
  onSkip: () => void;
  onPrev: () => void;
  onSelectQuestion?: (index: number) => void;
  onReturnToEdit?: (index?: number) => void;
  onHint: () => void;
  onEndBatch: () => void;
  onRequestEndConfirm: () => void;
}

export function BatchInterviewStage({
  modeBadge,
  isJobPrep,
  company,
  position,
  topic,
  topicName,
  questions,
  currentIndex,
  answers,
  drillInput,
  hints,
  hintLoading,
  submitting,
  finished,
  restoring,
  evalProgress,
  evalError,
  quality,
  saveStatus,
  lastSavedAt,
  onDrillInputChange,
  onSubmitAnswer,
  onSkip,
  onPrev,
  onSelectQuestion,
  onReturnToEdit,
  onHint,
  onEndBatch,
  onRequestEndConfirm,
}: BatchInterviewStageProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [collapsedHints, setCollapsedHints] = useState<Record<string, boolean>>({});
  const currentQ = questions[currentIndex];
  const totalQ = questions.length;
  const answeredCount = questions.filter((q) => (answers[q.id] || "").trim().length > 0).length;
  const allAnswered = questions.length > 0 && answeredCount === questions.length;

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: 0, behavior: "smooth" });
    if (window.matchMedia?.("(min-width: 768px) and (hover: hover)").matches) {
      textareaRef.current?.focus();
    }
  }, [currentIndex]);

  const autoResizeDrill = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    const cap =
      window.innerWidth < 768
        ? Math.round(window.innerHeight * 0.38)
        : Math.round(window.innerHeight * 0.6);
    if (el.scrollHeight > cap) {
      el.style.height = `${cap}px`;
      el.style.overflowY = "auto";
    } else {
      el.style.height = `${el.scrollHeight}px`;
      el.style.overflowY = "hidden";
    }
  }, []);

  useLayoutEffect(() => {
    autoResizeDrill();
  }, [drillInput, currentIndex, autoResizeDrill]);

  useEffect(() => {
    const onResize = () => autoResizeDrill();
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [autoResizeDrill]);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      onSubmitAnswer();
    }
  };

  return (
    <div className="sig-page sig-workspace flex-1 flex flex-col h-full">
      <div className="sig-workspace-header flex flex-nowrap items-center justify-between gap-2 px-3 py-2.5 md:px-6 md:py-3 border-b border-border/50">
        <div className="flex-1 min-w-0 flex items-center gap-2 md:gap-3 flex-nowrap overflow-hidden">
          <Badge variant={modeBadge.variant as any} className="shrink-0">{modeBadge.text}</Badge>
          {isJobPrep ? (
            <span className="text-sm text-dim truncate min-w-0">
              {company ? `${company} · ` : ""}
              {position || "目标岗位"}
            </span>
          ) : (
            (topicName || topic) && <span className="text-sm text-dim truncate min-w-0">{topicName || topic}</span>
          )}
          <span className="text-[13px] text-dim whitespace-nowrap shrink-0">
            {answeredCount}/{totalQ} 已答
          </span>
          <SaveIndicator status={saveStatus} lastSavedAt={lastSavedAt} />
        </div>
        <Button
          variant="destructive"
          size="sm"
          onClick={() => (finished ? onEndBatch() : onRequestEndConfirm())}
          disabled={submitting}
          className="shrink-0"
        >
          {submitting ? "评估中..." : finished ? "查看评估" : isJobPrep ? "结束备面" : "结束训练"}
        </Button>
      </div>

      <div
        ref={scrollRef}
        className="sig-workspace-scroll flex-1 overflow-y-auto px-3 pt-4 pb-[max(2rem,calc(env(safe-area-inset-bottom,0px)+1.5rem))] md:px-6 md:py-8 flex flex-col items-center gap-4 md:gap-5"
      >
        <div className="w-full max-w-[720px]">
          <QuestionQualityNotice quality={quality} />
        </div>

        {evalError && !submitting && (
          <div className="w-full max-w-[720px] rounded-md bg-red/8 border border-red/20 px-4 py-3.5 flex flex-col gap-2 animate-fade-in">
            <div className="text-sm text-red font-medium leading-relaxed">评估失败：{evalError}</div>
            <div className="text-[13px] text-dim">答案已保留，可直接重试。</div>
            <div className="flex justify-end">
              <Button variant="default" size="sm" className="gap-1.5" onClick={onEndBatch}>
                <RefreshCw size={14} />
                重新评估
              </Button>
            </div>
          </div>
        )}

        {!restoring && !finished && !submitting && allAnswered && !evalError && (
          <div className="w-full max-w-[720px] rounded-md bg-primary/8 border border-primary/20 px-4 py-3.5 flex flex-col gap-2 animate-fade-in">
            <div className="text-sm font-medium leading-relaxed">检测到你已完成全部作答，但尚未生成评估报告。</div>
            <div className="flex justify-end">
              <Button variant="default" size="sm" onClick={onEndBatch}>
                生成评估报告
              </Button>
            </div>
          </div>
        )}

        {submitting ? (
          <div className="w-full max-w-[720px] flex flex-col items-center justify-center gap-4 py-15 text-dim text-base">
            <div className="flex gap-2">
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot" />
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.2s]" />
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.4s]" />
            </div>
            <span>{isJobPrep ? "正在生成岗位匹配复盘..." : "正在批量评估你的回答..."}</span>
            <span className="text-[13px] text-dim opacity-60">
              {evalProgress || (isJobPrep ? "AI 会结合 JD 判断你的真实匹配度" : `AI 将对 ${totalQ} 道题逐一点评`)}
            </span>
          </div>
        ) : finished ? (
          <div className="w-full max-w-[720px]">
            <Card className="mb-5">
              <CardContent className="p-6 md:p-8 text-center">
                <div className="text-xl font-semibold mb-3">{isJobPrep ? "定向备面完成" : "训练完成"}</div>
                <div className="text-[15px] text-dim mb-6 leading-relaxed">
                  共 {totalQ} 题，已回答 {answeredCount} 题，跳过 {totalQ - answeredCount} 题
                </div>
                <div className="flex flex-wrap items-center justify-center gap-3">
                  {onReturnToEdit && (
                    <Button type="button" variant="outline" size="lg" className="w-full sm:w-auto" onClick={() => onReturnToEdit()}>
                      返回检查 / 修改答案
                    </Button>
                  )}
                  <Button type="button" variant="default" size="lg" className="w-full sm:w-auto px-10" onClick={onEndBatch}>
                    提交评估
                  </Button>
                </div>
              </CardContent>
            </Card>
            <div className="flex flex-col gap-1.5">
              {questions.map((q, idx) => {
                const answered = (answers[q.id] || "").trim().length > 0;
                if (onReturnToEdit) {
                  return (
                    <button
                      key={q.id}
                      type="button"
                      onClick={() => onReturnToEdit(idx)}
                      className="w-full text-left flex items-center justify-between gap-2 px-3 py-2 bg-secondary hover:bg-secondary/80 border border-transparent hover:border-border/70 rounded-md text-[13px] text-dim hover:text-text transition-colors cursor-pointer group"
                    >
                      <span className="flex items-center gap-2 min-w-0">
                        {answered ? (
                          <Check size={14} className="text-green shrink-0" />
                        ) : (
                          <Minus size={14} className="text-dim opacity-50 shrink-0" />
                        )}
                        <span className="truncate">
                          {formatQuestionLabel(q.id)}: {q.question}
                        </span>
                      </span>
                      <span className="text-[11px] text-dim group-hover:text-primary shrink-0">
                        {answered ? "修改" : "补答"}
                      </span>
                    </button>
                  );
                }
                return (
                  <div key={q.id} className="flex items-center gap-2 px-3 py-2 bg-secondary rounded-md text-[13px] text-dim">
                    {answered ? (
                      <Check size={14} className="text-green shrink-0" />
                    ) : (
                      <Minus size={14} className="text-dim opacity-50 shrink-0" />
                    )}
                    <span className="truncate">
                      {formatQuestionLabel(q.id)}: {q.question}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        ) : currentQ ? (
          <>
            <div className="w-full max-w-[720px] space-y-2.5">
              <div className="flex items-center gap-3">
                <div className="sig-progress flex-1">
                  <div className="sig-progress-fill" style={{ width: `${((currentIndex + 1) / totalQ) * 100}%` }} />
                </div>
                <span className="text-[12px] text-dim whitespace-nowrap sig-num">
                  {currentIndex + 1} / {totalQ}
                </span>
              </div>
              {totalQ > 1 && (
                <nav
                  aria-label="题目导航"
                  className="flex flex-nowrap items-center overflow-x-auto py-0.5 -mx-1 px-1 gap-1.5 md:flex-wrap md:overflow-visible md:mx-0 md:px-0"
                >
                  {questions.map((q, idx) => {
                    const isCurrent = idx === currentIndex;
                    const isAnswered = (answers[q.id] || "").trim().length > 0;
                    return (
                      <button
                        key={q.id}
                        type="button"
                        aria-current={isCurrent ? "step" : undefined}
                        aria-label={`第 ${idx + 1} 题（${isCurrent ? "当前" : isAnswered ? "已作答" : "未作答"}）`}
                        onClick={() => onSelectQuestion?.(idx)}
                        className={`sig-num shrink-0 min-h-[34px] min-w-[38px] md:min-h-0 md:min-w-0 px-2.5 md:px-2 py-1 md:py-0.5 text-xs md:text-[11px] rounded border transition-colors cursor-pointer ${
                          isCurrent
                            ? "border-primary bg-primary text-primary-foreground font-semibold"
                            : isAnswered
                              ? "border-[color:var(--sig-success)]/45 bg-[color:var(--sig-success)]/10 text-[color:var(--sig-success)] hover:border-[color:var(--sig-success)]"
                              : "border-[color:var(--sig-line)] text-dim hover:border-[color:var(--sig-line-2)] hover:text-text"
                        }`}
                      >
                        Q{idx + 1}
                      </button>
                    );
                  })}
                </nav>
              )}
            </div>

            <div key={currentQ.id} className="w-full max-w-[720px] flex gap-3 md:gap-5 animate-fade-in">
              <div className="hidden md:flex flex-col items-center gap-2 pt-1 shrink-0">
                <span className="text-[10px] font-mono uppercase tracking-widest text-dim/70">
                  {formatQuestionLabel(currentQ.id, 2)}
                </span>
                {currentQ.difficulty && (
                  <div className="flex flex-col items-center gap-0.5">
                    {Array.from({ length: 5 }, (_, i) => (
                      <Star
                        key={i}
                        size={8}
                        className={i < currentQ.difficulty! ? "text-primary fill-primary" : "text-border"}
                      />
                    ))}
                  </div>
                )}
              </div>

              <Card className="flex-1 min-w-0 question-hero">
                <CardContent className="p-5 md:p-8">
                  <div className="flex items-center gap-2 flex-wrap mb-5 md:mb-6">
                    {currentQ.category && (
                      <Badge variant={isJobPrep ? ("blue" as any) : "secondary"}>{currentQ.category}</Badge>
                    )}
                    {currentQ.focus_area && (
                      <Badge variant="outline" className="text-dim border-border/60">
                        {currentQ.focus_area}
                      </Badge>
                    )}
                    {currentQ.difficulty && (
                      <div className="md:hidden flex items-center gap-0.5 ml-auto">
                        {Array.from({ length: 5 }, (_, i) => (
                          <Star
                            key={i}
                            size={11}
                            className={i < currentQ.difficulty! ? "text-primary fill-primary" : "text-dim"}
                          />
                        ))}
                      </div>
                    )}
                  </div>

                  <h2 className="text-lg md:text-[22px] font-bold leading-[1.65] text-text tracking-tight mb-4">
                    <div className="md-content">
                      <Markdown>{currentQ.question}</Markdown>
                    </div>
                  </h2>

                  {isJobPrep && currentQ.intent && (
                    <div className="rounded-md bg-tertiary/8 border border-tertiary/20 px-4 py-3 text-sm leading-relaxed text-dim">
                      <span className="text-tertiary font-semibold text-xs uppercase tracking-wider mr-1.5">
                        面试官在看什么
                      </span>
                      {currentQ.intent}
                    </div>
                  )}
                </CardContent>
              </Card>
            </div>

            {(() => {
              const hintState: HintState = hints[currentQ.id] || { stage: "none" };
              const content = hintState.stage === "full" ? hintState.full : hintState.hint;
              const hintCollapseKey = `${currentQ.id}:${hintState.stage}`;
              const isHintCollapsed = !!collapsedHints[hintCollapseKey];
              return (
                <div className="w-full max-w-[720px] flex flex-col gap-2">
                  <div className="flex items-center gap-2">
                    <Button
                      variant="ghost"
                      size="sm"
                      className="text-dim hover:text-primary gap-1.5"
                      disabled={hintLoading || hintState.stage === "full"}
                      onClick={onHint}
                    >
                      {hintLoading ? (
                        <Loader2 size={14} className="animate-spin" />
                      ) : hintState.stage === "none" ? (
                        <Lightbulb size={14} />
                      ) : (
                        <Eye size={14} />
                      )}
                      {hintState.stage === "none"
                        ? "查看提示"
                        : hintState.stage === "hint"
                          ? "查看参考答案"
                          : "已显示参考答案"}
                    </Button>
                  </div>
                  {content && (
                    <div
                      className={`rounded-md px-4 py-3 text-sm leading-relaxed animate-fade-in ${
                        hintState.stage === "hint"
                          ? "bg-orange/8 border border-orange/20 text-dim"
                          : "bg-primary/8 border border-primary/20"
                      }`}
                    >
                      <div className={`flex items-center justify-between gap-2 text-xs font-semibold ${isHintCollapsed ? "" : "mb-1.5"}`}>
                        <span className="flex items-center gap-1.5 opacity-70">
                          {hintState.stage === "hint" ? (
                            <>
                              <Lightbulb size={12} /> 提示
                            </>
                          ) : (
                            <>
                              <Eye size={12} /> 参考答案
                            </>
                          )}
                        </span>
                        <button
                          type="button"
                          aria-expanded={!isHintCollapsed}
                          onClick={() =>
                            setCollapsedHints((prev) => ({
                              ...prev,
                              [hintCollapseKey]: !prev[hintCollapseKey],
                            }))
                          }
                          className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs font-normal text-dim hover:bg-secondary/60 hover:text-text transition-colors cursor-pointer"
                        >
                          {isHintCollapsed ? (
                            <>
                              展开 <ChevronDown size={13} />
                            </>
                          ) : (
                            <>
                              收起 <ChevronUp size={13} />
                            </>
                          )}
                        </button>
                      </div>
                      {!isHintCollapsed && (
                        <div className="md-content">
                          <Markdown>{content}</Markdown>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })()}

            <div className="w-full max-w-[720px] flex flex-col gap-3 py-2">
              <div className="flex-1 relative">
                <textarea
                  ref={textareaRef}
                  className="sig-textarea w-full min-h-[100px] md:min-h-[80px] text-base md:text-sm resize-none"
                  value={drillInput}
                  onChange={(e) => onDrillInputChange(e.target.value)}
                  onKeyDown={handleKeyDown}
                  placeholder="输入你的回答... (Enter 提交)"
                  rows={3}
                />
              </div>
              <div className="flex items-center gap-2 sm:gap-3">
                {currentIndex > 0 && (
                  <button
                    type="button"
                    className="shrink-0 py-1.5 pr-1 text-dim text-[13px] hover:text-text transition-colors cursor-pointer"
                    onClick={onPrev}
                  >
                    ← 上一题
                  </button>
                )}
                <div className="ml-auto flex flex-1 sm:flex-none items-center justify-end gap-2 sm:gap-3">
                  <Button variant="ghost" size="sm" onClick={onSkip} className="shrink-0 text-[13px]">
                    跳过
                  </Button>
                  <Button
                    variant="default"
                    className="px-6 py-3 md:px-7 md:py-3.5 text-[14px] md:text-[15px] flex-1 sm:flex-none"
                    disabled={!drillInput.trim()}
                    onClick={onSubmitAnswer}
                  >
                    {currentIndex < totalQ - 1 ? "下一题" : "完成"}
                  </Button>
                </div>
              </div>
            </div>
          </>
        ) : null}
      </div>
    </div>
  );
}
