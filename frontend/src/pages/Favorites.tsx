import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { toast } from "sonner";
import { Markdown } from "../components/ChatBubble";
import { VectorEmojiText } from "../components/VectorEmoji";
import {
  Star, Trash2, Download, Tag, ChevronDown,
  Filter, X, Check, Search,
} from "lucide-react";
import {
  getFavorites, deleteFavorite, updateFavorite,
  getFavoriteTags, exportFavorites,
  getTopics, extractTopicNameMap, resolveTopicDisplayName,
} from "../api/interview";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ScorePill } from "@/components/ScorePill";
import type { Favorite } from "../types/api";

export default function Favorites() {
  const [items, setItems] = useState<Favorite[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [topicFilter, setTopicFilter] = useState("");
  const [tagFilter, setTagFilter] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [sortBy, setSortBy] = useState("created_at");
  const [allTags, setAllTags] = useState<string[]>([]);
  const [allTopics, setAllTopics] = useState<string[]>([]);
  const [topicNames, setTopicNames] = useState<Record<string, string>>({});
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [openedOnce, setOpenedOnce] = useState<Record<string, boolean>>({});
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

  const loadData = useCallback(async () => {
    const generation = ++loadGenerationRef.current;
    setLoading(true);
    try {
      const [favData, tags] = await Promise.all([
        getFavorites({ topic: topicFilter || undefined, tag: tagFilter || undefined, sort_by: sortBy }),
        getFavoriteTags(),
      ]);
      if (generation === loadGenerationRef.current) {
        setItems(favData.items);
        setTotal(favData.total);
        setAllTags(tags);
        const seenTopics = favData.items
          .map((it: Favorite) => it.topic)
          .filter((t): t is string => Boolean(t));
        if (seenTopics.length > 0) {
          setAllTopics((prev) => [...new Set([...prev, ...seenTopics])]);
        }
      }
    } catch (e) {
      console.error("加载收藏失败:", e);
    }
    if (generation === loadGenerationRef.current) setLoading(false);
  }, [sortBy, tagFilter, topicFilter]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    let active = true;
    getTopics()
      .then((raw) => {
        if (active) setTopicNames(extractTopicNameMap(raw));
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const handleDelete = async (id: string) => {
    if (deletingRef.current.has(id) || bulkDeletingRef.current) return;
    if (!confirm("确定删除这条收藏？")) return;
    deletingRef.current.add(id);
    setDeletingIds((prev) => new Set(prev).add(id));
    try {
      await deleteFavorite(id);
      setItems((prev) => prev.filter((it) => it.id !== id));
      setTotal((prev) => prev - 1);
      setSelected((prev) => { const s = new Set(prev); s.delete(id); return s; });
      toast.success("已删除");
    } catch (e: any) {
      toast.error("删除失败: " + (e?.message || e));
    } finally {
      deletingRef.current.delete(id);
      setDeletingIds((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  };

  const topics = useMemo(() => {
    const set = new Set(allTopics);
    if (topicFilter) set.add(topicFilter);
    return [...set];
  }, [allTopics, topicFilter]);

  const filteredItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return items;
    return items.filter((it) => {
      const displayTopic = resolveTopicDisplayName(it.topic, (it as any).topic_name, topicNames).toLowerCase();
      return (
        it.question.toLowerCase().includes(q) ||
        (it.user_answer ?? "").toLowerCase().includes(q) ||
        (it.reference_answer ?? "").toLowerCase().includes(q) ||
        (it.topic ?? "").toLowerCase().includes(q) ||
        displayTopic.includes(q) ||
        it.tags.some((t) => t.toLowerCase().includes(q))
      );
    });
  }, [items, searchQuery, topicNames]);

  const visibleSelectedIds = useMemo(
    () => filteredItems.filter((it) => selected.has(it.id)).map((it) => it.id),
    [filteredItems, selected],
  );

  const handleBulkDelete = async () => {
    if (bulkDeletingRef.current || visibleSelectedIds.length === 0) return;
    if (!confirm(`确定删除选中的 ${visibleSelectedIds.length} 条收藏？`)) return;
    const ids = [...visibleSelectedIds];
    bulkDeletingRef.current = true;
    setBulkDeleting(true);
    try {
      // Delete each independently so one failure doesn't leave the UI showing rows
      // that were actually deleted; only prune the ones that succeeded.
      const results = await Promise.allSettled(
        ids.map((id) => deleteFavorite(id).then(() => id)),
      );
      const deleted = new Set(
        results.filter((r) => r.status === "fulfilled").map((r) => (r as PromiseFulfilledResult<string>).value),
      );
      if (deleted.size) {
        setItems((prev) => prev.filter((it) => !deleted.has(it.id)));
        setTotal((prev) => prev - deleted.size);
        setSelected((prev) => new Set([...prev].filter((id) => !deleted.has(id))));
      }
      if (deleted.size < ids.length) {
        toast.error(`有 ${ids.length - deleted.size} 条删除失败，请重试。`);
      } else {
        toast.success(`已删除 ${deleted.size} 条收藏`);
      }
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
      const res = await exportFavorites(format, ids, topicFilter || undefined);
      const blob = await res.blob();
      const ext = format === "json" ? "json" : "md";
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `sparkoffer-favorites.${ext}`;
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
      await updateFavorite(id, { tags });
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

  const toggleExpand = (id: string) => {
    const willOpen = !expanded[id];
    setExpanded((p) => ({ ...p, [id]: !p[id] }));
    if (willOpen) {
      setOpenedOnce((prev) => (prev[id] ? prev : { ...prev, [id]: true }));
    }
  };

  const toggleSelect = (id: string) => {
    setSelected((prev) => {
      const s = new Set(prev);
      if (s.has(id)) s.delete(id);
      else s.add(id);
      return s;
    });
  };

  const allVisibleSelected =
    filteredItems.length > 0 && filteredItems.every((it) => selected.has(it.id));

  const toggleSelectAll = () => {
    if (allVisibleSelected) {
      setSelected((prev) => {
        const next = new Set(prev);
        for (const it of filteredItems) next.delete(it.id);
        return next;
      });
    } else {
      setSelected((prev) => {
        const next = new Set(prev);
        for (const it of filteredItems) next.add(it.id);
        return next;
      });
    }
  };

  const hasFilters = Boolean(topicFilter || tagFilter || searchQuery.trim());

  return (
    <div className="sig-page flex-1 overflow-y-auto min-h-0 px-4 py-5 pb-24 md:px-6 md:py-10 max-w-4xl mx-auto w-full">
      <div className="mb-8 animate-fade-in">
        <div className="sig-kicker mb-2">// 收藏夹 / FAVORITES</div>
        <div className="flex items-center gap-2 mb-1">
          <Star size={20} className="text-orange fill-orange" />
          <h1 className="sig-display text-2xl md:text-[28px]">宝藏夹<span className="sig-accent-c">.</span></h1>
          <Badge variant="secondary" className="ml-2">{total} 题</Badge>
        </div>
        <p className="text-sm text-dim">收藏的面试题目，支持标签管理和导出</p>
      </div>

      {/* Filters & Actions */}
      <div className="flex flex-wrap items-center gap-2 mb-6">
        <div className="hidden sm:flex items-center gap-1.5 text-sm text-dim shrink-0">
          <Filter size={14} />
        </div>
        <div className="w-full sm:w-auto flex flex-wrap items-center gap-2 sm:flex-1 min-w-0">
          <div className="relative w-full sm:w-48">
            <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-dim" />
            <Input
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="搜索题目、答案或标签..."
              aria-label="搜索收藏题目"
              className={cn("h-9 sm:h-8 pl-8 text-xs", searchQuery && "pr-7")}
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                aria-label="清空搜索"
                title="清空搜索"
                className="absolute right-1.5 top-1/2 -translate-y-1/2 p-1 rounded text-dim hover:text-text cursor-pointer"
              >
                <X size={12} />
              </button>
            )}
          </div>
          <div className="grid grid-cols-3 gap-1.5 w-full sm:w-auto sm:contents">
            <select
              aria-label="按领域筛选"
              className="sig-field w-full sm:w-auto px-2 py-1 h-9 sm:h-8 text-base sm:text-sm min-w-0"
              value={topicFilter}
              onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setTopicFilter(e.target.value)}
            >
              <option value="">全部领域</option>
              {topics.map((t) => (
                <option key={t} value={t}>
                  {resolveTopicDisplayName(t, undefined, topicNames)}
                </option>
              ))}
            </select>
            <select
              aria-label="按标签筛选"
              className="sig-field w-full sm:w-auto px-2 py-1 h-9 sm:h-8 text-base sm:text-sm min-w-0"
              value={tagFilter}
              onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setTagFilter(e.target.value)}
            >
              <option value="">全部标签</option>
              {allTags.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
            <select
              aria-label="排序方式"
              className="sig-field w-full sm:w-auto px-2 py-1 h-9 sm:h-8 text-base sm:text-sm min-w-0"
              value={sortBy}
              onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setSortBy(e.target.value)}
            >
              <option value="created_at">按时间</option>
              <option value="score">按分数</option>
              <option value="topic">按领域</option>
            </select>
          </div>
          {filteredItems.length > 0 && (
            <Button variant="outline" size="sm" className="h-8 text-xs" onClick={toggleSelectAll}>
              {allVisibleSelected ? "取消全选" : "全选"}
            </Button>
          )}
        </div>

        {visibleSelectedIds.length > 0 && (
          <>
            <Button variant="destructive" size="sm" onClick={() => void handleBulkDelete()} disabled={bulkDeleting}>
              <Trash2 size={13} /> {bulkDeleting ? "删除中..." : `删除选中 (${visibleSelectedIds.length})`}
            </Button>
            <Button variant="outline" size="sm" onClick={() => void handleExport("json", visibleSelectedIds)} disabled={exporting || bulkDeleting}>
              <Download size={13} /> 导出选中
            </Button>
          </>
        )}
        <Button variant="outline" size="sm" onClick={() => void handleExport("json")} disabled={exporting}>
          <Download size={13} /> JSON
        </Button>
        <Button variant="outline" size="sm" onClick={() => void handleExport("markdown")} disabled={exporting}>
          <Download size={13} /> MD
        </Button>
      </div>

      {/* Cards */}
      {loading ? (
        <div className="flex flex-col gap-4">
          {[1, 2, 3].map((i) => <Skeleton key={i} className="h-32 rounded-[6px]" />)}
        </div>
      ) : filteredItems.length === 0 ? (
        <div className="text-center py-20 text-dim">
          <Star size={40} className="mx-auto mb-3 opacity-30" />
          <div className="text-lg font-medium mb-1">
            {hasFilters ? "没有匹配当前筛选条件的收藏题目" : "还没有收藏的题目"}
          </div>
          <div className="text-sm mb-4">
            {hasFilters ? "试试清空搜索关键词或切换筛选条件" : "在训练复盘页面点击「收藏」按钮添加题目"}
          </div>
          {hasFilters && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setTopicFilter("");
                setTagFilter("");
                setSearchQuery("");
              }}
            >
              重置筛选
            </Button>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-4 stagger-children">
          {filteredItems.map((item) => {
            const isOpen = Boolean(expanded[item.id]);
            const shortDate = item.created_at?.slice(0, 10);
            return (
              <Card key={item.id} className={cn("transition-all", selected.has(item.id) && "ring-2 ring-primary")}>
                <CardContent className="p-4 md:p-5">
                  {/* Header */}
                  <div className="flex items-start gap-2.5 sm:gap-3">
                    <input
                      type="checkbox"
                      aria-label={`选择收藏题目：${item.question.slice(0, 24)}`}
                      className="w-4 h-4 mt-1 shrink-0 accent-primary cursor-pointer"
                      checked={selected.has(item.id)}
                      onChange={() => toggleSelect(item.id)}
                    />
                    <div className="flex-1 min-w-0 flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3">
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2 mb-1.5 flex-wrap">
                          {item.topic && (
                            <Badge variant="secondary">
                              {resolveTopicDisplayName(item.topic, (item as any).topic_name, topicNames)}
                            </Badge>
                          )}
                          {item.difficulty && <Badge variant="outline">难度 {item.difficulty}</Badge>}
                          {item.score != null && <ScorePill score={item.score} />}
                          {item.user_answer && (
                            <span className="sig-badge text-[10px]">含回答</span>
                          )}
                          {item.reference_answer && (
                            <span className="sig-badge sig-badge-info text-[10px]">含参考答案</span>
                          )}
                          {shortDate && (
                            <span className="text-[11px] text-dim font-mono tabular-nums ml-auto">{shortDate}</span>
                          )}
                        </div>
                        <div
                          role="button"
                          tabIndex={0}
                          aria-expanded={isOpen}
                          className="text-[15px] font-medium leading-relaxed cursor-pointer hover:text-primary transition-colors break-words"
                          onClick={() => toggleExpand(item.id)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              toggleExpand(item.id);
                            }
                          }}
                        >
                          <VectorEmojiText text={item.question} />
                        </div>
                        {/* Tags */}
                        <div className="flex items-center gap-1.5 mt-2 flex-wrap">
                          {editingTags === item.id ? (
                            <div className="flex items-center gap-2 w-full">
                              <Input
                                aria-label="编辑标签，逗号分隔"
                                className="h-7 text-xs flex-1"
                                placeholder="输入标签，逗号分隔"
                                value={tagInput}
                                disabled={savingTagId === item.id}
                                onChange={(e) => setTagInput(e.target.value)}
                                onKeyDown={(e) => e.key === "Enter" && !e.nativeEvent.isComposing && void handleSaveTags(item.id)}
                              />
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 px-2"
                                title="保存标签"
                                aria-label="保存标签"
                                disabled={savingTagId === item.id}
                                onClick={() => void handleSaveTags(item.id)}
                              >
                                <Check size={12} />
                              </Button>
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 px-2"
                                title="取消编辑标签"
                                aria-label="取消编辑标签"
                                disabled={savingTagId === item.id}
                                onClick={() => { setEditingTags(null); setTagInput(""); }}
                              >
                                <X size={12} />
                              </Button>
                            </div>
                          ) : (
                            <>
                              {item.tags.map((t) => (
                                <button
                                  key={t}
                                  type="button"
                                  title={tagFilter === t ? `取消按「${t}」筛选` : `按「${t}」筛选`}
                                  onClick={() => setTagFilter(tagFilter === t ? "" : t)}
                                  className="cursor-pointer"
                                >
                                  <Badge
                                    variant="outline"
                                    className={cn(
                                      "text-xs transition-colors hover:border-primary/50 hover:text-primary",
                                      tagFilter === t && "bg-primary/15 border-primary/50 text-primary",
                                    )}
                                  >
                                    {t}
                                  </Badge>
                                </button>
                              ))}
                              <Button
                                variant="ghost"
                                size="sm"
                                title="编辑标签"
                                aria-label="编辑标签"
                                className="h-6 px-1.5 text-dim"
                                onClick={() => { setEditingTags(item.id); setTagInput(item.tags.join(", ")); }}
                              >
                                <Tag size={11} />
                              </Button>
                            </>
                          )}
                        </div>
                      </div>
                      <div className="flex items-center justify-end gap-1 shrink-0 self-end sm:self-start pt-1 border-t border-border/50 w-full sm:w-auto sm:pt-0 sm:border-t-0">
                        <Button
                          variant="ghost"
                          size="sm"
                          title={isOpen ? "收起详情" : "展开详情"}
                          aria-label={isOpen ? "收起详情" : "展开详情"}
                          aria-expanded={isOpen}
                          className="h-8 sm:h-7 px-2 text-dim"
                          onClick={() => toggleExpand(item.id)}
                        >
                          <ChevronDown
                            size={14}
                            className={cn("transition-transform duration-200", isOpen && "rotate-180")}
                          />
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          title="删除收藏"
                          aria-label="删除收藏"
                          className="h-8 sm:h-7 px-2 text-dim hover:text-[color:var(--sig-danger)]"
                          disabled={deletingIds.has(item.id) || bulkDeleting}
                          onClick={() => void handleDelete(item.id)}
                        >
                          <Trash2 size={13} />
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          title="导出为 Markdown"
                          aria-label="导出为 Markdown"
                          className="h-8 sm:h-7 px-2 text-dim"
                          disabled={exporting || deletingIds.has(item.id)}
                          onClick={() => void handleExport("markdown", [item.id])}
                        >
                          <Download size={13} />
                        </Button>
                      </div>
                    </div>
                  </div>

                  {/* Expanded Content (smooth CSS grid collapse) */}
                  <div
                    className="sig-collapse-grid"
                    data-open={isOpen}
                    inert={!isOpen || undefined}
                    aria-hidden={!isOpen}
                  >
                    <div>
                      <div className="mt-4 pt-3 border-t border-border space-y-3">
                        {item.user_answer && (
                          <div>
                            <div className="text-xs font-semibold text-dim mb-1">我的回答</div>
                            <div className="bg-secondary rounded-[6px] px-3 py-2.5 text-sm leading-relaxed whitespace-pre-wrap">
                              <VectorEmojiText text={item.user_answer} />
                            </div>
                          </div>
                        )}
                        {item.reference_answer && (
                          <div>
                            <div className="text-xs font-semibold text-dim mb-1">参考答案</div>
                            <div className="md-content overflow-x-auto bg-secondary rounded-[6px] px-3.5 py-3 text-sm leading-[1.8]">
                              {(isOpen || openedOnce[item.id]) && <Markdown>{item.reference_answer}</Markdown>}
                            </div>
                          </div>
                        )}
                        {item.assessment && (
                          <div>
                            <div className="text-xs font-semibold text-dim mb-1">点评</div>
                            <div className="text-sm leading-relaxed text-text">
                              <VectorEmojiText text={item.assessment} />
                            </div>
                          </div>
                        )}
                        <div className="text-xs text-dim font-mono">
                          收藏于 {new Date(item.created_at).toLocaleString("zh-CN")}
                        </div>
                      </div>
                    </div>
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
