import React, { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { BookOpen, Loader2, RefreshCw, Send } from "lucide-react";
import ChatBubble from "../../components/ChatBubble";
import { scrollToElement } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import type { ChatMessage } from "../../types/api";

export interface ResumeInterviewStageProps {
  modeBadge: { text: string; variant: string };
  topic?: string;
  topicName?: string;
  progress: string;
  backgroundSyncing: boolean;
  messages: ChatMessage[];
  input: string;
  sending: boolean;
  sendProgress: string;
  reviewing: boolean;
  evalProgress: string;
  finished: boolean;
  withdrawing: boolean;
  resumeRestoreWarning: string | null;
  resumeSendError: string | null;
  resumeEvalError: string | null;
  onInputChange: (v: string) => void;
  onSend: () => void;
  onRegenerate: () => void;
  onEditFailedAnswer: () => void;
  onRetrySync: () => void;
  onEndResume: () => void;
  onRequestEndConfirm: () => void;
}

export function ResumeInterviewStage({
  modeBadge,
  topic,
  topicName,
  progress,
  backgroundSyncing,
  messages,
  input,
  sending,
  sendProgress,
  reviewing,
  evalProgress,
  finished,
  withdrawing,
  resumeRestoreWarning,
  resumeSendError,
  resumeEvalError,
  onInputChange,
  onSend,
  onRegenerate,
  onEditFailedAnswer,
  onRetrySync,
  onEndResume,
  onRequestEndConfirm,
}: ResumeInterviewStageProps) {
  const chatEndRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    scrollToElement(chatEndRef.current);
  }, [messages, sending]);

  const autoResizeComposer = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    const maxH = window.innerWidth < 768 ? 140 : 240;
    const nextH = Math.min(el.scrollHeight, maxH);
    el.style.height = `${nextH}px`;
    el.style.overflowY = el.scrollHeight > maxH ? "auto" : "hidden";
  }, []);

  useLayoutEffect(() => {
    autoResizeComposer();
  }, [input, autoResizeComposer]);

  useEffect(() => {
    window.addEventListener("resize", autoResizeComposer);
    return () => window.removeEventListener("resize", autoResizeComposer);
  }, [autoResizeComposer]);

  const composerDisabled =
    finished || sending || reviewing || withdrawing || !!resumeSendError || !!resumeRestoreWarning;

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (!composerDisabled) onSend();
    }
  };

  return (
    <div className="sig-page sig-workspace flex-1 flex flex-col h-full">
      <div className="sig-workspace-header flex flex-nowrap items-center justify-between gap-2 px-3 py-2 md:px-6 md:py-3 border-b border-border/50">
        <div className="flex-1 min-w-0 flex items-center gap-1.5 md:gap-3 flex-nowrap overflow-x-auto">
          <Badge variant={modeBadge.variant as any} className="shrink-0">{modeBadge.text}</Badge>
          {(topicName || topic) && <span className="text-sm text-dim truncate">{topicName || topic}</span>}
          {progress && (
            <Badge variant="outline" className="shrink-0 text-[11px] font-mono text-dim border-border/80">
              <span className="hidden sm:inline">进度 · </span>{progress}
            </Badge>
          )}
          {backgroundSyncing && (
            <span className="shrink-0 text-[11px] text-dim flex items-center gap-1 whitespace-nowrap">
              <Loader2 size={11} className="animate-spin" />
              同步中
            </span>
          )}
        </div>
        <Button
          variant="destructive"
          size="sm"
          className="shrink-0 h-8 px-2.5 sm:px-4 text-xs"
          onClick={() => (finished ? onEndResume() : onRequestEndConfirm())}
          disabled={reviewing || sending || withdrawing || !!resumeSendError || !!resumeRestoreWarning}
          title={
            resumeSendError
              ? "请先恢复或修改上一轮回答，再结束面试"
              : resumeRestoreWarning
                ? "请先重新同步会话，再结束面试"
                : sending
                  ? "面试官回复中，请稍候"
                  : withdrawing
                    ? "正在撤回上一轮回答，请稍候"
                    : undefined
          }
        >
          {reviewing ? evalProgress || "生成复盘中..." : finished ? "查看复盘" : "结束面试"}
        </Button>
      </div>

      <div className="sig-workspace-scroll flex-1 overflow-y-auto px-3.5 py-4 md:px-6 md:py-8 flex flex-col gap-5 md:gap-7 max-w-3xl w-full mx-auto">
        {messages.map((msg, i) => (
          <ChatBubble key={i} role={msg.role} content={msg.content} />
        ))}

        {resumeRestoreWarning && !sending && (
          <div className="rounded-md bg-orange/8 border border-orange/25 px-4 py-3 flex flex-col gap-2 animate-fade-in">
            <div className="text-sm font-medium leading-relaxed">{resumeRestoreWarning}</div>
            <div className="text-[13px] text-dim">当前展示本地保留内容，可重新同步服务端会话。</div>
            <div className="flex justify-end">
              <Button variant="outline" size="sm" className="gap-1.5" onClick={onRetrySync}>
                <RefreshCw size={14} />
                重新同步
              </Button>
            </div>
          </div>
        )}

        {resumeSendError && !sending && (
          <div className="rounded-md bg-red/8 border border-red/20 px-4 py-3 flex flex-col gap-2 animate-fade-in">
            <div className="text-sm text-red font-medium leading-relaxed">面试官回复中断：{resumeSendError}</div>
            <div className="text-[13px] text-dim">你的回答已保留，可重新生成回复，或撤回后修改这条回答。</div>
            <div className="flex justify-end gap-2">
              <Button
                variant="outline"
                size="sm"
                className="gap-1.5"
                onClick={onEditFailedAnswer}
                disabled={withdrawing || sending}
              >
                {withdrawing ? <Loader2 size={14} className="animate-spin" /> : null}
                修改回答
              </Button>
              <Button
                variant="default"
                size="sm"
                className="gap-1.5"
                onClick={onRegenerate}
                disabled={withdrawing || sending}
              >
                <RefreshCw size={14} />
                重新生成
              </Button>
            </div>
          </div>
        )}

        {resumeEvalError && !reviewing && (
          <div className="rounded-md bg-red/8 border border-red/20 px-4 py-3 flex flex-col gap-2 animate-fade-in">
            <div className="text-sm text-red font-medium leading-relaxed">复盘生成失败：{resumeEvalError}</div>
            <div className="text-[13px] text-dim">面试记录已保存，可直接重试。</div>
            <div className="flex justify-end">
              <Button variant="default" size="sm" className="gap-1.5" onClick={onEndResume}>
                <RefreshCw size={14} />
                重新生成复盘
              </Button>
            </div>
          </div>
        )}

        {reviewing && (
          <div className="flex flex-col items-center gap-3 px-4 py-6 text-dim text-sm animate-fade-in">
            <div className="flex gap-2">
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot" />
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.2s]" />
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.4s]" />
            </div>
            <span>正在生成面试复盘...</span>
            <span className="text-[13px] opacity-60">{evalProgress || "AI 正在回顾整场面试并评估你的表现"}</span>
          </div>
        )}

        {!resumeSendError &&
          !resumeRestoreWarning &&
          !sending &&
          !reviewing &&
          messages.length >= 2 &&
          messages[messages.length - 2]?.role === "user" &&
          messages[messages.length - 1]?.role === "assistant" && (
            <div className="flex">
              <Button
                variant="ghost"
                size="sm"
                className="text-dim h-7 px-2 text-xs gap-1"
                onClick={onRegenerate}
                title="重新生成上一条回复（无需重新输入回答）"
              >
                <RefreshCw className="w-3.5 h-3.5" />
                重新生成
              </Button>
            </div>
          )}

        {sending && (
          <div className="flex flex-wrap items-center gap-2 px-4 py-3 text-dim text-sm">
            <div className="flex gap-1.5">
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot" />
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.2s]" />
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.4s]" />
            </div>
            {sendProgress && (sendProgress.includes("知识库") || sendProgress.includes("查阅")) ? (
              <span
                role="status"
                className="inline-flex items-center gap-1.5 rounded-full border border-primary/25 bg-primary/8 px-2.5 py-0.5 text-xs text-primary/90"
              >
                <BookOpen size={12} className="shrink-0" />
                <span>{sendProgress}</span>
              </span>
            ) : (
              <span className="ml-1">{sendProgress || "面试官思考中..."}</span>
            )}
          </div>
        )}
        <div ref={chatEndRef} />
      </div>

      <div className="sig-workspace-composer px-3 pt-3 pb-4 md:px-6 md:pt-4 md:pb-6 flex justify-center safe-area-bottom border-t border-border/50">
        <div className="relative w-full max-w-3xl flex items-end gap-2">
          <textarea
            ref={textareaRef}
            className="sig-textarea flex-1 min-w-0 min-h-[44px] md:min-h-[80px] max-h-[140px] md:max-h-[240px] text-base md:text-[15px] py-2.5 md:py-3"
            value={input}
            onChange={(e) => onInputChange(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={
              finished
                ? "面试已结束"
                : reviewing
                  ? "正在生成面试复盘..."
                  : withdrawing
                    ? "正在撤回上一轮回答..."
                    : resumeRestoreWarning
                      ? "请先重新同步会话"
                      : resumeSendError
                        ? "请先恢复上一轮回复"
                        : "输入你的回答... (Enter 发送)"
            }
            disabled={composerDisabled}
            rows={1}
          />
          <Button
            type="button"
            variant="default"
            size="sm"
            className="shrink-0 h-11 md:h-10 px-3.5 md:px-4"
            disabled={composerDisabled || !input.trim()}
            onClick={onSend}
          >
            <Send size={14} />
            发送
          </Button>
        </div>
      </div>
    </div>
  );
}
