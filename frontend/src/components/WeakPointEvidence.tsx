import { useState } from "react";
import { Link } from "react-router-dom";
import { API_BASE, authFetch, readApiError } from "../api/client";
import type { WeakPoint } from "../types/api";
import { Button } from "./ui/button";

export function WeakPointEvidence({ point, onChanged }: { point: WeakPoint; onChanged: () => void }) {
  const [note, setNote] = useState(point.user_note || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const disputed = point.review_status === "disputed";
  return <details className="mt-3 text-xs">
    <summary className="cursor-pointer text-primary font-medium hover:underline">查看依据与纠错</summary>
    <div className="space-y-3 mt-3 pt-2.5 border-t border-border/70">
      {point.sr?.next_review && <p className="text-dim font-mono tabular-nums">下次复习：{point.sr.next_review}</p>}
      {point.evidence?.length ? <ul className="space-y-2.5">{point.evidence.slice(-5).reverse().map((entry, index) => <li key={index} className="border-l-2 border-border pl-3 space-y-1">
        <span className="text-dim font-mono">{entry.observed_at.slice(0, 10)} · 训练观察</span>
        {entry.point && <p className="my-1 text-text">{entry.point}</p>}
        {entry.questions?.map(q => <p key={q.question_id} className="my-1 text-dim tabular-nums">题目 {q.question_id} · {q.score}/10{q.difficulty != null ? ` · 难度 ${q.difficulty}/5` : ""}{q.assessment ? ` · ${q.assessment}` : ""}</p>)}
        {entry.match_method === "substring" && <p className="text-dim">由薄弱点关键词匹配关联，可核对原题并纠错。</p>}
        {entry.session_id && <Link className="inline-block text-primary underline" to={`/review/${encodeURIComponent(entry.session_id)}`}>查看原始训练与评分</Link>}
      </li>)}</ul> : <p className="text-dim">这条历史反馈尚未关联具体训练依据，后续观察会在此记录。</p>}
      {point.topic && <div className="flex flex-wrap gap-3"><Link className="text-primary underline" to={`/training?mode=topic_drill&topic=${encodeURIComponent(point.topic)}${point.id ? `&weak_point_id=${encodeURIComponent(point.id)}` : ""}`}>{point.id ? "针对这一项复练" : "练同类题"}</Link><Link className="text-primary underline" to={`/knowledge-training?topic=${encodeURIComponent(point.topic)}`}>复习知识卡</Link></div>}
      {point.id && <>
        <label className="block text-dim">你的说明<textarea rows={2} aria-label="反馈纠错说明" className="sig-textarea w-full mt-1 text-xs py-1.5" maxLength={2000} value={note} onChange={event => setNote(event.target.value)} /></label>
        <p className="text-dim">标记不准确后暂停按此项推荐和复习，保留原始观察及分数。可随时恢复。</p>
        {error && <p role="alert" className="text-red">{error}</p>}
        <Button size="sm" variant="outline" disabled={busy} onClick={async () => {
          setBusy(true); setError("");
          try {
            const response = await authFetch(`${API_BASE}/profile/weak-points/${encodeURIComponent(point.id!)}/review`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ disputed: !disputed, note, expected_point: point.point }) });
            if (!response.ok) throw await readApiError(response);
            onChanged();
          } catch (err) { setError(err instanceof Error ? err.message : "反馈保存失败"); }
          finally { setBusy(false); }
        }}>{busy ? "正在保存" : disputed ? "恢复此项训练建议" : "标记这条判断不准确"}</Button>
      </>}
    </div>
  </details>;
}
