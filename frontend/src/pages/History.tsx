import React, { useState, useEffect, useCallback, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { X, Clock, MessageSquare, RotateCcw, ChevronRight, History as HistoryIcon, ArrowRight, AlertTriangle, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { getHistory, deleteSession, getInterviewTopics } from "../api/interview";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ScorePill } from "@/components/ScorePill";
import { VectorEmojiText } from "@/components/VectorEmoji";
import { getModeBadge } from "@/lib/badge-presets";

const PAGE_SIZE = 15;

const FILTER_OPTIONS = [
  { key: "all", label: "全部" },
  { key: "resume", label: "简历面试" },
  { key: "topic_drill", label: "专项训练" },
  { key: "jd_prep", label: "JD 备面" },
  { key: "recording", label: "录音复盘" },
];

const MODE_BORDER_CLASS: Record<string, string> = {
  resume: "border-l-primary",
  topic_drill: "border-l-green",
  jd_prep: "border-l-info",
  job_prep: "border-l-info",
  recording: "border-l-orange",
};

export default function History() {
  const navigate = useNavigate();
  const [sessions, setSessions] = useState<any[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [modeFilter, setModeFilter] = useState("all");
  const [topicFilter, setTopicFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState<"completed" | "in_progress">("completed");
  const [topics, setTopics] = useState<{ key: string; name: string }[]>([]);
  const [deletingIds, setDeletingIds] = useState<Set<string>>(new Set());
  const deletingRef = useRef<Set<string>>(new Set());
  const filterGenerationRef = useRef(0);

  useEffect(() => { getInterviewTopics().then(setTopics).catch(() => {}); }, []);

  // sessions.length intentionally NOT in deps — that would refetch every time
  // setSessions runs and re-create the callback. Loaders pass their own offset.
  const fetchSessions = useCallback((reset: boolean, currentLen = 0) => {
    const generation = reset ? ++filterGenerationRef.current : filterGenerationRef.current;
    const offset = reset ? 0 : currentLen;
    const setter = reset ? setLoading : setLoadingMore;
    setter(true);
    if (reset) setLoadError(null);
    const mode = modeFilter === "all" ? null : modeFilter;
    const topic = topicFilter === "all" ? null : topicFilter;
    getHistory(PAGE_SIZE, offset, mode, topic, statusFilter)
      .then((data: any) => {
        if (generation !== filterGenerationRef.current) return;
        setLoadError(null);
        setSessions((prev) => (reset ? data.items : [...prev, ...data.items]));
        setTotal(data.total);
      })
      .catch((err: unknown) => {
        if (generation !== filterGenerationRef.current) return;
        const msg = err instanceof Error && err.message ? err.message : "加载训练历史失败";
        if (reset) {
          setLoadError(msg);
        } else {
          toast.error(`加载更多失败: ${msg}`);
        }
      })
      .finally(() => {
        if (generation === filterGenerationRef.current) setter(false);
      });
  }, [modeFilter, topicFilter, statusFilter]);

  useEffect(() => {
    fetchSessions(true);
  }, [fetchSessions]);

  const handleModeChange = (mode: string) => {
    // Topic dropdown is hidden for both of these modes — clear the filter so a
    // stale selection doesn't silently constrain the query.
    if (mode === "resume" || mode === "jd_prep") setTopicFilter("all");
    setModeFilter(mode);
  };

  const handleDelete = async (e: React.MouseEvent, sessionId: string) => {
    e.stopPropagation();
    if (deletingRef.current.has(sessionId)) return;
    if (!window.confirm("确定要删除这条记录吗？")) return;
    deletingRef.current.add(sessionId);
    setDeletingIds((prev) => new Set(prev).add(sessionId));
    try {
      await deleteSession(sessionId);
      setSessions((prev) => prev.filter((s) => s.session_id !== sessionId));
      setTotal((prev) => prev - 1);
      toast.success("记录已删除");
    } catch (err: any) {
      toast.error("删除失败: " + err.message);
    } finally {
      deletingRef.current.delete(sessionId);
      setDeletingIds((prev) => {
        const next = new Set(prev);
        next.delete(sessionId);
        return next;
      });
    }
  };

  const hasFilters = modeFilter !== "all" || topicFilter !== "all";

  const resetFilters = () => {
    setModeFilter("all");
    setTopicFilter("all");
    setStatusFilter("completed");
  };

  return (
    <div className="sig-page flex-1 overflow-y-auto min-h-0 px-4 py-5 pb-24 md:px-6 md:py-10 max-w-3xl mx-auto w-full">
      <div className="mb-5 animate-fade-in">
        <div className="sig-kicker mb-2">// 历史记录 / HISTORY</div>
        <div className="flex items-baseline justify-between">
          <h1 className="sig-display text-2xl md:text-[28px]">训练历史<span className="sig-accent-c">.</span></h1>
          <div className="sig-num text-sm text-dim">共 {total} 条</div>
        </div>
      </div>

      <div className="flex items-center gap-1 mb-4 p-1 rounded-[6px] w-fit border border-border bg-card">
        {([
          { key: "completed", label: "已完成" },
          { key: "in_progress", label: "进行中" },
        ] as const).map((opt) => {
          const active = statusFilter === opt.key;
          return (
            <button
              key={opt.key}
              type="button"
              onClick={() => setStatusFilter(opt.key)}
              className={cn(
                "px-4 py-1.5 rounded-[4px] text-[12px] font-medium transition-all duration-200 cursor-pointer",
                active
                  ? "bg-primary text-primary-foreground"
                  : "text-dim hover:text-text"
              )}
            >
              {opt.label}
            </button>
          );
        })}
      </div>

      <div className="flex items-center gap-2 mb-5 flex-wrap animate-fade-in-up">
        {FILTER_OPTIONS.map((m) => {
          const active = modeFilter === m.key;
          return (
            <button
              key={m.key}
              type="button"
              onClick={() => handleModeChange(m.key)}
              className={cn(
                "px-3.5 py-1.5 rounded-[6px] text-[12px] font-medium transition-all duration-200 border cursor-pointer",
                active
                  ? "bg-primary/10 border-primary text-primary"
                  : "text-dim border-border hover:text-text hover:border-border/80 hover:-translate-y-px"
              )}
            >
              {m.label}
            </button>
          );
        })}

        {modeFilter !== "resume" && modeFilter !== "jd_prep" && topics.length > 0 && (
          <>
            <div className="hidden sm:block w-px h-5 mx-1 bg-border" />
            <select
              aria-label="按知识领域筛选"
              className="sig-field py-1 px-2.5 h-9 sm:h-8 w-full sm:w-auto text-base sm:text-[12px] cursor-pointer"
              value={topicFilter}
              onChange={(e) => setTopicFilter(e.target.value)}
            >
              <option value="all">全部领域</option>
              {topics.map((t) => <option key={t.key} value={t.key}>{t.name}</option>)}
            </select>
          </>
        )}
      </div>

      {loading ? (
        <div className="flex flex-col gap-2.5" aria-busy="true" aria-label="正在加载训练历史">
          {[...Array(5)].map((_, i) => <Skeleton key={i} className="h-[74px] w-full rounded-[6px]" />)}
        </div>
      ) : loadError && sessions.length === 0 ? (
        <Card interactive={false} className="animate-fade-in">
          <CardContent className="py-10 px-6 text-center flex flex-col items-center gap-3">
            <div className="flex items-center gap-2 text-sm font-medium" style={{ color: "var(--sig-danger)" }}>
              <AlertTriangle size={16} />
              <span>训练历史加载失败</span>
            </div>
            <p className="text-xs text-dim max-w-md break-words">{loadError}</p>
            <Button variant="outline" size="sm" className="gap-1.5" onClick={() => fetchSessions(true)}>
              <RefreshCw size={13} /> 重试
            </Button>
          </CardContent>
        </Card>
      ) : sessions.length === 0 ? (
        <Card interactive={false} className="border-dashed animate-fade-in">
          <CardContent className="py-12 px-6 text-center flex flex-col items-center gap-3">
            <div className="w-10 h-10 rounded-[6px] bg-secondary text-dim flex items-center justify-center">
              <HistoryIcon size={18} />
            </div>
            <div>
              <div className="text-sm font-medium text-text">
                {hasFilters
                  ? "没有匹配当前筛选条件的训练记录"
                  : statusFilter === "in_progress"
                    ? "当前没有进行中的训练"
                    : "还没有已完成的训练记录"}
              </div>
              <p className="text-xs text-dim mt-1">
                {hasFilters
                  ? "可以重置筛选条件查看全部记录，或直接开启一轮新训练"
                  : "开始一次简历面试、专项训练或 JD 备面，系统会自动记录你的每次作答与评估"}
              </p>
            </div>
            <div className="flex flex-wrap items-center justify-center gap-2 mt-1">
              {hasFilters && (
                <Button variant="outline" size="sm" onClick={resetFilters}>
                  重置筛选
                </Button>
              )}
              <Button variant="cta" size="sm" onClick={() => navigate("/")}>
                开始训练 <ArrowRight size={13} />
              </Button>
            </div>
          </CardContent>
        </Card>
      ) : (
        <>
          {loadError && (
            <div
              role="alert"
              className="mb-4 flex items-start justify-between gap-3 rounded-md border border-border px-3.5 py-2.5 text-xs"
              style={{
                color: "var(--sig-danger)",
                background: "color-mix(in srgb, var(--sig-danger) 8%, transparent)",
              }}
            >
              <div className="flex items-start gap-2 min-w-0">
                <AlertTriangle size={14} className="shrink-0 mt-0.5" />
                <span className="break-words">刷新训练历史失败：{loadError}</span>
              </div>
              <Button variant="outline" size="sm" className="h-7 gap-1.5 shrink-0" onClick={() => fetchSessions(true)}>
                <RefreshCw size={12} /> 重试
              </Button>
            </div>
          )}
          <div className="flex flex-col gap-2.5 stagger-children">
            {sessions.map((s) => {
              const badge = getModeBadge(s.mode);
              const title = s.meta?.position || s.topic_name || s.topic || "综合面试";
              const subtitle = s.meta?.company || "";
              const timeRaw = s.created_at?.slice(0, 16)?.replace("T", " ") || "";
              const qCount = s.question_count ?? s.questions?.length;
              const shortId = s.session_id?.slice(-6);
              const leftBorderClass =
                statusFilter === "in_progress" && s.awaiting_eval
                  ? "border-l-orange"
                  : (MODE_BORDER_CLASS[s.mode] ?? "border-l-border");

              const targetPath =
                statusFilter === "in_progress" ? `/interview/${s.session_id}` : `/review/${s.session_id}`;
              const openLabel = `打开${statusFilter === "in_progress" ? "面试" : "回顾"}记录：${title}`;

              return (
                <Card
                  key={s.session_id}
                  hoverLift
                  className={cn(
                    "group cursor-pointer overflow-hidden border-l-[3px]",
                    leftBorderClass,
                  )}
                  onClick={(e) => {
                    if ((e.target as HTMLElement).closest("button,a,input,textarea,select")) return;
                    navigate(targetPath);
                  }}
                >
                  <CardContent className="p-3.5 md:p-4">
                    <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2.5 sm:gap-3">
                      <div className="min-w-0 flex-1">
                        {/* L1 — Mode + Title + Subtitle */}
                        <div className="flex items-start sm:items-center gap-2 mb-1.5 flex-wrap">
                          <Badge variant={badge.variant as any} className="shrink-0 text-[10px] mt-0.5 sm:mt-0">{badge.text}</Badge>
                          {statusFilter === "in_progress" && s.awaiting_eval && (
                            <Badge
                              variant="outline"
                              className="shrink-0 text-[10px] bg-orange/10 border-orange/40 text-orange mt-0.5 sm:mt-0"
                            >
                              评估未完成
                            </Badge>
                          )}
                          <button
                            type="button"
                            aria-label={openLabel}
                            onClick={() => navigate(targetPath)}
                            className="text-sm text-text font-medium line-clamp-2 sm:truncate text-left hover:text-primary transition-colors cursor-pointer min-w-0 flex-1 sm:flex-initial"
                          >
                            <VectorEmojiText text={title} />
                          </button>
                          {subtitle && <span className="text-xs text-dim truncate">· {subtitle}</span>}
                        </div>
                        {/* L2 — Meta */}
                        <div className="flex items-center gap-2 text-[11px] text-dim flex-wrap">
                          {timeRaw && (
                            <span className="flex items-center gap-1 font-mono tabular-nums">
                              <Clock size={11} className="opacity-60" /> {timeRaw}
                            </span>
                          )}
                          {qCount != null && (
                            <>
                              <span className="opacity-40">·</span>
                              <span className="flex items-center gap-1 font-mono tabular-nums">
                                <MessageSquare size={11} className="opacity-60" /> {qCount} 轮
                              </span>
                            </>
                          )}
                          {shortId && (
                            <span className="font-mono text-dim/50 ml-auto">#{shortId}</span>
                          )}
                        </div>
                      </div>
                      {/* Right rail */}
                      <div className="flex items-center justify-end gap-2 shrink-0 pt-2 border-t border-border/60 sm:pt-0 sm:border-t-0">
                        <ScorePill score={s.avg_score} />
                        {(s.mode === "topic_drill" || s.mode === "jd_prep" || s.mode === "resume") && (
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={deletingIds.has(s.session_id)}
                            className="h-8 sm:h-7 px-2.5 sm:px-2 text-[11px] gap-1 border-orange/40 text-orange hover:bg-orange/10"
                            title="重新生成评估报告"
                            onClick={(e) => {
                              e.stopPropagation();
                              navigate(`/interview/${s.session_id}`, {
                                state: {
                                  autoEvaluate: true,
                                  forceReevaluate: true,
                                  mode: s.mode,
                                  topic: s.topic,
                                  topic_name: s.topic_name,
                                },
                              });
                            }}
                          >
                            <RotateCcw size={12} /> 重新评估
                          </Button>
                        )}
                        <button
                          type="button"
                          disabled={deletingIds.has(s.session_id)}
                          className="min-w-8 min-h-8 p-1.5 flex items-center justify-center rounded-[4px] text-dim md:opacity-0 md:group-hover:opacity-100 md:group-focus-within:opacity-100 hover:text-[color:var(--sig-danger)] hover:bg-secondary transition-all cursor-pointer disabled:opacity-30 disabled:pointer-events-none"
                          title="删除"
                          aria-label={`删除记录 ${title}`}
                          onClick={(e) => void handleDelete(e, s.session_id)}
                        >
                          <X size={14} />
                        </button>
                        <ChevronRight
                          size={15}
                          className="text-dim/60 group-hover:text-primary group-hover:translate-x-0.5 transition-all"
                          aria-hidden="true"
                        />
                      </div>
                    </div>
                  </CardContent>
                </Card>
              );
            })}
          </div>

          {sessions.length < total && (
            <Button
              variant="outline"
              className="block w-full py-3 mt-4"
              onClick={() => fetchSessions(false, sessions.length)}
              disabled={loadingMore}
            >
              {loadingMore ? "加载中..." : `加载更多 (${sessions.length}/${total})`}
            </Button>
          )}
        </>
      )}
    </div>
  );
}
