import { useState } from "react";
import type { KeyboardEvent } from "react";
import {
  ArrowRight,
  CheckCircle2,
  AlertTriangle,
  ShieldAlert,
  Lock,
  RotateCcw,
  Terminal,
  Layers,
  GitCommitHorizontal,
  Sparkles,
  Check,
  Minus,
} from "lucide-react";

/* ─────────────────────────────────────────────────────────────
   LandingShowcase — 访客页静态脱敏交互演示与工程能力展示
   - 严禁发起任何后端 API 请求；所有数据均为脱敏示例快照
   - 严禁在条件渲染的 tabpanel 内部使用 .sig-reveal（Landing 仅在 mount 时观察一次）
   - 严格复用 sig 设计系统 token 与工具类，兼容亮/暗双主题
   ───────────────────────────────────────────────────────────── */

type SandboxTabId = "jd" | "claim" | "replay";
type GapCategory = "all" | "expression" | "evidence" | "capability";

const SANDBOX_TABS: { id: SandboxTabId; index: string; label: string }[] = [
  { id: "jd", index: "01", label: "岗位缺口拆解" },
  { id: "claim", index: "02", label: "Claim 压力追问" },
  { id: "replay", index: "03", label: "回放与证据质疑" },
];

const HARD_REQUIREMENTS: {
  requirement: string;
  status: "met" | "pending";
  statusLabel: string;
  note: string;
}[] = [
  {
    requirement: "Python / FastAPI 生产后端开发经验 ≥ 2 年",
    status: "met",
    statusLabel: "明确满足",
    note: "简历与历史训练记录可对应异步 API 与持久层实现",
  },
  {
    requirement: "具备 RAG 检索与 Agent 工具编排落地经历",
    status: "met",
    statusLabel: "明确满足",
    note: "有混合检索、工具调用与状态机项目证据",
  },
  {
    requirement: "有 Kafka / Celery 等分布式任务队列生产经验",
    status: "pending",
    statusLabel: "待确认",
    note: "简历仅体现单机有界任务队列，需确认团队是否接受架构迁移背景",
  },
];

const JD_GAPS: {
  id: string;
  category: Exclude<GapCategory, "all">;
  label: string;
  field: string;
  badgeClass: string;
  title: string;
  diagnosis: string;
  nextAction: string;
  demoPath: string;
  demoCta: string;
}[] = [
  {
    id: "g-exp-1",
    category: "expression",
    label: "表达缺口",
    field: "expression_gaps",
    badgeClass: "sig-badge-info",
    title: "“实现知识库检索优化”未对齐 JD 关注的混合召回与隔离词",
    diagnosis: "实际已落地 Dense + BM25 RRF 融合与共享种子 Copy-on-Write，但简历仍写成泛化短句，筛选阶段易被漏判。",
    nextAction: "交接 resume-evidence-audit 按 JD 焦点重写 bullet，仅补实已有设计，不虚构新功能。",
    demoPath: "/demo/assistant?skill=resume-evidence-audit",
    demoCta: "去 05 展台看教练改写轨迹",
  },
  {
    id: "g-evi-1",
    category: "evidence",
    label: "证据不足",
    field: "evidence_gaps",
    badgeClass: "sig-badge-warning",
    title: "“召回率显著提升 / 稳定运行”缺少基线口径与样本边界",
    diagnosis: "只出现结果结论，未写明评测集条数、判定标准（关键词代理 vs 人工标注）及置信下界，现场深挖风险高。",
    nextAction: "回查冻结评测脚本与 reports/baseline.json，补齐样本量、检索路径与耗时边界后再写入简历。",
    demoPath: "/demo/diagnostics?tab=rag",
    demoCta: "去 06 展台核对冻结评测基线",
  },
  {
    id: "g-evi-2",
    category: "evidence",
    label: "证据不足",
    field: "evidence_gaps",
    badgeClass: "sig-badge-warning",
    title: "未说明模型超时与断连场景下的幂等/并发边界",
    diagnosis: "JD 明确考察“长耗时 Agent 任务可靠性”，当前简历侧重正向链路，缺少失败路径与排障实例佐证。",
    nextAction: "补充 1 条真实故障修复（如同步超时槽位占用或幂等租约防迟到回写），并用 resume-claim-grill 压测。",
    demoPath: "/demo/diagnostics?tab=rag",
    demoCta: "去 06 展台核对双轨看板与诊断链",
  },
  {
    id: "g-cap-1",
    category: "capability",
    label: "真实缺口",
    field: "capability_gaps",
    badgeClass: "sig-badge-danger",
    title: "缺少多节点分布式队列消费与死信治理实战",
    diagnosis: "现有项目基于单进程双 worker + SQLite WAL，历史薄弱点记录亦未覆盖分区重平衡与跨节点锁取舍。",
    nextAction: "不硬凑“高并发分布式”措辞；先走聚合补写与专项训练补齐原理，并在面试中讲清为何单机阶段刻意不做。",
    demoPath: "/demo/knowledge?mode=resume",
    demoCta: "去 03 展台看缺口补写与闪卡",
  },
];

const GAP_FILTERS: { id: GapCategory; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "expression", label: "表达缺口" },
  { id: "evidence", label: "证据不足" },
  { id: "capability", label: "真实缺口" },
];

const CLAIM_CATEGORIES = [
  { code: "Ownership", label: "归属权", active: false },
  { code: "Metric", label: "量化指标", active: true },
  { code: "Technical", label: "技术实现", active: false },
  { code: "Architecture", label: "架构权衡", active: false },
  { code: "Result", label: "业务结果", active: false },
];

