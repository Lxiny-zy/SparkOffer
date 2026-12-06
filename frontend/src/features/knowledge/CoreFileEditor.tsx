import React, { lazy, Suspense, memo, useCallback, useEffect, useRef, useState } from "react";
import { Eye, Loader2, Pencil } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const Markdown = lazy(() => import("../../components/ChatBubble").then((m) => ({ default: m.Markdown })));

export interface CoreFileEditorProps {
  filename: string;
  savedContent: string;
  initialDraft: string | undefined;
  conflict: boolean;
  saving: string | null;
  onSync: (filename: string, value: string) => void;
  onSave: (filename: string, content: string) => void;
}

/** Core-knowledge file editor with local keystroke isolation and optional Markdown preview. */
export const CoreFileEditor = memo(function CoreFileEditor({
  filename,
  savedContent,
  initialDraft,
  conflict,
  saving,
  onSync,
  onSave,
}: CoreFileEditorProps) {
  const [draft, setDraft] = useState(initialDraft ?? savedContent);
  const [mode, setMode] = useState<"edit" | "preview">("edit");
  const draftRef = useRef(draft);
  const syncTimerRef = useRef<number | null>(null);
  const isMarkdown = filename.toLowerCase().endsWith(".md");

  const cancelPendingSync = useCallback(() => {
    if (syncTimerRef.current) {
      window.clearTimeout(syncTimerRef.current);
      syncTimerRef.current = null;
    }
  }, []);

  useEffect(
    () => () => {
      if (syncTimerRef.current) {
        window.clearTimeout(syncTimerRef.current);
        onSync(filename, draftRef.current);
      }
    },
    [filename, onSync]
  );

  const dirty = draft !== savedContent;
  const lineCount = draft === "" ? 0 : draft.split("\n").length;

  const triggerSave = useCallback(() => {
    if (!dirty || saving !== null || conflict) return;
    cancelPendingSync();
    onSync(filename, draftRef.current);
    onSave(filename, draftRef.current);
  }, [dirty, saving, conflict, cancelPendingSync, onSync, filename, onSave]);

  useEffect(() => {
    if (!dirty || saving !== null || conflict) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        triggerSave();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [dirty, saving, conflict, triggerSave]);

  const handleChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const v = e.target.value;
    setDraft(v);
    draftRef.current = v;
    cancelPendingSync();
    syncTimerRef.current = window.setTimeout(() => onSync(filename, v), 400);
  };

  const handleReset = () => {
    cancelPendingSync();
    setDraft(savedContent);
    draftRef.current = savedContent;
    onSync(filename, savedContent);
  };

  return (
    <div className="animate-fade-in">
      {isMarkdown && (
        <div className="flex items-center gap-1 mb-2.5">
          <button
            type="button"
            onClick={() => setMode("edit")}
            className={cn(
              "inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium border transition-colors cursor-pointer",
              mode === "edit"
                ? "bg-primary/10 text-primary border-primary/35"
                : "text-dim border-transparent hover:text-text hover:bg-secondary/60"
            )}
          >
            <Pencil size={12} /> 编辑源码
          </button>
          <button
            type="button"
            onClick={() => setMode("preview")}
            className={cn(
              "inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium border transition-colors cursor-pointer",
              mode === "preview"
                ? "bg-primary/10 text-primary border-primary/35"
                : "text-dim border-transparent hover:text-text hover:bg-secondary/60"
            )}
          >
            <Eye size={12} /> 预览排版
          </button>
        </div>
      )}

      {mode === "preview" && isMarkdown ? (
        <div
          key="preview"
          className="animate-fade-in w-full min-h-[420px] p-4 rounded-md border border-border bg-bg text-text text-sm leading-relaxed md-content"
        >
          <Suspense fallback={<div className="text-xs text-dim">正在渲染预览…</div>}>
            <Markdown>{draft || "*（空白文档）*"}</Markdown>
          </Suspense>
        </div>
      ) : (
        <textarea
          key="edit"
          className="animate-fade-in w-full min-h-[420px] p-3.5 rounded-md border border-border bg-bg text-text text-[13px] font-mono leading-relaxed resize-y focus:outline-none focus:border-primary transition-colors"
          value={draft}
          onChange={handleChange}
        />
      )}

      <div className="flex flex-wrap gap-2 mt-3 justify-between items-center">
        <div className="text-[11px] text-dim font-mono tabular-nums flex items-center gap-2">
          <span>{draft.length} 字 · {lineCount} 行</span>
          {dirty && !conflict && (
            <span className="hidden sm:inline text-dim/70">· Ctrl/Cmd+S 保存</span>
          )}
        </div>
        <div className="flex gap-2 items-center ml-auto">
          {dirty && saving !== filename && (
            <Button variant="ghost" size="sm" onClick={handleReset}>
              撤销修改
            </Button>
          )}
          <Button
            variant={dirty ? "default" : "outline"}
            size="sm"
            onClick={triggerSave}
            disabled={!dirty || saving !== null || conflict}
          >
            {saving === filename ? (
              <>
                <Loader2 size={14} className="animate-spin" /> 保存中
              </>
            ) : (
              "保存"
            )}
          </Button>
        </div>
      </div>
    </div>
  );
});
