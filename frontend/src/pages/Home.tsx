import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ArrowRight, BookOpen, BriefcaseBusiness, CalendarDays, Check, Clock3, FileText, Loader2, MessageSquare, Play, Plus, RefreshCw, RotateCcw, SkipForward, Target, TrendingUp, AlertCircle } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { createPlan, getWorkspace, localDay, setCurrentTarget, startTask, updateTask, type TrainingTask, type WorkspaceData, type WorkspaceSession } from "../api/workspace";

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
  const loadAbort = useRef<AbortController | null>(null);
  const taskAbort = useRef<AbortController | null>(null);
  const mounted = useRef(false);

  const refresh = useCallback(async () => {
    loadAbort.current?.abort();
    const controller = new AbortController();
    loadAbort.current = controller;
    setLoading(true);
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
    setProgress("正在准备训练...");
    try {
      const result = await startTask(task.id, {
        onProgress: (message) => { if (!controller.signal.aborted) setProgress(message); },
      }, controller.signal);
      if (!controller.signal.aborted) navigate(`/${result.status === "completed" ? "review" : "interview"}/${result.session_id}`);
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

  return (
    <div className="sig-page workspace-page flex-1 min-h-0 overflow-y-auto">
      <div className="workspace-inner">
        <header className="workspace-heading">
          <div><p className="workspace-date"><CalendarDays size={14} />{dateLabel}</p><h1>今日</h1></div>
          <div className="flex items-center gap-2">
            <Button variant="ghost" size="icon" aria-label="刷新工作台" title="刷新工作台" disabled={loading || !!busy} onClick={() => void refresh()}><RefreshCw size={17} className={loading ? "animate-spin" : ""} /></Button>
            <Button variant="outline" asChild><Link to="/training"><Play size={15} />自由训练</Link></Button>
          </div>
        </header>

        {error && <div className="workspace-error" role="alert"><AlertCircle size={17} /><span>{error}</span><Button variant="ghost" size="sm" onClick={() => void refresh()}>重试</Button></div>}
        {!data && loading ? <div className="space-y-6 py-4"><Skeleton className="h-20 w-full" /><Skeleton className="h-64 w-full" /></div> : data && <>
          <div className="workspace-target-bar">
            <BriefcaseBusiness size={20} className="text-[color:var(--sig-accent)] shrink-0" />
            <label className="workspace-target-select"><span>当前目标</span>
              <select aria-label="当前目标岗位" value={target?.id ?? ""} disabled={!!busy || loading}
                onChange={(event) => void act("target", () => setCurrentTarget(event.target.value || null))}>
                <option value="">通用能力训练</option>
                {data.targets.filter((item) => item.status === "active").map((item) => <option key={item.id} value={item.id}>{item.company ? `${item.company} · ` : ""}{item.position}</option>)}
              </select>
            </label>
            {target?.interview_date && <span className="workspace-deadline"><CalendarDays size={14} />{daysLeft !== null && daysLeft >= 0 ? `距面试 ${daysLeft} 天` : `面试日期 ${target.interview_date}`}</span>}
            <Link className="workspace-inline-link ml-auto" to={target ? `/job-prep?target=${target.id}` : "/job-prep"}>{target ? "查看岗位" : "添加岗位"}<ArrowRight size={15} /></Link>
          </div>

          <div className="workspace-layout">
            <section className="workspace-tasks" aria-labelledby="today-tasks">
              <div className="workspace-section-heading"><h2 id="today-tasks">今日任务</h2><span className="text-xs text-dim">{data.plan ? `${completed} / ${scheduled} 已完成` : "待安排"}</span></div>
              {data.plan ? <>
                <div className="workspace-completion" role="progressbar" aria-label="今日任务完成进度" aria-valuemin={0} aria-valuemax={scheduled || 1} aria-valuenow={completed}><div style={{ width: `${scheduled ? completed / scheduled * 100 : 0}%` }} /></div>
                <div className="workspace-task-list">
                  {taskList.map((task, index) => <article key={task.id} className={`workspace-task workspace-task-${task.status}`}>
                    <span className="workspace-task-index">{task.status === "completed" ? <Check size={18} /> : String(index + 1).padStart(2, "0")}</span>
                    <div className="min-w-0 flex-1">
                      <div className="workspace-task-meta"><span>{statusLabels[task.status]}</span><span><Clock3 size={12} />预计 {task.estimated_minutes} 分钟</span>{task.avg_score != null && <span>{task.avg_score}/10</span>}</div>
                      <h3>{task.title}</h3><p>{task.reason}</p>
                      {busy === task.id && <p role="status" className="workspace-task-progress"><Loader2 size={13} className="animate-spin" />{progress || "正在更新..."}</p>}
                      <div className="workspace-task-actions">
                        {task.status !== "skipped" && <Button size="sm" variant={task.status === "completed" ? "outline" : "default"} disabled={!!busy || task.status === "generating"} onClick={() => void openTask(task)}>
                          {task.status === "completed" ? <FileText size={14} /> : <Play size={14} />}{task.status === "completed" ? "查看复盘" : task.status === "in_progress" ? "继续训练" : task.status === "generating" ? "生成中" : "开始训练"}
                        </Button>}
                        {(task.status === "planned" || task.status === "skipped") && <Button size="icon" variant="ghost" aria-label={`${task.status === "skipped" ? "恢复" : "跳过"}${task.title}`} title={task.status === "skipped" ? "恢复任务" : "跳过任务"} disabled={!!busy} onClick={() => void act(task.id, () => updateTask(task.id, task.status === "skipped" ? "planned" : "skipped"))}>{task.status === "skipped" ? <RotateCcw size={15} /> : <SkipForward size={15} />}</Button>}
                      </div>
                    </div>
                  </article>)}
                </div>
                {scheduled > 0 && completed === scheduled && <p className="workspace-finished"><Check size={16} />今日任务已完成</p>}
              </> : <div className="workspace-plan-empty">
                <Target size={30} strokeWidth={1.5} className="text-[color:var(--sig-accent)]" />
                <h3>{target ? `${target.position}的下一轮训练` : "开始今天的训练"}</h3>
                <label className="workspace-budget"><span>今日时间预算</span><select value={minutes} onChange={(event) => setMinutes(Number(event.target.value))} disabled={!!busy} aria-label="今日时间预算">{Array.from(new Set([30, 60, 90, 120, 180, minutes])).sort((a, b) => a - b).map((value) => <option key={value} value={value}>{value} 分钟</option>)}</select></label>
                <Button disabled={!!busy || loading || (!target && Object.keys(data.topics).length === 0)} onClick={() => void act("plan", () => createPlan(day, minutes, target ?? null))}>{busy === "plan" ? <Loader2 size={16} className="animate-spin" /> : <Plus size={16} />}安排今日任务</Button>
                {!target && Object.keys(data.topics).length === 0 && <Link className="workspace-inline-link mt-3" to="/knowledge">添加训练领域<ArrowRight size={14} /></Link>}
              </div>}
              {resumes.length > 0 && <section className="workspace-continue" aria-labelledby="continue-heading"><div className="workspace-section-heading"><h2 id="continue-heading">继续训练</h2><Link to="/history" className="workspace-inline-link">全部记录<ArrowRight size={14} /></Link></div>{resumes.map((session) => <Link to={`/interview/${session.session_id}`} key={session.session_id} className="workspace-session-row"><Play size={16} /><div className="min-w-0 flex-1"><strong>{sessionTitle(session)}</strong><span>{session.total ? `${session.answered} / ${session.total} 题已保存` : "面试进行中"}</span></div><ArrowRight size={16} /></Link>)}</section>}
            </section>

            <aside className="workspace-overview" aria-label="备战概况">
              <section><div className="workspace-section-heading"><h2>备战概况</h2><Link to="/profile" aria-label="查看成长报告" title="查看成长报告"><TrendingUp size={17} /></Link></div>
                <dl className="workspace-stats"><div><dt>完整训练</dt><dd>{data.profile.stats?.total_sessions ?? 0}<small>次</small></dd></div><div><dt>平均得分</dt><dd>{data.profile.stats?.avg_score ?? "待评估"}{data.profile.stats?.avg_score != null && <small>/10</small>}</dd></div><div><dt>待改善</dt><dd>{(data.profile.weak_points ?? []).filter((point) => !point.improved).length}<small>项</small></dd></div></dl>
              </section>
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
            {history.length >= 2 && <section><div className="workspace-section-heading"><h2>近期表现</h2><span className="text-xs text-dim">最近 {Math.min(history.length, 7)} 次</span></div><Suspense fallback={<Skeleton className="h-40" />}><ScoreTrendChart history={history.slice(-7)} /></Suspense></section>}
          </section>
        </>}
      </div>
    </div>
  );
}
