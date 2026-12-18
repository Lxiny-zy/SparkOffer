import { useState } from "react";

export default function AssessmentExperiments() {
  const [reports, setReports] = useState<any[]>([]);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState("");
  const caseIds = Array.from(
    new Set(reports.flatMap((report) => (Array.isArray(report.case_ids) ? report.case_ids : []))),
  );
  const comparable = reports.length === 2 && reports.every(r => r.live_execution && r.comparable === true && r.summary?.attempted > 0 && r.summary.valid === r.summary.attempted) && !!reports[0].comparison_signature && reports[0].comparison_signature === reports[1].comparison_signature;
  return <section aria-label="评分方案对照" className="sig-card p-4 mb-6 space-y-3">
    <h2 className="font-semibold">评分方案对照</h2>
    <p className="text-xs text-dim">导入评测 CLI 生成的报告，在本机查看，不上传作答内容。示例标签未经人工复核时不能作为独立效果证明。</p>
    <label className="text-sm text-primary block">导入一至两份评测报告<input className="block mt-2 w-full max-w-full text-xs" type="file" accept=".json" multiple onChange={async event => {
      const inputEl = event.target;
      try {
        const files = Array.from(inputEl.files || []).slice(0, 2);
        if (!files.length) return;
        if (files.some(file => file.size > 5_000_000)) throw new Error("每份报告不得超过 5 MB");
        const next = await Promise.all(files.map(async file => JSON.parse(await file.text())));
        if (next.some(r => !["assessment-benchmark-v1", "assessment-benchmark-v2"].includes(r.schema) || !Array.isArray(r.case_ids) || (r.live_execution && !Array.isArray(r.results)))) throw new Error("报告格式不正确");
        const unionIds = Array.from(new Set(next.flatMap(r => r.case_ids)));
        setReports(next);
        setError("");
        setSelected(prev => (prev && unionIds.includes(prev) ? prev : unionIds[0] || ""));
      } catch (err: any) {
        setError(err.message);
        setReports([]);
      } finally {
        inputEl.value = "";
      }
    }} /></label>
    {error && <p role="alert">{error}</p>}
    {!!reports.length && <p className="text-xs text-dim">{comparable ? "数据、模型配置和规则身份一致，可按策略对照；仍需核对失败案例及标签质量。" : "未形成同口径的双报告对照，以下各自展示。"}</p>}
    <div className="grid md:grid-cols-2 gap-3">{reports.map((report, index) => <article key={index} className="border border-border p-3 rounded text-sm space-y-2">
      <p>{report.policy} · {report.split} · {report.live_execution ? "实际模型运行" : "仅执行计划"}</p>
      <p className="text-xs text-dim">标签状态：{report.annotation_status}</p>
      {report.summary && <dl><div>有效产物：{report.summary.valid}/{report.summary.attempted}</div><div>评分落入示例区间：{report.summary.within_interval}/{report.summary.scored}</div><div>平均区间外误差：{report.summary.mean_interval_error ?? "未观测"}</div><div>用量可观测：{report.summary.usage_observed}/{report.summary.attempted}</div></dl>}
      <details><summary className="cursor-pointer">数据身份</summary><p className="text-xs break-all">{report.dataset_hash}</p></details>
    </article>)}</div>
    {!!reports.length && <label className="block text-sm">查看样本<select className="sig-input block mt-1 py-0 text-base sm:text-xs h-9 px-2.5 w-full sm:w-auto" value={selected} onChange={event => setSelected(event.target.value)}>{caseIds.map((id: string) => <option key={id} value={id}>{id}</option>)}</select></label>}
    <div className="grid md:grid-cols-2 gap-3">{reports.map((report, index) => <div key={index}>{report.results?.filter((row: any) => row.id === selected).map((row: any) => <article key={row.repetition} className="text-sm rounded bg-secondary/30 p-3 space-y-2">
      <p>{row.question}</p><p className="whitespace-pre-wrap text-dim">{row.answer || "空白回答"}</p><p>第 {row.repetition + 1} 次 · {row.status} · {row.score ?? "无有效评分"}</p><p className="text-xs">{row.provider_error_type || row.error_type || row.artifact?.scores?.[0]?.assessment}</p>
    </article>)}</div>)}</div>
  </section>;
}
