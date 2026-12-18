import { useEffect, useState } from "react";
import { API_BASE, authFetch, readApiError } from "../api/client";
import { Button } from "./ui/button";

type Reflection = { note: string; acknowledged: boolean; training_active_seconds: number | null };
export default function LearningReflection({ sessionId }: { sessionId: string }) {
  const [value, setValue] = useState<Reflection | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    let active = true;
    void authFetch(`${API_BASE}/interview/session/${encodeURIComponent(sessionId)}/learning`).then(async response => {
      if (!response.ok) throw await readApiError(response);
      const data = await response.json();
      if (active) setValue(data);
    }).catch(err => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [sessionId]);
  return (
    <section aria-label="本次复盘笔记" className="sig-card p-4 my-4 space-y-3 min-w-0">
      <div>
        <span className="sig-kicker block mb-1">REFLECTION</span>
        <h2 className="font-semibold">把这次反馈变成下一次行动</h2>
      </div>
      {value && (
        <>
          <p className="text-xs text-dim leading-relaxed break-words">
            作答活跃交互估计：{value.training_active_seconds == null ? "尚无采样" : `${(value.training_active_seconds / 60).toFixed(1)} 分钟`}。仅估计页面可见、有焦点且近一分钟有操作的时段；不等于全部思考时间。
          </p>
          <label className="block text-sm">
            下次准备怎么改
            <textarea
              aria-label="复盘笔记"
              maxLength={4000}
              className="sig-textarea w-full mt-2"
              value={value.note || ""}
              onChange={(event) => { setValue({ ...value, note: event.target.value }); setSaved(false); }}
            />
          </label>
          <label className="flex min-h-9 py-1 items-center gap-2 text-sm cursor-pointer">
            <input
              type="checkbox"
              className="h-4 w-4 shrink-0 accent-[var(--sig-accent)] cursor-pointer"
              checked={!!value.acknowledged}
              onChange={(event) => { setValue({ ...value, acknowledged: event.target.checked }); setSaved(false); }}
            />
            <span>我已核对反馈并完成本次复盘</span>
          </label>
          <Button
            size="sm"
            variant="outline"
            className="min-h-9 md:min-h-8"
            disabled={busy}
            onClick={async () => {
              setBusy(true); setError(""); setSaved(false);
              try {
                const response = await authFetch(`${API_BASE}/interview/session/${encodeURIComponent(sessionId)}/reflection`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ note: value.note || "", acknowledged: !!value.acknowledged }) });
                if (!response.ok) throw await readApiError(response);
                setValue(await response.json()); setSaved(true);
              } catch (err) { setError(err instanceof Error ? err.message : "保存失败"); }
              finally { setBusy(false); }
            }}
          >
            {busy ? "正在保存" : "保存复盘"}
          </Button>
          {saved && <p role="status" className="text-xs text-primary">复盘已保存</p>}
        </>
      )}
      {error && <p role="alert" className="text-xs text-red">{error}</p>}
    </section>
  );
}
