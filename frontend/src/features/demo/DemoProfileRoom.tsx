import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Award,
  CheckCircle2,
  GitMerge,
  Lock,
  RotateCcw,
  ShieldAlert,
  TrendingUp,
} from "lucide-react";

/* ─────────────────────────────────────────────────────────────
   DemoProfileRoom — 长期画像、可观测成长雷达 & 证据分离质疑展台
   - 脱敏示例快照 · 零后端调用
   - 纯内联响应式 SVG 图表（零第三方图表库 / 零 ResizeObserver）
   - 严格复用 sig 瑞士编辑 × 终端蓝图设计系统，兼容亮/暗双主题
   ───────────────────────────────────────────────────────────── */

type MergeOp = "ALL" | "ADD" | "UPDATE" | "IMPROVE" | "NOOP";

interface RadarDomainSeed {
  id: string;
  label: string;
  prevMastery: number;
  lastDifficulty: number;
  lastLlmScore: number;
  coverage: number;
  nextBand: string;
  activeWeakCount: number;
  note: string;
}

interface RadarDomainItem extends RadarDomainSeed {
  sessionScore: number;
  sessionWeight: number;
  score: number;
}

interface SessionTrendPoint {
  sessionId: string;
  score: number;
  modeLabel: string;
  focus: string;
  difficultyLabel: string;
  deltaLabel: string;
}

interface Mem0MergeEntry {
  id: string;
  op: Exclude<MergeOp, "ALL">;
  targetField: string;
  beforeSnapshot: string;
  stage1Extracted: string;
  stage2Merged: string;
  rationale: string;
}

interface WeakPointCardItem {
  id: string;
  topicLabel: string;
  title: string;
  rawScore: string;
  difficulty: number;
  sessionId: string;
  questionId: string;
  matchMethod: "stable_id" | "exact_text";
  legacyMatchBadge?: string;
  llmObservation: string;
  defaultDisputeNote: string;
  srSummary: string;
}

const RAW_RADAR_DOMAINS: RadarDomainSeed[] = [
  {
    id: "agent",
    label: "Agent 编排",
    prevMastery: 82,
    lastDifficulty: 5,
    lastLlmScore: 8.7,
    coverage: 1.0,
    nextBand: "L4-L5 架构边界与故障恢复压测",
    activeWeakCount: 0,
    note: "单进程有界工具循环、action_id 持久化绑定 ai_runs 与代际围栏推导扎实。",
  },
  {
    id: "rag",
    label: "Hybrid RAG",
    prevMastery: 86,
    lastDifficulty: 5,
    lastLlmScore: 9.1,
    coverage: 1.0,
    nextBand: "L5 生产容量估算与评测置信下界深挖",
    activeWeakCount: 1,
    note: "熟悉共享种子 BM25 + Qdrant RRF 融合及 Wilson 95% 置信下界基准。",
  },
  {
    id: "async",
    label: "Python 异步",
    prevMastery: 72,
    lastDifficulty: 5,
    lastLlmScore: 8.2,
    coverage: 1.0,
    nextBand: "L3-L4 事件循环阻塞与跨线程上下文传播",
    activeWeakCount: 1,
    note: "能区分 asyncio.to_thread 与长驻队列 worker 的 ContextVar 边界。",
  },
  {
    id: "sqlite",
    label: "SQLite/事务",
    prevMastery: 73,
    lastDifficulty: 4,
    lastLlmScore: 8.5,
    coverage: 1.0,
    nextBand: "L3 并发写锁争用与崩溃恢复幂等",
    activeWeakCount: 1,
    note: "WAL 读写并发原理清晰，但 DEFERRED 读升级写锁快速失败细节仍需巩固。",
  },
  {
    id: "security",
    label: "系统安全",
    prevMastery: 79,
    lastDifficulty: 5,
    lastLlmScore: 8.4,
    coverage: 1.0,
    nextBand: "L4 多租户路径隔离与 Prompt 注入清洗",
    activeWeakCount: 0,
    note: "租户目录防穿越与动态检索 XML/评估标记转义边界回答完整。",
  },
  {
    id: "distributed",
    label: "分布式设计",
    prevMastery: 65,
    lastDifficulty: 4,
    lastLlmScore: 7.5,
    coverage: 1.0,
    nextBand: "L2-L3 分区重平衡、幂等消费与租约锁基础",
    activeWeakCount: 0,
    note: "单机架构取舍清楚，跨节点队列再均衡与死信治理实战案例较少。",
  },
];

/** Derived directly via `backend/memory.py:1478` (`session_weight = coverage * 0.4`). */
const RADAR_DOMAINS: RadarDomainItem[] = RAW_RADAR_DOMAINS.map((item) => {
  const sessionScore = Number(
    ((item.lastDifficulty / 5) * (item.lastLlmScore / 10) * 100).toFixed(1),
  );
  const sessionWeight = Number((item.coverage * 0.4).toFixed(2));
  const score = Number(
    (item.prevMastery * (1 - sessionWeight) + sessionScore * sessionWeight).toFixed(1),
  );
  return {
    ...item,
    sessionScore,
    sessionWeight,
    score,
  };
});

const SESSION_TREND: SessionTrendPoint[] = [
  {
    sessionId: "S-12",
    score: 58,
    modeLabel: "专项特训",
    focus: "Python 异步与线程池隔离",
    difficultyLabel: "L2 基础应用",
    deltaLabel: "基线会话",
  },
  {
    sessionId: "S-13",
    score: 62,
    modeLabel: "简历模拟面试",
    focus: "Hybrid RAG 召回口径核验",
    difficultyLabel: "L3 工程机制",
    deltaLabel: "+4 pts",
  },
  {
    sessionId: "S-14",
    score: 61,
    modeLabel: "专项特训",
    focus: "SQLite WAL 事务与 SAVEPOINT",
    difficultyLabel: "L3 工程机制",
    deltaLabel: "-1 pt",
  },
  {
    sessionId: "S-15",
    score: 67,
    modeLabel: "岗位 JD 备面",
    focus: "Agent 运行时超时与并发准入",
    difficultyLabel: "L3 工程机制",
    deltaLabel: "+6 pts",
  },
  {
    sessionId: "S-16",
    score: 71,
    modeLabel: "SM-2 到期复习",
    focus: "ContextVar 与后台任务追踪轴",
    difficultyLabel: "L3 工程机制",
    deltaLabel: "+4 pts",
  },
  {
    sessionId: "S-17",
    score: 74,
    modeLabel: "简历模拟面试",
    focus: "Reranker 512 截断与按路重排",
    difficultyLabel: "L4 架构权衡",
    deltaLabel: "+3 pts",
  },
  {
    sessionId: "S-18",
    score: 78,
    modeLabel: "专项特训",
    focus: "Qdrant on-disk + int8 内存画像",
    difficultyLabel: "L4 架构权衡",
    deltaLabel: "+4 pts",
  },
  {
    sessionId: "S-19",
    score: 81,
    modeLabel: "简历模拟面试",
    focus: "全链路容错、前缀缓存与证据账本",
    difficultyLabel: "L4 架构权衡",
    deltaLabel: "+3 pts",
  },
];