const REPLAY_STEPS: {
  step: string;
  title: string;
  duration: string;
  detail: string;
  tag?: string;
}[] = [
  {
    step: "01",
    title: "意图登记与租约加锁",
    duration: "12 ms",
    detail: "ai_runs 唯一幂等键防重，签发不可复用 lease token，防止重复点击或迟到 worker 覆盖。",
  },
  {
    step: "02",
    title: "三层上下文与混合检索",
    duration: "418 ms",
    detail: "Dense + BM25 RRF 召回 12 段原文，锁定本轮服务端知识快照供后续评分复用。",
  },
  {
    step: "03",
    title: "流式逐题生成（8 题 JD 定向）",
    duration: "7.8 s",
    detail: "逐题写入 SSE 预览；浏览器切走或断连不取消后台 worker，重连按单调游标续读。",
  },
  {
    step: "04",
    title: "Q04 语义修复替换预览",
    duration: "1.9 s",
    tag: "question_update",
    detail: "校验发现第 4 题偏离 JD 焦点，在有限修复预算内按稳定题号原地替换，不重跑整批。",
  },
  {
    step: "05",
    title: "冻结最终题组与原子绑定",
    duration: "19 ms",
    tag: "sha256: 7c41…e9b2",
    detail: "会话、工作台任务与 run 在单事务提交；后续展开回放直接读物化快照，不调用模型。",
  },
];

interface CoachSkillItem {
  index: string;
  slug: string;
  title: string;
  summary: string;
  prompt: string;
  round1: string;
  round2Tools: string[];
  round2Note: string;
  reference: string;
  round3Note: string;
  deliverable: string;
}

const COACH_SKILLS: CoachSkillItem[] = [
  {
    index: "01",
    slug: "jd-evidence-match",
    title: "岗位匹配与投递决策",
    summary: "对照目标 JD 与简历/画像证据，单列硬性门槛，输出五档证据状态与四档定性投递结论。",
    prompt: "帮我看看这份 AI Agent 后端 JD 值不值得投，硬性门槛有没有卡住，先补哪块最划算？",
    round1: "read_coach_guide(skill=\"jd-evidence-match\")",
    round2Tools: ["get_full_profile", "get_weak_points_detail", "list_topics", "query_knowledge_base"],
    round2Note: "核对已有经历、高频短板与已启用知识库领域，定位可补洞路径。",
    reference: "references/evidence-matrix.md",
    round3Note: "仅在需要细化五档证据判定与四档投递结论门槛时按需加载。",
    deliverable: "硬性门槛审核表 + 证据矩阵 + 四档定性结论（拒绝伪精确百分比）+ 最小补强清单。",
  },
  {
    index: "02",
    slug: "resume-claim-grill",
    title: "简历 Claim 压力追问",
    summary: "按 5 类 Claim 与 6 类高风险信号逐层追问，严格执行卡壳降阶与连续 2 轮无新证据止损。",
    prompt: "把我简历里“Qdrant 混合检索优化”这段问穿，看看面试官最可能抓哪些漏洞。",
    round1: "read_coach_guide(skill=\"resume-claim-grill\")",
    round2Tools: ["get_full_profile", "get_weak_points_detail", "search_history", "get_session_transcript"],
    round2Note: "调取历史 resume 面试逐字稿与重复失分点，优先抽查上次没讲清的断点。",
    reference: "references/claim-question-contract.md",
    round3Note: "按需读取三阶追问阶梯、止损纪律与“简历写强了”的三条诚实出路。",
    deliverable: "高风险 Claim 优先级列表 + 逐题压力追问 + 证据缺口归档与复练建议。",
  },
  {
    index: "03",
    slug: "resume-evidence-audit",
    title: "简历证据链与改写审计",
    summary: "用九段交付证据链拆解项目与 AI 编程过程，转译内部黑话并划清个人与团队边界。",
    prompt: "帮我改写 SparkOffer 这段简历 bullet，我怕把个人动作和结果口径写虚了。",
    round1: "read_coach_guide(skill=\"resume-evidence-audit\")",
    round2Tools: ["get_full_profile", "search_history", "get_session_detail", "search_knowledge_memory"],
    round2Note: "交叉比对历史复盘记录与已验证掌握度，避免把未验证假设写进简历。",
    reference: "references/delivery-evidence-chain.md",
    round3Note: "按需载入九段证据链模板与口径自查表，逐条核对交付阶段与责任边界。",
    deliverable: "九段证据核验清单 + 改写前后对照 bullet + HR 开场白与待补实缺口。",
  },
  {
    index: "04",
    slug: "study-plan",
    title: "7 天复习与冲刺排期",
    summary: "平衡 SM-2 到期复习、高频薄弱点攻克与目标岗位准备，给出可执行日粒度计划。",
    prompt: "距离下周二一面还有 7 天，每天最多 2 小时，帮我排一份不超载的冲刺计划。",
    round1: "read_coach_guide(skill=\"study-plan\")",
    round2Tools: ["get_due_reviews", "get_training_stats", "get_weak_points_detail", "list_trained_topics"],
    round2Note: "先盘点真实到期卡片、近期训练频率与各领域掌握度，避免纸上谈兵排满日程。",
    reference: "references/schedule-heuristics.md",
    round3Note: "按需读取到期项与新题配比规则及考前 48 小时降噪策略。",
    deliverable: "7 天分日任务表 + SM-2 复习配额 + 明确触发 start_interview 的确认入口。",
  },
  {
    index: "05",
    slug: "weak-point-diagnosis",
    title: "薄弱点根因穿透诊断",
    summary: "穿透多次历史得分趋势与作答原文，区分概念误解、表达散乱、边界漏答与迁移失败。",
    prompt: "我最近刷 Redis 和并发老卡在 6 分左右，帮我查查到底一直丢分在哪里？",
    round1: "read_coach_guide(skill=\"weak-point-diagnosis\")",
    round2Tools: ["get_score_trends", "get_weak_points_detail", "search_history", "get_session_transcript"],
    round2Note: "先看分数走势定位平台期，再下钻具体低分会话原文定位重复失分模式。",
    reference: "references/root-cause-checklist.md",
    round3Note: "按需读取四类根因分类核对表，避免把“没答到点上”笼统归因为“基础差”。",
    deliverable: "带会话/题号出处的根因诊断报告 + 针对性纠偏动作与下一轮验证题。",
  },
  {
    index: "06",
    slug: "resume-drill-prep",
    title: "简历缺口定向备面",
    summary: "围绕简历项目锚点排查知识库盲区，排定补齐顺序并衔接知识卡片与模拟面试。",
    prompt: "准备约简历深挖模拟了，先帮我检查一下哪些项目知识点在我知识库里还是空的。",
    round1: "read_coach_guide(skill=\"resume-drill-prep\")",
    round2Tools: ["check_profile", "list_topics", "get_weak_points_detail", "query_knowledge_base"],
    round2Note: "检查简历已就绪状态与对应 topic 原文覆盖度，筛出缺口与低掌握度锚点。",
    reference: "references/gap-priority.md",
    round3Note: "按需加载缺口优先级矩阵，按“高频必问 × 覆盖缺失”排序准备动作。",
    deliverable: "简历锚点覆盖检查表 + 需 AI 补写到 resume_gaps 的条目 + 备面演练顺序。",
  },
  {
    index: "07",
    slug: "offer-decision",
    title: "多 Offer 加权对比谈薪",
    summary: "拆解薪资结构、成长空间、团队稳定度与个人成本，输出透明加权对比与谈薪要点。",
    prompt: "手里有两个后端 Offer，一个总包高但偏业务维护，一个偏 AI 工程但现金少一点，怎么比？",
    round1: "read_coach_guide(skill=\"offer-decision\")",
    round2Tools: ["check_profile", "get_full_profile", "get_training_stats"],
    round2Note: "结合用户长期技术目标与已有能力画像设定权重前提，缺项先向用户确认。",
    reference: "references/offer-comparison-rubric.md",
    round3Note: "按需加载固定现金/绩效/期权折算口径与谈薪沟通底线清单。",
    deliverable: "多维度加权对比矩阵 + 现金流与风险拆解 + 可直接复用的 HR 核实问题。",
  },
];

