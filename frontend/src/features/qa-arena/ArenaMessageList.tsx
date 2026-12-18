import { memo, useEffect, useState } from "react";
import { AlertCircle, Brain, Loader2, MessageSquare, Plus, RefreshCw } from "lucide-react";
import { Markdown } from "../../components/ChatBubble";
import { fetchAuthedImage, type QAMessage } from "../../api/qa_arena";
import { Button } from "@/components/ui/button";
import { ALL_SUGGESTED_QUESTIONS, pickRandomQuestions, SUGGESTED_COUNT } from "./qaArenaUtils";

function ResolvedChatImage({ src }: { src: string }) {
  return (
    <a href={src} target="_blank" rel="noopener noreferrer" className="block">
      <img
        src={src}
        alt="对话图片"
        className="max-w-[160px] max-h-[160px] rounded-md border border-border object-cover hover:opacity-90 transition-opacity"
      />
    </a>
  );
}

function RemoteChatImage({ src }: { src: string }) {
  const [resolved, setResolved] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let obj: string | null = null;
    const controller = new AbortController();
    fetchAuthedImage(src, controller.signal)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        obj = url;
        setResolved(url);
      })
      .catch((error: any) => {
        if (!cancelled && error?.name !== "AbortError") setFailed(true);
      });
    return () => {
      cancelled = true;
      controller.abort();
      if (obj) URL.revokeObjectURL(obj);
    };
  }, [attempt, src]);

  if (failed) {
    return (
      <div className="w-28 h-28 rounded-md border border-border flex flex-col gap-2 items-center justify-center text-dim text-xs text-center px-2">
        <span>图片加载失败</span>
        <button
          type="button"
          className="inline-flex items-center gap-1 text-primary hover:underline"
          onClick={() => {
            setResolved(null);
            setFailed(false);
            setAttempt((value) => value + 1);
          }}
        >
          <RefreshCw className="w-3 h-3" /> 重试
        </button>
      </div>
    );
  }
  if (!resolved) {
    return <div className="w-28 h-28 rounded-md border border-border bg-secondary animate-pulse" />;
  }
  return <ResolvedChatImage src={resolved} />;
}

const ChatImage = memo(function ChatImage({ src }: { src: string }) {
  const isLocal = src.startsWith("blob:") || src.startsWith("data:");
  if (isLocal) return <ResolvedChatImage src={src} />;
  return <RemoteChatImage key={src} src={src} />;
});

export const ChatMessage = memo(function ChatMessage({
  role,
  content,
  reasoning,
  streaming,
  emptyHint,
  images,
}: {
  role: string;
  content: string;
  reasoning?: string;
  streaming?: boolean;
  emptyHint?: boolean;
  images?: string[];
}) {
  if (role === "user") {
    return (
      <div className="flex flex-col items-end gap-1.5 animate-fade-in">
        {images && images.length > 0 && (
          <div className="flex flex-wrap gap-1.5 justify-end max-w-[85%] sm:max-w-[75%]">
            {images.map((src, i) => (
              <ChatImage key={i} src={src} />
            ))}
          </div>
        )}
        {content && (
          <div
            className="max-w-[85%] sm:max-w-[75%] px-4 py-2.5 rounded-md text-[15px] leading-[1.7] whitespace-pre-wrap break-words [overflow-wrap:anywhere]"
            style={{ background: "var(--sig-accent)", color: "var(--sig-accent-fg)" }}
          >
            {content}
          </div>
        )}
      </div>
    );
  }
  return (
    <div className="flex flex-col animate-fade-in">
      <div className="sig-card max-w-full leading-[1.8] text-[15px] text-text px-4 py-3">
        {reasoning && (
          <details className="mb-2 -mt-0.5" open={streaming}>
            <summary className="cursor-pointer select-none text-xs text-dim flex items-center gap-1.5 list-none">
              <Brain className="w-3.5 h-3.5 shrink-0" style={{ color: "var(--sig-accent)" }} />
              思考过程{streaming && !content ? "（进行中…）" : ""}
            </summary>
            <div
              className="mt-2 mb-1 text-xs leading-relaxed text-dim whitespace-pre-wrap max-h-64 overflow-y-auto border-l-2 pl-3"
              style={{ borderColor: "var(--sig-line-2)" }}
            >
              {reasoning}
            </div>
          </details>
        )}
        <div className="md-content">
          {content ? (
            <Markdown>{content}</Markdown>
          ) : emptyHint ? (
            <span className="text-dim text-sm italic">（本次回复为空，请点击下方“重新生成”）</span>
          ) : null}
        </div>
      </div>
    </div>
  );
});

