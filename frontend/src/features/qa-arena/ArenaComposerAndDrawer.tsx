import React, { RefObject, useEffect, useRef } from "react";
import { AlertCircle, BookPlus, CheckCircle2, Download, ImagePlus, Loader2, Send, Square, X } from "lucide-react";
import { Markdown } from "../../components/ChatBubble";
import { downloadMarkdown, type QASummaryResult } from "../../api/qa_arena";
import { Button } from "@/components/ui/button";
import { MAX_IMAGES } from "./qaArenaUtils";

export interface ArenaComposerProps {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  input: string;
  attachments: { preview: string; dataUrl: string }[];
  isStreaming: boolean;
  sessionLoading: boolean;
  sessionLoadError: string | null;
  streamError: string | null;
  onInputChange: (v: string) => void;
  onAddImageFiles: (files: FileList | File[] | null) => void;
  onRemoveAttachment: (idx: number) => void;
  onSend: () => void;
  onStop: () => void;
}

export function ArenaComposer({
  inputRef,
  input,
  attachments,
  isStreaming,
  sessionLoading,
  sessionLoadError,
  streamError,
  onInputChange,
  onAddImageFiles,
  onRemoveAttachment,
  onSend,
  onStop,
}: ArenaComposerProps) {
  const fileInputRef = useRef<HTMLInputElement>(null);

  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(e.clipboardData?.items || [])
      .filter((it) => it.kind === "file" && it.type.startsWith("image/"))
      .map((it) => it.getAsFile())
      .filter((f): f is File => !!f);
    if (files.length > 0) {
      e.preventDefault();
      onAddImageFiles(files);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      onSend();
    }
  };

  return (
    <div
      className="sig-workspace-composer px-3 md:px-8 py-3 border-t border-border/50 safe-area-bottom"
      style={{ background: "var(--sig-bg)" }}
    >
      {streamError && !isStreaming && (
        <div className="max-w-3xl mx-auto mb-2 flex items-center gap-1.5 text-xs text-dim">
          <AlertCircle className="w-3.5 h-3.5 shrink-0" style={{ color: "var(--sig-danger)" }} />
          <span>{streamError}</span>
        </div>
      )}
      <div className="max-w-3xl mx-auto">
        {attachments.length > 0 && (
          <div className="flex flex-wrap gap-2 mb-2">
            {attachments.map((a, i) => (
              <div key={i} className="relative">
                <img
                  src={a.preview}
                  alt={`附件 ${i + 1}`}
                  className="w-16 h-16 object-cover rounded-md border border-border"
                />
                <button
                  type="button"
                  onClick={() => onRemoveAttachment(i)}
                  className="absolute -top-2 -right-2 w-6 h-6 rounded bg-bg border border-border flex items-center justify-center text-dim hover:text-destructive shadow-sm"
                  aria-label={`移除附件 ${i + 1}`}
                  title="移除"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            ))}
          </div>
        )}
        <div className="flex items-end gap-2">
          <input
            ref={fileInputRef}
            type="file"
            accept="image/png,image/jpeg,image/webp,image/gif"
            multiple
            className="hidden"
            onChange={(e) => {
              onAddImageFiles(e.target.files);
              e.target.value = "";
            }}
          />
          <Button
            size="icon"
            variant="outline"
            className="h-11 w-11 md:h-10 md:w-10 shrink-0"
            aria-label="上传图片"
            onClick={() => fileInputRef.current?.click()}
            disabled={sessionLoading || isStreaming || !!sessionLoadError || attachments.length >= MAX_IMAGES}
            title="上传图片（最多 4 张，支持粘贴截图）"
          >
            <ImagePlus className="w-4 h-4" />
          </Button>
          <textarea
            ref={inputRef}
            className="sig-textarea flex-1 text-base md:text-sm min-h-[44px] py-2.5 leading-snug"
            rows={1}
            placeholder="输入问题，支持上传图片…"
            value={input}
            onChange={(e) => onInputChange(e.target.value)}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            onInput={(e) => {
              const t = e.target as HTMLTextAreaElement;
              t.style.height = "auto";
              t.style.height = Math.min(t.scrollHeight, 160) + "px";
            }}
            disabled={sessionLoading || isStreaming || !!sessionLoadError}
            aria-label="输入问题"
          />
          {isStreaming ? (
            <Button
              size="icon"
              variant="destructive"
              className="h-11 w-11 md:h-10 md:w-10 shrink-0"
              aria-label="停止生成"
              onClick={onStop}
              title="停止生成"
            >
              <Square className="w-4 h-4" />
            </Button>
          ) : (
            <Button
              size="icon"
              className="h-11 w-11 md:h-10 md:w-10 shrink-0"
              onClick={onSend}
              disabled={sessionLoading || !!sessionLoadError || (!input.trim() && attachments.length === 0)}
              aria-label="发送问题"
            >
              <Send className="w-4 h-4" />
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

export function ArenaSummaryDrawer({
  summaryResult,
  sessionLoading,
  ingesting,
  ingestResult,
  onIngestKnowledge,
  onClose,
}: {
  summaryResult: QASummaryResult;
  sessionLoading: boolean;
  ingesting: boolean;
  ingestResult: { ok: boolean; topic: string | null; reason: string } | null;
  onIngestKnowledge: () => void;
  onClose: () => void;
}) {
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !ingesting) {
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onClose, ingesting]);

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      style={{ background: "var(--sig-overlay)" }}
      onClick={() => {
        if (!ingesting) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="知识卡片预览"
        className="w-full max-w-2xl bg-bg h-full overflow-y-auto shadow-2xl animate-slide-in-right flex flex-col border-l border-border"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-3.5 sm:px-5 py-3 sm:py-4 border-b border-border flex items-center justify-between gap-2 sticky top-0 bg-bg z-10">
          <h3 className="font-medium text-base truncate min-w-0">知识卡片预览</h3>
          <div className="flex items-center gap-1 sm:gap-2 shrink-0">
            <Button
              variant="outline"
              size="sm"
              className="gap-1 h-9 w-9 px-0 sm:h-8 sm:w-auto sm:px-3 text-xs"
              onClick={onIngestKnowledge}
              disabled={sessionLoading || ingesting || !!ingestResult?.ok}
              aria-label="收录到知识库"
              title="把卡片中确定的知识清洗后收录进知识库，供今后出题检索（自我进化）"
            >
              {ingesting ? <Loader2 className="w-4 h-4 animate-spin" /> : <BookPlus className="w-4 h-4" />}
              <span className="hidden sm:inline">{ingestResult?.ok ? "已收录" : "收录进知识库"}</span>
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="gap-1 h-9 w-9 px-0 sm:h-8 sm:w-auto sm:px-3 text-xs"
              onClick={() => downloadMarkdown(summaryResult.content, summaryResult.filename)}
              aria-label="下载 Markdown"
            >
              <Download className="w-4 h-4" />
              <span className="hidden sm:inline">下载 Markdown</span>
            </Button>
            <button
              type="button"
              onClick={onClose}
              className="p-2 -mr-1 rounded hover:bg-secondary text-dim"
              aria-label="关闭知识卡片预览"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>
        {ingestResult && (
          <div
            className="px-3.5 sm:px-5 py-2 text-xs border-b border-border/50 flex items-center gap-1.5"
            style={{ color: ingestResult.ok ? "var(--sig-accent)" : "var(--sig-dim)" }}
          >
            {ingestResult.ok ? (
              <>
                <CheckCircle2 size={13} aria-hidden="true" /> 已收录到「{ingestResult.topic}」知识库，下次出题即可检索到
              </>
            ) : (
              ingestResult.reason
            )}
          </div>
        )}
        <div className="px-3.5 sm:px-5 py-4 pb-[max(1.25rem,env(safe-area-inset-bottom,0px))] flex-1">
          <div className="md-content text-sm leading-[1.8]">
            <Markdown>{summaryResult.content}</Markdown>
          </div>
        </div>
      </div>
    </div>
  );
}
