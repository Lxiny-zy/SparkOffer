import { lazy, Suspense, useState, useRef, useEffect, useCallback, KeyboardEvent } from "react";
import { useNavigate } from "react-router-dom";
import { X, Send, Square, Trash2 } from "lucide-react";
import { toast } from "sonner";
import {
  streamAssistantChat,
  fetchAssistantHistory,
  clearAssistantHistory,
  fetchWelcomeMessage,
  reportAssistantAction,
  type AssistantActionReceipt,
  type AssistantToolStatus,
  type AssistantTurnStatus,
} from "../../api/assistant";
import { startInterview } from "../../api/interview";
import { cn } from "@/lib/utils";
import CatAvatar from "../CatAvatar";
import { VectorEmojiText } from "../VectorEmoji";
import { AssistantExecutionCard, type AssistantActionState } from "../AssistantExecutionCard";
import AssistantRunHistory from "../AssistantRunHistory";

const Markdown = lazy(() => import("../ChatBubble").then((module) => ({ default: module.Markdown })));

interface Message {
  role: "user" | "assistant";
  content: string;
  streamKey?: number;
}

const ACTION_STAGE_LABELS: Record<string, string> = {
  prepare: "准备上下文",
  retrieve: "检索知识库",
  generate: "AI 生成题目",
  validate: "校验题组",
  finalize: "保存训练会话",
};

interface AssistantAction {
  action: string;
  path?: string;
  mode?: string;
  topic?: string;
  action_id?: string;
  [key: string]: unknown;
}

export interface FloatingAssistantPanelProps {
  isOpen: boolean;
  isMobile: boolean;
  onClose: () => void;
  pendingPrompt?: { id: number; text: string } | null;
  onConsumePendingPrompt?: () => void;
}