const MEM0_DIFF_ENTRIES: Mem0MergeEntry[] = [
  {
    id: "merge-add",
    op: "ADD",
    targetField: "strong_point_ops[0] → strong_points[+1] · topic: rag_vector",
    beforeSnapshot: "（存量 profile.json strong_points 中尚无 Qdrant 量化存储布局条目）",
    stage1Extracted:
      "候选人完整推导出 2C2G 下 Qdrant int8 常驻 RAM 粗排 + on-disk 原向量 rescore 的延迟/内存交换，并说明存量分片需显式 retrofit。",
    stage2Merged:
      '+ { "action": "ADD", "point": "掌握 Qdrant int8 RAM 粗排 + on-disk 原向量重打分与存量分片显式 retrofit", "topic": "rag_vector", "first_seen": "2026-12-16T14:20:00Z" }',
    rationale: "全新验证通过的高阶工程强项，不在 existing_strong 集合内，执行 strong_point_ops ADD 原子追加。",
  },
  {
    id: "merge-update",
    op: "UPDATE",
    targetField: "weak_point_ops[0] → weak_points[index=1] · topic: sqlite",
    beforeSnapshot:
      '{ "id": "wp_042", "point": "SQLite WAL 写锁超时与事务隔离边界模糊", "topic": "sqlite", "times_seen": 1, "last_seen": "2026-12-10T09:15:00Z" }',
    stage1Extracted:
      "已掌握 WAL 读写并发，但在 DEFERRED 读快照升级写锁遇到并发已提交写事务时漏答立即抛 SQLITE_BUSY（跳过 busy_timeout）。",
    stage2Merged:
      '~ { "action": "UPDATE", "index": 1, "new_point": "SQLite WAL DEFERRED 读快照升级写锁冲突跳过 busy_timeout 边界" } → times_seen: 1 → 2, last_seen 已刷新',
    rationale: "同领域（scope=\"sqlite\"）命中既有薄弱点语义，原位精炼 new_point 表述并递增 times_seen (+1)，避免 weak_points 无界重复膨胀。",
  },
  {
    id: "merge-improve",
    op: "IMPROVE",
    targetField: "weak_point_ops / improvements 门控 · topic: python_async",
    beforeSnapshot:
      '{ "id": "wp_031", "point": "Python ContextVar 跨长驻队列 worker 传播语义", "sr": { "consecutive_high": 1, "last_score": 8 } }',
    stage1Extracted:
      "候选人本场完整答出 EmbeddingTaskQueue.submit() 显式快照 origin_request_id，Stage-2 LLM 输出 IMPROVE 毕业提议。",
    stage2Merged:
      "⊘ GATED BY memory.py:1366（拦截单次 LLM IMPROVE 直通毕业 · 保持活跃态 consecutive_high=1/3，毕业严格要求 SM-2 连续 3 次得分 ≥ 7）",
    rationale: "memory.py 显式忽略模型单场 IMPROVE 提议，防止偶发单次发挥过早注销薄弱点；毕业权唯一归属 spaced_repetition.py 确定性三连 ≥7 分规则。",
  },
  {
    id: "merge-noop",
    op: "NOOP",
    targetField: "weak_point_ops[1] / strong_point_ops[1] · topic: agent_orchestration",
    beforeSnapshot:
      '{ "point": "熟悉 LangGraph SqliteSaver 状态机跨重启持久化与 volatile turn_ctx 动态检索注入", "topic": "agent_orchestration" }',
    stage1Extracted:
      "候选人熟悉 LangGraph 面试状态机 SQLite 持久化与固定系统前缀命中网关缓存。",
    stage2Merged: '≡ { "action": "NOOP" }（零文件改写 · 向量记忆侧余弦相似度 0.86 ≥ 0.75 自动走语义去重合并）',
    rationale: "语义已被同领域存量条目完全覆盖，Stage-2 裁决 NOOP 跳过写盘亦不虚增 times_seen，杜绝重复同义句污染上下文。",
  },
];

