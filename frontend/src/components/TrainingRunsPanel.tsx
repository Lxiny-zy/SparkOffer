import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Loader2, Play, RefreshCw } from "lucide-react";
import { getTrainingRuns, retryTrainingRun, type TrainingRun } from "../api/trainingRuns";
import { Button } from "./ui/button";
import { QuestionQualityNotice } from "./QuestionQualityNotice";
import TrainingRunReplay from "./TrainingRunReplay";

export default function TrainingRunsPanel() {
  const [runs, setRuns] = useState<TrainingRun[]>([]);
  const [error, setError] = useState("");
  const [retrying, setRetrying] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    let controller: AbortController | null = null;
    const load = async () => {
      if (document.visibilityState === "hidden") return;
      controller?.abort();
      controller = new AbortController();
      const current = controller;
      try {
        const items = await getTrainingRuns(current.signal);
        if (active && !current.signal.aborted) { setRuns(items); setError(""); }
      } catch (err) {
        if (active && !current.signal.aborted) setError(err instanceof Error ? err.message : "训练状态暂不可用");
      }
    };
    void load();
    const timer = window.setInterval(() => void load(), 5000);
    const focus = () => { void load(); };
    window.addEventListener("focus", focus);
    return () => { active = false; controller?.abort(); clearInterval(timer); window.removeEventListener("focus", focus); };
  }, []);
  const visible = runs.filter(run => !["succeeded", "deleted"].includes(run.status)).concat(runs.filter(run => run.status === "succeeded").slice(0, 2)).slice(0, 5);
  if (!visible.length && !error) return null;
  const labels = { queued: "等待准备", running: "正在准备", succeeded: "已准备好", failed: "准备未完成", interrupted: "准备已中断", deleted: "训练已删除" };
  return <section aria-label="训练准备记录" className="mt-6 space-y-3">
    <div className="workspace-section-heading"><h2>训练准备记录</h2><span className="text-xs text-dim">离开页面后可在这里继续</span></div>
    {error && <p role="alert" className="text-sm text-[color:var(--sig-warning)]">{error}</p>}
    {visible.map(run => <article key={run.run_id} className="sig-card p-4 space-y-3">
      <div className="flex items-center gap-2 text-sm"><span>{run.kind === "job_prep" ? "岗位训练" : run.kind === "workspace" ? "今日任务" : "面试训练"}</span><span role="status" className="ml-auto text-xs text-dim flex items-center gap-1">{["queued", "running"].includes(run.status) && <Loader2 size={13} className="animate-spin" />}{labels[run.status]}</span></div>
      {run.error && <p className="text-xs text-dim">{run.error}</p>}
      {run.status === "succeeded" && <QuestionQualityNotice quality={run.result?.quality} />}
      {run.session_id && !["queued", "running"].includes(run.status) ? <Button asChild variant="outline" size="sm"><Link to={`/interview/${run.session_id}`}><Play size={14} />打开训练记录</Link></Button>
        : ["failed", "interrupted"].includes(run.status) && <Button variant="outline" size="sm" disabled={!!retrying} onClick={async () => {
          setRetrying(run.run_id);
          try { const next = await retryTrainingRun(run.run_id); setRuns(previous => previous.map(item => item.run_id === next.run_id ? next : item)); setError(""); }
          catch (err) { setError(err instanceof Error ? err.message : "重试失败"); }
          finally { setRetrying(null); }
        }}><RefreshCw size={14} />重新准备</Button>}
      <TrainingRunReplay run={run} />
    </article>)}
  </section>;
}
