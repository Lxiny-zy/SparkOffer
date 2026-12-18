import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ChevronDown } from "lucide-react";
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
  if (error) return <div role="alert" className="sig-card p-4 flex flex-wrap items-center justify-between gap-2 mb-4"><span>{error}</span><Button variant="ghost" size="sm" className="min-h-9 md:min-h-8" onClick={() => setAttempt(n => n + 1)}>重新读取对照</Button></div>;
  if (!data?.target) return null;
  return (
    <section aria-label="定向复练对照" className="sig-card p-4 mb-4 space-y-3 min-w-0">
      <div className="space-y-1">
        <span className="sig-kicker block">PRACTICE COMPARISON</span>
        <h2 className="font-semibold break-words">本次复练：{data.target.point}</h2>
        <p className="text-xs text-dim break-words">{data.note}</p>
        {data.baseline_available && (
          <Link className="inline-block text-primary text-sm underline" to={`/review/${data.target.baseline_session_id}`}>
            查看上次训练
          </Link>
        )}
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        {[["上次作答", data.before], ["本次作答", data.after]].map(([title, rows]: any) => (
          <div key={title} className="min-w-0 space-y-2">
            <h3 className="text-sm font-medium">{title}</h3>
            {!rows?.length && <p className="text-xs text-dim">暂无可用的原始作答</p>}
            {rows?.length > 0 && (
              <div className="border-t border-b border-[color:var(--sig-line)] divide-y divide-[color:var(--sig-line)]">
                {rows.map((row: any) => (
                  <details key={row.question.id} className="group py-2.5 text-sm min-w-0">
                    <summary className="flex min-h-9 items-center justify-between gap-2 cursor-pointer list-none [&::-webkit-details-marker]:hidden select-none">
                      <span className="min-w-0 flex-1 break-words font-medium leading-relaxed">
                        {row.question.question} · <span className="sig-num text-xs text-dim">{row.score?.score == null ? "未评分" : `${row.score.score}/10`}</span>
                      </span>
                      <ChevronDown size={15} className="shrink-0 text-dim transition-transform duration-200 group-open:rotate-180" aria-hidden="true" />
                    </summary>
                    <div className="pt-2 space-y-1.5 min-w-0">
                      {row.question.difficulty != null && <p className="text-xs text-dim">难度 {row.question.difficulty}/5</p>}
                      <p className="whitespace-pre-wrap break-words">{row.answer || "未作答"}</p>
                      {row.score?.assessment && <p className="text-dim break-words">点评：{row.score.assessment}</p>}
                      {row.score?.improvement && <p className="text-primary break-words">建议：{row.score.improvement}</p>}
                    </div>
                  </details>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
