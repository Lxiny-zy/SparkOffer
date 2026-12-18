import { useEffect } from "react";
import { Check, MessageSquare, Pencil, Plus, Trash2, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import type { QASession } from "../../api/qa_arena";

interface SessionListProps {
  sessions: QASession[];
  activeId: string | null;
  editingId: string | null;
  editTitle: string;
  busy: boolean;
  listError: string | null;
  touch?: boolean;
  onSelect: (id: string) => void;
  onEditTitleChange: (v: string) => void;
  onRename: (id: string) => void;
  onCancelEdit: () => void;
  onStartEdit: (id: string, title: string) => void;
  onDelete: (id: string) => void;
}

function SessionList({
  sessions,
  activeId,
  editingId,
  editTitle,
  busy,
  listError,
  touch,
  onSelect,
  onEditTitleChange,
  onRename,
  onCancelEdit,
  onStartEdit,
  onDelete,
}: SessionListProps) {
  return (
    <div className="sig-workspace-sidebar-list flex-1 overflow-y-auto pb-[env(safe-area-inset-bottom,0px)]">
      {sessions.map((s) => (
        <div
          key={s.id}
          data-active={s.id === activeId}
          role="button"
          tabIndex={0}
          aria-current={s.id === activeId ? "page" : undefined}
          aria-label={`打开会话：${s.title}`}
          className={cn(
            "sig-workspace-row group flex items-center gap-2 px-3 py-2.5 cursor-pointer transition-colors border-b border-border/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary",
            s.id === activeId ? "bg-secondary" : "hover:bg-secondary/50"
          )}
          onClick={() => onSelect(s.id)}
          onKeyDown={(e) => {
            if ((e.target as HTMLElement).closest("button,input,a,textarea,select")) return;
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelect(s.id);
            }
          }}
        >
          <MessageSquare className="w-4 h-4 shrink-0 text-dim" />
          {editingId === s.id ? (
            <div className="flex-1 min-w-0 flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
              <input
                className="flex-1 min-w-0 bg-transparent border-b border-primary text-base lg:text-sm outline-none"
                value={editTitle}
                onChange={(e) => onEditTitleChange(e.target.value)}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing) return;
                  if (e.key === "Enter") onRename(s.id);
                  if (e.key === "Escape") onCancelEdit();
                }}
                autoFocus
                disabled={busy}
                onClick={(e) => e.stopPropagation()}
              />
              <button
                type="button"
                disabled={busy}
                onClick={(e) => {
                  e.stopPropagation();
                  onRename(s.id);
                }}
                className="p-1.5 rounded hover:bg-secondary text-primary shrink-0"
                aria-label="保存会话标题"
              >
                <Check className="w-3.5 h-3.5" />
              </button>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  onCancelEdit();
                }}
                className="p-1.5 rounded hover:bg-secondary text-dim shrink-0"
                aria-label="取消编辑会话标题"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          ) : (
            <>
              <span className="flex-1 text-sm truncate">{s.title}</span>
              <div className={cn("items-center gap-0.5 shrink-0", touch ? "flex" : "hidden group-hover:flex [@media(hover:none)]:flex")}>
                <button
                  type="button"
                  disabled={busy}
                  onClick={(e) => {
                    e.stopPropagation();
                    onStartEdit(s.id, s.title);
                  }}
                  className={cn(
                    "rounded hover:bg-muted text-dim",
                    touch ? "p-2 min-h-[34px] min-w-[34px] flex items-center justify-center" : "p-0.5",
                  )}
                  aria-label={`编辑会话 ${s.title}`}
                >
                  <Pencil className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={(e) => {
                    e.stopPropagation();
                    onDelete(s.id);
                  }}
                  className={cn(
                    "rounded hover:bg-destructive/10 text-dim hover:text-destructive",
                    touch ? "p-2 min-h-[34px] min-w-[34px] flex items-center justify-center" : "p-0.5",
                  )}
                  aria-label={`删除会话 ${s.title}`}
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </>
          )}
        </div>
      ))}
      {sessions.length === 0 && (
        <div className="p-6 text-center text-dim text-sm">{listError || "还没有对话，开始一个吧"}</div>
      )}
    </div>
  );
}

