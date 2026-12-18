import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Loader2, Play, RefreshCw } from "lucide-react";
import { getTrainingRuns, retryTrainingRun, type TrainingRun } from "../api/trainingRuns";
import { Button } from "./ui/button";
import { QuestionQualityNotice } from "./QuestionQualityNotice";
import TrainingRunReplay from "./TrainingRunReplay";

export default function TrainingRunsPanel({ onRunCompleted }: { onRunCompleted?: () => void } = {}) {
  const [runs, setRuns] = useState<TrainingRun[]>([]);
  const [error, setError] = useState("");
  const [retrying, setRetrying] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const observedStatusesRef = useRef<Map<string, TrainingRun["status"]>>(new Map());
  const onRunCompletedRef = useRef(onRunCompleted);
  onRunCompletedRef.current = onRunCompleted;

  useEffect(() => {
    let active = true;
    let controller: AbortController | null = null;
    let timer: number | undefined;
    const load = async () => {
      window.clearTimeout(timer);
      if (document.visibilityState === "hidden") return;
      controller?.abort();
      controller = new AbortController();
      const current = controller;
      try {
        const items = await getTrainingRuns(current.signal);
        if (active && !current.signal.aborted) {
          let sawCompletionTransition = false;
          const prevMap = observedStatusesRef.current;
          const nextMap = new Map<string, TrainingRun["status"]>();
          for (const item of items) {
            const prevStatus = prevMap.get(item.run_id);
            if ((prevStatus === "queued" || prevStatus === "running") && item.status === "succeeded") {
              sawCompletionTransition = true;
            }
            nextMap.set(item.run_id, item.status);
          }
          observedStatusesRef.current = nextMap;
          setRuns(items);
          setError("");
          if (sawCompletionTransition) {
            onRunCompletedRef.current?.();
          }
          if (items.some(item => ["queued", "running"].includes(item.status))) timer = window.setTimeout(() => void load(), 5000);
        }
      } catch (err) {
        if (active && !current.signal.aborted) {
          setError(err instanceof Error ? err.message : "训练状态暂不可用");
          timer = window.setTimeout(() => void load(), 15000);
        }
      }
    };
    void load();
    const focus = () => { void load(); };
    window.addEventListener("focus", focus);
    document.addEventListener("visibilitychange", focus);
    return () => { active = false; controller?.abort(); clearTimeout(timer); window.removeEventListener("focus", focus); document.removeEventListener("visibilitychange", focus); };
  }, [revision]);
  const visible = runs.filter(run => !["succeeded", "deleted"].includes(run.status)).concat(runs.filter(run => run.status === "succeeded").slice(0, 2)).slice(0, 5);
  if (!visible.length && !error) return null;
  const labels = { queued: "等待准备", running: "正在准备", succeeded: "已准备好", failed: "准备未完成", interrupted: "准备已中断", deleted: "训练已删除" };
  return <section aria-label="训练准备记录" className="mt-6 space-y-3">
    <div className="workspace-section-heading flex-wrap"><h2>训练准备记录</h2><span className="text-xs text-dim">离开页面后可在这里继续</span></div>
    {error && <p role="alert" className="text-sm text-[color:var(--sig-warning)]">{error}</p>}
    {visible.map(run => <article key={run.run_id} className="sig-card p-4 space-y-3">
      <div className="flex items-center gap-2 text-sm"><span>{run.kind === "job_prep" ? "岗位训练" : run.kind === "workspace" ? "今日任务" : "面试训练"}</span><span role="status" className="ml-auto text-xs text-dim flex items-center gap-1">{["queued", "running"].includes(run.status) && <Loader2 size={13} className="animate-spin" />}{labels[run.status]}</span></div>
      {run.error && <p className="text-xs text-dim">{run.error}</p>}
      {run.status === "succeeded" && <QuestionQualityNotice quality={run.result?.quality} />}
      {run.session_id && !["queued", "running"].includes(run.status) ? <Button asChild variant="outline" size="sm" className="min-h-9 md:min-h-8"><Link to={`/${run.reviewed ? "review" : "interview"}/${run.session_id}`}><Play size={14} />打开训练记录</Link></Button>
        : ["failed", "interrupted"].includes(run.status) && <Button variant="outline" size="sm" className="min-h-9 md:min-h-8" disabled={!!retrying} onClick={async () => {
          setRetrying(run.run_id);
          try { const next = await retryTrainingRun(run.run_id); setRuns(previous => previous.map(item => item.run_id === next.run_id ? next : item)); setError(""); setRevision(n => n + 1); }
          catch (err) { setError(err instanceof Error ? err.message : "重试失败"); }
          finally { setRetrying(null); }
        }}><RefreshCw size={14} />重新准备</Button>}
      <TrainingRunReplay run={run} />
    </article>)}
  </section>;
}
