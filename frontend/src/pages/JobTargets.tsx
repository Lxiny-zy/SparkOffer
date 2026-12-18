import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Archive, ArrowRight, BriefcaseBusiness, CalendarDays, Check, Loader2, Plus, RefreshCw, RotateCcw } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ApiError } from "../api/client";
import { archiveTarget, getTarget, getTargets, setCurrentTarget, type JobTarget, type TargetSummary } from "../api/workspace";
import JobPrep from "./JobPrep";

export default function JobTargets() {
  const [params, setSearchParams] = useSearchParams();
  const targetId = params.get("target");
  const isNew = params.get("new") === "1";
  const navigate = useNavigate();
  const [items, setItems] = useState<TargetSummary[]>([]);
  const [target, setTarget] = useState<JobTarget>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const [showArchived, setShowArchived] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    const detailPromise = targetId
      ? getTarget(targetId, controller.signal).catch((err: unknown) => {
          if (err instanceof ApiError && err.status === 404) return null;
          throw err;
        })
      : Promise.resolve(undefined);

    Promise.all([getTargets(controller.signal), detailPromise])
      .then(([list, detail]) => {
        if (controller.signal.aborted) return;
        setItems(list.items);
        if (targetId && detail === null) {
          setTarget(undefined);
          setSearchParams({}, { replace: true });
          return;
        }
        if (!targetId && !isNew && list.items.length > 0) {
          const preferred =
            list.items.find((i) => i.is_current && i.status !== "archived") ??
            list.items.find((i) => i.status !== "archived") ??
            list.items[0];
          if (preferred?.id) {
            setSearchParams({ target: preferred.id }, { replace: true });
            return;
          }
        }
        if (detail?.status === "archived" || (targetId && list.items.some((i) => i.id === targetId && i.status === "archived"))) {
          setShowArchived(true);
        }
        setTarget(detail ?? undefined);
        setLoading(false);
      })
      .catch((err: Error) => {
        if (!controller.signal.aborted) {
          setError(err.message);
          setLoading(false);
        }
      });
    return () => controller.abort();
  }, [targetId, isNew, retry, setSearchParams]);

  const changeArchive = async () => {
    if (!target || busy) return;
    setBusy(true);
    try { await archiveTarget(target.id, target.status !== "archived"); setRetry((value) => value + 1); }
    catch (err) { toast.error(err instanceof Error ? err.message : "更新失败"); }
    finally { setBusy(false); }
  };
  const makeCurrent = async () => {
    if (!target || busy) return;
    setBusy(true);
    try { await setCurrentTarget(target.id); setRetry((value) => value + 1); }
    catch (err) { toast.error(err instanceof Error ? err.message : "切换失败"); }
    finally { setBusy(false); }
  };

  return <div className="sig-page workspace-page flex-1 min-h-0 overflow-y-auto"><div className="workspace-inner">
    <header className="workspace-heading"><div><p className="workspace-date"><BriefcaseBusiness size={14} />岗位备战</p><h1>目标岗位</h1></div><Button asChild><Link to="/job-prep?new=1"><Plus size={16} />新建岗位</Link></Button></header>
    {loading ? <div role="status" className="flex items-center gap-2 py-12 text-sm text-dim"><Loader2 size={18} className="animate-spin" />正在加载岗位...</div> : error ? <div className="workspace-error" role="alert"><span>{error}</span><Button size="sm" variant="ghost" onClick={() => setRetry((value) => value + 1)}><RefreshCw size={14} />重试</Button></div> : <div className="job-target-layout">
      <aside className="job-target-index" aria-label="已保存岗位">
        <div className="workspace-section-heading"><h2>已保存岗位</h2><span className="text-xs text-dim">{items.filter((item) => item.status !== "archived").length}</span></div>
        {(() => {
          const visibleItems = items.filter((item) => showArchived || item.status !== "archived");
          return (
            <>
              <div className="job-target-list">{visibleItems.map((item) => <Link key={item.id} to={`/job-prep?target=${item.id}`} className={`job-target-item ${item.id === targetId ? "is-selected" : ""}`} aria-current={item.id === targetId ? "page" : undefined}>
                <span className="flex justify-between gap-2 text-xs text-dim"><span>{item.company || "未填写公司"}</span>{!!item.is_current && <Check size={14} className="text-[color:var(--sig-success)]" />}</span>
                <strong>{item.position}</strong><span className="text-xs text-dim">{item.status === "archived" ? "已归档" : `${item.completed} 次已完成 · ${item.sessions - item.completed} 次进行中`}</span>
                {item.interview_date && <span className="flex items-center gap-1.5 text-xs text-dim mt-2"><CalendarDays size={12} />{item.interview_date}</span>}
              </Link>)}</div>
              {items.length === 0 ? (
                <p className="text-sm text-dim py-4">暂无目标岗位</p>
              ) : visibleItems.length === 0 ? (
                <p className="text-xs text-dim py-3">当前暂无进行中岗位（勾选下方可查看 {items.length} 个已归档岗位）</p>
              ) : null}
            </>
          );
        })()}
        <label className="inline-flex items-center gap-2 mt-4 min-h-9 py-1.5 cursor-pointer text-xs text-dim"><input type="checkbox" className="w-4 h-4 accent-[var(--sig-accent)]" checked={showArchived} onChange={(event) => setShowArchived(event.target.checked)} />显示已归档</label>
      </aside>
      <div className="min-w-0">
        {target && <div className="job-target-toolbar"><Button variant="outline" size="sm" className="min-h-9 md:min-h-8" disabled={busy || target.status === "archived" || !!target.is_current} onClick={() => void makeCurrent()}><Check size={14} />{target.is_current ? "当前目标" : "设为当前目标"}</Button><Button size="icon" variant="ghost" className="min-h-9 min-w-9 md:min-h-8 md:min-w-8" disabled={busy} aria-label={target.status === "archived" ? "恢复岗位" : "归档岗位"} title={target.status === "archived" ? "恢复岗位" : "归档岗位"} onClick={() => void changeArchive()}>{target.status === "archived" ? <RotateCcw size={16} /> : <Archive size={16} />}</Button><Link to="/workspace" className="workspace-inline-link ml-auto">今日任务<ArrowRight size={14} /></Link></div>}
        {target || isNew || items.length === 0 ? <JobPrep key={`${target?.id ?? "new"}:${target?.version ?? 0}:${target?.status ?? "active"}`} initialTarget={target} onSaved={(saved) => { navigate(`/job-prep?target=${saved.id}`, { replace: true }); setRetry((value) => value + 1); }} /> : <div className="job-target-welcome"><BriefcaseBusiness size={32} strokeWidth={1.5} /><h2>选择目标岗位</h2><Button variant="outline" asChild><Link to="/job-prep?new=1"><Plus size={15} />新建岗位</Link></Button></div>}
      </div>
    </div>}
  </div></div>;
}