export function LoadFailure({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="h-full flex flex-col items-center justify-center text-center px-6">
      <AlertCircle className="w-8 h-8 mb-3 text-destructive" />
      <p className="text-sm text-dim max-w-md mb-4">{message}</p>
      <Button variant="outline" size="sm" className="gap-1.5" onClick={onRetry}>
        <RefreshCw className="w-4 h-4" /> 重试
      </Button>
    </div>
  );
}

export function EmptyWelcome({ onNewSession }: { onNewSession: () => void }) {
  return (
    <div className="flex-1 flex flex-col items-center justify-center text-center py-10 sm:py-20">
      <div
        className="w-16 h-16 rounded-md flex items-center justify-center mb-4 mx-auto"
        style={{ background: "color-mix(in srgb, var(--sig-accent) 10%, transparent)" }}
      >
        <MessageSquare className="w-8 h-8" style={{ color: "var(--sig-accent)" }} />
      </div>
      <div className="sig-kicker mb-2">// 问答演练场 / Q&amp;A ARENA</div>
      <h3 className="sig-display text-2xl mb-2">
        自由提问<span className="sig-accent-c">.</span>
      </h3>
      <p className="text-dim text-sm mb-6 max-w-sm">
        自由提问，深入学习技术知识。AI 导师会记住你之前的学习内容，帮你建立完整的知识体系。
      </p>
      <Button onClick={onNewSession} variant="cta" className="gap-1.5 px-5">
        <Plus className="w-4 h-4" /> 开始新对话
      </Button>
    </div>
  );
}

export function EmptyChat({ onSend }: { onSend: (q: string) => void }) {
  const [questions] = useState(() => pickRandomQuestions(ALL_SUGGESTED_QUESTIONS, SUGGESTED_COUNT));
  return (
    <div className="max-w-3xl mx-auto flex flex-col items-center justify-center py-8 sm:py-16">
      <div
        className="w-14 h-14 rounded-md flex items-center justify-center mb-4 mx-auto"
        style={{ background: "color-mix(in srgb, var(--sig-accent) 10%, transparent)" }}
      >
        <MessageSquare className="w-7 h-7" style={{ color: "var(--sig-accent)" }} />
      </div>
      <h3 className="text-base font-medium mb-1 text-center">有什么想问的？</h3>
      <p className="text-dim text-sm mb-6 text-center">试试下面的问题，或者直接输入你的疑问</p>
      <div className="grid gap-2 w-full max-w-md">
        {questions.map((q, i) => (
          <button
            key={i}
            className="sig-card sig-hover-lift text-left px-4 py-3 text-sm transition-all duration-200"
            onClick={() => onSend(q)}
          >
            {q}
          </button>
        ))}
      </div>
    </div>
  );
}

export function ArenaMessageStream({
  messages,
  isStreaming,
  streamStage,
  imageContextNotice,
  sessionLoading,
  onRegenerate,
}: {
  messages: QAMessage[];
  isStreaming: boolean;
  streamStage: string;
  imageContextNotice?: string;
  sessionLoading: boolean;
  onRegenerate: () => void;
}) {
  return (
    <div className="max-w-3xl mx-auto space-y-6">
      {imageContextNotice && (
        <div
          role="status"
          aria-live="polite"
          className="rounded-md border px-4 py-3 text-sm text-dim"
          style={{
            borderColor: "var(--sig-line-2)",
            background: "color-mix(in srgb, var(--sig-accent) 7%, transparent)",
          }}
        >
          {imageContextNotice}
        </div>
      )}
      {messages.map((m, i) => (
        <ChatMessage
          key={i}
          role={m.role}
          content={m.content}
          reasoning={m.reasoning}
          images={m.images}
          streaming={isStreaming && i === messages.length - 1 && m.role === "assistant"}
          emptyHint={
            m.role === "assistant" && !m.content && !m.reasoning && !isStreaming && i === messages.length - 1
          }
        />
      ))}
      {isStreaming && messages[messages.length - 1]?.content === "" && (
        <div className="flex items-center gap-2 text-dim text-sm">
          <Loader2 className="w-4 h-4 animate-spin" /> {streamStage || "思考中..."}
        </div>
      )}
      {!sessionLoading && !isStreaming && messages.length > 0 && (
        <div className="flex">
          <Button
            variant="ghost"
            size="sm"
            className="text-dim h-7 px-2 text-xs gap-1"
            onClick={onRegenerate}
            title="重新生成上一条回复（无需重新输入问题）"
          >
            <RefreshCw className="w-3.5 h-3.5" /> 重新生成
          </Button>
        </div>
      )}
    </div>
  );
}
