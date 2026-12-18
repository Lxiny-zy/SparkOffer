import { lazy, Suspense, useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ArrowRight, BookOpen, BriefcaseBusiness, CalendarDays, Check, ChevronDown, Clock3, FileText, Loader2, MessageSquare, Play, Plus, RefreshCw, RotateCcw, SkipForward, Target, TrendingUp, AlertCircle, ChartNoAxesCombined, Flag, CheckCheck } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { CatCompanion } from "@/components/CatAvatar";
import { createPlan, getWorkspace, localDay, setCurrentTarget, startTask, updateTask, type TrainingTask, type WorkspaceData, type WorkspaceSession } from "../api/workspace";
import { PipelineTimeline, applyStageEvent, type PipelineStages } from "../components/PipelineTimeline";
import { QuestionQualityNotice } from "../components/QuestionQualityNotice";
import type { GenerationResult } from "../types/generation";
import TrainingRunsPanel from "../components/TrainingRunsPanel";

const ScoreTrendChart = lazy(() => import("../components/charts/ScoreTrendChart"));
const statusLabels = { planned: "待训练", generating: "生成中", in_progress: "进行中", completed: "已完成", skipped: "已跳过" };

export default function Home() {
  const navigate = useNavigate();
  const [day, setDay] = useState(localDay);
  const [data, setData] = useState<WorkspaceData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [minutes, setMinutes] = useState(30);
  const [busy, setBusy] = useState<string | null>(null);
  const [progress, setProgress] = useState("");
  const [stages, setStages] = useState<PipelineStages>({});
  const [readyTask, setReadyTask] = useState<{ id: string; result: GenerationResult } | null>(null);
  const loadAbort = useRef<AbortController | null>(null);
  const taskAbort = useRef<AbortController | null>(null);
  const mounted = useRef(false);

  const refresh = useCallback(async (quiet = false) => {
    loadAbort.current?.abort();
    const controller = new AbortController();
    loadAbort.current = controller;
    if (!quiet) setLoading(true);
    try {
      const next = await getWorkspace(day, controller.signal);
      if (controller.signal.aborted) return;
      setData(next);
      setMinutes(next.plan?.minutes ?? next.target?.daily_minutes ?? 30);
      setError("");
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "工作台加载失败");
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [day]);

  useEffect(() => {
    mounted.current = true;
    const timer = window.setInterval(() => setDay(localDay()), 30_000);
    return () => {
      mounted.current = false;
      clearInterval(timer);
      loadAbort.current?.abort();
      taskAbort.current?.abort();
    };
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);
  const hasGeneratingTask = data?.plan?.tasks.some(task => task.status === "generating") ?? false;
  useEffect(() => {
    if (!hasGeneratingTask || busy) return;
    const timer = window.setInterval(() => { void refresh(true); }, 5000);
    return () => clearInterval(timer);
  }, [hasGeneratingTask, busy, refresh]);
  useEffect(() => {
    const onFocus = () => { if (!busy) void refresh(true); };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [busy, refresh]);

  const act = async (id: string, action: () => Promise<unknown>) => {
    if (busy) return;
    setBusy(id);
    try {
      await action();
      if (mounted.current) await refresh();
    } catch (err) {
      if (mounted.current) toast.error(err instanceof Error ? err.message : "操作失败");
    } finally {
      if (mounted.current) setBusy(null);
    }
  };

  const openTask = async (task: TrainingTask) => {
    if (task.session_id) {
      navigate(`/${task.status === "completed" ? "review" : "interview"}/${task.session_id}`);
      return;
    }
    if (busy) return;
    const controller = new AbortController();
    taskAbort.current = controller;
    setBusy(task.id);
    setStages({});
    setReadyTask(null);
    setProgress("正在准备训练...");
    try {
      const result = await startTask(task.id, {
        onProgress: (message) => { if (!controller.signal.aborted) setProgress(message); },
        onSnapshot: snapshot => {
          if (!controller.signal.aborted) setStages(Object.values(snapshot.stages || {}).reduce(applyStageEvent, {}));
        },
        onStage: event => {
          if (controller.signal.aborted) return;
          setStages(previous => applyStageEvent(previous, event));
          if (event.status === "start") setProgress(event.label || "正在准备训练...");
        },
      }, controller.signal);
      if (!controller.signal.aborted) {
        setReadyTask({ id: task.id, result });
        await refresh(true);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        toast.error(err instanceof Error ? err.message : "训练生成失败");
        await refresh();
      }
    } finally {
      if (mounted.current && !controller.signal.aborted) { setBusy(null); setProgress(""); }
    }
  };

  const taskList = data?.plan?.tasks ?? [];
  const completed = taskList.filter((task) => task.status === "completed").length;
  const scheduled = taskList.filter((task) => task.status !== "skipped").length;
  const resumes = data?.recent_sessions.filter((session) => session.status === "in_progress").slice(0, 3) ?? [];
  const history = data?.profile.stats?.score_history ?? [];
  const target = data?.target;
  const daysLeft = target?.interview_date ? Math.round((Date.parse(`${target.interview_date}T12:00:00`) - Date.parse(`${day}T12:00:00`)) / 86_400_000) : null;
  const dateLabel = new Date(`${day}T12:00:00`).toLocaleDateString("zh-CN", { month: "long", day: "numeric", weekday: "long" });
  const sessionTitle = (session: WorkspaceSession) => session.position || (session.topic ? data?.topics[session.topic]?.name || session.topic : "模拟面试");
  const nextTask = taskList.find((task) => task.status === "in_progress" || task.status === "generating")
    ?? taskList.find((task) => task.status === "planned");
  const firstPendingId = taskList.find((task) => task.status === "planned")?.id;
  const taskStatusClass = (task: TrainingTask) => {
    if (task.status === "completed") return "workspace-task-completed";
    if (task.status === "in_progress") return "workspace-task-in_progress";
    if (task.status === "planned" && task.id === firstPendingId) return "workspace-task-planned workspace-task-next";
    return `workspace-task-${task.status}`;
  };
  const statusBadgeClass = (status: TrainingTask["status"]) => {
    if (status === "completed") return "sig-badge sig-badge-success";
    if (status === "in_progress" || status === "generating") return "sig-badge sig-badge-accent";
    return "sig-badge";
  };
  const allDone = scheduled > 0 && completed === scheduled;
  const remainingMinutes = taskList.filter((task) => !["completed", "skipped"].includes(task.status))
    .reduce((sum, task) => sum + task.estimated_minutes, 0);
  const completionPercent = scheduled ? Math.round(completed / scheduled * 100) : 0;
  const weakPoints = (data?.profile.weak_points ?? []).filter((point) => !point.improved && point.review_status !== "disputed");
  const average = data?.profile.stats?.avg_score;
  const averageScore = average != null && String(average).trim() !== "" && Number.isFinite(Number(average))
    ? Number(average).toFixed(1) : null;
  const canPlan = !!target || Object.keys(data?.topics ?? {}).length > 0;
  const focus = target?.preview?.focus_areas?.find((area) => area.priority === "high") ?? target?.preview?.focus_areas?.[0];
  const focusTitle = target ? focus?.area ?? target.position : weakPoints[0]?.point;
  const stateTitle = allDone ? "今天的任务已完成" : nextTask?.status === "generating" ? "正在准备你的训练"
    : nextTask ? "继续今天的备战" : data?.plan ? "今天的训练由你安排" : canPlan ? "今日训练，准备就绪" : "从你的目标岗位开始";
  const stateDetail = nextTask ? `下一项：${nextTask.title}` : allDone ? `已完成 ${completed} 项训练`
    : data?.plan ? "暂无待进行的任务" : target ? `${target.company ? `${target.company} · ` : ""}${target.position}`
    : "简历面试 / 专项训练 / 岗位备战";
  const mascotMood = allDone ? "happy" : busy || nextTask?.status === "generating" || nextTask?.status === "in_progress" ? "thinking" : "curious";

  return (
    <div className="sig-page workspace-page workspace-home flex-1 min-h-0 overflow-y-auto">
      <div className="workspace-inner">
        <header className="workspace-heading">
          <div className="workspace-home-heading"><span>备战工作台</span><p className="workspace-date"><CalendarDays size={14} />{dateLabel}</p></div>
          <div className="flex items-center gap-2">
            <Button variant="ghost" size="icon" aria-label="刷新工作台" title="刷新工作台" disabled={loading || !!busy} onClick={() => void refresh()}><RefreshCw size={17} className={loading ? "animate-spin" : ""} /></Button>
            <Button variant="outline" asChild><Link to="/training"><Play size={15} />自由训练</Link></Button>
          </div>
        </header>

        {error && <div className="workspace-error" role="alert"><AlertCircle size={17} /><span>{error}</span><Button variant="ghost" size="sm" onClick={() => void refresh()}>重试</Button></div>}
        {!data && loading ? (
          <div role="status" className="space-y-2">
            <span className="sr-only">正在加载工作台...</span>
            <section className="workspace-command">
              <div className="workspace-identity">
                <Skeleton className="w-[44px] h-[44px] sm:w-[72px] sm:h-[72px] md:w-[112px] md:h-[112px] rounded-md shrink-0" />
                <div className="workspace-brand-copy flex-1 space-y-2.5">
                  <Skeleton className="h-8 w-44 max-w-full" />
                  <Skeleton className="h-5 w-60 max-w-full" />
                  <Skeleton className="h-4 w-48 max-w-full" />
                </div>
              </div>
              <div className="workspace-daily">
                <Skeleton className="w-[64px] h-[64px] sm:w-[88px] sm:h-[88px] md:w-[104px] md:h-[104px] rounded-full shrink-0" />
                <div className="workspace-daily-action space-y-2.5">
                  <Skeleton className="h-7 w-full" />
                  <Skeleton className="h-10 w-full" />
                </div>
              </div>
            </section>
            <div className="workspace-target-bar">
              <Skeleton className="h-5 w-5 rounded shrink-0" />
              <div className="flex-1 space-y-1.5 min-w-0">
                <Skeleton className="h-3 w-16" />
                <Skeleton className="h-5 w-48 max-w-full" />
              </div>
              <Skeleton className="h-4 w-20 ml-auto" />
            </div>
            <div className="workspace-metric-strip">
              {[0, 1, 2].map((col) => (
                <div key={col} className="space-y-3">
                  <Skeleton className="h-4 w-20" />
                  <Skeleton className="h-7 w-16" />
                </div>
              ))}
            </div>
            <div className="workspace-layout">
              <div className="workspace-tasks space-y-3">
                <div className="workspace-section-heading">
                  <Skeleton className="h-5 w-24" />
                  <Skeleton className="h-4 w-16" />
                </div>
                {[0, 1, 2].map((row) => (
                  <div key={row} className="workspace-task">
                    <Skeleton className="h-4 w-5 shrink-0" />
                    <div className="flex-1 space-y-2.5 min-w-0">
                      <div className="flex gap-2">
                        <Skeleton className="h-5 w-14" />
                        <Skeleton className="h-4 w-20" />
                      </div>
                      <Skeleton className="h-5 w-3/4" />
                      <Skeleton className="h-4 w-full" />
                      <Skeleton className="h-8 w-24 mt-2" />
                    </div>
                  </div>
                ))}
              </div>
              <div className="workspace-overview space-y-4">
                <Skeleton className="h-5 w-24" />
                {[0, 1, 2].map((item) => (
                  <div key={item} className="space-y-2">
                    <Skeleton className="h-4 w-2/3" />
                    <Skeleton className="h-[5px] w-full" />
                  </div>
                ))}
              </div>
            </div>
          </div>
        ) : data && <>
          <section data-spotlight className="workspace-command spotlight" aria-labelledby="workspace-brand">
            <div className="workspace-identity">
              <div className="workspace-mascot"><CatCompanion size={112} mood={mascotMood} label="摸摸小鱼" /></div>
              <div className="workspace-brand-copy">
                <h1 id="workspace-brand">Spark<span className="sig-shine">Offer</span></h1>
                <h2>{stateTitle}</h2>
                <p>{stateDetail}</p>
              </div>
            </div>
            <div className="workspace-daily">
              <div className={`workspace-progress-ring${allDone ? " is-complete" : ""}`} style={{ "--workspace-progress": `${completionPercent}%` } as CSSProperties}
                role="img" aria-label={data.plan ? `今日完成 ${completed} 项，共 ${scheduled} 项` : "今日任务待安排"}>
                <div><strong>{data.plan ? completed : "--"}{scheduled > 0 && <small> / {scheduled}</small>}</strong><span>{allDone ? "全部完成" : data.plan ? "今日完成" : "待安排"}</span></div>
              </div>
              <div className="workspace-daily-action">
                {!data.plan && canPlan ? <label className="workspace-budget"><Clock3 size={14} /><span>今日投入</span><span className="relative inline-flex items-center flex-1 sm:flex-initial"><select value={minutes} onChange={(event) => setMinutes(Number(event.target.value))} disabled={!!busy || loading} aria-label="今日时间预算" className="appearance-none pr-7 cursor-pointer w-full">{Array.from(new Set([15, 30, 45, 60, 90, 120, 180, minutes])).sort((a, b) => a - b).map((value) => <option key={value} value={value}>{value} 分钟</option>)}</select><ChevronDown size={13} className="pointer-events-none absolute right-2 text-[color:var(--sig-dim)]" aria-hidden="true" /></span></label>
                  : <p className="workspace-daily-note">{allDone ? <CheckCheck size={15} /> : <Clock3 size={15} />}{allDone ? "本日备战已收尾" : nextTask ? `剩余预计 ${remainingMinutes} 分钟` : data.plan ? "按自己的节奏训练" : "尚未设置训练目标"}</p>}
                {!data.plan ? canPlan ? <Button className="workspace-primary-action" disabled={!!busy || loading} onClick={() => void act("plan", () => createPlan(day, minutes, target ?? null))}>{busy === "plan" ? <Loader2 size={16} className="animate-spin" /> : <Plus size={16} />}{busy === "plan" ? "正在安排任务" : "安排今日任务"}</Button>
                  : <Button className="workspace-primary-action" asChild><Link to="/job-prep?new=1"><Plus size={16} />添加目标岗位</Link></Button>
                  : nextTask ? <Button className="workspace-primary-action" disabled={!!busy || loading || nextTask.status === "generating"} onClick={() => void openTask(nextTask)}>{busy === nextTask.id || nextTask.status === "generating" ? <Loader2 size={16} className="animate-spin" /> : <Play size={16} />}{nextTask.status === "generating" ? "训练准备中" : nextTask.status === "in_progress" ? "继续当前训练" : "开始今日训练"}</Button>
                  : <Button className="workspace-primary-action" asChild><Link to={allDone ? "/history" : "/training"}>{allDone ? <FileText size={16} /> : <Play size={16} />}{allDone ? "查看训练记录" : "自由训练"}</Link></Button>}
                {busy && progress && <p className="workspace-action-status" role="status">{progress}</p>}
              </div>
            </div>
          </section>

          <div data-spotlight className="workspace-target-bar spotlight">
            <BriefcaseBusiness size={20} className="text-[color:var(--sig-accent)] shrink-0" />
            <label className="workspace-target-select"><span>当前目标</span>
              <span className="relative flex items-center min-w-0">
                <select aria-label="当前目标岗位" value={target?.id ?? ""} disabled={!!busy || loading}
                  className="appearance-none pr-7 cursor-pointer"
                  onChange={(event) => void act("target", () => setCurrentTarget(event.target.value || null))}>
                  <option value="">通用能力训练</option>
                  {data.targets.filter((item) => item.status === "active").map((item) => <option key={item.id} value={item.id}>{item.company ? `${item.company} · ` : ""}{item.position}</option>)}
                </select>
                <ChevronDown size={14} className="pointer-events-none absolute right-1 text-[color:var(--sig-dim)]" aria-hidden="true" />
              </span>
            </label>
            {target?.interview_date && <span className="workspace-deadline"><CalendarDays size={14} />{daysLeft !== null && daysLeft >= 0 ? `距面试 ${daysLeft} 天` : `面试日期 ${target.interview_date}`}</span>}
            <Link className="workspace-inline-link ml-auto" to={target ? `/job-prep?target=${target.id}` : "/job-prep"}>{target ? "查看岗位" : "添加岗位"}<ArrowRight size={15} /></Link>
          </div>

          <dl className="workspace-metric-strip" aria-label="累计训练概况">
            <div data-spotlight className="spotlight"><dt><CheckCheck size={17} />完成训练</dt><dd>{data.profile.stats?.total_sessions ?? 0}<small>次</small></dd><Link to="/history" aria-label="查看训练记录" title="查看训练记录"><ArrowRight size={17} /></Link></div>
            <div data-spotlight className="spotlight"><dt><ChartNoAxesCombined size={17} />训练平均得分</dt><dd>{averageScore ?? "待评估"}{averageScore !== null && <small>/ 10</small>}</dd><Link to="/profile" aria-label="查看得分与成长报告" title="查看得分与成长报告"><ArrowRight size={17} /></Link></div>
            <div data-spotlight className="spotlight"><dt><Flag size={17} />待补强</dt><dd>{weakPoints.length}<small>项</small></dd><Link to="/profile" aria-label="查看待补强项" title="查看待补强项"><ArrowRight size={17} /></Link></div>
          </dl>

          <div className="workspace-layout">
            <section className="workspace-tasks" aria-labelledby="today-tasks">
              <TrainingRunsPanel onRunCompleted={() => { void refresh(true); }} />
              <div className="workspace-section-heading"><h2 id="today-tasks">今日任务</h2><span className="text-xs text-dim">{data.plan ? `${completed} / ${scheduled} 已完成` : "待安排"}</span></div>
              {data.plan ? <>
                <div className="workspace-task-list">
                  {taskList.map((task, index) => <article key={task.id} data-spotlight className={`workspace-task ${taskStatusClass(task)} spotlight`}>
                    <span className="workspace-task-index">{task.status === "completed" ? <Check size={18} /> : String(index + 1).padStart(2, "0")}</span>
                    <div className="min-w-0 flex-1">
                      <div className="workspace-task-meta"><span className={statusBadgeClass(task.status)}>{statusLabels[task.status]}</span><span><Clock3 size={12} />预计 {task.estimated_minutes} 分钟</span>{task.question_count && <span>{task.question_count} 题</span>}{task.avg_score != null && <span>{task.avg_score}/10</span>}</div>
                      <h3>{task.title}</h3><p>{task.reason}</p>
                      {busy === task.id && <p role="status" className="workspace-task-progress"><Loader2 size={13} className="animate-spin" />{progress || "正在更新..."}</p>}
                      {busy === task.id && Object.keys(stages).length > 0 && <details className="mt-3 text-xs text-dim"><summary className="cursor-pointer">查看准备进度</summary><div className="mt-2"><PipelineTimeline stages={stages} totalHighlight={false} /></div></details>}
                      {task.status === "generating" && busy !== task.id && <p role="status">正在另一处准备训练，状态会自动更新。</p>}
                      {readyTask?.id === task.id && <div className="mt-3 space-y-3"><p role="status">训练已准备好，可以开始作答。</p><QuestionQualityNotice quality={readyTask.result.quality} />
                        <Button size="sm" className="min-h-9 md:min-h-8" disabled={!!busy} onClick={() => navigate(`/interview/${readyTask.result.session_id}`)}><Play size={14} />进入本次训练</Button></div>}
                      <div className="workspace-task-actions">
                        {task.status !== "skipped" && readyTask?.id !== task.id && <Button size="sm" variant="outline" className="min-h-9 md:min-h-8" disabled={!!busy || loading || task.status === "generating"} onClick={() => void openTask(task)}>
                          {task.status === "completed" ? <FileText size={14} /> : <Play size={14} />}{task.status === "completed" ? "查看复盘" : task.status === "in_progress" ? "继续训练" : task.status === "generating" ? "生成中" : "开始训练"}
                        </Button>}
                        {(task.status === "planned" || task.status === "skipped") && <Button size="icon" variant="ghost" className="min-h-9 min-w-9 md:min-h-8 md:min-w-8" aria-label={`${task.status === "skipped" ? "恢复" : "跳过"}${task.title}`} title={task.status === "skipped" ? "恢复任务" : "跳过任务"} disabled={!!busy} onClick={() => void act(task.id, () => updateTask(task.id, task.status === "skipped" ? "planned" : "skipped"))}>{task.status === "skipped" ? <RotateCcw size={15} /> : <SkipForward size={15} />}</Button>}
                      </div>
                    </div>
                  </article>)}
                </div>
                {scheduled > 0 && completed === scheduled && <p className="workspace-finished"><Check size={16} />今日任务已完成</p>}
              </> : <div className="workspace-plan-empty">
                <div className="workspace-empty-symbol"><Target size={24} strokeWidth={1.5} /></div>
                <div><span className="workspace-empty-label">{focusTitle ? "本次备战重点" : "今日计划待安排"}</span>
                  <h3>{focusTitle || (canPlan ? "通用能力训练" : "你的第一轮备战")}</h3>
                  <p>{target && focus?.reason ? focus.reason : focusTitle ? "来自训练中尚未改善的薄弱项" : canPlan ? `${Object.keys(data.topics).length} 个训练领域可用` : "尚无岗位或训练领域"}</p>
                  <Link className="workspace-inline-link" to={target ? `/job-prep?target=${target.id}` : focusTitle ? "/profile" : "/knowledge"}>{target ? "查看岗位分析" : focusTitle ? "查看能力反馈" : "管理训练领域"}<ArrowRight size={14} /></Link>
                </div>
              </div>}
              {resumes.length > 0 && <section className="workspace-continue" aria-labelledby="continue-heading"><div className="workspace-section-heading"><h2 id="continue-heading">继续训练</h2><Link to="/history" className="workspace-inline-link">全部记录<ArrowRight size={14} /></Link></div>{resumes.map((session) => <Link to={`/interview/${session.session_id}`} key={session.session_id} className="workspace-session-row"><Play size={16} /><div className="min-w-0 flex-1"><strong>{sessionTitle(session)}</strong><span>{session.total ? `${session.answered} / ${session.total} 题已保存` : "面试进行中"}</span></div><ArrowRight size={16} /></Link>)}</section>}
            </section>

            <aside className="workspace-overview" aria-label="备战概况">
              <section className="workspace-focus"><div className="workspace-section-heading"><h2>{target ? "岗位重点" : "领域掌握"}</h2>{target && <span className="text-xs text-dim">v{target.version}</span>}</div>
                {target ? (target.preview?.focus_areas?.length ? <ul>{target.preview.focus_areas.slice(0, 4).map((focus, index) => <li key={`${focus.area}-${index}`}><span className={`workspace-priority ${focus.priority === "high" ? "is-high" : ""}`} /><div><strong>{focus.area}</strong><p>{focus.reason}</p></div></li>)}</ul> : <Link className="workspace-inline-link" to={`/job-prep?target=${target.id}`}>分析岗位要求<ArrowRight size={14} /></Link>) : Object.keys(data.profile.topic_mastery ?? {}).length ? <ul>{Object.entries(data.profile.topic_mastery ?? {}).slice(0, 4).map(([topic, mastery]) => <li key={topic}><div className="flex-1 min-w-0"><div className="flex items-center justify-between gap-3"><strong>{data.topics[topic]?.name || topic}</strong><span className="text-xs text-dim">{mastery.score ?? "待评估"}</span></div><div className="workspace-skill-bar"><div style={{ width: `${Math.max(0, Math.min(100, mastery.score ?? 0))}%` }} /></div></div></li>)}</ul> : <p className="text-sm text-dim">暂无训练评估记录</p>}
              </section>
              {(target?.preview?.resume_alignment?.risk_gaps?.length ?? 0) > 0 && <section className="workspace-gaps"><div className="workspace-section-heading"><h2>优先补强</h2></div><ul>{target!.preview!.resume_alignment!.risk_gaps!.slice(0, 3).map((gap, index) => <li key={index}>{gap}</li>)}</ul></section>}
            </aside>
          </div>

          <section className="workspace-bottom"><div><div className="workspace-section-heading"><h2>训练入口</h2></div><div className="workspace-shortcuts">{[
            { to: "/training?mode=resume", label: "模拟面试", Icon: FileText },
            { to: "/training?mode=topic_drill", label: "专项训练", Icon: Target },
            { to: "/knowledge-training", label: "知识复习", Icon: BookOpen },
            { to: "/qa-arena", label: "问答练习", Icon: MessageSquare },
          ].map(({ to, label, Icon }) => <Link key={to} to={to}><Icon size={18} /><span>{label}</span><ArrowRight size={14} /></Link>)}</div></div>
            <section><div className="workspace-section-heading"><h2>近期表现</h2><Link to="/profile" className="workspace-inline-link">{history.length >= 2 ? `最近 ${Math.min(history.length, 7)} 次` : "成长报告"}<TrendingUp size={15} /></Link></div>{history.length >= 2 ? <Suspense fallback={<Skeleton className="h-40" />}><ScoreTrendChart history={history.slice(-7)} /></Suspense> : <div className="workspace-trend-empty"><ChartNoAxesCombined size={28} strokeWidth={1.5} /><p>{history.length === 1 ? "已记录首次得分" : "暂无训练得分"}</p></div>}</section>
          </section>
        </>}
      </div>
    </div>
  );
}