const ACTIVE_WEAK_POINTS: WeakPointCardItem[] = [
  {
    id: "WP-042",
    topicLabel: "SQLite/事务",
    title: "SQLite WAL 单写者锁与事务边界",
    rawScore: "5.5 / 10",
    difficulty: 4,
    sessionId: "S-18",
    questionId: "q_s18_04",
    matchMethod: "stable_id",
    llmObservation:
      "模型评估摘录：回答提到了 WAL 允许并发读与 busy_timeout=5000ms，但遗漏了默认 DEFERRED 读快照升级写锁遇到并发已提交写事务时会立即返回 SQLITE_BUSY 而不等待超时。",
    defaultDisputeNote:
      "当时后半段明确补充了写路径需显式 BEGIN IMMEDIATE 抢占写锁，语音转写截断了末尾两句，申请排除重复低阶轰炸。",
    srSummary: "ease_factor=2.22 · interval=1d · consecutive_high=0/3",
  },
  {
    id: "WP-031",
    topicLabel: "Python 异步",
    title: "Python ContextVar 跨线程池传播语义",
    rawScore: "6.0 / 10",
    difficulty: 4,
    sessionId: "S-16",
    questionId: "q_s16_02",
    matchMethod: "stable_id",
    legacyMatchBadge: "历史会话 #S-09 含 1 条 substring_match（子串匹配 · 已显式标注区分）",
    llmObservation:
      "模型评估摘录：正确说明了 asyncio.to_thread 会自动复制当前 Context，但在解释 lifespan 常驻队列 worker 为何拿不到请求级 request_id 时未点明需要在 submit() 栈显式快照 origin_request_id。",
    defaultDisputeNote:
      "该点已在 S-19 追问中完整答出 submit() 快照与 worker bind(stage='bg:*') 机制，无需继续按旧薄弱点高频派题。",
    srSummary: "ease_factor=2.36 · interval=3d · consecutive_high=1/3",
  },
  {
    id: "WP-019",
    topicLabel: "Hybrid RAG",
    title: "Reranker 512 字符截断与多路意图混叠",
    rawScore: "6.5 / 10",
    difficulty: 4,
    sessionId: "S-17",
    questionId: "q_s17_07",
    matchMethod: "stable_id",
    llmObservation:
      "模型评估摘录：指出了多路 query 拼接会触发 MAX_QUERY_CHARS=512 截断，但在单路超长 JD 场景误答为取前 512 字符，未区分「前缀截短」与「技术信号段蒸馏（_jd_signal_excerpt）」。",
    defaultDisputeNote:
      "当时口误说成取前段摘要，随即在同轮追问中纠正为抽取末尾任职要求技术栈关键词，标记不作为持续薄弱项。",
    srSummary: "ease_factor=2.36 · interval=3d · consecutive_high=0/3",
  },
];

function mergeOpBadgeClass(op: Exclude<MergeOp, "ALL">): string {
  switch (op) {
    case "ADD":
      return "sig-badge-success";
    case "UPDATE":
      return "sig-badge-info";
    case "IMPROVE":
      return "sig-badge-accent";
    case "NOOP":
      return "";
  }
}

function polarToCartesian(cx: number, cy: number, radius: number, index: number, total: number) {
  const angle = -Math.PI / 2 + (index * 2 * Math.PI) / total;
  return {
    x: Number((cx + radius * Math.cos(angle)).toFixed(1)),
    y: Number((cy + radius * Math.sin(angle)).toFixed(1)),
  };
}