const COMPARISON_ROWS: {
  dimension: string;
  generic: string;
  sparkoffer: string;
}[] = [
  {
    dimension: "记忆与成长闭环",
    generic: "单次聊天答完即结束，下次出题从零开始；或者直接堆叠聊天记录，标签错了也无法纠正。",
    sparkoffer: "评估 → Mem0 风格二阶段画像合并（ADD/UPDATE/IMPROVE/NOOP）→ 向量记忆 → SM-2 调度；弱点带精确题号证据，允许争议且保留原始评分。",
  },
  {
    dimension: "求职匹配与追问",
    generic: "给出缺乏依据的“78% 匹配度”；简历追问要么泛泛而谈，要么反复车轮战拖垮节奏。",
    sparkoffer: "硬性门槛独立单列，缺口拆分为表达 / 证据 / 真实三层与四档定性结论；5 类 Claim 追问配合卡壳降阶与连续 2 轮无新证据止损。",
  },
  {
    dimension: "Agent 工程边界",
    generic: "重复点击容易建多场训练；刷新/断连丢失进度；工具调用无上限，缺少权限围栏与审计。",
    sparkoffer: "单 Agent + 19 Tools + 7 渐进披露 Skills；3 轮 × 4 调用（2 并发）、ToolPolicy 对称围栏、TurnBudget、幂等租约与零 LLM 物化回放。",
  },
  {
    dimension: "检索与生产运维",
    generic: "只跑本地 Demo 或堆砌重型组件；线上报错靠翻日志，缓存命中与检索质量无从验证。",
    sparkoffer: "Qdrant（on-disk + int8）+ Shared-Seed Copy-on-Write + Dense/BM25 RRF；全链路 request_id、token 账本与内置 /diagnostics，稳跑 2C2G。",
  },
];

const METRICS = [
  {
    value: "1,843",
    label: "后端自动化契约测试",
    sub: "pytest 全量通过 · 2 skipped · 0 failed",
  },
  {
    value: "576 MiB",
    label: "后端容器内存上限",
    sub: "2C2G 宿主机 · Qdrant 192M / Redis 80M / Front 32M",
  },
  {
    value: "98.2%",
    label: "冻结评测 Hit@8",
    sub: "54/55 · Wilson 95% 下界 90.4%",
  },
  {
    value: "0",
    label: "外部监控栈依赖",
    sub: "内置 /diagnostics · 零 Prometheus / psutil",
  },
];

function handleRovingKeyDown<T extends string>(
  event: KeyboardEvent<HTMLElement>,
  items: { id: T }[],
  currentId: T,
  onSelect: (id: T) => void,
  orientation: "horizontal" | "vertical" = "horizontal",
) {
  const prevKey = orientation === "horizontal" ? "ArrowLeft" : "ArrowUp";
  const nextKey = orientation === "horizontal" ? "ArrowRight" : "ArrowDown";
  const idx = items.findIndex((item) => item.id === currentId);
  if (idx === -1) return;
  let nextIdx: number | null = null;
  if (event.key === nextKey) nextIdx = (idx + 1) % items.length;
  else if (event.key === prevKey) nextIdx = (idx - 1 + items.length) % items.length;
  else if (event.key === "Home") nextIdx = 0;
  else if (event.key === "End") nextIdx = items.length - 1;
  if (nextIdx !== null) {
    event.preventDefault();
    onSelect(items[nextIdx].id);
    const tabs = event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]');
    tabs[nextIdx]?.focus();
  }
}