export default function FloatingAssistantPanel({
  isOpen,
  isMobile,
  onClose,
  pendingPrompt,
  onConsumePendingPrompt,
}: FloatingAssistantPanelProps) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [isStreaming, setIsStreaming] = useState(false);
  const [actionProgress, setActionProgress] = useState<string | null>(null);
  const [tools, setTools] = useState<AssistantToolStatus[]>([]);
  const [turnId, setTurnId] = useState("");
  const [turnStatus, setTurnStatus] = useState<AssistantTurnStatus | "running" | null>(null);
  const [actionState, setActionState] = useState<AssistantActionState | null>(null);
  const [isIdle, setIsIdle] = useState(false);
  const [clearing, setClearing] = useState(false);

  const actionRunning = useRef(false);
  const actionAbortRef = useRef<AbortController | null>(null);
  const clearingRef = useRef(false);
  const historyLoadedRef = useRef(false);
  const historyLoadingRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const rafRef = useRef<number | null>(null);
  const isStreamingRef = useRef(false);
  const streamSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(false);
  const isOpenRef = useRef(isOpen);
  isOpenRef.current = isOpen;
  const navigate = useNavigate();

  useEffect(() => {
    isOpenRef.current = isOpen;
  }, [isOpen]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      actionAbortRef.current?.abort();
      if (rafRef.current) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!isOpen || historyLoadedRef.current || historyLoadingRef.current) return;
    historyLoadingRef.current = true;
    (async () => {
      try {
        const history = await fetchAssistantHistory();
        if (!mountedRef.current) return;
        if (history.length > 0) {
          setMessages(history.map((m: { role: "user" | "assistant"; content: string }) => ({ role: m.role, content: m.content })));
        } else {
          const welcome = await fetchWelcomeMessage();
          if (mountedRef.current && welcome) {
            setMessages([{ role: "assistant", content: welcome }]);
          }
        }
        historyLoadedRef.current = true;
      } catch (err) {
        console.warn("Failed to load assistant history:", err);
      } finally {
        historyLoadingRef.current = false;
      }
    })();
  }, [isOpen]);

  useEffect(() => {
    if (isOpen && !isMobile && inputRef.current) inputRef.current.focus();
  }, [isOpen, isMobile]);

  useEffect(() => {
    if (!pendingPrompt) return;
    setInput(pendingPrompt.text);
    onConsumePendingPrompt?.();
    requestAnimationFrame(() => {
      if (inputRef.current) {
        inputRef.current.focus();
        const len = pendingPrompt.text.length;
        inputRef.current.setSelectionRange(len, len);
      }
    });
  }, [pendingPrompt, onConsumePendingPrompt]);

  useEffect(() => {
    if (onConsumePendingPrompt) return;
    const handleOpenEvent = (event: Event) => {
      const detail = (event as CustomEvent<{ prompt?: string }>).detail;
      const promptText = typeof detail?.prompt === "string" ? detail.prompt.trim() : "";
      if (promptText) {
        setInput(promptText);
        requestAnimationFrame(() => inputRef.current?.focus());
      }
    };
    window.addEventListener("sparkoffer:open-assistant", handleOpenEvent);
    return () => window.removeEventListener("sparkoffer:open-assistant", handleOpenEvent);
  }, [onConsumePendingPrompt]);

  useEffect(() => {
    if (!isOpen || !scrollRef.current || isStreamingRef.current) return;
    scrollRef.current.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, isStreaming, actionProgress, isOpen]);

  useEffect(() => {
    if (!isOpen || isStreaming || messages.length === 0) return;
    const timer = window.setTimeout(() => setIsIdle(true), 30000);
    return () => {
      window.clearTimeout(timer);
      setIsIdle(false);
    };
  }, [isStreaming, messages.length, isOpen]);

  const handleClearHistory = useCallback(async () => {
    if (clearingRef.current || isStreamingRef.current || actionRunning.current) return;
    clearingRef.current = true;
    setClearing(true);
    try {
      await clearAssistantHistory();
      if (!mountedRef.current) return;
      setMessages([]);
      setTools([]);
      setTurnStatus(null);
      setActionState(null);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "清空对话失败，请稍后重试");
    } finally {
      clearingRef.current = false;
      if (mountedRef.current) setClearing(false);
    }
  }, []);

  const handleStop = useCallback(() => {
    abortRef.current?.abort();
    actionAbortRef.current?.abort();
  }, []);

  const appendReceiptMessage = useCallback((rawMessage?: string, reused?: boolean) => {
    const trimmed = typeof rawMessage === "string" ? rawMessage.trim() : "";
    if (!trimmed || reused) return;
    setMessages((prev) => {
      if (prev.some((m) => m.role === "assistant" && m.content.includes(trimmed))) return prev;
      return [...prev, { role: "assistant", content: trimmed }];
    });
  }, []);

  const handleAction = useCallback(
    async (action: AssistantAction) => {
      if (action.action === "navigate" && typeof action.path === "string") {
        if (isOpenRef.current) {
          navigate(action.path);
          onClose();
        }
      } else if (action.action === "start_interview") {
        if (actionRunning.current) return;
        actionRunning.current = true;
        actionAbortRef.current?.abort();
        const controller = new AbortController();
        actionAbortRef.current = controller;
        setActionState({ status: "running" });
        setActionProgress("正在为你准备面试...");
        let createdSessionId: string | undefined;
        let receiptPending = false;
        const seenQuestionIds = new Set<string>();
        try {
          const data = await startInterview(
            action.mode || "topic_drill",
            action.topic ?? null,
            {
              onProgress: (msg) => {
                if (mountedRef.current && !controller.signal.aborted) {
                  setActionProgress(msg || "正在为你准备面试...");
                }
              },
              onStage: (evt) => {
                if (!mountedRef.current || controller.signal.aborted) return;
                const label = evt.label || ACTION_STAGE_LABELS[evt.stage] || evt.stage;
                if (evt.status === "start") {
                  setActionProgress(`正在${label}…`);
                } else if (evt.status === "ok" && evt.detail) {
                  setActionProgress(`${label}：${evt.detail}`);
                }
              },
              onQuestion: (question) => {
                if (!mountedRef.current || controller.signal.aborted) return;
                if (question?.id != null) seenQuestionIds.add(String(question.id));
                setActionProgress(`已生成 ${seenQuestionIds.size || 1} 道题目…`);
              },
            },
            action.action_id,
            controller.signal,
          );
          createdSessionId = data.session_id;
          let receipt: AssistantActionReceipt | null = null;
          if (action.action_id) {
            try {
              receipt = await reportAssistantAction(action.action_id, true, data.session_id);
            } catch (receiptError) {
              receiptPending = true;
              console.warn("Assistant action receipt failed", receiptError);
            }
          }
          if (!mountedRef.current) return;
          appendReceiptMessage(receipt?.message, receipt?.reused);
          const finalSessionId = receipt?.session_id || data.session_id;
          if (receipt?.status === "pending" && !finalSessionId) {
            setActionState({ status: "unknown" });
            return;
          }
          if (receipt?.status === "failed" && !finalSessionId) {
            setActionState({ status: "failed", error: receipt.message || "训练创建失败，请稍后重试" });
            return;
          }
          setActionState({ status: "succeeded", sessionId: finalSessionId, receiptPending });
          if (isOpenRef.current && finalSessionId) {
            navigate(`/interview/${finalSessionId}`, { state: data });
            onClose();
          }
        } catch (err: any) {
          if (controller.signal.aborted || err?.name === "AbortError") {
            if (mountedRef.current) {
              setActionState((prev) =>
                prev?.status === "running"
                  ? { status: "unknown", error: "已停止当前等待，后台任务若在运行可在工作台查看" }
                  : prev,
              );
            }
            return;
          }
          const errorMessage = err instanceof Error && err.message ? err.message : "训练创建失败，请稍后重试";
          let receipt: AssistantActionReceipt | null = null;
          let receiptFailed = false;
          if (action.action_id && !createdSessionId) {
            try {
              receipt = await reportAssistantAction(action.action_id, false);
            } catch (receiptError) {
              receiptFailed = true;
              console.warn("Assistant action receipt failed", receiptError);
            }
          }
          if (!mountedRef.current) return;
          appendReceiptMessage(receipt?.message, receipt?.reused);
          if (receipt?.status === "succeeded" && receipt.session_id) {
            setActionState({ status: "succeeded", sessionId: receipt.session_id });
            if (isOpenRef.current) {
              navigate(`/interview/${receipt.session_id}`);
              onClose();
            }
          } else if (receipt?.status === "pending") {
            setActionState({
              status: "unknown",
              error: errorMessage,
            });
          } else if (
            receipt?.status === "failed" ||
            !action.action_id ||
            (!receiptFailed && receipt !== null && !receipt.status)
          ) {
            setActionState({
              status: "failed",
              error: errorMessage,
            });
          } else {
            setActionState({
              status: "unknown",
              error: errorMessage,
            });
          }
        } finally {
          if (actionAbortRef.current === controller) actionAbortRef.current = null;
          actionRunning.current = false;
          if (mountedRef.current) setActionProgress(null);
        }
      }
    },
    [appendReceiptMessage, navigate, onClose]
  );

  const handleSend = async () => {
    const text = input.trim();
    if (!text || isStreamingRef.current || actionRunning.current) return;

    const streamKey = ++streamSeqRef.current;
    const userMsg: Message = { role: "user", content: text };
    setMessages((prev) => [...prev, userMsg, { role: "assistant", content: "", streamKey }]);
    setInput("");
    setIsStreaming(true);
    isStreamingRef.current = true;
    setTools([]);
    setTurnStatus("running");
    setActionState(null);

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    let assistantContent = "";
    let pendingUpdate = false;

    const flushUpdate = () => {
      rafRef.current = null;
      pendingUpdate = false;
      setMessages((prev) => {
        const updated = [...prev];
        const targetIdx = updated.findIndex((m) => m.streamKey === streamKey);
        const idx = targetIdx >= 0 ? targetIdx : updated.length - 1;
        if (idx >= 0) {
          updated[idx] = { role: "assistant", content: assistantContent, streamKey };
        }
        return updated;
      });
      if (scrollRef.current) {
        scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
      }
    };

    try {
      for await (const event of streamAssistantChat(text, controller.signal)) {
        if (event.type === "turn") {
          setTurnId(event.turn_id);
        } else if (event.type === "token") {
          assistantContent += event.content;
          if (!pendingUpdate) {
            pendingUpdate = true;
            rafRef.current = requestAnimationFrame(flushUpdate);
          }
        } else if (event.type === "action") {
          void handleAction(event);
        } else if (event.type === "tool_status") {
          setTools((previous) =>
            previous.some((tool) => tool.call_id === event.call_id)
              ? previous.map((tool) => (tool.call_id === event.call_id ? event : tool))
              : [...previous, event]
          );
        } else if (event.type === "done") {
          setTurnStatus(event.status);
        }
      }
    } catch (err: unknown) {
      if (controller.signal.aborted) {
        setTurnStatus((previous) => (previous === "running" ? null : previous));
        setTools((previous) =>
          previous.map((tool) => (tool.status === "running" ? { ...tool, status: "failed" } : tool))
        );
      } else {
        const message = err instanceof Error ? err.message : "请求失败";
        setTurnStatus((previous) => (previous === "running" ? "failed" : previous));
        setTools((previous) =>
          previous.map((tool) => (tool.status === "running" ? { ...tool, status: "failed" } : tool))
        );
        const diagMatch = message.match(/（诊断号\s*([^）]+)）\s*$/);
        const diagId = diagMatch ? diagMatch[1].trim() : "";
        const diagNote = diagId ? `（诊断号 ${diagId}）` : "";
        const baseMessage = (diagMatch ? message.slice(0, diagMatch.index) : message).trim();
        if (baseMessage && assistantContent.includes(baseMessage)) {
          if (diagId && !assistantContent.includes(diagId)) {
            assistantContent = `${assistantContent}\n\n${diagNote}`;
          }
        } else if (!assistantContent.includes(message)) {
          assistantContent = assistantContent
            ? `${assistantContent}\n\n> **注意 · 本轮未完成**：${message}`
            : `出错了: ${message}`;
        }
      }
    } finally {
      if (rafRef.current) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      const isCurrent = abortRef.current === controller;
      if (mountedRef.current && isCurrent) {
        setMessages((prev) => {
          const updated = [...prev];
          const targetIdx = updated.findIndex((m) => m.streamKey === streamKey);
          const idx = targetIdx >= 0 ? targetIdx : updated.length - 1;
          if (controller.signal.aborted && !assistantContent && idx >= 0 && updated[idx]?.role === "assistant") {
            return updated.filter((_, i) => i !== idx);
          }
          if (idx >= 0) {
            updated[idx] = { role: "assistant", content: assistantContent };
          }
          return updated;
        });
        isStreamingRef.current = false;
        setIsStreaming(false);
      }
      if (abortRef.current === controller) abortRef.current = null;
    }
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void handleSend();
    }
  };

  if (!isOpen) return null;

  const chatPanelClass = isMobile
    ? "inset-x-0 bottom-0 w-full h-[86dvh] max-h-[calc(100dvh-env(safe-area-inset-top,0px)-0.75rem)] rounded-t-xl border-x-0 border-b-0"
    : "bottom-6 right-6 w-[400px] max-w-[calc(100vw-2rem)] h-[600px] max-h-[calc(100vh-4rem)] rounded-lg";

  return (
    <>
      {isMobile && (
        <div
          className="fixed inset-0 z-[54] md:hidden animate-fade-in"
          style={{ background: "var(--sig-overlay)" }}
          onClick={onClose}
          aria-hidden="true"
        />
      )}
      <div
        className={cn(
          "sig-root sig-card fixed z-[55] flex flex-col overflow-hidden animate-fade-in shadow-[0_12px_48px_rgba(0,0,0,0.22)]",
          chatPanelClass
        )}
      >
        {isMobile && (
          <div className="pt-2 pb-0.5 flex justify-center shrink-0" aria-hidden="true">
            <div className="w-9 h-1 rounded-full bg-border" />
          </div>
        )}
        {/* Header */}
        <div className="flex items-center justify-between px-4 py-2.5 sm:py-3 border-b shrink-0" style={{ borderColor: "var(--sig-line)" }}>
        <div className="flex items-center gap-2.5">
          <CatAvatar size={36} mood={isStreaming ? "thinking" : isIdle ? "sleepy" : "happy"} />
          <div>
            <div className="text-sm font-medium text-text">小鱼学姐</div>
            <div className="text-[11px] text-muted-fg">你的面试陪练伙伴</div>
          </div>
        </div>
        <div className="flex items-center gap-1">
          {messages.length > 0 && (
            <button
              type="button"
              onClick={() => void handleClearHistory()}
              disabled={clearing || isStreaming || !!actionProgress}
              className="w-10 h-10 md:w-8 md:h-8 rounded-md flex items-center justify-center text-muted-fg hover:text-[color:var(--sig-danger)] hover:bg-secondary transition-all active:scale-[0.93] disabled:opacity-50"
              aria-label="Clear conversation"
              title="清空对话"
            >
              <Trash2 size={15} />
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            className="w-10 h-10 md:w-8 md:h-8 rounded-md flex items-center justify-center text-muted-fg hover:text-text hover:bg-secondary transition-all active:scale-[0.93]"
            aria-label="Close assistant"
          >
            <X size={16} />
          </button>
        </div>
      </div>

      {/* Messages */}
      <div ref={scrollRef} className="flex-1 overflow-y-auto px-4 py-4 space-y-4">
        <AssistantRunHistory refreshKey={`${turnId}:${turnStatus}:${messages.length}`} />
        <AssistantExecutionCard
          tools={tools}
          status={turnStatus}
          action={actionState}
          progress={actionProgress}
          onOpenSession={(id) => {
            navigate(`/interview/${id}`);
            onClose();
          }}
          onOpenWorkspace={() => {
            navigate("/workspace");
            onClose();
          }}
        />
        {messages.length === 0 && (
          <div className="text-center py-6">
            <CatAvatar size={64} className="mx-auto mb-3" mood="happy" />
            <div className="text-sm font-medium text-text mb-1">嗨～我是小鱼</div>
            <div className="text-[13px] text-muted-fg mb-4">有什么面试问题都可以问我呀</div>
            <div className="flex flex-col gap-2">
              {["帮我分析一下现在的水平", "有哪些知识点该复习了？", "帮我开始一场面试", "我的思维模式有什么特点？"].map((q) => (
                <button
                  key={q}
                  onClick={() => setInput(q)}
                  className="sig-btn justify-start text-left text-[13px]"
                >
                  {q}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((msg, i) => {
          if (msg.role === "assistant" && !msg.content && isStreaming && i === messages.length - 1) return null;
          return (
            <div key={i} className={cn("flex", msg.role === "user" ? "justify-end" : "justify-start")}>
              {msg.role === "assistant" && (
                <div className="w-6 h-6 shrink-0 mr-1.5 mt-1">
                  <CatAvatar size={24} mood="static" />
                </div>
              )}
              <div
                className={cn(
                  "max-w-[88%] sm:max-w-[80%] min-w-0 px-3.5 sm:px-4 py-2.5 text-sm leading-relaxed break-words",
                  msg.role === "user"
                    ? "rounded-md bg-primary text-primary-foreground"
                    : "rounded-md bg-secondary text-secondary-foreground"
                )}
              >
                {msg.role === "assistant" ? (
                  <div className="md-content overflow-x-auto">
                    <Suspense fallback={<span className="whitespace-pre-wrap"><VectorEmojiText text={msg.content || "..."} /></span>}>
                      <Markdown>{msg.content || "..."}</Markdown>
                    </Suspense>
                  </div>
                ) : (
                  <VectorEmojiText text={msg.content} />
                )}
              </div>
            </div>
          );
        })}

        {isStreaming && messages[messages.length - 1]?.role === "assistant" && !messages[messages.length - 1]?.content && (
          <div className="flex items-center gap-1.5 px-2">
            <div className="w-6 h-6 shrink-0">
              <CatAvatar size={24} mood="static" />
            </div>
            <div className="flex gap-1.5">
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot" />
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.2s]" />
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.4s]" />
            </div>
          </div>
        )}

        {actionProgress && (
          <div className="flex items-center gap-2 px-2 animate-fade-in">
            <div className="w-6 h-6 shrink-0">
              <CatAvatar size={24} mood="static" />
            </div>
            <div className="flex items-center gap-2 rounded-md bg-secondary px-3 py-2 text-[13px] text-secondary-foreground">
              <span className="flex gap-1">
                <span className="w-1 h-1 rounded-full bg-primary animate-pulse-dot" />
                <span className="w-1 h-1 rounded-full bg-primary animate-pulse-dot [animation-delay:0.2s]" />
                <span className="w-1 h-1 rounded-full bg-primary animate-pulse-dot [animation-delay:0.4s]" />
              </span>
              <VectorEmojiText text={actionProgress} />
            </div>
          </div>
        )}
      </div>

      {/* Input */}
      <div className="px-4 pt-2.5 pb-[max(0.75rem,env(safe-area-inset-bottom,0px))] border-t shrink-0" style={{ borderColor: "var(--sig-line)" }}>
        <div className="flex items-end gap-2">
          <textarea
            ref={inputRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="和小鱼聊聊吧～"
            rows={input.includes("\n") ? Math.min(3, input.split("\n").length) : 1}
            className="sig-textarea flex-1 max-h-[110px] text-base md:text-sm"
            aria-label="Assistant message"
          />
          {isStreaming || actionState?.status === "running" ? (
            <button
              type="button"
              onClick={handleStop}
              className="sig-btn w-10 h-10 p-0 shrink-0 text-[color:var(--sig-danger)] border-[color:var(--sig-danger)]"
              aria-label="停止生成"
              title="停止生成"
            >
              <Square size={15} />
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void handleSend()}
              disabled={!input.trim() || clearing || !!actionProgress}
              className="sig-btn sig-btn-accent w-10 h-10 p-0 shrink-0"
              aria-label="Send message"
            >
              <Send size={16} />
            </button>
          )}
        </div>
      </div>
      </div>
    </>
  );
}
