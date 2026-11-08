import { useEffect, useState } from "react";
import { API_BASE, authFetch } from "../api/client";

type Progress = { completed_sessions: number; reflected_sessions: number; repractice_sessions: number; observed_sessions: number; training_active_seconds: number | null };
export default function LearningProgress() {
  const [data, setData] = useState<Progress | null>(null);
  useEffect(() => {
    let active = true;
    void authFetch(`${API_BASE}/learning/summary`).then(async response => {
      if (response.ok) { const value = await response.json(); if (active) setData(value); }
    }).catch(() => {});
    return () => { active = false; };
  }, []);
  if (!data || typeof data.completed_sessions !== "number") return null;
  return <section aria-label="学习闭环记录" className="sig-card p-4 mb-6 space-y-3">
    <h2 className="font-semibold">学习闭环记录</h2>
    <div className="grid grid-cols-3 gap-3 text-sm">
      <p><strong>{data.completed_sessions}</strong><br />已完成评估</p>
      <p><strong>{data.reflected_sessions}</strong><br />已确认复盘</p>
      <p><strong>{data.repractice_sessions}</strong><br />同领域再次训练</p>
    </div>
    <p className="text-xs text-dim">活跃交互估计 {data.training_active_seconds == null ? "尚无采样" : `${(data.training_active_seconds / 60).toFixed(1)} 分钟`}，覆盖 {data.observed_sessions} 次训练。复练统计同领域后续完成的专项训练，不表示分数提升。</p>
  </section>;
}