export function InteractiveSandbox({
  onTryLogin,
  onOpenDemo,
}: {
  onTryLogin: () => void;
  onOpenDemo?: (path: string) => void;
}) {
  const [activeTab, setActiveTab] = useState<SandboxTabId>("jd");
  const [gapFilter, setGapFilter] = useState<GapCategory>("all");
  const [stopLossShown, setStopLossShown] = useState(false);
  const [disputed, setDisputed] = useState(false);

  const visibleGaps =
    gapFilter === "all" ? JD_GAPS : JD_GAPS.filter((g) => g.category === gapFilter);

  const gapCount = (cat: GapCategory) =>
    cat === "all" ? JD_GAPS.length : JD_GAPS.filter((g) => g.category === cat).length;

  return (
    <div className="border border-[color:var(--sig-line-2)] rounded-[6px] bg-[color:var(--sig-surface)] overflow-hidden">
      {/* Terminal header bar */}
      <div className="px-4 md:px-6 py-3 bg-[color:var(--sig-surface-2)] border-b border-[color:var(--sig-line)] flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5 min-w-0">
          <span
            className="status-dot shrink-0"
            style={{ background: "var(--sig-accent)" }}
            aria-hidden="true"
          />
          <span className="sig-mono text-[11.5px] tracking-[0.06em] text-[color:var(--sig-fg)] truncate">
            LIVE SNAPSHOT // 脱敏示例快照 · 零后端调用
          </span>
        </div>
        <span className="sig-mono text-[11px] uppercase tracking-[0.14em] text-[color:var(--sig-dim)]">
          Static · Read-Only Preview
        </span>
      </div>

      {/* Tab strip */}
      <div
        role="tablist"
        aria-label="核心交互能力预览"
        className="grid grid-cols-1 sm:grid-cols-3 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-bg)]"
        onKeyDown={(e) => handleRovingKeyDown<SandboxTabId>(e, SANDBOX_TABS, activeTab, setActiveTab, "horizontal")}
      >
        {SANDBOX_TABS.map((tab, i) => {
          const selected = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              id={`sandbox-tab-${tab.id}`}
              aria-selected={selected}
              aria-controls={`sandbox-panel-${tab.id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => setActiveTab(tab.id)}
              className={[
                "relative text-left px-4 md:px-6 py-3.5 md:py-4 transition-colors cursor-pointer flex items-center gap-3",
                i > 0 ? "border-t sm:border-t-0 sm:border-l border-[color:var(--sig-line)]" : "",
                selected
                  ? "bg-[color:var(--sig-surface)] text-[color:var(--sig-fg)]"
                  : "text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)] hover:bg-[color:color-mix(in_srgb,var(--sig-fg)_3%,transparent)]",
              ].join(" ")}
            >
              {selected && (
                <span
                  aria-hidden="true"
                  className="absolute left-0 right-0 bottom-0 h-[2px] bg-[color:var(--sig-accent)]"
                />
              )}
              <span
                className={[
                  "sig-mono text-[11.5px] font-semibold",
                  selected ? "text-[color:var(--sig-accent)]" : "text-[color:var(--sig-faint)]",
                ].join(" ")}
              >
                {tab.index}
              </span>
              <span className="text-[13.5px] md:text-sm font-semibold tracking-[-0.01em]">
                {tab.label}
              </span>
            </button>
          );
        })}
      </div>

      {/* Panel body — strictly no .sig-reveal inside conditional branches */}
      <div className="p-4 sm:p-6 md:p-8">
        {activeTab === "jd" && (
          <div
            role="tabpanel"
            id="sandbox-panel-jd"
            aria-labelledby="sandbox-tab-jd"
            className="space-y-6"
          >
            {/* Target role & verdict */}
            <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4 pb-5 border-b border-[color:var(--sig-line)]">
              <div>
                <div className="sig-kicker text-[11px]">TARGET ROLE // 示例岗位</div>
                <h3 className="mt-1.5 text-lg md:text-xl font-semibold tracking-[-0.015em]">
                  高级 AI Agent 后端工程师
                </h3>
                <p className="mt-1 text-[12.5px] text-[color:var(--sig-dim)]">
                  统一输出四档定性结论（建议投递 / 补充材料后投递 / 谨慎投递 / 暂不建议投递），避免无统计依据的伪精确打分。
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2 shrink-0">
                <span className="sig-badge sig-badge-warning sig-mono py-1.5 px-2.5 text-[11.5px]">
                  <AlertTriangle size={12} aria-hidden="true" />
                  补充材料后投递
                </span>
                <span className="sig-badge sig-mono py-1.5 px-2.5 text-[11px]">
                  拒绝伪精确「78% 匹配度」
                </span>
              </div>
            </div>

            {/* Pinned hard requirements */}
            <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 md:p-5">
              <div className="flex flex-wrap items-baseline justify-between gap-2 mb-3">
                <span className="sig-mono text-[11.5px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-fg)]">
                  硬性门槛独立审核 · hard_requirements
                </span>
                <span className="text-[11.5px] text-[color:var(--sig-dim)]">
                  单列置顶，绝不用加分项抵消
                </span>
              </div>
              <div className="divide-y divide-[color:var(--sig-line)]">
                {HARD_REQUIREMENTS.map((item) => (
                  <div
                    key={item.requirement}
                    className="py-2.5 first:pt-1 last:pb-0 flex flex-col sm:flex-row sm:items-center justify-between gap-2"
                  >
                    <div className="min-w-0">
                      <div className="text-[13px] font-medium text-[color:var(--sig-fg)]">
                        {item.requirement}
                      </div>
                      <div className="mt-0.5 text-[12px] text-[color:var(--sig-dim)]">
                        {item.note}
                      </div>
                    </div>
                    <span
                      className={`sig-badge sig-mono shrink-0 self-start sm:self-center ${
                        item.status === "met" ? "sig-badge-success" : "sig-badge-warning"
                      }`}
                    >
                      {item.status === "met" ? (
                        <CheckCircle2 size={11} aria-hidden="true" />
                      ) : (
                        <AlertTriangle size={11} aria-hidden="true" />
                      )}
                      {item.statusLabel}
                    </span>
                  </div>
                ))}
              </div>
            </div>

            {/* Interactive 3-tier gap filters */}
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="sig-mono text-[11.5px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-dim)]">
                  三层缺口拆解（点击筛选）
                </span>
                <div className="flex flex-wrap gap-1.5" role="group" aria-label="按缺口类型筛选">
                  {GAP_FILTERS.map((f) => {
                    const active = gapFilter === f.id;
                    return (
                      <button
                        key={f.id}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setGapFilter(f.id)}
                        className={[
                          "sig-mono text-[11.5px] px-2.5 py-1.5 rounded-[4px] border transition-colors cursor-pointer",
                          active
                            ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_12%,transparent)] text-[color:var(--sig-accent)] font-semibold"
                            : "border-[color:var(--sig-line-2)] text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)] hover:border-[color:var(--sig-fg)]",
                        ].join(" ")}
                      >
                        {f.label} ({gapCount(f.id)})
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {visibleGaps.map((gap) => (
                  <div
                    key={gap.id}
                    className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 flex flex-col justify-between gap-3"
                  >
                    <div>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className={`sig-badge ${gap.badgeClass}`}>{gap.label}</span>
                        <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                          {gap.field}
                        </span>
                      </div>
                      <h4 className="mt-2.5 text-[13.5px] font-semibold leading-snug text-[color:var(--sig-fg)]">
                        {gap.title}
                      </h4>
                      <p className="mt-1.5 text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                        {gap.diagnosis}
                      </p>
                    </div>
                    <div className="pt-2.5 border-t border-[color:var(--sig-line)] text-[12px] text-[color:var(--sig-fg)]">
                      {onOpenDemo ? (
                        <button
                          type="button"
                          onClick={() => onOpenDemo(gap.demoPath)}
                          className="group w-full text-left cursor-pointer hover:text-[color:var(--sig-accent)] transition-colors"
                        >
                          <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)] mr-1.5">
                            NEXT →
                          </span>
                          <span>{gap.nextAction}</span>
                          <span className="mt-1.5 sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)] inline-flex items-center gap-1 block">
                            {gap.demoCta} <ArrowRight size={12} className="transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
                          </span>
                        </button>
                      ) : (
                        <>
                          <span className="sig-mono text-[11px] text-[color:var(--sig-accent)] mr-1.5">
                            NEXT →
                          </span>
                          {gap.nextAction}
                        </>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>

            {/* Footer CTA */}
            <div className="pt-4 border-t border-[color:var(--sig-line)] flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <span className="text-[12px] text-[color:var(--sig-dim)]">
                可进入完整展台查看 8 道 JD 定制考题与准备回放，或登录后分析真实 JD。
              </span>
              <div className="flex flex-wrap items-center gap-2 self-start sm:self-auto">
                {onOpenDemo && (
                  <button
                    type="button"
                    onClick={() => onOpenDemo("/demo/job-prep")}
                    className="sig-btn sig-mono text-[12px] cursor-pointer"
                  >
                    进入岗位特训展台 <ArrowRight size={13} aria-hidden="true" />
                  </button>
                )}
                <button
                  type="button"
                  onClick={onTryLogin}
                  className="sig-btn sig-btn-accent sig-mono text-[12px] uppercase tracking-[0.08em] cursor-pointer"
                >
                  登录后分析我的真实 JD <ArrowRight size={14} aria-hidden="true" />
                </button>
              </div>
            </div>
          </div>
        )}

        {activeTab === "claim" && (
          <div
            role="tabpanel"
            id="sandbox-panel-claim"
            aria-labelledby="sandbox-tab-claim"
            className="space-y-6"
          >
            {/* Phase & 5 claim categories */}
            <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 pb-5 border-b border-[color:var(--sig-line)]">
              <div>
                <div className="sig-kicker text-[11px]">
                  LangGraph 状态机 · project_deep_dive 阶段
                </div>
                <p className="mt-1.5 text-[12.5px] text-[color:var(--sig-dim)]">
                  仅简历模拟面试使用 LangGraph <span className="sig-mono">StateGraph</span>（greeting → self_intro → technical → project_deep_dive → reverse_qa → end），持久化至 SQLite checkpointer。
                </p>
              </div>
              <div className="flex flex-wrap gap-1.5 shrink-0">
                {CLAIM_CATEGORIES.map((c) => (
                  <span
                    key={c.code}
                    className={`sig-badge sig-mono ${c.active ? "sig-badge-accent" : ""}`}
                  >
                    {c.label} · {c.code}
                  </span>
                ))}
              </div>
            </div>

            {/* Quoted claim */}
            <div
              className="border rounded-[4px] p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
              style={{
                borderColor: "color-mix(in srgb, var(--sig-accent) 42%, transparent)",
                background: "color-mix(in srgb, var(--sig-accent) 6%, var(--sig-bg))",
              }}
            >
              <div className="min-w-0">
                <div className="sig-mono text-[11px] uppercase tracking-[0.12em] text-[color:var(--sig-accent)]">
                  TARGET CLAIM // 抽查简历原句
                </div>
                <div className="mt-1 text-sm md:text-[15px] font-semibold text-[color:var(--sig-fg)]">
                  “通过 Qdrant 混合检索与重排，把召回率提升到 98%。”
                </div>
              </div>
              <span className="sig-badge sig-badge-warning shrink-0 self-start sm:self-center">
                高风险信号：孤立数字 · 缺基线口径
              </span>
            </div>

            {/* 2-turn transcript */}
            <div className="space-y-4">
              {/* Turn 1 */}
              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                    TURN 01 // L1 事实与口径锚定
                  </span>
                  <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                    INTERVIEWER → CANDIDATE
                  </span>
                </div>
                <div className="text-[13px] leading-relaxed text-[color:var(--sig-fg)]">
                  <span className="sig-mono text-[11px] text-[color:var(--sig-dim)] mr-2">[面试官]</span>
                  你写召回率提升到 98%，评测集有多少条样本？优化前基线是多少，相关性是人工逐块标注还是关键词代理？
                </div>
                <div className="pl-3 border-l-2 border-[color:var(--sig-line-2)] text-[13px] leading-relaxed text-[color:var(--sig-dim)]">
                  <span className="sig-mono text-[11px] mr-2">[候选人]</span>
                  大概几十条内部问题，之前印象里低一些，加上混合检索和重排之后基本都能命中。
                </div>
                <div className="text-[11.5px] sig-mono text-[color:var(--sig-warning)]">
                  // EVAL: 缺少基线绝对值、样本量 n 与相关性判定口径，进入 L2 追问
                </div>
              </div>

              {/* Turn 2 */}
              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                    TURN 02 // L2 边界与防饱和核验
                  </span>
                  <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                    INTERVIEWER → CANDIDATE
                  </span>
                </div>
                <div className="text-[13px] leading-relaxed text-[color:var(--sig-fg)]">
                  <span className="sig-mono text-[11px] text-[color:var(--sig-dim)] mr-2">[面试官]</span>
                  我们缩小范围：这个结果是在 top-k 等于几测的？K 较大时点估计容易饱和，有没有算 95% 置信下界或拆开检索跳耗时？
                </div>
                <div className="pl-3 border-l-2 border-[color:var(--sig-line-2)] text-[13px] leading-relaxed text-[color:var(--sig-dim)]">
                  <span className="sig-mono text-[11px] mr-2">[候选人]</span>
                  当时脚本跑完主要看总百分比，具体配置和细节我现在有点记不清了。
                </div>
                <div className="text-[11.5px] sig-mono text-[color:var(--sig-danger)]">
                  // EVAL: 连续第 2 轮无新事实/新数据/新机制 → 满足止损条件
                </div>
              </div>
            </div>

            {/* Interactive stop-loss toggle */}
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="text-[12.5px] text-[color:var(--sig-dim)]">
                  证据充分时最多补 1 个反事实题收束；连续 2 轮无新证据则自动止损，避免无效高压僵持。
                </span>
                <button
                  type="button"
                  aria-pressed={stopLossShown}
                  onClick={() => setStopLossShown((v) => !v)}
                  className={`sig-btn sig-mono text-[12px] ${stopLossShown ? "sig-btn-accent" : ""}`}
                >
                  <Sparkles size={13} aria-hidden="true" />
                  {stopLossShown ? "收起止损切换动作" : "模拟触发：2 轮止损切换"}
                </button>
              </div>

              {stopLossShown && (
                <div
                  className="border rounded-[4px] p-4 space-y-2.5"
                  style={{
                    borderColor: "color-mix(in srgb, var(--sig-warning) 50%, transparent)",
                    background: "color-mix(in srgb, var(--sig-warning) 8%, var(--sig-bg))",
                  }}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="sig-badge sig-badge-warning sig-mono">
                      STOP-LOSS TRIGGERED
                    </span>
                    <span className="sig-mono text-[12px] font-semibold text-[color:var(--sig-fg)]">
                      连续 2 轮无新证据 → 标记为「待核实」并平滑切入下一考点
                    </span>
                  </div>
                  <p className="text-[13px] leading-relaxed text-[color:var(--sig-fg)]">
                    <span className="sig-mono text-[11px] text-[color:var(--sig-dim)] mr-2">[面试官]</span>
                    明白，这项指标的基线口径我先记为待核实，复盘时建议回查评测报告。我们切到下一个点：你的 SSE 流式出题如果用户在生成中途断连，后台任务和连接清理是怎么做的？
                  </p>
                  <div className="pt-2 border-t border-[color:var(--sig-line)] text-[11.5px] text-[color:var(--sig-dim)]">
                    复盘诚实出路（严禁编造压测数据）：<strong className="text-[color:var(--sig-fg)]">补事实</strong>（查 PR/日志）·{" "}
                    <strong className="text-[color:var(--sig-fg)]">补知识</strong>（转知识库核对）·{" "}
                    <strong className="text-[color:var(--sig-fg)]">降表述强度</strong>（如改为“离线 55 条评测集验证”）。
                  </div>
                </div>
              )}
            </div>
          </div>
        )}

        {activeTab === "replay" && (
          <div
            role="tabpanel"
            id="sandbox-panel-replay"
            aria-labelledby="sandbox-tab-replay"
            className="grid grid-cols-1 lg:grid-cols-12 gap-5"
          >
            {/* Left/Top: Materialized replay */}
            <div className="lg:col-span-7 border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 md:p-5 flex flex-col justify-between gap-4">
              <div>
                <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-[color:var(--sig-line)]">
                  <div className="flex items-center gap-2">
                    <GitCommitHorizontal size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
                    <span className="text-[13.5px] font-semibold">物化准备过程回放</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="sig-badge sig-mono">run_9f2a</span>
                    <span className="sig-badge sig-badge-success sig-mono">0 LLM calls on read</span>
                    <span className="sig-badge sig-mono">幂等键 req_jd_04</span>
                  </div>
                </div>

                <ol className="mt-4 space-y-3">
                  {REPLAY_STEPS.map((item) => (
                    <li key={item.step} className="flex gap-3">
                      <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)] pt-0.5 w-6 shrink-0">
                        {item.step}
                      </div>
                      <div className="flex-1 min-w-0 pb-3 border-b border-[color:var(--sig-line)] last:border-b-0 last:pb-0">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-[13px] font-semibold text-[color:var(--sig-fg)]">
                              {item.title}
                            </span>
                            {item.tag && (
                              <span className="sig-badge sig-badge-accent sig-mono text-[10.5px]">
                                {item.tag}
                              </span>
                            )}
                          </div>
                          <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                            {item.duration}
                          </span>
                        </div>
                        <p className="mt-1 text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                          {item.detail}
                        </p>
                      </div>
                    </li>
                  ))}
                </ol>
              </div>

              <p className="pt-3 border-t border-[color:var(--sig-line)] text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                边界说明：仅保存当前尝试的有界业务事件（最近 500 条）与物化快照，非完整 event sourcing；指纹用于核对产物一致性，不证明模型质量。
              </p>
            </div>

            {/* Right/Bottom: Stateful evidence dispute card */}
            <div className="lg:col-span-5 border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 md:p-5 flex flex-col justify-between gap-4">
              <div className="space-y-4">
                <div className="flex items-center justify-between gap-2 pb-3 border-b border-[color:var(--sig-line)]">
                  <div className="flex items-center gap-2">
                    <ShieldAlert size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
                    <span className="text-[13.5px] font-semibold">学习证据与用户质疑</span>
                  </div>
                  <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">WP-042</span>
                </div>

                <div>
                  <h4 className="text-[15px] font-semibold text-[color:var(--sig-fg)]">
                    SQLite WAL 并发锁与事务边界
                  </h4>
                  <div className="mt-2 flex flex-wrap items-center gap-2 sig-mono text-[11px] text-[color:var(--sig-dim)]">
                    <span>来源 #S-18 / Q03</span>
                    <span aria-hidden="true">·</span>
                    <span>精确题号绑定</span>
                  </div>
                </div>

                {/* Locked raw score vs mutable dispute status */}
                <div className="grid grid-cols-2 gap-2.5">
                  <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-surface)] p-3">
                    <div className="flex items-center gap-1.5 sig-mono text-[10.5px] uppercase tracking-[0.1em] text-[color:var(--sig-dim)]">
                      <Lock size={11} aria-hidden="true" />
                      原始模型评分
                    </div>
                    <div className="mt-1.5 sig-num text-xl font-bold text-[color:var(--sig-fg)]">
                      5.5 <span className="text-xs font-normal text-[color:var(--sig-dim)]">/ 10</span>
                    </div>
                    <div className="mt-0.5 text-[11px] text-[color:var(--sig-faint)]">
                      {disputed ? "保持不变（不可伪造）" : "由评估流水线写入"}
                    </div>
                  </div>
                  <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-surface)] p-3 flex flex-col justify-between">
                    <div className="sig-mono text-[10.5px] uppercase tracking-[0.1em] text-[color:var(--sig-dim)]">
                      调度状态
                    </div>
                    <div className="mt-2">
                      <span
                        className={`sig-badge whitespace-normal leading-snug ${
                          disputed ? "sig-badge-warning" : "sig-badge-info"
                        }`}
                      >
                        {disputed
                          ? "已争议 · 不再参与推荐与 SM-2 调度"
                          : "有效观察 · 参与推荐与 SM-2 调度"}
                      </span>
                    </div>
                  </div>
                </div>

                <div
                  className={[
                    "border rounded-[4px] p-3.5 text-[12.5px] leading-relaxed transition-colors",
                    disputed
                      ? "border-dashed border-[color:var(--sig-warning)] text-[color:var(--sig-dim)] bg-[color:color-mix(in_srgb,var(--sig-warning)_6%,transparent)]"
                      : "border-[color:var(--sig-line)] text-[color:var(--sig-fg)] bg-[color:var(--sig-surface)]",
                  ].join(" ")}
                >
                  “追问写事务并发竞争与 <span className="sig-mono">busy_timeout</span> 时，混淆了单写者锁与行级锁语义，未说明读写并发通过 WAL 快照隔离。”
                </div>
              </div>

              <div className="space-y-3 pt-3 border-t border-[color:var(--sig-line)]">
                <button
                  type="button"
                  aria-pressed={disputed}
                  onClick={() => setDisputed((v) => !v)}
                  className={`sig-btn w-full justify-center sig-mono text-[12px] ${
                    disputed ? "sig-btn-accent" : ""
                  }`}
                >
                  {disputed ? (
                    <>
                      <RotateCcw size={13} aria-hidden="true" /> 恢复为有效观察
                    </>
                  ) : (
                    <>
                      <AlertTriangle size={13} aria-hidden="true" /> 质疑此观察
                    </>
                  )}
                </button>
                <p className="text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                  标记不准确后仅暂停按此项推荐、SM-2 复习与提示词记忆注入，保留原始观察及 <span className="sig-mono">5.5 / 10</span> 分数；可随时恢复。
                </p>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export function CoachSkillsShowcase() {
  const [selectedSlug, setSelectedSlug] = useState<string>(COACH_SKILLS[0].slug);
  const active = COACH_SKILLS.find((s) => s.slug === selectedSlug) ?? COACH_SKILLS[0];
  const rovingItems = COACH_SKILLS.map((s) => ({ id: s.slug }));

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 lg:gap-8">
        {/* Left: hairline index */}
        <div
          role="tablist"
          aria-label="7 个内置渐进披露教练技能"
          aria-orientation="vertical"
          className="lg:col-span-5 border-t border-[color:var(--sig-line)]"
          onKeyDown={(e) => handleRovingKeyDown(e, rovingItems, selectedSlug, setSelectedSlug, "vertical")}
        >
          {COACH_SKILLS.map((skill) => {
            const isSelected = skill.slug === active.slug;
            return (
              <button
                key={skill.slug}
                type="button"
                role="tab"
                id={`skill-tab-${skill.slug}`}
                aria-selected={isSelected}
                aria-controls={`skill-panel-${skill.slug}`}
                tabIndex={isSelected ? 0 : -1}
                onClick={() => setSelectedSlug(skill.slug)}
                className={[
                  "relative w-full text-left px-3.5 py-3.5 border-b border-[color:var(--sig-line)] flex items-baseline gap-3.5 transition-colors cursor-pointer",
                  isSelected
                    ? "bg-[color:color-mix(in_srgb,var(--sig-accent)_7%,var(--sig-surface))]"
                    : "hover:bg-[color:color-mix(in_srgb,var(--sig-fg)_3%,transparent)]",
                ].join(" ")}
              >
                {isSelected && (
                  <span
                    aria-hidden="true"
                    className="absolute left-0 top-0 bottom-0 w-[2px] bg-[color:var(--sig-accent)]"
                  />
                )}
                <span
                  className={[
                    "sig-mono text-[11.5px] font-semibold w-6 shrink-0",
                    isSelected ? "text-[color:var(--sig-accent)]" : "text-[color:var(--sig-faint)]",
                  ].join(" ")}
                >
                  {skill.index}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="text-[14px] font-semibold text-[color:var(--sig-fg)]">
                    {skill.title}
                  </div>
                  <div className="mt-0.5 sig-mono text-[11px] text-[color:var(--sig-dim)] truncate">
                    {skill.slug}
                  </div>
                </div>
                <ArrowRight
                  size={14}
                  aria-hidden="true"
                  className={[
                    "shrink-0 transition-opacity",
                    isSelected ? "opacity-100 text-[color:var(--sig-accent)]" : "opacity-0",
                  ].join(" ")}
                />
              </button>
            );
          })}
        </div>

        {/* Right: terminal blueprint card */}
        <div
          role="tabpanel"
          id={`skill-panel-${active.slug}`}
          aria-labelledby={`skill-tab-${active.slug}`}
          className="lg:col-span-7 border border-[color:var(--sig-line-2)] rounded-[6px] bg-[color:var(--sig-surface)] overflow-hidden flex flex-col justify-between"
        >
          <div>
            <div className="px-4 md:px-6 py-3 bg-[color:var(--sig-surface-2)] border-b border-[color:var(--sig-line)] flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <Terminal size={14} className="text-[color:var(--sig-accent)] shrink-0" aria-hidden="true" />
                <span className="sig-mono text-[11.5px] text-[color:var(--sig-fg)] truncate">
                  backend/assistant_skills/{active.slug}/SKILL.md
                </span>
              </div>
              <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                SKILL {active.index} / 07
              </span>
            </div>

            <div className="p-5 md:p-6 space-y-5">
              <div>
                <h3 className="text-lg md:text-xl font-semibold tracking-[-0.015em]">
                  {active.title}
                </h3>
                <p className="mt-1.5 text-[13.5px] leading-relaxed text-[color:var(--sig-dim)]">
                  {active.summary}
                </p>
              </div>

              {/* Sample prompt */}
              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] px-4 py-3">
                <div className="sig-mono text-[10.5px] uppercase tracking-[0.14em] text-[color:var(--sig-faint)]">
                  USER PROMPT // 示例提问
                </div>
                <div className="mt-1 text-[13px] text-[color:var(--sig-fg)] leading-relaxed">
                  “{active.prompt}”
                </div>
              </div>

              {/* 3-round progressive disclosure plan */}
              <div className="space-y-3">
                <div className="flex items-center gap-2 sig-mono text-[11px] uppercase tracking-[0.14em] text-[color:var(--sig-dim)]">
                  <Layers size={13} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
                  三轮渐进披露执行计划（不在首轮塞入全部长提示词）
                </div>

                <div className="divide-y divide-[color:var(--sig-line)] border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)]">
                  <div className="p-3.5">
                    <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                      ROUND 01 · 加载技能指南
                    </div>
                    <div className="mt-1 sig-mono text-[12px] text-[color:var(--sig-fg)] break-all">
                      {active.round1}
                    </div>
                  </div>
                  <div className="p-3.5">
                    <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                      ROUND 02 · 只读工具取证（每轮 ≤4 次调用 · 并发上限 2）
                    </div>
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {active.round2Tools.map((tool) => (
                        <span key={tool} className="sig-badge sig-mono text-[11px]">
                          {tool}
                        </span>
                      ))}
                    </div>
                    <p className="mt-1.5 text-[12px] text-[color:var(--sig-dim)]">
                      {active.round2Note}
                    </p>
                  </div>
                  <div className="p-3.5">
                    <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                      ROUND 03 · 按需加载细则参考
                    </div>
                    <div className="mt-1 sig-mono text-[12px] text-[color:var(--sig-fg)]">
                      {active.reference}
                    </div>
                    <p className="mt-1 text-[12px] text-[color:var(--sig-dim)]">
                      {active.round3Note}
                    </p>
                  </div>
                </div>
              </div>

              {/* Deliverable */}
              <div className="text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-fg)] mr-2">
                  OUTPUT //
                </span>
                {active.deliverable}
              </div>
            </div>
          </div>

          {/* 4 guardrail badges */}
          <div className="px-5 md:px-6 py-3.5 border-t border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] flex flex-wrap gap-2">
            {[
              "单 Agent · 19 Tools",
              "3 轮 × 4 调用 / 2 并发",
              "ToolPolicy 对称围栏",
              "28 条零 LLM 路由校验",
            ].map((badge) => (
              <span key={badge} className="sig-badge sig-badge-accent sig-mono text-[11px]">
                {badge}
              </span>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export function EngineeringSection() {
  return (
    <div className="space-y-12">
      {/* 4-row Swiss hairline comparison */}
      <div className="border-t border-[color:var(--sig-line)]">
        <div className="hidden md:grid md:grid-cols-12 gap-6 py-3 border-b border-[color:var(--sig-line)] sig-kicker text-[11px]">
          <div className="md:col-span-3">对比维度</div>
          <div className="md:col-span-4">普通 AI 面试工具</div>
          <div className="md:col-span-5 text-[color:var(--sig-accent)]">SparkOffer</div>
        </div>
        {COMPARISON_ROWS.map((row, idx) => (
          <div
            key={row.dimension}
            className="grid grid-cols-1 md:grid-cols-12 gap-3 md:gap-6 py-5 md:py-6 border-b border-[color:var(--sig-line)] items-start"
          >
            <div className="md:col-span-3 flex items-baseline gap-3">
              <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                {String(idx + 1).padStart(2, "0")}
              </span>
              <h3 className="text-[14.5px] md:text-[15px] font-semibold tracking-[-0.01em]">
                {row.dimension}
              </h3>
            </div>
            <div className="md:col-span-4 flex items-start gap-2.5 text-[13px] leading-relaxed text-[color:var(--sig-dim)]">
              <Minus size={14} className="shrink-0 mt-1 text-[color:var(--sig-faint)]" aria-hidden="true" />
              <div>
                <span className="md:hidden sig-mono text-[10.5px] uppercase tracking-[0.1em] text-[color:var(--sig-faint)] block mb-0.5">
                  普通 AI 面试工具
                </span>
                {row.generic}
              </div>
            </div>
            <div className="md:col-span-5 flex items-start gap-2.5 text-[13px] leading-relaxed text-[color:var(--sig-fg)]">
              <Check size={14} className="shrink-0 mt-1 text-[color:var(--sig-accent)]" aria-hidden="true" />
              <div>
                <span className="md:hidden sig-mono text-[10.5px] uppercase tracking-[0.1em] text-[color:var(--sig-accent)] block mb-0.5">
                  SparkOffer
                </span>
                {row.sparkoffer}
              </div>
            </div>
          </div>
        ))}
      </div>

      {/* 4-column monospace metric strip */}
      <div className="space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-px bg-[color:var(--sig-line)] border border-[color:var(--sig-line)]">
          {METRICS.map((m) => (
            <div key={m.label} className="bg-[color:var(--sig-bg)] p-6 md:p-7">
              <div className="sig-stat text-3xl md:text-[34px] text-[color:var(--sig-fg)]">
                {m.value}
              </div>
              <div className="mt-3 text-[13.5px] font-semibold text-[color:var(--sig-fg)]">
                {m.label}
              </div>
              <div className="mt-1 sig-mono text-[11px] leading-relaxed text-[color:var(--sig-dim)]">
                {m.sub}
              </div>
            </div>
          ))}
        </div>

        <p className="sig-mono text-[11px] leading-relaxed text-[color:var(--sig-dim)]">
          // 评测口径：backend/eval/reports/baseline.json（2026-12-06，data/eval/rag_queries.json，n=55，easy 10 / hard 45，text-embedding-v4，Qdrant topic_context，top_k=8，MRR 0.8465，kw_coverage 0.8791，precision 0.5409）。采用关键词代理判定而非人工逐块穷举标注；延迟仅计检索跳（query embedding + vector search，p50 369 ms / p95 931 ms），不含融合、去重、重排与生成；K=8 处命中率易饱和，对外以 Wilson 95% 下界 90.4% 为准。
        </p>
      </div>
    </div>
  );
}