export interface ArenaSessionSidebarProps {
  sessions: QASession[];
  activeId: string | null;
  editingId: string | null;
  editTitle: string;
  busy: boolean;
  listError: string | null;
  sidebarOpen: boolean;
  onCloseSidebar: () => void;
  onNewSession: () => void;
  onSelectSession: (id: string, fromMobile?: boolean) => void;
  onEditTitleChange: (v: string) => void;
  onRename: (id: string) => void;
  onCancelEdit: () => void;
  onStartEdit: (id: string, title: string) => void;
  onDelete: (id: string) => void;
}

export function ArenaSessionSidebar({
  sessions,
  activeId,
  editingId,
  editTitle,
  busy,
  listError,
  sidebarOpen,
  onCloseSidebar,
  onNewSession,
  onSelectSession,
  onEditTitleChange,
  onRename,
  onCancelEdit,
  onStartEdit,
  onDelete,
}: ArenaSessionSidebarProps) {
  useEffect(() => {
    if (!sidebarOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (editingId) return;
        onCloseSidebar();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [sidebarOpen, editingId, onCloseSidebar]);

  return (
    <>
      <aside className="sig-workspace-sidebar hidden lg:flex flex-col border-r border-border bg-bg shrink-0 w-64">
        <div className="sig-workspace-sidebar-head p-3 flex items-center gap-2 border-b border-border">
          <span className="sig-workspace-sidebar-label flex-1">SESSION INDEX</span>
          <Button variant="outline" size="sm" className="flex-1 gap-1.5" onClick={onNewSession} disabled={busy}>
            <Plus className="w-4 h-4" /> 新对话
          </Button>
        </div>
        <SessionList
          sessions={sessions}
          activeId={activeId}
          editingId={editingId}
          editTitle={editTitle}
          busy={busy}
          listError={listError}
          onSelect={(id) => onSelectSession(id, false)}
          onEditTitleChange={onEditTitleChange}
          onRename={onRename}
          onCancelEdit={onCancelEdit}
          onStartEdit={onStartEdit}
          onDelete={onDelete}
        />
      </aside>

      {sidebarOpen && (
        <div className="fixed inset-0 z-50 lg:hidden flex">
          <aside
            role="dialog"
            aria-modal="true"
            aria-label="会话列表"
            className="sig-workspace-sidebar flex flex-col border-r border-border bg-bg w-72 max-w-[85vw] shadow-2xl animate-slide-in-left z-10"
          >
            <div className="sig-workspace-sidebar-head p-3 border-b border-border flex items-center justify-between">
              <span className="sig-workspace-sidebar-label">SESSION INDEX</span>
              <button
                type="button"
                onClick={onCloseSidebar}
                className="p-1.5 rounded hover:bg-secondary text-dim"
                aria-label="关闭会话列表"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="flex flex-col flex-1 min-h-0">
              <div className="p-3 flex items-center gap-2 border-b border-border">
                <Button variant="outline" size="sm" className="flex-1 gap-1.5" onClick={onNewSession} disabled={busy}>
                  <Plus className="w-4 h-4" /> 新对话
                </Button>
              </div>
              <SessionList
                sessions={sessions}
                activeId={activeId}
                editingId={editingId}
                editTitle={editTitle}
                busy={busy}
                listError={listError}
                touch
                onSelect={(id) => onSelectSession(id, true)}
                onEditTitleChange={onEditTitleChange}
                onRename={onRename}
                onCancelEdit={onCancelEdit}
                onStartEdit={onStartEdit}
                onDelete={onDelete}
              />
            </div>
          </aside>
          <div className="flex-1" style={{ background: "var(--sig-overlay)" }} onClick={onCloseSidebar} />
        </div>
      )}
    </>
  );
}
