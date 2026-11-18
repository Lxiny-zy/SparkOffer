import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { API_BASE, authFetch, readApiError } from "../api/client";
import { Button } from "./ui/button";

export default function PracticeComparison({ sessionId }: { sessionId: string }) {
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError(""); setData(null);
    (async () => {
      try {
        const response = await authFetch(`${API_BASE}/interview/session/${encodeURIComponent(sessionId)}/comparison`, { signal: controller.signal });
        if (!response.ok) throw await readApiError(response);
        const value = await response.json();
        if (!controller.signal.aborted) setData(value);
      } catch (err) { if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "暂时无法读取复练对照"); }
    })();
    return () => controller.abort();
  }, [sessionId, attempt]);
  if (error) return <div role="alert" className="sig-card p-4">{error}<Button variant="ghost" onClick={() => setAttempt(n => n + 1)}>重新读取对照</Button></div>;
  if (!data?.target) return null;
  return <section aria-label="定向复练对照" className="sig-card p-4 mb-4 space-y-3">
    <h2 className="font-semibold">本次复练：{data.target.point}</h2>
    <p className="text-xs text-dim">{data.note}</p>
    {data.baseline_available && <Link className="text-primary text-sm underline" to={`/review/${data.target.baseline_session_id}`}>查看上次训练</Link>}
    <div className="grid gap-4 md:grid-cols-2">{[["上次作答", data.before], ["本次作答", data.after]].map(([title, rows]: any) => <div key={title} className="min-w-0 space-y-3">
      <h3 className="text-sm font-medium">{title}</h3>
      {!rows?.length && <p className="text-xs text-dim">暂无可用的原始作答</p>}
      {rows?.map((row: any) => <details key={row.question.id} className="rounded border border-border p-3 text-sm">
        <summary className="cursor-pointer">{row.question.question} · {row.score?.score == null ? "未评分" : `${row.score.score}/10`}</summary>
        {row.question.difficulty != null && <p className="text-xs text-dim mt-2">难度 {row.question.difficulty}/5</p>}
        <p className="whitespace-pre-wrap mt-2">{row.answer || "未作答"}</p>
        {row.score?.assessment && <p className="mt-2 text-dim">点评：{row.score.assessment}</p>}
        {row.score?.improvement && <p className="mt-2 text-primary">建议：{row.score.improvement}</p>}
      </details>)}
    </div>)}</div>
  </section>;
}
