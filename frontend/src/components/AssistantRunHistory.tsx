import { useEffect, useRef, useState } from "react";
import { API_BASE, authFetch, readApiError } from "../api/client";
import { Button } from "./ui/button";

export default function AssistantRunHistory({ refreshKey }: { refreshKey: string }) {
  const [open, setOpen] = useState(false);
  const [runs, setRuns] = useState<any[]>([]);
  const [detail, setDetail] = useState<any>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  const detailRequest = useRef<AbortController | null>(null);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    authFetch(`${API_BASE}/assistant/turns`, { signal: controller.signal }).then(async response => {
      if (!response.ok) throw await readApiError(response);
      const data = await response.json();
      if (!controller.signal.aborted) { setRuns(data.items || []); setError(""); }
    }).catch(err => { if (!controller.signal.aborted) setError(String(err.message)); });
    return () => controller.abort();
  }, [open, refreshKey, revision]);
  useEffect(() => {
    detailRequest.current?.abort(); setDetail(null); setBusy(false);
    return () => detailRequest.current?.abort();
  }, [refreshKey]);
  async function load(path: string, method = "GET") {
    detailRequest.current?.abort();
    const controller = new AbortController(); detailRequest.current = controller;
    setBusy(true); setError("");
    try {
      const response = await authFetch(`${API_BASE}${path}`, { method, signal: controller.signal });
      if (!response.ok) throw await readApiError(response);
      const data = await response.json();
      if (!controller.signal.aborted) { setDetail(data); setRevision(n => n + 1); }
    } catch (err: any) { if (!controller.signal.aborted) setError(err.message); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  const labels: Record<string,string> = { running:"进行中", completed:"已完成", partial:"部分完成", failed:"失败", interrupted:"已中断", deleted:"来源已删除", timed_out:"已超时", awaiting_action:"等待训练结果", budget_exhausted:"达到本轮上限" };
  return <details open={open} onToggle={event => setOpen(event.currentTarget.open)} className="text-xs border border-border rounded p-3">
    <summary className="cursor-pointer text-primary">已保存的助手执行记录</summary>
    {error && <p role="alert" className="my-2">{error}</p>}
    <Button size="sm" variant="ghost" disabled={busy} onClick={() => setRevision(n => n + 1)}>刷新执行记录</Button>
    {runs.slice(0, 5).map(run => <button disabled={busy} key={run.turn_id} className="block text-left py-2 text-dim" onClick={() => load(`/assistant/turns/${run.turn_id}`)}>{run.created_at} · {labels[run.status] || run.status}</button>)}
    {detail && <div className="space-y-3 border-t border-border pt-3">
      <p>{labels[detail.status] || detail.status} · 工具耗时包含等待执行槽位的时间</p>
      {detail.steps?.map((step: any) => <article key={step.step_id} className="rounded bg-secondary/40 p-2 space-y-1">
        <p>{step.tool} · {labels[step.status] || step.status} · {step.duration_ms == null ? "无完整耗时" : `${Math.round(step.duration_ms)} ms`}</p>
        <p className="text-dim">参数字段：{step.argument_fields.join("、") || "无"}</p>
        {step.result?.data && <details><summary className="cursor-pointer">查看当时的查询结果</summary><p className="whitespace-pre-wrap break-words">{typeof step.result.data === "string" ? step.result.data : JSON.stringify(step.result.data)}</p></details>}
        {step.result?.action && <p className="text-dim">业务动作请到工作台查看训练准备记录。</p>}
        {step.effect === "read" && ["failed", "interrupted"].includes(step.status) && detail.status !== "running" && <Button size="sm" variant="outline" disabled={busy} onClick={() => load(`/assistant/turns/${detail.turn_id}/steps/${encodeURIComponent(step.step_id)}/retry`, "POST")}>按当前资料重新查询</Button>}
      </article>)}
      {!!detail.attempts?.length && <div><p className="mb-2">本轮模型调用耗时</p>{detail.attempts.map((attempt: any) => <div key={attempt.attempt_id} className="my-2">
        <p>{attempt.stage} · 第 {attempt.attempt_number} 次 · {attempt.status}</p>
        <div className="h-2 rounded bg-primary/50 my-1" style={{ width: `${Math.max(2, (attempt.latency_ms || 0) / Math.max(1, ...detail.attempts.map((a: any) => a.latency_ms || 0)) * 100)}%` }} />
        <p className="text-dim">排队 {attempt.queue_ms == null ? "未知" : `${Math.round(attempt.queue_ms)}ms`} · 首输出 {attempt.first_output_ms == null ? "未知" : `${Math.round(attempt.first_output_ms)}ms`} · 总计 {attempt.latency_ms == null ? "未结束" : `${Math.round(attempt.latency_ms)}ms`}</p>
      </div>)}</div>}
    </div>}
  </details>;
}
