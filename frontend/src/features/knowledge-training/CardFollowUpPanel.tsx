import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ChevronDown,
  ChevronUp,
  Loader2,
  MessageCircle,
  Send,
  Square,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Markdown } from "@/components/ChatBubble";
import {
  askCardFollowUp,
  deleteCardFollowUp,
  type KnowledgeTrainingCard,
} from "@/api/knowledgeTraining";
import { FOLLOWUP_QUICK_PROMPTS } from "./depthMeta";

export interface CardFollowUpPanelProps {
  card: KnowledgeTrainingCard;
  onCardUpdated: (updated: KnowledgeTrainingCard) => void;
}

export default function CardFollowUpPanel({ card, onCardUpdated }: CardFollowUpPanelProps) {
  const followUps = card.follow_ups ?? [];
  const [expanded, setExpanded] = useState(followUps.length > 0);
  const [draft, setDraft] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [pendingQuestion, setPendingQuestion] = useState("");
  const [streamingAnswer, setStreamingAnswer] = useState("");
  const [progressText, setProgressText] = useState("");
  const [error, setError] = useState("");
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  const submitQuestion = useCallback(
    async (rawQuestion: string) => {
      const question = rawQuestion.trim();
      if (!question || streaming) return;
      setExpanded(true);
      setError("");
      setDraft("");
      setStreaming(true);
      setPendingQuestion(question);
      setStreamingAnswer("");
      setProgressText("助教思考中...");

      const controller = new AbortController();
      abortRef.current = controller;
      try {
        const res = await askCardFollowUp(
          card.id,
          question,
          {
            onDelta: (delta) => {
              if (!mountedRef.current || controller.signal.aborted) return;
              setProgressText("");
              setStreamingAnswer((prev) => prev + delta);
            },
            onProgress: (msg) => {
              if (!mountedRef.current || controller.signal.aborted) return;
              setProgressText(msg);
            },
          },
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) return;
        onCardUpdated(res.card);
        setPendingQuestion("");
        setStreamingAnswer("");
        setProgressText("");
      } catch (e: unknown) {
        if (!mountedRef.current || controller.signal.aborted) return;
        const msg = e instanceof Error ? e.message : "追问回复失败，请稍后重试";
        setError(msg);
        setDraft(question);
      } finally {
        if (abortRef.current === controller) abortRef.current = null;
        if (mountedRef.current) {
          setStreaming(false);
          setProgressText("");
        }
      }
    },
    [card.id, onCardUpdated, streaming],
  );

  const handleStop = () => {
    const prevQ = pendingQuestion;
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    setPendingQuestion("");
    setStreamingAnswer("");
    setProgressText("");
    if (prevQ && !draft) setDraft(prevQ);
  };

  const handleDelete = async (followupId: string) => {
    if (deletingId || streaming) return;
    setDeletingId(followupId);
    try {
      const res = await deleteCardFollowUp(card.id, followupId);
      if (!mountedRef.current) return;
      onCardUpdated(res.card);
      toast.success("已删除追问笔记");
    } catch (e: unknown) {
      if (!mountedRef.current) return;
      toast.error(e instanceof Error ? e.message : "删除追问笔记失败");
    } finally {
      if (mountedRef.current) setDeletingId(null);
    }
  };

  return (
    <section className="border-t border-border/60 pt-4">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        aria-expanded={expanded}
        className="flex w-full items-center justify-between gap-2 rounded-md px-1.5 py-1.5 text-left transition-colors hover:bg-secondary/40 cursor-pointer"
      >
        <span className="flex min-w-0 items-center gap-2">
          <MessageCircle size={14} className="shrink-0 text-primary" />
          <span className="text-xs font-semibold text-text">追问记忆助教</span>
          {followUps.length > 0 && (
            <Badge variant="outline" className="sig-num text-[10px]">
              {followUps.length} 条笔记
            </Badge>
          )}
          <span className="hidden truncate text-xs text-dim sm:inline">
            还有没看懂的词？点这里问一句，答得简短并随卡保存
          </span>
        </span>
        {expanded ? (
          <ChevronUp size={15} className="shrink-0 text-dim" />
        ) : (
          <ChevronDown size={15} className="shrink-0 text-dim" />
        )}
      </button>

      {expanded && (
        <div className="mt-3 space-y-3 pl-1 animate-fade-in">
          {followUps.length > 0 && (
            <div className="divide-y divide-border/50 rounded-md bg-secondary/25 px-3.5 py-1">
              {followUps.map((item, idx) => (
                <div key={item.id} className="py-2.5 text-sm">
                  <div className="mb-1 flex items-start justify-between gap-2">
                    <div className="min-w-0 font-medium leading-6 text-text break-words">
                      <span className="mr-1.5 sig-mono text-[11px] text-primary">Q{idx + 1}</span>
                      {item.question}
                    </div>
                    <button
                      type="button"
                      aria-label="删除追问笔记"
                      title="删除这条追问笔记"
                      disabled={deletingId === item.id || streaming}
                      onClick={() => void handleDelete(item.id)}
                      className="shrink-0 rounded p-2 sm:p-1 text-dim transition-colors hover:bg-red/10 hover:text-red disabled:opacity-40 cursor-pointer"
                    >
                      {deletingId === item.id ? (
                        <Loader2 size={12} className="animate-spin" />
                      ) : (
                        <Trash2 size={12} />
                      )}
                    </button>
                  </div>
                  <div className="md-content kt-prose min-w-0 pl-5 text-[13.5px] text-text/90">
                    <Markdown>{item.answer}</Markdown>
                  </div>
                </div>
              ))}
            </div>
          )}

          {streaming && (
            <div className="rounded-md bg-primary/[0.04] px-3.5 py-2.5 text-sm">
              <div className="mb-1 font-medium leading-6 text-text break-words">
                <span className="mr-1.5 sig-mono text-[11px] text-primary">Q{followUps.length + 1}</span>
                {pendingQuestion}
              </div>
              {streamingAnswer ? (
                <div className="md-content kt-prose min-w-0 pl-5 text-[13.5px] text-text/90">
                  <Markdown>{streamingAnswer}</Markdown>
                </div>
              ) : (
                <div className="flex items-center gap-1.5 pl-5 text-xs text-primary">
                  <Loader2 size={12} className="animate-spin" />
                  <span>{progressText || "助教思考中..."}</span>
                </div>
              )}
            </div>
          )}

          {error && (
            <div className="flex items-start gap-1.5 rounded-md border border-red/30 bg-red/10 px-2.5 py-2 text-xs text-red">
              <AlertCircle size={13} className="mt-0.5 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <div className="flex flex-wrap gap-1.5" role="group" aria-label="快捷追问">
            {FOLLOWUP_QUICK_PROMPTS.map((prompt) => (
              <button
                key={prompt}
                type="button"
                disabled={streaming}
                onClick={() => void submitQuestion(prompt)}
                className="rounded-full border border-border/80 bg-card px-2.5 py-1.5 sm:py-1 text-[11px] text-dim transition-colors hover:border-primary/50 hover:text-text disabled:opacity-40 cursor-pointer"
              >
                {prompt}
              </button>
            ))}
          </div>

          <div className="flex items-end gap-2">
            <textarea
              rows={2}
              maxLength={600}
              value={draft}
              disabled={streaming}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void submitQuestion(draft);
                }
              }}
              placeholder="输入你想追问的术语、疑惑或场景（Enter 发送，Shift+Enter 换行）..."
              aria-label="卡片追问输入框"
              className="min-h-[52px] flex-1 resize-y rounded-md border border-[color:var(--sig-line-2)] bg-card px-3 py-2 text-base sm:text-xs leading-5 text-text placeholder:text-dim/70 focus:border-[color:var(--sig-accent)] focus:outline-none disabled:opacity-60"
            />
            {streaming ? (
              <Button type="button" size="sm" variant="outline" onClick={handleStop} className="shrink-0 h-9 sm:h-8">
                <Square size={12} />
                停止
              </Button>
            ) : (
              <Button
                type="button"
                size="sm"
                disabled={!draft.trim()}
                onClick={() => void submitQuestion(draft)}
                className="shrink-0 h-9 sm:h-8"
              >
                <Send size={13} />
                追问
              </Button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
