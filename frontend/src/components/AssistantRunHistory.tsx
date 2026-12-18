import { useEffect, useRef, useState } from "react";
import { API_BASE, authFetch, readApiError } from "../api/client";
import { Button } from "./ui/button";

const TOOL_LABELS: Record<string, string> = {
  navigate: "打开相关页面",
  start_interview: "准备训练请求",
  check_profile: "查询学习画像",
  search_history: "查询训练历史",
  list_topics: "查询训练领域",
  list_favorites: "查询收藏题目",
  get_session_detail: "读取训练详情",
  get_score_trends: "分析得分趋势",
  get_training_stats: "查询训练概况",
  search_favorites_detail: "检索收藏内容",
  list_trained_topics: "查询已练领域",
  get_due_reviews: "查询到期复习",
  search_algorithm_cards: "检索算法题",
  get_full_profile: "读取能力画像",
  search_knowledge_memory: "检索训练记忆",
  get_session_transcript: "读取训练对话",
  get_weak_points_detail: "查询薄弱点依据",
  query_knowledge_base: "检索知识库",
  read_coach_guide: "查阅教练方法指南",
};

const STATUS_LABELS: Record<string, string> = {
  running: "进行中",
  queued: "排队中",
  pending: "等待中",
  completed: "已完成",
  succeeded: "已完成",
  partial: "部分完成",
  failed: "失败",
  interrupted: "已中断",
  cancelled: "已取消",
  skipped: "已跳过",
  deleted: "来源已删除",
  timed_out: "已超时",
  awaiting_action: "等待训练结果",
  budget_exhausted: "达到本轮上限",
};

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
      if (!controller.signal.aborted) {
        setDetail(data);
        if (method !== "GET") setRevision(n => n + 1);
      }
    } catch (err: any) { if (!controller.signal.aborted) setError(err.message); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  return <details open={open} onToggle={event => setOpen(event.currentTarget.open)} className="text-xs border border-border rounded p-3">
    <summary className="cursor-pointer text-primary">已保存的助手执行记录</summary>
    {error && <p role="alert" className="my-2">{error}</p>}
    <Button size="sm" variant="ghost" disabled={busy} onClick={() => setRevision(n => n + 1)}>刷新执行记录</Button>
    {runs.slice(0, 5).map(run => <button type="button" disabled={busy} key={run.turn_id} className="block w-full truncate text-left py-2 text-dim" onClick={() => load(`/assistant/turns/${run.turn_id}`)}>{run.created_at} · {STATUS_LABELS[run.status] || run.status}</button>)}
    {detail && <div className="space-y-3 border-t border-border pt-3">
      <p>{STATUS_LABELS[detail.status] || detail.status} · 工具耗时包含等待执行槽位的时间</p>
      {detail.steps?.map((step: any) => <article key={step.step_id} className="rounded bg-secondary/40 p-2 space-y-1">
        <p>{TOOL_LABELS[step.tool] || step.tool} · {STATUS_LABELS[step.status] || step.status} · {step.duration_ms == null ? "无完整耗时" : `${Math.round(step.duration_ms)} ms`}</p>
        <p className="text-dim">参数字段：{step.argument_fields.join("、") || "无"}</p>
        {step.result?.data && <details><summary className="cursor-pointer">查看当时的查询结果</summary><p className="whitespace-pre-wrap break-all overflow-x-auto">{typeof step.result.data === "string" ? step.result.data : JSON.stringify(step.result.data)}</p></details>}
        {step.result?.action && <p className="text-dim">业务动作请到工作台查看训练准备记录。</p>}
        {step.effect === "read" && ["failed", "interrupted"].includes(step.status) && detail.status !== "running" && <Button size="sm" variant="outline" disabled={busy} onClick={() => load(`/assistant/turns/${detail.turn_id}/steps/${encodeURIComponent(step.step_id)}/retry`, "POST")}>按当前资料重新查询</Button>}
      </article>)}
      {!!detail.attempts?.length && <div><p className="mb-2">本轮模型调用耗时</p>{detail.attempts.map((attempt: any) => <div key={attempt.attempt_id} className="my-2">
        <p>{attempt.stage || "模型调用"} · 第 {attempt.attempt_number} 次 · {STATUS_LABELS[attempt.status] || attempt.status}</p>
        <div className="h-2 rounded bg-primary/50 my-1" style={{ width: `${Math.max(2, (attempt.latency_ms || 0) / Math.max(1, ...detail.attempts.map((a: any) => a.latency_ms || 0)) * 100)}%` }} />
        <p className="text-dim">排队 {attempt.queue_ms == null ? "未知" : `${Math.round(attempt.queue_ms)}ms`} · 首输出 {attempt.first_output_ms == null ? "未知" : `${Math.round(attempt.first_output_ms)}ms`} · 总计 {attempt.latency_ms == null ? "未结束" : `${Math.round(attempt.latency_ms)}ms`}</p>
      </div>)}</div>}
    </div>}
  </details>;
}
