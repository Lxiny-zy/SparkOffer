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
  return (
    <section aria-label="学习闭环记录" className="sig-card p-4 md:p-5 mb-6 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold text-sm md:text-base">学习闭环记录</h2>
        <span className="sig-kicker text-[10px]">CLOSED-LOOP PROGRESS</span>
      </div>
      <div className="grid grid-cols-3 gap-px bg-border border border-border rounded-[4px] overflow-hidden">
        <div className="bg-card px-2 sm:px-3 py-2.5">
          <div className="text-xl md:text-2xl sig-stat tabular-nums text-text">{data.completed_sessions}</div>
          <div className="text-[11px] text-dim mt-1">已完成评估</div>
        </div>
        <div className="bg-card px-2 sm:px-3 py-2.5">
          <div className="text-xl md:text-2xl sig-stat tabular-nums text-text">{data.reflected_sessions}</div>
          <div className="text-[11px] text-dim mt-1">已确认复盘</div>
        </div>
        <div className="bg-card px-2 sm:px-3 py-2.5">
          <div className="text-xl md:text-2xl sig-stat tabular-nums text-text">{data.repractice_sessions}</div>
          <div className="text-[11px] text-dim mt-1">同领域再次训练</div>
        </div>
      </div>
      <p className="text-xs text-dim leading-relaxed">
        活跃交互估计 {data.training_active_seconds == null ? "尚无采样" : `${(data.training_active_seconds / 60).toFixed(1)} 分钟`}，覆盖 {data.observed_sessions} 次训练。复练统计同领域后续完成的专项训练，不表示分数提升。
      </p>
    </section>
  );
}
