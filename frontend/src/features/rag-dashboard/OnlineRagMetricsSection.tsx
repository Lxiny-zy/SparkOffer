import { Fragment, useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  PolarAngleAxis,
  PolarGrid,
  PolarRadiusAxis,
  Radar,
  RadarChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { ChevronDown, ChevronUp, ExternalLink, FileText, GitBranch } from "lucide-react";
import type { RAGMetricsRecord } from "@/api/interview";
import { METRIC_SPEC } from "@/lib/metrics";
import { Card, CardContent } from "@/components/ui/card";
import {
  GenTrendTooltip,
  MetricCard,
  MetricPill,
  RetrievalTrendTooltip,
} from "./RagDashboardPrimitives";
import { halfMeanDelta } from "./ragEvalUtils";

export interface OnlineRagMetricsSectionProps {
  records: RAGMetricsRecord[];
  selectedTopic: string;
  topics: Record<string, any>;
  onOpenSessionReview: (sessionId: string, evaluated?: boolean) => void;
}

function splitTopicKeys(raw?: string | null): string[] {
  if (!raw) return [];
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function formatSingleTopicName(key: string, topics: Record<string, any>): string {
  if (key === "jd_prep") return "JD 备面";
  if (key === "resume_gaps") return topics[key]?.name || "简历补充知识";
  return topics[key]?.name || key;
}

function formatTopicLabel(raw: string | null | undefined, topics: Record<string, any>): string {
  const keys = splitTopicKeys(raw);
  if (keys.length === 0) return "--";
  return keys.map((k) => formatSingleTopicName(k, topics)).join(" / ");
}

function QualityDistTooltip({
  active,
  payload,
  label,
}: {
  active?: boolean;
  payload?: any[];
  label?: string;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="bg-popover text-popover-foreground border border-border rounded-md px-3 py-2 text-xs shadow-lg">
      <div className="font-medium mb-1">{label}</div>
      <div className="space-y-0.5 font-mono tabular-nums">
        {payload.map((entry: any) => (
          <div key={entry.dataKey} className="flex items-center justify-between gap-3">
            <span className="flex items-center gap-1.5 text-muted-fg">
              <span className="w-2 h-2 rounded-xs shrink-0" style={{ backgroundColor: entry.color }} />
              {entry.name}
            </span>
            <span className="font-semibold text-foreground">{entry.value ?? 0}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

export function OnlineRagMetricsSection({
  records,
  selectedTopic,
  topics,
  onOpenSessionReview,
}: OnlineRagMetricsSectionProps) {
  const [expandedSessionId, setExpandedSessionId] = useState<string | null>(null);
  const filtered = useMemo(() => {
    if (!selectedTopic) return records;
    return records.filter((r) => splitTopicKeys(r.topic).includes(selectedTopic));
  }, [records, selectedTopic]);

  const retrievalRecords = useMemo(
    () => filtered.filter((r) => r.stage === "question_gen" && r.relevance != null && Number.isFinite(r.relevance)),
    [filtered],
  );

  const evalRecords = useMemo(
    () => filtered.filter((r) => r.stage === "answer_eval" && r.faithfulness != null && Number.isFinite(r.faithfulness)),
    [filtered],
  );

  const avgRelevance = retrievalRecords.length
    ? retrievalRecords.reduce((s, r) => s + (r.relevance ?? 0), 0) / retrievalRecords.length
    : null;
  const avgFaithfulness = evalRecords.length
    ? evalRecords.reduce((s, r) => s + (r.faithfulness ?? 0), 0) / evalRecords.length
    : null;

  const relevanceDelta = halfMeanDelta(retrievalRecords, (r) => r.relevance);
  const faithfulnessDelta = halfMeanDelta(evalRecords, (r) => r.faithfulness);

  const retrievalTrend = useMemo(
    () =>
      [...retrievalRecords].reverse().map((r, i) => ({
        index: i,
        date: r.created_at?.slice(0, 10) || "",
        topic: formatTopicLabel(r.topic, topics),
        relevance: r.relevance,
        coverage: r.coverage,
        diversity: r.diversity,
        sparse_status: r.detail?.sparse_status as string | undefined,
      })),
    [retrievalRecords, topics],
  );

  const firstHybridMarkerDate = useMemo(() => {
    const idx = retrievalTrend.findIndex((pt) => pt.sparse_status === "applied");
    if (idx <= 0) return null;
    return retrievalTrend[idx].date || null;
  }, [retrievalTrend]);

  const hybridSummary = useMemo(() => {
    let applied = 0;
    let degraded = 0;
    let off = 0;
    let empty = 0;
    let sparseOnlySum = 0;
    let sparseOnlyCount = 0;
    for (const r of retrievalRecords) {
      const status = r.detail?.sparse_status;
      if (status === "applied") applied += 1;
      else if (status === "degraded") degraded += 1;
      else if (status === "off") off += 1;
      else if (status === "empty") empty += 1;
      if (typeof r.detail?.sparse_only_chunks === "number" && Number.isFinite(r.detail.sparse_only_chunks)) {
        sparseOnlySum += r.detail.sparse_only_chunks;
        sparseOnlyCount += 1;
      }
    }
    const totalTracked = applied + degraded + off + empty;
    return {
      totalTracked,
      applied,
      degraded,
      off,
      empty,
      avgSparseOnly: sparseOnlyCount > 0 ? (sparseOnlySum / sparseOnlyCount).toFixed(1) : null,
    };
  }, [retrievalRecords]);

  // User-answer grounding trend: scores the user's submitted answer against
  // retrieved references (answer_eval stage), not model output.
  const genTrend = useMemo(
    () =>
      [...evalRecords].reverse().map((r, i) => ({
        index: i,
        date: r.created_at?.slice(0, 10) || "",
        topic: formatTopicLabel(r.topic, topics),
        faithfulness: r.faithfulness,
        answer_relevance: r.answer_relevance,
        correctness: r.answer_correctness,
      })),
    [evalRecords, topics],
  );

  const radarData = useMemo(() => {
    const byTopic: Record<string, number[]> = {};
    for (const r of retrievalRecords) {
      if (r.relevance == null || !Number.isFinite(r.relevance)) continue;
      const keys = splitTopicKeys(r.topic);
      const targets = selectedTopic ? keys.filter((k) => k === selectedTopic) : (keys.length ? keys : ["unknown"]);
      for (const k of targets) {
        if (!byTopic[k]) byTopic[k] = [];
        byTopic[k].push(r.relevance);
      }
    }
    return Object.entries(byTopic).map(([topic, vals]) => ({
      topic: formatSingleTopicName(topic, topics),
      relevance: Math.round((vals.reduce((a, b) => a + b, 0) / vals.length) * 100),
    }));
  }, [retrievalRecords, selectedTopic, topics]);

  const relSpec = METRIC_SPEC.relevance;
  const relNormMinPct = Math.round(relSpec.normal[0] * 100);
  const relExcPct = Math.round(relSpec.excellent * 100);

  // Buckets follow METRIC_SPEC.relevance.
  const qualityDist = useMemo(() => {
    const spec = METRIC_SPEC.relevance;
    const byTopic: Record<string, { excellent: number; good: number; fair: number; poor: number }> = {};
    for (const r of retrievalRecords) {
      const v = r.relevance ?? 0;
      const keys = splitTopicKeys(r.topic);
      const targets = selectedTopic ? keys.filter((k) => k === selectedTopic) : (keys.length ? keys : ["unknown"]);
      for (const k of targets) {
        if (!byTopic[k]) byTopic[k] = { excellent: 0, good: 0, fair: 0, poor: 0 };
        if (v >= spec.excellent) byTopic[k].excellent++;
        else if (v >= spec.normal[0]) byTopic[k].good++;
        else if (v >= 0.3) byTopic[k].fair++;
        else byTopic[k].poor++;
      }
    }
    return Object.entries(byTopic).map(([topic, d]) => ({
      topic: formatSingleTopicName(topic, topics),
      ...d,
    }));
  }, [retrievalRecords, selectedTopic, topics]);

  const recentSessions = useMemo(() => {
    const map: Record<string, { retrieval?: RAGMetricsRecord; eval?: RAGMetricsRecord }> = {};
    for (const r of filtered) {
      if (!map[r.session_id]) map[r.session_id] = {};
      // Records arrive newest-first; keep only the latest reading per stage.
      if (r.stage === "question_gen" && !map[r.session_id].retrieval) map[r.session_id].retrieval = r;
      else if (r.stage === "answer_eval" && !map[r.session_id].eval) map[r.session_id].eval = r;
    }
    return Object.entries(map)
      .map(([sid, data]) => ({ session_id: sid, ...data }))
      .slice(0, 20);
  }, [filtered]);

  return (
    <>
      <div className="flex items-start gap-3 rounded-md border border-border bg-card px-4 py-3">
        <GitBranch size={15} className="text-primary shrink-0 mt-0.5" />
        <div>
          <div className="text-xs font-medium">在线会话健康监控</div>
          <p className="text-[11px] text-muted-fg mt-0.5">
            以下数据来自真实专项训练 Session：检索侧是无 ground truth 的 embedding 健康信号；作答侧评估的是用户回答是否切题、是否有检索参考依据。
            它们不是上方的固定离线回归结果。
          </p>
        </div>
      </div>

      {records.length === 0 ? (
        <Card>
          <CardContent className="p-8 text-center text-muted-fg">
            <p className="text-lg mb-2">暂无在线会话指标</p>
            <p className="text-sm">完成一次专项训练后，实时检索健康度与用户作答依据质量将在这里展示。</p>
          </CardContent>
        </Card>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <MetricCard
              label="在线平均检索相关度"
              value={avgRelevance}
              delta={relevanceDelta}
              metricKey="relevance"
            />
            <MetricCard
              label="平均作答依据一致性"
              value={avgFaithfulness}
              delta={faithfulnessDelta}
              metricKey="online_faithfulness"
            />
            <div className="rounded-md border border-border bg-card px-4 py-3 text-center">
              <div className="text-[11px] text-muted-fg mb-1">检索 Sessions</div>
              <div className="sig-num text-2xl font-bold text-foreground">{retrievalRecords.length}</div>
            </div>
            <div className="rounded-md border border-border bg-card px-4 py-3 text-center">
              <div className="text-[11px] text-muted-fg mb-1">作答评估 Sessions</div>
              <div className="sig-num text-2xl font-bold text-foreground">{evalRecords.length}</div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-5 gap-4">
            <Card className="lg:col-span-3">
              <CardContent className="p-4">
                <div className="text-xs font-medium text-muted-fg mb-3">在线检索健康趋势</div>
                {retrievalTrend.length >= 2 ? (
                  <ResponsiveContainer width="100%" height={240}>
                    <LineChart data={retrievalTrend} margin={{ top: 8, right: 8, bottom: 4, left: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                      <XAxis dataKey="date" minTickGap={16} tick={{ fontSize: 10, fill: "var(--muted-foreground)" }} />
                      <YAxis
                        width={34}
                        domain={[0, 1]}
                        tickFormatter={(v: number) => `${Math.round(v * 100)}%`}
                        tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
                      />
                      <Tooltip content={<RetrievalTrendTooltip />} />
                      <Legend wrapperStyle={{ fontSize: 10 }} iconSize={8} />
                      {firstHybridMarkerDate && (
                        <ReferenceLine
                          x={firstHybridMarkerDate}
                          stroke="var(--sig-accent)"
                          strokeDasharray="3 3"
                          label={{ value: "启用混合检索", position: "insideTopRight", fontSize: 10, fill: "var(--sig-accent)" }}
                        />
                      )}
                      <Line type="monotone" dataKey="relevance" stroke="var(--primary)" strokeWidth={2} dot={false} name="相关度" />
                      <Line type="monotone" dataKey="coverage" stroke="var(--green)" strokeWidth={1.5} dot={false} name="覆盖度" />
                      <Line type="monotone" dataKey="diversity" stroke="var(--warning)" strokeWidth={1.5} dot={false} name="多样性" />
                    </LineChart>
                  </ResponsiveContainer>
                ) : (
                  <div className="h-[240px] flex items-center justify-center text-sm text-muted-fg">
                    需要至少 2 条数据才能显示趋势
                  </div>
                )}
              </CardContent>
            </Card>

            <Card className="lg:col-span-2">
              <CardContent className="p-4">
                <div className="text-xs font-medium text-muted-fg mb-3">Topic 相关度</div>
                {radarData.length >= 3 ? (
                  <ResponsiveContainer width="100%" height={240}>
                    <RadarChart data={radarData} cx="50%" cy="50%" outerRadius="70%">
                      <PolarGrid stroke="var(--border)" />
                      <PolarAngleAxis
                        dataKey="topic"
                        tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
                        tickFormatter={(v: string) => (v.length > 5 ? `${v.slice(0, 5)}…` : v)}
                      />
                      <PolarRadiusAxis domain={[0, 100]} tick={{ fontSize: 9, fill: "var(--muted-foreground)" }} />
                      <Radar dataKey="relevance" stroke="var(--primary)" fill="var(--primary)" fillOpacity={0.2} strokeWidth={2} />
                    </RadarChart>
                  </ResponsiveContainer>
                ) : (
                  <div className="h-[240px] flex items-center justify-center text-sm text-muted-fg">
                    需要至少 3 个 topic 数据
                  </div>
                )}
              </CardContent>
            </Card>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <Card>
              <CardContent className="p-4">
                <div className="text-xs font-medium text-muted-fg mb-3">在线检索健康分布</div>
                {qualityDist.length > 0 ? (
                  <ResponsiveContainer width="100%" height={220}>
                    <BarChart data={qualityDist} margin={{ top: 8, right: 8, bottom: 4, left: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                      <XAxis dataKey="topic" minTickGap={16} tick={{ fontSize: 10, fill: "var(--muted-foreground)" }} />
                      <YAxis width={34} tick={{ fontSize: 10, fill: "var(--muted-foreground)" }} />
                      <Tooltip content={<QualityDistTooltip />} cursor={{ fill: "var(--muted)" }} />
                      <Legend wrapperStyle={{ fontSize: 10 }} iconSize={8} />
                      <Bar dataKey="excellent" stackId="a" fill="var(--green)" name={`优秀 (≥${relExcPct}%)`} radius={[0, 0, 0, 0]} />
                      <Bar dataKey="good" stackId="a" fill="var(--sig-chart-2)" name={`正常 (${relNormMinPct}-${relExcPct}%)`} />
                      <Bar dataKey="fair" stackId="a" fill="var(--warning)" name={`偏低 (30-${relNormMinPct}%)`} />
                      <Bar dataKey="poor" stackId="a" fill="var(--red)" name="差 (<30%)" radius={[4, 4, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                ) : (
                  <div className="h-[220px] flex items-center justify-center text-sm text-muted-fg">暂无数据</div>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardContent className="p-4">
                <div className="text-xs font-medium text-muted-fg mb-1">用户作答引用 / 依据质量趋势</div>
                <div className="text-[10px] text-muted-fg mb-3">
                  衡量用户答案是否切题、是否可由检索参考支撑；不是模型生成质量。
                </div>
                {genTrend.length >= 2 ? (
                  <ResponsiveContainer width="100%" height={220}>
                    <LineChart data={genTrend} margin={{ top: 8, right: 8, bottom: 4, left: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                      <XAxis dataKey="date" minTickGap={16} tick={{ fontSize: 10, fill: "var(--muted-foreground)" }} />
                      <YAxis
                        width={34}
                        domain={[0, 1]}
                        tickFormatter={(v: number) => `${Math.round(v * 100)}%`}
                        tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
                      />
                      <Tooltip content={<GenTrendTooltip />} />
                      <Legend wrapperStyle={{ fontSize: 10 }} iconSize={8} />
                      <Line type="monotone" dataKey="faithfulness" stroke="var(--sig-chart-2)" strokeWidth={2} dot={false} name="依据一致性" />
                      <Line type="monotone" dataKey="answer_relevance" stroke="var(--sig-chart-1)" strokeWidth={1.5} dot={false} name="回答切题度" />
                      <Line type="monotone" dataKey="correctness" stroke="var(--sig-chart-3)" strokeWidth={1.5} dot={false} name="综合依据质量" />
                    </LineChart>
                  </ResponsiveContainer>
                ) : (
                  <div className="h-[220px] flex items-center justify-center text-sm text-muted-fg">
                    需要至少 2 条评估数据
                  </div>
                )}
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardContent className="p-4">
              <div className="flex items-center justify-between gap-2 flex-wrap mb-3">
                <div className="text-xs font-medium text-muted-fg">近期在线 Session 明细</div>
                {hybridSummary.totalTracked > 0 && (
                  <div className="text-[11px] text-muted-fg font-mono flex flex-wrap items-center gap-2">
                    <span>
                      混合检索：已生效 {hybridSummary.applied} · 降级 {hybridSummary.degraded} · 关闭 {hybridSummary.off}
                      {hybridSummary.empty > 0 ? ` · 空语料 ${hybridSummary.empty}` : ""}
                    </span>
                    {hybridSummary.avgSparseOnly != null && (
                      <span>· 平均仅关键词 +{hybridSummary.avgSparseOnly} 条</span>
                    )}
                  </div>
                )}
              </div>
              {recentSessions.length === 0 ? (
                <div className="py-8 text-center text-sm text-muted-fg">暂无数据</div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[720px] text-[12px]">
                    <thead>
                      <tr className="border-b border-border text-muted-fg">
                        <th className="text-left py-2 px-2 font-medium">Session</th>
                        <th className="text-left py-2 px-2 font-medium">Topic</th>
                        <th className="text-center py-2 px-2 font-medium">相关度</th>
                        <th className="text-center py-2 px-2 font-medium">覆盖</th>
                        <th className="text-center py-2 px-2 font-medium">多样</th>
                        <th className="text-center py-2 px-2 font-medium">依据一致</th>
                        <th className="text-center py-2 px-2 font-medium">回答切题</th>
                        <th className="text-center py-2 px-2 font-medium">日期</th>
                        <th className="py-2 px-2"></th>
                      </tr>
                    </thead>
                    <tbody>
                      {recentSessions.map(({ session_id, retrieval, eval: evalR }) => {
                        const detail = (retrieval?.detail ?? {}) as Record<string, any>;
                        const denseChunks = typeof detail.dense_chunks === "number" ? detail.dense_chunks : null;
                        const sparseChunks = typeof detail.sparse_chunks === "number" ? detail.sparse_chunks : null;
                        const sparseOnly = typeof detail.sparse_only_chunks === "number" ? detail.sparse_only_chunks : null;
                        const sparseStatus = detail.sparse_status as string | undefined;
                        const sparseFailures = Array.isArray(detail.sparse_failures) ? detail.sparse_failures : [];
                        const chunkDetails: Array<Record<string, any>> = Array.isArray(detail.chunk_details)
                          ? detail.chunk_details
                          : [];
                        const isChunksOpen = expandedSessionId === session_id;
                        return (
                        <Fragment key={session_id}>
                          <tr className="border-b border-border/50 hover:bg-muted/30 transition-colors">
                            <td className="py-2 px-2 sig-num text-[11px] text-muted-fg">
                              <div className="inline-flex items-center gap-1.5 flex-wrap">
                                <span>{session_id.slice(0, 8)}</span>
                                {Boolean(detail.from_cache) && (
                                  <span
                                    className="sig-badge text-[10px] py-0.5 px-1.5"
                                    title="本次检索命中上下文缓存，指标沿用缓存源检索结果"
                                  >
                                    缓存复用
                                  </span>
                                )}
                                {(denseChunks != null || sparseChunks != null) && (
                                  <span className="sig-badge text-[10px] py-0.5 px-1.5 font-mono">
                                    向量 {denseChunks ?? 0} · 关键词 {sparseChunks ?? 0}
                                    {sparseOnly != null && sparseOnly > 0 ? ` (+${sparseOnly})` : ""}
                                  </span>
                                )}
                                {sparseStatus === "degraded" && (
                                  <span
                                    className="sig-badge sig-badge-warning text-[10px] py-0.5 px-1.5"
                                    title={sparseFailures.length ? sparseFailures.join("；") : "BM25 关键词检索降级"}
                                  >
                                    关键词检索已降级
                                  </span>
                                )}
                                {chunkDetails.length > 0 && (
                                  <button
                                    type="button"
                                    onClick={() => setExpandedSessionId((cur) => (cur === session_id ? null : session_id))}
                                    className="inline-flex items-center gap-0.5 text-[10px] text-primary hover:underline"
                                  >
                                    片段 ({chunkDetails.length})
                                    {isChunksOpen ? <ChevronUp size={11} /> : <ChevronDown size={11} />}
                                  </button>
                                )}
                              </div>
                            </td>
                            <td className="py-2 px-2">
                              {formatTopicLabel(retrieval?.topic || evalR?.topic, topics)}
                            </td>
                            <td className="py-2 px-2 text-center">
                              <MetricPill value={retrieval?.relevance} metricKey="relevance" />
                            </td>
                            <td className="py-2 px-2 text-center">
                              <MetricPill value={retrieval?.coverage} metricKey="coverage" />
                            </td>
                            <td className="py-2 px-2 text-center">
                              <MetricPill value={retrieval?.diversity} metricKey="diversity" />
                            </td>
                            <td className="py-2 px-2 text-center">
                              <MetricPill value={evalR?.faithfulness} metricKey="online_faithfulness" />
                            </td>
                            <td className="py-2 px-2 text-center">
                              <MetricPill value={evalR?.answer_relevance} metricKey="answer_relevance" />
                            </td>
                            <td className="py-2 px-2 text-center sig-num text-muted-fg">
                              {(retrieval?.created_at || evalR?.created_at || "").slice(0, 10)}
                            </td>
                            <td className="py-2 px-2">
                              <button
                                type="button"
                                onClick={() => onOpenSessionReview(session_id, Boolean(evalR))}
                                className="text-primary hover:text-primary/80 transition-colors"
                                title={evalR ? "查看复盘" : "继续训练（尚未完成评估）"}
                                aria-label={evalR ? "查看复盘" : "继续训练"}
                              >
                                <ExternalLink size={13} />
                              </button>
                            </td>
                          </tr>
                          {isChunksOpen && chunkDetails.length > 0 && (
                            <tr className="bg-muted/20 border-b border-border/50">
                              <td colSpan={9} className="px-3 py-2">
                                <div className="sticky left-0 max-w-[calc(100vw-4.5rem)] sm:static sm:max-w-none space-y-1">
                                  {chunkDetails.map((chunk, ci) => (
                                    <div
                                      key={ci}
                                      className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] px-2 py-1 rounded bg-card/50 border border-border/40"
                                    >
                                      <FileText size={11} className="text-muted-fg shrink-0" />
                                      <span className="truncate text-muted-fg flex-1 min-w-0" title={chunk.source}>
                                        {chunk.source || `片段 ${ci + 1}`}
                                      </span>
                                      <span className="font-mono tabular-nums text-[10px] text-muted-fg">
                                        {typeof chunk.score === "number" ? `综合 ${(chunk.score * 100).toFixed(0)}% · ` : ""}
                                        向量 {typeof chunk.dense_score === "number" ? chunk.dense_score.toFixed(3) : "—"} · 关键词{" "}
                                        {typeof chunk.sparse_score === "number" ? chunk.sparse_score.toFixed(3) : "—"}
                                      </span>
                                    </div>
                                  ))}
                                </div>
                              </td>
                            </tr>
                          )}
                        </Fragment>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </CardContent>
          </Card>
        </>
      )}
    </>
  );
}
