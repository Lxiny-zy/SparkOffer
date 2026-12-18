import { useState, useEffect, useCallback, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { Markdown } from "../components/ChatBubble";
import {
  Library, Trash2, Download, Tag, ChevronDown, ChevronUp,
  Filter, X, Check, Code2, ExternalLink, Search,
} from "lucide-react";
import { toast } from "sonner";
import {
  getAlgorithmCards, deleteAlgorithmCard, updateAlgorithmCard,
  getAlgorithmTags, exportAlgorithmCards,
} from "../api/interview";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import type { AlgorithmCard } from "../types/api";

const DIFFICULTY_MAP: Record<string, { label: string; color: string }> = {
  easy: { label: "Easy", color: "var(--green)" },
  // var(--orange) was never defined — Medium badges rendered uncolored.
  medium: { label: "Medium", color: "var(--warning)" },
  hard: { label: "Hard", color: "var(--red)" },
};

function safeHttpUrl(raw?: string | null): string | null {
  const trimmed = (raw || "").trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

function DifficultyBadge({ difficulty }: { difficulty: string }) {
  const d = DIFFICULTY_MAP[difficulty];
  if (!d) return null;
  return (
    <span
      className="inline-flex items-center text-xs font-semibold px-2 py-0.5 rounded"
      style={{ color: d.color, background: `color-mix(in srgb, ${d.color} 12%, transparent)` }}
    >
      {d.label}
    </span>
  );
}

export default function AlgorithmCollection() {
  const navigate = useNavigate();
  const [items, setItems] = useState<AlgorithmCard[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [difficultyFilter, setDifficultyFilter] = useState("");
  const [tagFilter, setTagFilter] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  // Server-side search runs on the debounced copy — one request per pause
  // instead of one per keystroke.
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [sortBy, setSortBy] = useState("created_at");
  const [allTags, setAllTags] = useState<string[]>([]);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [editingTags, setEditingTags] = useState<string | null>(null);
  const [tagInput, setTagInput] = useState("");
  const [deletingIds, setDeletingIds] = useState<Set<string>>(new Set());
  const [bulkDeleting, setBulkDeleting] = useState(false);
  const [savingTagId, setSavingTagId] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const deletingRef = useRef<Set<string>>(new Set());
  const bulkDeletingRef = useRef(false);
  const savingTagRef = useRef<Set<string>>(new Set());
  const exportingRef = useRef(false);
  const loadGenerationRef = useRef(0);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedQuery(searchQuery), 300);
    return () => window.clearTimeout(t);
  }, [searchQuery]);

  const loadData = useCallback(async () => {
    const generation = ++loadGenerationRef.current;
    setLoading(true);
    try {
      const [cardData, tags] = await Promise.all([
        getAlgorithmCards({
          difficulty: difficultyFilter || undefined,
          tag: tagFilter || undefined,
          search: debouncedQuery || undefined,
          sort_by: sortBy,
        }),
        getAlgorithmTags(),
      ]);
      if (generation === loadGenerationRef.current) {
        setItems(cardData.items);
        setTotal(cardData.total);
        setAllTags(tags);
      }
    } catch (e) {
      console.error("加载算法收藏失败:", e);
    }
    if (generation === loadGenerationRef.current) setLoading(false);
  }, [difficultyFilter, debouncedQuery, sortBy, tagFilter]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleDelete = async (id: string) => {
    if (deletingRef.current.has(id) || bulkDeletingRef.current) return;
    if (!window.confirm("确定删除这张卡片吗？")) return;
    deletingRef.current.add(id);
    setDeletingIds((prev) => new Set(prev).add(id));
    try {
      await deleteAlgorithmCard(id);
      setItems((prev) => prev.filter((it) => it.id !== id));
      setTotal((prev) => prev - 1);
      setSelected((prev) => { const s = new Set(prev); s.delete(id); return s; });
      toast.success("已删除");
    } catch (e: any) {
      toast.error("删除失败: " + (e?.message || "请稍后重试"));
    } finally {
      deletingRef.current.delete(id);
      setDeletingIds((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  };

  const handleBulkDelete = async () => {
    if (bulkDeletingRef.current || selected.size === 0) return;
    if (!window.confirm(`确定删除选中的 ${selected.size} 张卡片吗？`)) return;
    const ids = [...selected];
    bulkDeletingRef.current = true;
    setBulkDeleting(true);
    try {
      // Parallel + per-item outcome: a single failure no longer aborts the batch
      // or silently drops the remaining cards (the old serial for…await did both).
      const results = await Promise.allSettled(ids.map((id) => deleteAlgorithmCard(id)));
      const failedIds = new Set(ids.filter((_, i) => results[i].status === "rejected"));
      const succeeded = ids.length - failedIds.size;
      const targetSet = new Set(ids);
      setItems((prev) => prev.filter((it) => !targetSet.has(it.id) || failedIds.has(it.id)));
      setTotal((prev) => prev - succeeded);
      setSelected(failedIds);
      if (failedIds.size > 0) toast.error(`${failedIds.size} 张删除失败，其余 ${succeeded} 张已删除`);
      else toast.success(`已删除 ${succeeded} 张卡片`);
    } finally {
      bulkDeletingRef.current = false;
      setBulkDeleting(false);
    }
  };

  const handleExport = async (format: string, ids?: string[] | null) => {
    if (exportingRef.current) return;
    exportingRef.current = true;
    setExporting(true);
    try {
      const res = await exportAlgorithmCards(format, ids, difficultyFilter || undefined);
      const blob = await res.blob();
      const ext = format === "json" ? "json" : "md";
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `sparkoffer-algorithm.${ext}`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e: any) {
      toast.error("导出失败: " + (e?.message || "请稍后重试"));
    } finally {
      exportingRef.current = false;
      setExporting(false);
    }
  };

  const handleSaveTags = async (id: string) => {
    if (savingTagRef.current.has(id)) return;
    const tags = tagInput.split(/[,，\s]+/).filter(Boolean);
    savingTagRef.current.add(id);
    setSavingTagId(id);
    try {
      await updateAlgorithmCard(id, { tags });
      setItems((prev) => prev.map((it) => it.id === id ? { ...it, tags } : it));
      setEditingTags(null);
      setTagInput("");
      void loadData();
    } catch (e: any) {
      toast.error("更新标签失败: " + (e?.message || "请稍后重试"));
    } finally {
      savingTagRef.current.delete(id);
      setSavingTagId((cur) => (cur === id ? null : cur));
    }
  };

  const handleReopen = (item: AlgorithmCard) => {
    navigate("/algorithm", {
      state: {
        problemText: item.problem_text,
        sourceUrl: item.source_url,
        language: item.language,
        // Restore the full saved session so re-opening shows the original
        // solve + chat flow (read-only review), not just the problem text.
        solution: item.solution,
        conversationHistory: item.conversation_history || [],
      },
    });
  };

  const toggleExpand = (id: string) => setExpanded((p) => ({ ...p, [id]: !p[id] }));
  const toggleSelect = (id: string) => {
    setSelected((prev) => {
      const s = new Set(prev);
      if (s.has(id)) s.delete(id);
      else s.add(id);
      return s;
    });
  };

  return (
    <div className="sig-page flex-1 overflow-y-auto min-h-0 px-3.5 py-4 pb-[max(2.5rem,calc(env(safe-area-inset-bottom,0px)+1.5rem))] md:px-6 md:py-10 max-w-4xl mx-auto w-full">
      {/* Header */}
      <div className="mb-4 md:mb-8 animate-fade-in">
        <div className="sig-kicker mb-2">// 算法收藏 / ALGORITHMS</div>
        <div className="flex items-center justify-between gap-2 flex-wrap mb-1">
          <div className="flex items-center gap-2">
            <Library size={20} className="text-[color:var(--sig-accent)] shrink-0" />
            <h1 className="sig-display text-2xl md:text-[28px]">算法收藏<span className="sig-accent-c">.</span></h1>
            <Badge variant="secondary" className="ml-1 sm:ml-2">{total} 题</Badge>
          </div>
          <Button variant="outline" size="sm" className="shrink-0" onClick={() => navigate("/algorithm")}>
            <Code2 size={14} /> 去解题
          </Button>
        </div>
        <p className="text-sm text-dim">保存的算法题解答，方便复习回顾</p>
      </div>

      {/* Filters & Actions */}
      <div className="flex flex-wrap items-center gap-2 mb-6">
        <div className="hidden sm:flex items-center gap-1.5 text-sm text-dim">
          <Filter size={14} />
        </div>
        <select
          aria-label="按难度筛选"
          className="sig-field h-9 px-2 py-1 text-base sm:text-sm flex-1 min-w-[calc(33.333%-0.35rem)] max-w-full truncate sm:flex-none sm:min-w-0 sm:w-auto"
          value={difficultyFilter}
          onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setDifficultyFilter(e.target.value)}
        >
          <option value="">全部难度</option>
          <option value="easy">Easy</option>
          <option value="medium">Medium</option>
          <option value="hard">Hard</option>
        </select>
        <select
          aria-label="按标签筛选"
          className="sig-field h-9 px-2 py-1 text-base sm:text-sm flex-1 min-w-[calc(33.333%-0.35rem)] max-w-full truncate sm:flex-none sm:min-w-0 sm:w-auto"
          value={tagFilter}
          onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setTagFilter(e.target.value)}
        >
          <option value="">全部标签</option>
          {allTags.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
        <select
          aria-label="排序方式"
          className="sig-field h-9 px-2 py-1 text-base sm:text-sm flex-1 min-w-[calc(33.333%-0.35rem)] max-w-full truncate sm:flex-none sm:min-w-0 sm:w-auto"
          value={sortBy}
          onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setSortBy(e.target.value)}
        >
          <option value="created_at">按时间</option>
          <option value="difficulty">按难度</option>
          <option value="title">按标题</option>
        </select>
        <div className="relative basis-full sm:basis-auto sm:flex-1 sm:min-w-[160px]">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-dim" />
          <Input
            placeholder="搜索题目..."
            className="pl-8 h-9 sm:h-8 text-base sm:text-sm"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
        </div>

        {selected.size > 0 && (
          <>
            <Button variant="destructive" size="sm" onClick={() => void handleBulkDelete()} disabled={bulkDeleting}>
              <Trash2 size={13} /> {bulkDeleting ? "删除中..." : `删除选中 (${selected.size})`}
            </Button>
            <Button variant="outline" size="sm" onClick={() => void handleExport("json", [...selected])} disabled={exporting || bulkDeleting}>
              <Download size={13} /> 导出选中
            </Button>
          </>
        )}
        <Button variant="outline" size="sm" onClick={() => void handleExport("json")} disabled={exporting}>
          <Download size={13} /> JSON
        </Button>
        <Button variant="outline" size="sm" onClick={() => void handleExport("markdown")} disabled={exporting}>
          <Download size={13} /> Markdown
        </Button>
      </div>

      {/* Cards */}
      {loading ? (
        <div className="flex flex-col gap-4">
          {[1, 2, 3].map((i) => <Skeleton key={i} className="h-32 rounded-[6px]" />)}
        </div>
      ) : items.length === 0 ? (
        <div className="text-center py-20 text-dim">
          <Library size={40} className="mx-auto mb-3 opacity-30" />
          <div className="text-lg font-medium mb-1">还没有收藏的算法题</div>
          <div className="text-sm mb-4">在算法解题页面完成解答后点击「保存到收藏」</div>
          <Button variant="outline" onClick={() => navigate("/algorithm")}>
            <Code2 size={14} /> 去解题
          </Button>
        </div>
      ) : (
        <div className="flex flex-col gap-4 stagger-children">
          {items.map((item) => (
            <Card key={item.id} className={`animate-fade-in transition-all ${selected.has(item.id) ? "ring-2 ring-primary" : ""}`}>
              <CardContent className="p-4 md:p-5">
                {/* Header */}
                <div className="flex items-start gap-2.5 sm:gap-3">
                  <input
                    type="checkbox"
                    aria-label={`选择 ${item.title}`}
                    className="mt-1.5 h-4 w-4 shrink-0 accent-primary"
                    checked={selected.has(item.id)}
                    onChange={() => toggleSelect(item.id)}
                  />
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 mb-1.5 flex-wrap">
                      <DifficultyBadge difficulty={item.difficulty} />
                      <Badge variant="secondary" className="text-xs">{item.language || "python"}</Badge>
                      {(() => {
                        const safeUrl = safeHttpUrl(item.source_url);
                        return safeUrl ? (
                          <a href={safeUrl} target="_blank" rel="noopener noreferrer"
                             className="text-dim hover:text-primary transition-colors">
                            <ExternalLink size={12} />
                          </a>
                        ) : null;
                      })()}
                    </div>
                    <div
                      className="text-[15px] font-medium leading-relaxed break-words cursor-pointer hover:text-primary transition-colors"
                      onClick={() => toggleExpand(item.id)}
                    >
                      {item.title}
                    </div>
                    {/* Tags */}
                    <div className="flex items-center gap-1.5 mt-2 flex-wrap">
                      {editingTags === item.id ? (
                        <div className="flex items-center gap-1.5 sm:gap-2 w-full">
                          <Input
                            aria-label="编辑标签"
                            className="h-8 sm:h-7 text-base sm:text-xs flex-1 min-w-0"
                            placeholder="输入标签，逗号分隔"
                            value={tagInput}
                            disabled={savingTagId === item.id}
                            onChange={(e) => setTagInput(e.target.value)}
                            onKeyDown={(e) => e.key === "Enter" && !e.nativeEvent.isComposing && void handleSaveTags(item.id)}
                          />
                          <Button variant="ghost" size="sm" className="h-8 w-8 p-0 sm:h-7 sm:w-auto sm:px-2 shrink-0" aria-label="保存标签" disabled={savingTagId === item.id} onClick={() => void handleSaveTags(item.id)}>
                            <Check size={12} />
                          </Button>
                          <Button variant="ghost" size="sm" className="h-8 w-8 p-0 sm:h-7 sm:w-auto sm:px-2 shrink-0" aria-label="取消编辑标签" disabled={savingTagId === item.id} onClick={() => { setEditingTags(null); setTagInput(""); }}>
                            <X size={12} />
                          </Button>
                        </div>
                      ) : (
                        <>
                          {item.tags.map((t) => (
                            <Badge key={t} variant="outline" className="text-xs">{t}</Badge>
                          ))}
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-label={`编辑 ${item.title} 的标签`}
                            className="h-7 px-1.5 sm:h-6 text-dim"
                            onClick={() => { setEditingTags(item.id); setTagInput(item.tags.join(", ")); }}
                          >
                            <Tag size={11} />
                          </Button>
                        </>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-0.5 sm:gap-1 shrink-0">
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={expanded[item.id] ? "收起详情" : "展开详情"}
                      aria-expanded={!!expanded[item.id]}
                      className="h-8 w-8 p-0 sm:h-7 sm:w-auto sm:px-2 text-dim"
                      onClick={() => toggleExpand(item.id)}
                    >
                      {expanded[item.id] ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={`删除 ${item.title}`}
                      className="h-8 w-8 p-0 sm:h-7 sm:w-auto sm:px-2 text-dim hover:text-[color:var(--sig-danger)]"
                      disabled={deletingIds.has(item.id) || bulkDeleting}
                      onClick={() => void handleDelete(item.id)}
                    >
                      <Trash2 size={13} />
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={`导出 ${item.title}`}
                      className="h-8 w-8 p-0 sm:h-7 sm:w-auto sm:px-2 text-dim"
                      disabled={exporting || deletingIds.has(item.id)}
                      onClick={() => void handleExport("markdown", [item.id])}
                    >
                      <Download size={13} />
                    </Button>
                  </div>
                </div>

                {/* Expanded Content */}
                {expanded[item.id] && (
                  <div className="mt-4 pt-3 border-t border-border space-y-3 animate-fade-in">
                    {item.problem_text && (
                      <div>
                        <div className="text-xs font-semibold text-dim mb-1">题目描述</div>
                        <div className="bg-secondary rounded-[6px] px-3 py-2.5 text-sm leading-relaxed whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
                          {item.problem_text}
                        </div>
                      </div>
                    )}
                    {item.solution && (
                      <div>
                        <div className="text-xs font-semibold text-dim mb-1">解答</div>
                        <div className="md-content bg-secondary rounded-[6px] px-3.5 py-3 text-sm leading-[1.8]">
                          <Markdown>{item.solution}</Markdown>
                        </div>
                      </div>
                    )}
                    {item.conversation_history && item.conversation_history.length > 0 && (
                      <div>
                        <div className="text-xs font-semibold text-dim mb-1">
                          对话记录 ({item.conversation_history.length} 条)
                        </div>
                        <div className="bg-secondary rounded-[6px] px-3 py-2.5 space-y-2 max-h-[300px] overflow-y-auto">
                          {item.conversation_history.map((msg, i) => (
                            <div key={i} className="text-sm break-words [overflow-wrap:anywhere]">
                              <span className={`font-medium ${msg.role === "user" ? "text-primary" : "text-text"}`}>
                                {msg.role === "user" ? "你: " : "AI: "}
                              </span>
                              <span className="text-text leading-relaxed">{msg.content.slice(0, 200)}{msg.content.length > 200 ? "..." : ""}</span>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                    {item.note && (
                      <div>
                        <div className="text-xs font-semibold text-dim mb-1">笔记</div>
                        <div className="text-sm leading-relaxed text-text whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{item.note}</div>
                      </div>
                    )}
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="text-xs text-dim">
                        保存于 {new Date(item.created_at).toLocaleString("zh-CN")}
                      </div>
                      <Button variant="outline" size="sm" onClick={() => handleReopen(item)}>
                        <Code2 size={12} /> 重新打开解题
                      </Button>
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