export default function DemoProfileRoom() {
  const { token } = useAuth();
  const isAuthenticated = Boolean(token);
  const [selectedDomainId, setSelectedDomainId] = useState<string>("rag");
  const [selectedSessionId, setSelectedSessionId] = useState<string>("S-19");
  const [mergeFilter, setMergeFilter] = useState<MergeOp>("ALL");

  // Disputed weak-point IDs map (all 3 active by default)
  const [disputedMap, setDisputedMap] = useState<Record<string, boolean>>({
    "WP-042": false,
    "WP-031": false,
    "WP-019": false,
  });

  const selectedDomain = useMemo(
    () => RADAR_DOMAINS.find((d) => d.id === selectedDomainId) ?? RADAR_DOMAINS[0],
    [selectedDomainId],
  );

  const selectedSession = useMemo(
    () => SESSION_TREND.find((s) => s.sessionId === selectedSessionId) ?? SESSION_TREND[SESSION_TREND.length - 1],
    [selectedSessionId],
  );

  const visibleMergeEntries = useMemo(
    () =>
      mergeFilter === "ALL"
        ? MEM0_DIFF_ENTRIES
        : MEM0_DIFF_ENTRIES.filter((item) => item.op === mergeFilter),
    [mergeFilter],
  );

  const activeWeakPointCount = useMemo(
    () => ACTIVE_WEAK_POINTS.filter((wp) => !disputedMap[wp.id]).length,
    [disputedMap],
  );

  const disputedCount = ACTIVE_WEAK_POINTS.length - activeWeakPointCount;

  // Radar SVG geometry
  const radarCx = 230;
  const radarCy = 158;
  const radarMaxR = 102;
  const radarTotal = RADAR_DOMAINS.length;

  const radarDataPolygon = RADAR_DOMAINS.map((d, i) => {
    const pt = polarToCartesian(radarCx, radarCy, (d.score / 100) * radarMaxR, i, radarTotal);
    return `${pt.x},${pt.y}`;
  }).join(" ");

  // Trend SVG geometry
  const plotLeft = 44;
  const plotRight = 476;
  const plotTop = 24;
  const plotBottom = 172;
  const plotWidth = plotRight - plotLeft;
  const plotHeight = plotBottom - plotTop;
  const yMin = 40;
  const yMax = 100;

  const trendCoords = SESSION_TREND.map((pt, idx) => {
    const x = Number((plotLeft + (idx / (SESSION_TREND.length - 1)) * plotWidth).toFixed(1));
    const y = Number(
      (plotBottom - ((pt.score - yMin) / (yMax - yMin)) * plotHeight).toFixed(1),
    );
    return { ...pt, x, y };
  });

  const trendPolyline = trendCoords.map((p) => `${p.x},${p.y}`).join(" ");
  const trendAreaPath = `${plotLeft},${plotBottom} ${trendPolyline} ${plotRight},${plotBottom}`;

  const priorWeight = Number((1 - selectedDomain.sessionWeight).toFixed(2));

  const toggleDispute = (wpId: string) => {
    setDisputedMap((prev) => ({
      ...prev,
      [wpId]: !prev[wpId],
    }));
  };

  return (
    <div className="w-full max-w-[1160px] mx-auto px-4 sm:px-8 pt-6 md:pt-8 pb-4 space-y-8 text-[color:var(--sig-fg)]">
      {/* ── Top Editorial Header Strip ── */}
      <header className="sig-card p-6 md:p-8 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="sig-kicker text-[11.5px] text-[color:var(--sig-accent)]">
            DEMO / PROFILE &amp; EVIDENCE · 脱敏示例快照 · 零后端调用
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="sig-badge sig-badge-accent sig-mono">
              脱敏示例快照 · 零后端调用
            </span>
            <span className="sig-badge sig-mono">
              profile.json 文件即真相 · 原子事务锁
            </span>
          </div>
        </div>

        <div className="flex flex-col lg:flex-row lg:items-end justify-between gap-5">
          <div className="space-y-2.5 max-w-4xl">
            <h1 className="sig-display text-2xl sm:text-3xl md:text-[32px] leading-[1.12] tracking-[-0.025em] text-[color:var(--sig-fg)]">
              成长报告：Mem0 风格长期画像、确定性掌握度与可质疑学习证据
            </h1>
            <p className="text-[13.5px] md:text-sm leading-relaxed text-[color:var(--sig-dim)]">
              拒绝一次性问答与不可解释的“黑盒能力分”：每场会话产出的观察经{" "}
              <code className="sig-mono text-[12.5px] text-[color:var(--sig-fg)]">memory.py</code>{" "}
              两阶段提取归并，掌握度由确定性代码公式推进，而{" "}
              <code className="sig-mono text-[12.5px] text-[color:var(--sig-fg)]">memory_evidence.py</code>{" "}
              赋予用户对任意模型误判一键争议剔除的权利，同时永久锁定原始评分不篡改历史账本。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5 shrink-0">
            <Link
              to="/demo/knowledge"
              className="sig-btn sig-mono text-[12px]"
            >
              <ArrowLeft size={13} aria-hidden="true" /> 知识训练场展台
            </Link>
            <Link
              to={isAuthenticated ? "/profile" : "/login"}
              className="sig-btn sig-btn-accent sig-mono text-[12px]"
            >
              {isAuthenticated ? "进入真实对应页面" : "登录真实系统"} <ArrowRight size={13} aria-hidden="true" />
            </Link>
          </div>
        </div>
      </header>

      {/* ── Section 1: Observability Row (2 Responsive Inline SVG Blueprint Charts) ── */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-6" aria-label="能力掌握度雷达与跨会话成长趋势">
        {/* Left: 6-Axis Mastery Radar (0-100) */}
        <div className="lg:col-span-6 sig-card overflow-hidden flex flex-col justify-between">
          <div className="px-5 py-4 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Activity size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
              <span className="sig-mono text-[12px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-fg)]">
                01A // 6-AXIS MASTERY RADAR (0–100)
              </span>
            </div>
            <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
              点击任一维度检视确定性加权拆解
            </span>
          </div>

          <div className="p-5 space-y-4">
            {/* Inline Responsive SVG Radar Chart */}
            <div className="w-full rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2">
              <svg
                viewBox="0 0 460 316"
                className="w-full h-auto block select-none"
                role="img"
                aria-label="六维技术领域掌握度雷达图"
              >
                {/* Concentric hexagonal rings: 25, 50, 75, 100 */}
                {[25, 50, 75, 100].map((ring) => {
                  const pts = RADAR_DOMAINS.map((_, idx) => {
                    const p = polarToCartesian(
                      radarCx,
                      radarCy,
                      (ring / 100) * radarMaxR,
                      idx,
                      radarTotal,
                    );
                    return `${p.x},${p.y}`;
                  }).join(" ");
                  return (
                    <g key={ring}>
                      <polygon
                        points={pts}
                        fill="none"
                        stroke={ring === 75 ? "var(--sig-line-2)" : "var(--sig-line)"}
                        strokeWidth={1}
                        strokeDasharray={ring === 75 ? "3 3" : undefined}
                      />
                      <text
                        x={radarCx + 5}
                        y={radarCy - (ring / 100) * radarMaxR + 10}
                        fill="var(--sig-faint)"
                        fontSize="9.5"
                        fontFamily="JetBrains Mono, ui-monospace, monospace"
                      >
                        {ring}
                      </text>
                    </g>
                  );
                })}

                {/* Axis spokes */}
                {RADAR_DOMAINS.map((domain, idx) => {
                  const outer = polarToCartesian(radarCx, radarCy, radarMaxR, idx, radarTotal);
                  const isActive = domain.id === selectedDomain.id;
                  return (
                    <line
                      key={domain.id}
                      x1={radarCx}
                      y1={radarCy}
                      x2={outer.x}
                      y2={outer.y}
                      stroke={isActive ? "var(--sig-accent)" : "var(--sig-line)"}
                      strokeWidth={isActive ? 1.75 : 1}
                    />
                  );
                })}

                {/* Data polygon */}
                <polygon
                  points={radarDataPolygon}
                  fill="var(--sig-accent)"
                  fillOpacity={0.16}
                  stroke="var(--sig-accent)"
                  strokeWidth={2.2}
                />

                {/* Interactive vertices & axis labels */}
                {RADAR_DOMAINS.map((domain, idx) => {
                  const pt = polarToCartesian(
                    radarCx,
                    radarCy,
                    (domain.score / 100) * radarMaxR,
                    idx,
                    radarTotal,
                  );
                  const labelPos = polarToCartesian(
                    radarCx,
                    radarCy,
                    radarMaxR + 24,
                    idx,
                    radarTotal,
                  );
                  const isActive = domain.id === selectedDomain.id;
                  const anchor =
                    idx === 0 || idx === 3 ? "middle" : idx < 3 ? "start" : "end";

                  return (
                    <g
                      key={domain.id}
                      onClick={() => setSelectedDomainId(domain.id)}
                      className="cursor-pointer"
                    >
                      {isActive && (
                        <circle
                          cx={pt.x}
                          cy={pt.y}
                          r={8.5}
                          fill="var(--sig-accent)"
                          fillOpacity={0.22}
                        />
                      )}
                      <circle
                        cx={pt.x}
                        cy={pt.y}
                        r={isActive ? 4.8 : 3.6}
                        fill={isActive ? "var(--sig-accent)" : "var(--sig-surface)"}
                        stroke="var(--sig-accent)"
                        strokeWidth={2}
                      />
                      <text
                        x={labelPos.x}
                        y={labelPos.y + 4}
                        textAnchor={anchor}
                        fill={isActive ? "var(--sig-accent)" : "var(--sig-fg)"}
                        fontSize="11.5"
                        fontWeight={isActive ? "700" : "500"}
                        fontFamily="Inter, PingFang SC, Microsoft YaHei, sans-serif"
                      >
                        {domain.label}{" "}
                        <tspan fontFamily="JetBrains Mono, ui-monospace, monospace">
                          {domain.score}
                        </tspan>
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>

            {/* Accessible Domain Selector Buttons */}
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="选择技术领域查看掌握度计算拆解">
              {RADAR_DOMAINS.map((d) => {
                const active = d.id === selectedDomain.id;
                return (
                  <button
                    key={d.id}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setSelectedDomainId(d.id)}
                    className={[
                      "sig-mono text-[11.5px] px-2.5 py-1.5 rounded-[4px] border transition-colors",
                      active
                        ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_12%,transparent)] text-[color:var(--sig-accent)] font-semibold"
                        : "border-[color:var(--sig-line-2)] text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)]",
                    ].join(" ")}
                  >
                    {d.label} · {d.score}
                  </button>
                );
              })}
            </div>

            {/* Selected Domain Deterministic Breakdown Box */}
            <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="sig-mono text-[12px] font-semibold text-[color:var(--sig-fg)]">
                  [{selectedDomain.label}] 当前掌握度 {selectedDomain.score} / 100
                </span>
                <span className="sig-badge sig-badge-accent sig-mono">
                  下次出题：{selectedDomain.nextBand}
                </span>
              </div>

              <div className="text-[12px] leading-relaxed text-[color:var(--sig-fg)] border-l-2 border-[color:var(--sig-accent)] pl-2.5">
                评分输入由 LLM 评估产出；掌握度更新走确定性加权（难度/5 × 得分/10），决定下次出题难度带
              </div>

              <div className="sig-mono text-[11.5px] text-[color:var(--sig-dim)] bg-[color:var(--sig-surface)] border border-[color:var(--sig-line)] rounded-[4px] px-3 py-2 space-y-1">
                <div>
                  本场领域表现分 = ({selectedDomain.lastDifficulty}/5 × {selectedDomain.lastLlmScore}/10) × 100 ={" "}
                  <span className="text-[color:var(--sig-fg)] font-semibold">{selectedDomain.sessionScore}</span>
                  {" "}（满覆盖 session_weight = coverage×0.4 = {selectedDomain.sessionWeight}）
                </div>
                <div>
                  领域雷达更新（memory.py:1478）= round({priorWeight}×{selectedDomain.prevMastery} +{" "}
                  {selectedDomain.sessionWeight}×{selectedDomain.sessionScore}, 1) ={" "}
                  <span className="text-[color:var(--sig-accent)] font-semibold">
                    {selectedDomain.score}
                  </span>
                </div>
                <div className="text-[11px] text-[color:var(--sig-faint)]">
                  注：单条薄弱点掌握度（spaced_repetition.py:168）独立采用 round(0.7×prev + 0.3×contribution) 更新。
                </div>
              </div>

              <p className="text-[12px] text-[color:var(--sig-dim)]">
                画像摘要：{selectedDomain.note}
              </p>
            </div>
          </div>
        </div>

        {/* Right: 8-Session Growth Trend SVG Line Chart + Summary Stats */}
        <div className="lg:col-span-6 sig-card overflow-hidden flex flex-col justify-between">
          <div className="px-5 py-4 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <TrendingUp size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
              <span className="sig-mono text-[12px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-fg)]">
                01B // 8-SESSION GROWTH TREND (S-12 → S-19)
              </span>
            </div>
            <span className="sig-badge sig-badge-success sig-mono">
              58 → 81 (+23 pts)
            </span>
          </div>

          <div className="p-5 space-y-4">
            {/* Inline Responsive SVG Line Chart */}
            <div className="w-full rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2">
              <svg
                viewBox="0 0 500 212"
                className="w-full h-auto block select-none"
                role="img"
                aria-label="最近 8 场训练会话得分成长折线图（S-12 58 分至 S-19 81 分）"
              >
                {/* Horizontal gridlines: 40, 60, 80, 100 */}
                {[40, 60, 80, 100].map((val) => {
                  const y = Number(
                    (plotBottom - ((val - yMin) / (yMax - yMin)) * plotHeight).toFixed(1),
                  );
                  return (
                    <g key={val}>
                      <line
                        x1={plotLeft}
                        y1={y}
                        x2={plotRight}
                        y2={y}
                        stroke="var(--sig-line)"
                        strokeWidth={1}
                      />
                      <text
                        x={plotLeft - 8}
                        y={y + 3.5}
                        textAnchor="end"
                        fill="var(--sig-faint)"
                        fontSize="10"
                        fontFamily="JetBrains Mono, ui-monospace, monospace"
                      >
                        {val}
                      </text>
                    </g>
                  );
                })}

                {/* Target mastery graduation band line at 75 */}
                {(() => {
                  const y75 = Number(
                    (plotBottom - ((75 - yMin) / (yMax - yMin)) * plotHeight).toFixed(1),
                  );
                  return (
                    <g>
                      <line
                        x1={plotLeft}
                        y1={y75}
                        x2={plotRight}
                        y2={y75}
                        stroke="var(--sig-success)"
                        strokeOpacity={0.6}
                        strokeWidth={1}
                        strokeDasharray="4 4"
                      />
                      <text
                        x={plotLeft + 6}
                        y={y75 - 5}
                        textAnchor="start"
                        fill="var(--sig-success)"
                        fontSize="9.5"
                        fontFamily="JetBrains Mono, ui-monospace, monospace"
                      >
                        TARGET ≥ 75
                      </text>
                    </g>
                  );
                })()}

                {/* Area fill & Trend line */}
                <polygon
                  points={trendAreaPath}
                  fill="var(--sig-accent)"
                  fillOpacity={0.11}
                />
                <polyline
                  points={trendPolyline}
                  fill="none"
                  stroke="var(--sig-accent)"
                  strokeWidth={2.25}
                />

                {/* Session vertices */}
                {trendCoords.map((pt) => {
                  const isActive = pt.sessionId === selectedSession.sessionId;
                  return (
                    <g
                      key={pt.sessionId}
                      onClick={() => setSelectedSessionId(pt.sessionId)}
                      className="cursor-pointer"
                    >
                      {isActive && (
                        <line
                          x1={pt.x}
                          y1={plotTop}
                          x2={pt.x}
                          y2={plotBottom}
                          stroke="var(--sig-accent)"
                          strokeOpacity={0.4}
                          strokeWidth={1}
                          strokeDasharray="2 2"
                        />
                      )}
                      {isActive && (
                        <circle
                          cx={pt.x}
                          cy={pt.y}
                          r={8}
                          fill="var(--sig-accent)"
                          fillOpacity={0.22}
                        />
                      )}
                      <circle
                        cx={pt.x}
                        cy={pt.y}
                        r={isActive ? 4.8 : 3.6}
                        fill={isActive ? "var(--sig-accent)" : "var(--sig-surface)"}
                        stroke="var(--sig-accent)"
                        strokeWidth={2}
                      />
                      <text
                        x={pt.x}
                        y={pt.y - 10}
                        textAnchor="middle"
                        fill={isActive ? "var(--sig-accent)" : "var(--sig-fg)"}
                        fontSize="10.5"
                        fontWeight={isActive ? "700" : "500"}
                        fontFamily="JetBrains Mono, ui-monospace, monospace"
                      >
                        {pt.score}
                      </text>
                      <text
                        x={pt.x}
                        y={plotBottom + 20}
                        textAnchor="middle"
                        fill={isActive ? "var(--sig-accent)" : "var(--sig-dim)"}
                        fontSize="10.5"
                        fontWeight={isActive ? "700" : "500"}
                        fontFamily="JetBrains Mono, ui-monospace, monospace"
                      >
                        {pt.sessionId}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>

            {/* Selected Session Inspector Bar */}
            <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-[12px]">
              <div className="flex flex-wrap items-center gap-2">
                <span className="sig-mono font-semibold text-[color:var(--sig-accent)]">
                  #{selectedSession.sessionId}
                </span>
                <span className="sig-badge sig-mono">{selectedSession.modeLabel}</span>
                <span className="text-[color:var(--sig-fg)] font-medium">
                  {selectedSession.focus}
                </span>
              </div>
              <div className="sig-mono text-[11.5px] text-[color:var(--sig-dim)]">
                {selectedSession.difficultyLabel} · 综合得分{" "}
                <span className="text-[color:var(--sig-fg)] font-semibold">
                  {selectedSession.score}
                </span>{" "}
                ({selectedSession.deltaLabel})
              </div>
            </div>

            {/* 4 Vector Memory & Telemetry Summary Stat Tiles */}
            <div className="grid grid-cols-2 gap-3">
              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3">
                <div className="sig-kicker text-[10px]">累计有效会话</div>
                <div className="sig-stat text-xl mt-1 text-[color:var(--sig-fg)]">
                  19
                </div>
                <div className="text-[11px] text-[color:var(--sig-dim)] mt-0.5">
                  训练历史永久保留，不进自动清理
                </div>
              </div>

              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3">
                <div className="sig-kicker text-[10px]">向量记忆条目</div>
                <div className="sig-stat text-xl mt-1 text-[color:var(--sig-accent)]">
                  142 / 500 上限
                </div>
                <div className="text-[11px] text-[color:var(--sig-dim)] mt-0.5">
                  MAX_VECTORS_PER_USER 有界内存预算
                </div>
              </div>

              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3">
                <div className="sig-kicker text-[10px]">时间衰减模型</div>
                <div className="sig-mono text-[13px] font-bold mt-1 text-[color:var(--sig-fg)]">
                  14 天半衰期时间衰减
                </div>
                <div className="text-[11px] text-[color:var(--sig-dim)] mt-0.5">
                  上限 30% 权重 · 防止陈旧失误压过近况
                </div>
              </div>

              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3">
                <div className="sig-kicker text-[10px]">入库去重防线</div>
                <div className="sig-mono text-[13px] font-bold mt-1 text-[color:var(--sig-fg)]">
                  0.75 语义去重
                </div>
                <div className="text-[11px] text-[color:var(--sig-dim)] mt-0.5">
                  numpy / Qdrant 双后端统一余弦阈值
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* ── Section 2: Mem0-Style Two-Stage Profile Merge Diff Viewer (memory.py) ── */}
      <section className="sig-card overflow-hidden" aria-label="Mem0 风格两阶段画像合并 Diff 检视器">
        <div className="px-5 py-4 md:px-6 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <GitMerge size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
            <span className="sig-mono text-[12px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-fg)]">
              02 // MEM0-STYLE TWO-STAGE PROFILE MERGE · memory.py (#S-19)
            </span>
          </div>

          <div className="flex flex-wrap gap-1.5" role="group" aria-label="按画像合并动作筛选">
            {(["ALL", "ADD", "UPDATE", "IMPROVE", "NOOP"] as MergeOp[]).map((op) => {
              const active = mergeFilter === op;
              return (
                <button
                  key={op}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setMergeFilter(op)}
                  className={[
                    "sig-mono text-[11.5px] px-2.5 py-1 rounded-[4px] border transition-colors",
                    active
                      ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_12%,transparent)] text-[color:var(--sig-accent)] font-semibold"
                      : "border-[color:var(--sig-line-2)] text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)]",
                  ].join(" ")}
                >
                  {op === "ALL" ? "全部动作 (4)" : op}
                </button>
              );
            })}
          </div>
        </div>

        <div className="p-5 md:p-6 space-y-5">
          {/* Two-Stage Pipeline Banner */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3.5">
              <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                STAGE 01 // EXTRACT + 1-SHOT REPAIR
              </div>
              <p className="mt-1 text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                从会话 #S-19 对话与评分中提炼结构化观察；若模型输出 JSON 语法破损，共享单次有界修复预算校准后验证入参。
              </p>
            </div>
            <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3.5">
              <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                STAGE 02 // ADD / UPDATE / NOOP + IMPROVE GATE
              </div>
              <p className="mt-1 text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                对照同领域存量条目裁决 <code className="sig-mono">weak_point_ops</code> / <code className="sig-mono">strong_point_ops</code>：新增 ADD、精炼并递增 <code className="sig-mono">times_seen</code> 为 UPDATE、同义重复 NOOP；LLM IMPROVE 提议受门控拦截（严格要求 SM-2 三连 ≥7 分毕业）。
              </p>
            </div>
            <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3.5">
              <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                COMMIT // ATOMIC LOCK &amp; IDEMPOTENCY
              </div>
              <p className="mt-1 text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                通过 per-user 文件互斥锁与 <code className="sig-mono">_applied_operations</code>（上限 512 条）幂等围栏原子落盘，崩溃重试零重复计分。
              </p>
            </div>
          </div>

          {/* 4 Diff Entries */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {visibleMergeEntries.map((entry) => (
              <div
                key={entry.id}
                className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 space-y-3 flex flex-col justify-between"
              >
                <div className="space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className={`sig-badge sig-mono ${mergeOpBadgeClass(entry.op)}`}>
                      OP :: {entry.op}
                    </span>
                    <code className="sig-mono text-[11.5px] text-[color:var(--sig-dim)] break-all sm:break-normal">
                      {entry.targetField}
                    </code>
                  </div>

                  <div className="space-y-2 text-[12px]">
                    <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-2.5">
                      <div className="sig-mono text-[10.5px] text-[color:var(--sig-faint)] mb-0.5">
                        BEFORE // 存量快照
                      </div>
                      <div className="sig-mono text-[11.5px] text-[color:var(--sig-dim)] break-words">
                        {entry.beforeSnapshot}
                      </div>
                    </div>

                    <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-2.5">
                      <div className="sig-mono text-[10.5px] text-[color:var(--sig-info)] mb-0.5">
                        STAGE 1 EXTRACTED // #S-19 新提取观察
                      </div>
                      <div className="text-[12px] text-[color:var(--sig-fg)] leading-relaxed">
                        {entry.stage1Extracted}
                      </div>
                    </div>

                    <div
                      className="rounded-[4px] border p-2.5"
                      style={{
                        borderColor: "color-mix(in srgb, var(--sig-accent) 36%, transparent)",
                        background: "color-mix(in srgb, var(--sig-accent) 6%, var(--sig-surface))",
                      }}
                    >
                      <div className="sig-mono text-[10.5px] text-[color:var(--sig-accent)] mb-0.5">
                        STAGE 2 MERGED // 最终落盘结果
                      </div>
                      <div className="sig-mono text-[11.5px] text-[color:var(--sig-fg)] break-words">
                        {entry.stage2Merged}
                      </div>
                    </div>
                  </div>
                </div>

                <div className="pt-2 border-t border-[color:var(--sig-line)] text-[11.5px] text-[color:var(--sig-dim)]">
                  合并依据：{entry.rationale}
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* ── Section 3: Interactive Learning Evidence & User Dispute Table (memory_evidence.py) ── */}
      <section className="sig-card overflow-hidden" aria-label="学习证据账本与用户争议交互工作台">
        <div className="px-5 py-4 md:px-6 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <ShieldAlert size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
            <span className="sig-mono text-[12px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-fg)]">
              03 // LEARNING EVIDENCE &amp; USER DISPUTE LEDGER · memory_evidence.py
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span className="sig-badge sig-badge-accent sig-mono py-1 px-2.5 text-[11.5px]">
              当前生效待攻克薄弱点数量：{activeWeakPointCount}
            </span>
            {disputedCount > 0 && (
              <span className="sig-badge sig-badge-warning sig-mono py-1 px-2.5 text-[11.5px]">
                已争议排除调度：{disputedCount}
              </span>
            )}
          </div>
        </div>

        <div className="p-5 md:p-6 space-y-6">
          {/* Core Architectural Principle Banner */}
          <div
            className="border rounded-[4px] p-4 flex items-start gap-3"
            style={{
              borderColor: "color-mix(in srgb, var(--sig-accent) 42%, transparent)",
              background: "color-mix(in srgb, var(--sig-accent) 6%, var(--sig-bg))",
            }}
          >
            <Lock size={16} className="text-[color:var(--sig-accent)] mt-0.5 shrink-0" aria-hidden="true" />
            <p className="text-[13px] leading-relaxed text-[color:var(--sig-fg)] font-medium">
              学习证据与模型判断严格分离：每条薄弱点要求精确唯一题号绑定（子串匹配会显式标注）；用户争议后从推荐、SM-2 复习和提示词记忆中剔除，但永久保留原始观察文本与模型评分，绝不篡改历史分数。
            </p>
          </div>

          {/* Live Counter Telemetry Row */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3.5">
              <div className="sig-kicker text-[10px]">ACTIVE WEAK POINTS</div>
              <div className="flex items-baseline gap-2 mt-1">
                <span className="sig-stat text-2xl text-[color:var(--sig-accent)]">
                  {activeWeakPointCount}
                </span>
                <span className="text-[12px] text-[color:var(--sig-dim)]">
                  当前生效待攻克薄弱点数量
                </span>
              </div>
            </div>

            <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3.5">
              <div className="sig-kicker text-[10px]">USER DISPUTED (EXCLUDED)</div>
              <div className="flex items-baseline gap-2 mt-1">
                <span className="sig-stat text-2xl text-[color:var(--sig-warning)]">
                  {disputedCount}
                </span>
                <span className="text-[12px] text-[color:var(--sig-dim)]">
                  已从出题推荐 / SM-2 / Prompt 剔除
                </span>
              </div>
            </div>

            <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3.5">
              <div className="sig-kicker text-[10px]">AUTO-GRADUATED (STREAK ≥ 3)</div>
              <div className="flex items-baseline gap-2 mt-1">
                <span className="sig-stat text-2xl text-[color:var(--sig-success)]">
                  1
                </span>
                <span className="text-[12px] text-[color:var(--sig-dim)]">
                  连续 3 次 ≥7 分 · 已自动毕业
                </span>
              </div>
            </div>
          </div>

          {/* 3 Interactive Active Weak-Point Cards */}
          <div className="space-y-4">
            {ACTIVE_WEAK_POINTS.map((wp) => {
              const isDisputed = Boolean(disputedMap[wp.id]);
              return (
                <div
                  key={wp.id}
                  className={[
                    "border rounded-[6px] p-4 md:p-5 space-y-3.5 transition-colors",
                    isDisputed
                      ? "border-[color:color-mix(in_srgb,var(--sig-warning)_45%,transparent)] bg-[color:color-mix(in_srgb,var(--sig-warning)_4%,var(--sig-bg))]"
                      : "border-[color:var(--sig-line-2)] bg-[color:var(--sig-bg)]",
                  ].join(" ")}
                >
                  <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="sig-mono text-[12px] font-bold text-[color:var(--sig-accent)]">
                        {wp.id}
                      </span>
                      <h3 className="text-[15px] font-semibold text-[color:var(--sig-fg)]">
                        {wp.title}
                      </h3>
                      <span className="sig-badge sig-mono">{wp.topicLabel}</span>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      {/* Locked Raw Model Score — NEVER altered when disputed */}
                      <span
                        className="sig-badge sig-mono py-1 px-2.5 text-[11.5px] text-[color:var(--sig-fg)] border-[color:var(--sig-line-2)] bg-[color:var(--sig-surface)]"
                        title="原始模型评分受账本保护，用户争议仅改变后续调度状态，绝不篡改历史得分"
                      >
                        <Lock size={11} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
                        原始评分锁定：{wp.rawScore}
                      </span>

                      {/* Live Scheduling Badge */}
                      {isDisputed ? (
                        <span className="sig-badge sig-badge-warning sig-mono py-1 px-2.5 text-[11.5px]">
                          <AlertTriangle size={11} aria-hidden="true" />
                          已争议 · 已排除调度与记忆注入
                        </span>
                      ) : (
                        <span className="sig-badge sig-badge-info sig-mono py-1 px-2.5 text-[11.5px]">
                          <CheckCircle2 size={11} aria-hidden="true" />
                          参与推荐与 SM-2
                        </span>
                      )}
                    </div>
                  </div>

                  {/* Evidence Provenance Metadata */}
                  <div className="flex flex-wrap items-center gap-2 text-[11.5px] sig-mono text-[color:var(--sig-dim)]">
                    <span>session_id: #{wp.sessionId}</span>
                    <span>·</span>
                    <span>question_id: {wp.questionId}（精确唯一题号绑定 · {wp.matchMethod}）</span>
                    <span>·</span>
                    <span>difficulty: L{wp.difficulty}/5</span>
                    <span>·</span>
                    <span>{wp.srSummary}</span>
                    {wp.legacyMatchBadge && (
                      <span className="sig-badge sig-badge-warning sig-mono">
                        {wp.legacyMatchBadge}
                      </span>
                    )}
                  </div>

                  {/* Immutable Raw Observation */}
                  <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-3 text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                    {wp.llmObservation}
                  </div>

                  {/* Disputed User Review Note & reviewed_memory_text() effect */}
                  {isDisputed && (
                    <div className="rounded-[4px] border border-[color:color-mix(in_srgb,var(--sig-warning)_40%,transparent)] bg-[color:var(--sig-surface)] p-3 space-y-1.5 text-[12px]">
                      <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-warning)]">
                        USER_CORRECTION // 用户纠偏记录（保留审计轨迹，立即生效于 WeakVectorView）
                      </div>
                      <p className="text-[color:var(--sig-fg)]">
                        备注：“{wp.defaultDisputeNote}”
                      </p>
                      <p className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                        → reviewed_memory_text() 拦截生效：精确薄弱点条目已剔除；包含该句的历史长摘要自动附加前缀「[历史记录中有用户已标记不准确的判断，不作为当前能力结论]」。
                      </p>
                    </div>
                  )}

                  {/* Action Footer */}
                  <div className="pt-2 border-t border-[color:var(--sig-line)] flex flex-wrap items-center justify-between gap-3">
                    <span className="text-[11.5px] text-[color:var(--sig-dim)]">
                      {isDisputed
                        ? "当前状态：review_status = \"disputed\"（原始分数 " + wp.rawScore + " 已锁定保留）"
                        : "当前状态：active_weak_point() = True，按 ease_factor 升序进入到期复习队列"}
                    </span>

                    <button
                      type="button"
                      onClick={() => toggleDispute(wp.id)}
                      className={
                        isDisputed
                          ? "sig-btn sig-btn-accent sig-mono text-[12px] w-full sm:w-auto justify-center"
                          : "sig-btn sig-mono text-[12px] w-full sm:w-auto justify-center"
                      }
                    >
                      {isDisputed ? (
                        <>
                          <RotateCcw size={13} aria-hidden="true" />
                          恢复此项训练建议
                        </>
                      ) : (
                        <>
                          <AlertTriangle size={13} aria-hidden="true" />
                          标记这条判断不准确
                        </>
                      )}
                    </button>
                  </div>
                </div>
              );
            })}

            {/* Graduated Badge Example Card (WP-008) */}
            <div
              className="border rounded-[6px] p-4 md:p-5 space-y-3"
              style={{
                borderColor: "color-mix(in srgb, var(--sig-success) 42%, transparent)",
                background: "color-mix(in srgb, var(--sig-success) 5%, var(--sig-bg))",
              }}
            >
              <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="sig-mono text-[12px] font-bold text-[color:var(--sig-success)]">
                    WP-008
                  </span>
                  <h3 className="text-[15px] font-semibold text-[color:var(--sig-fg)]">
                    LangGraph 系统前缀字节冻结与网关缓存命中统计
                  </h3>
                  <span className="sig-badge sig-mono">Agent 编排</span>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <span className="sig-badge sig-mono py-1 px-2.5 text-[11.5px] text-[color:var(--sig-fg)] border-[color:var(--sig-line-2)] bg-[color:var(--sig-surface)]">
                    <Lock size={11} className="text-[color:var(--sig-success)]" aria-hidden="true" />
                    历史三连高分：7.5 → 8.0 → 8.5 / 10
                  </span>
                  <span className="sig-badge sig-badge-success sig-mono py-1 px-2.5 text-[11.5px]">
                    <Award size={12} aria-hidden="true" />
                    连续 3 次 ≥7 分 · 已自动毕业
                  </span>
                </div>
              </div>

              <p className="text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                毕业轨迹（<code className="sig-mono text-[11.5px]">improved_reason: &quot;spaced_repetition_mastery&quot;</code>）：在会话 #S-13、#S-16、#S-19 连续三次取得 ≥7 分（<code className="sig-mono text-[11.5px]">consecutive_high = 3</code>），已自动退出到期薄弱点队列并幂等写入 <code className="sig-mono text-[11.5px]">strong_points</code>（「已掌握: LangGraph 系统前缀字节冻结与网关缓存命中统计」）。
              </p>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
