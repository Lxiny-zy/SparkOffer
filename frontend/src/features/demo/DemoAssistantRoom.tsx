import { useState } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import {
  Bot,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  ChevronDown,
  ChevronRight,
  Lock,
  CheckCircle2,
  BookOpen,
  FileCode2,
  Layers,
  Cpu,
  AlertTriangle,
  Sparkles,
} from "lucide-react";

/* ─────────────────────────────────────────────────────────────
   DemoAssistantRoom (/demo/assistant)
   悬浮教练助手：单 Agent + 19 工具 + 7 套渐进披露技能与 ToolPolicy 围栏展台
   - 脱敏示例快照 · 零后端调用（纯静态 TypeScript 数据，不发起任何网络请求）
   - 严格使用 backend/assistant.py 中真实注册的 19 个工具名与真实参考文档名
   ───────────────────────────────────────────────────────────── */

type VerifiedToolName =
  | "navigate"
  | "start_interview"
  | "check_profile"
  | "search_history"
  | "list_topics"
  | "list_favorites"
  | "get_session_detail"
  | "get_score_trends"
  | "get_training_stats"
  | "search_favorites_detail"
  | "list_trained_topics"
  | "get_due_reviews"
  | "search_algorithm_cards"
  | "get_full_profile"
  | "search_knowledge_memory"
  | "get_session_transcript"
  | "get_weak_points_detail"
  | "query_knowledge_base"
  | "read_coach_guide";

type ToolCategory = "read" | "navigate" | "action";
type TurnPurposeMode = "general" | "review_only";
type ConflictPreset = "nav_then_action" | "action_then_nav" | "double_nav";

const VERIFIED_TOOLS_CATALOG: {
  name: VerifiedToolName;
  category: ToolCategory;
  desc: string;
}[] = [
  { name: "navigate", category: "navigate", desc: "受控路由跳转交接" },
  { name: "start_interview", category: "action", desc: "创建有副作用的训练会话" },
  { name: "read_coach_guide", category: "read", desc: "按需渐进加载技能指南与细则" },
  { name: "check_profile", category: "read", desc: "检查简历与画像就绪摘要" },
  { name: "get_full_profile", category: "read", desc: "读取完整长期能力画像档案" },
  { name: "get_weak_points_detail", category: "read", desc: "读取带题号证据的薄弱点明细" },
  { name: "get_due_reviews", category: "read", desc: "查询 SM-2 到期复习队列" },
  { name: "get_training_stats", category: "read", desc: "汇总训练频次与完成率统计" },
  { name: "get_score_trends", category: "read", desc: "读取各领域历史得分趋势" },
  { name: "list_topics", category: "read", desc: "列出当前启用知识库领域" },
  { name: "list_trained_topics", category: "read", desc: "列出已训练领域与掌握度" },
  { name: "query_knowledge_base", category: "read", desc: "混合检索租户知识库原文" },
  { name: "search_knowledge_memory", category: "read", desc: "带时间衰减的向量记忆检索" },
  { name: "search_history", category: "read", desc: "按条件检索历史面试会话" },
  { name: "get_session_detail", category: "read", desc: "读取单场训练评分与题级反馈" },
  { name: "get_session_transcript", category: "read", desc: "读取历史会话问答逐字稿" },
  { name: "list_favorites", category: "read", desc: "列出收藏题目清单" },
  { name: "search_favorites_detail", category: "read", desc: "深度检索收藏题解析与笔记" },
  { name: "search_algorithm_cards", category: "read", desc: "检索算法竞技场错题与卡片" },
];

interface ToolTraceCall {
  id: string;
  tool: VerifiedToolName;
  category: ToolCategory;
  durationMs: number;
  status: "ok" | "denied";
  errorCode?: "READ_ONLY_TURN" | "WAITING_FOR_USER" | "DUPLICATE_NAVIGATION";
  args: Record<string, unknown>;
  result: Record<string, unknown>;
}

interface SkillScenario {
  id: string;
  index: string;
  kind: "skill" | "policy";
  slug: string;
  title: string;
  tag: string;
  summary: string;
  userPrompt: string;
  skillGuideChars: number;
  skillGuideExcerpt: string;
  round2Note: string;
  round2Calls: ToolTraceCall[];
  referenceFile?: string;
  referenceChars?: number;
  referenceExcerpt?: string;
  round3Note?: string;
  coachHeadline: string;
  coachSections: { label: string; badgeClass: string; items: string[] }[];
  coachFooterNote: string;
}

const SCENARIOS: SkillScenario[] = [
  {
    id: "s01",
    index: "01",
    kind: "skill",
    slug: "jd-evidence-match",
    title: "岗位匹配与投递决策",
    tag: "Skill 01",
    summary: "硬性门槛独立单列，输出五档证据状态、三层缺口拆解与四档定性投递结论。",
    userPrompt: "帮我看看这份 AI Agent 后端工程师 JD 值不值得投？硬性门槛有没有卡住，投之前最该补哪一块？",
    skillGuideChars: 1720,
    skillGuideExcerpt: "---\nname: jd-evidence-match\ndescription: 对照目标 JD 与已验证画像证据输出硬性门槛表与四档投递结论\n---\n1. 严禁输出伪精确匹配百分比；硬性门槛必须独立单列。\n2. 缺口严格拆分为 expression_gaps / evidence_gaps / capability_gaps。",
    round2Note: "并发度 2（单轮上限 4 调用）：同步核对长期画像、薄弱点证据、启用知识库与混合检索语料。",
    round2Calls: [
      {
        id: "s01-c1",
        tool: "get_full_profile",
        category: "read",
        durationMs: 18,
        status: "ok",
        args: {},
        result: {
          ok: true,
          summary: "2.5 年 Python/FastAPI 后端；已落地 LangGraph 状态机、Qdrant+BM25 RRF 混合检索与单进程双 worker 幂等队列。",
          verified_strengths: ["FastAPI 异步事务边界", "Hybrid RAG 与重排蒸馏", "Agent 工具幂等围栏"],
        },
      },
      {
        id: "s01-c2",
        tool: "get_weak_points_detail",
        category: "read",
        durationMs: 24,
        status: "ok",
        args: { include_improved: false },
        result: {
          ok: true,
          items: [
            { id: "wp_dist_mq", topic: "distributed", point: "跨节点消费组重平衡与死信幂等", avg_score: 5.8, evidence_qid: "sess_812#Q06" },
            { id: "wp_rag_ci", topic: "rag", point: "离线召回率置信区间口径表述", avg_score: 6.4, evidence_qid: "sess_819#Q03" },
          ],
        },
      },
      {
        id: "s01-c3",
        tool: "list_topics",
        category: "read",
        durationMs: 9,
        status: "ok",
        args: {},
        result: {
          ok: true,
          enabled_topics: ["agent", "rag", "python_async", "redis", "system_design"],
          shared_seed_mode: true,
        },
      },
      {
        id: "s01-c4",
        tool: "query_knowledge_base",
        category: "read",
        durationMs: 142,
        status: "ok",
        args: { topic: "agent", query: "长耗时工具调用幂等租约与崩溃恢复" },
        result: {
          ok: true,
          hits: 3,
          top_excerpt: "ai_runs 表通过唯一 action_id + 不可复用 lease token 保证断连重连不重复建场，与分布式队列形成清晰的单机工程取舍对照。",
        },
      },
    ],
    referenceFile: "references/evidence-matrix.md",
    referenceChars: 2460,
    referenceExcerpt: "# 五档证据判定与四档投递结论细则\n- 证据状态：已充分验证 / 有项目无量化口径 / 仅单次作答覆盖 / 表达遗漏 / 真实空白\n- 投递结论档位：优先直投 / 补齐表达与口径后投 / 补强关键缺口后冲刺 / 硬门槛受阻暂缓",
    round3Note: "发现候选人存在 1 项待确认分布式队列门槛与 1 项量化口径缺口，按需加载五档证据矩阵细则。",
    coachHeadline: "定性结论：【补齐表达与口径后投】（拒绝伪精确百分比）",
    coachSections: [
      {
        label: "硬性门槛核验（独立单列）",
        badgeClass: "sig-badge-accent",
        items: [
          "[明确满足] Python / FastAPI 异步生产后端 ≥ 2 年：画像与项目链路完整支撑。",
          "[明确满足] RAG 检索与 Agent 编排落地：具备 Qdrant+BM25 RRF 与 ToolPolicy 实证。",
          "[待确认] Kafka/Celery 分布式队列：当前为单机 SQLite WAL + 双 worker 租约，需确认是否接受架构权衡迁移背景。",
        ],
      },
      {
        label: "三层缺口优先级动作",
        badgeClass: "sig-badge-warning",
        items: [
          "表达缺口（expression_gaps）：把“优化知识库检索”改写为“Shared-Seed CoW + Dense/BM25 RRF 按路重排”。",
          "证据不足（evidence_gaps）：补齐 Hit@8 = 98.2% (54/55) 的 Wilson 95% 下界 90.4% 与关键词代理前提。",
          "真实缺口（capability_gaps）：考前走 1 轮 system_design 专项补齐消费组重平衡与死信治理对比口径。",
        ],
      },
    ],
    coachFooterNote: "下一步建议：先转入 resume-evidence-audit 修订 2 条核心项目 bullet，未收到你确认前不自动触发 start_interview。",
  },
  {
    id: "s02",
    index: "02",
    kind: "skill",
    slug: "resume-claim-grill",
    title: "简历 Claim 压力追问",
    tag: "Skill 02",
    summary: "围绕 5 类 Claim 与 6 类高风险信号逐阶深挖，执行卡壳降阶与连续 2 轮无新证据止损。",
    userPrompt: "把我简历里“实现 Qdrant + BM25 混合检索并将召回率提升至 98.2%”这句话问穿，模拟二面技术主管。",
    skillGuideChars: 1640,
    skillGuideExcerpt: "---\nname: resume-claim-grill\ndescription: 提取简历高风险 Claim，按三阶漏斗追问并执行连续两轮无新证据止损\n---\n- 5 类 Claim：Ownership / Metric / Technical / Architecture / Result\n- 严禁车轮战：卡壳立即降阶给脚手架，连续 2 轮无新增量证据即刻止损归档。",
    round2Note: "调取完整画像、历史薄弱点、过往简历面会话列表与上次卡壳逐字稿。",
    round2Calls: [
      {
        id: "s02-c1",
        tool: "get_full_profile",
        category: "read",
        durationMs: 16,
        status: "ok",
        args: {},
        result: {
          ok: true,
          high_risk_claims: ["Metric: Hit@8 98.2%", "Architecture: 多路查询按路重排 vs 拼接重排"],
        },
      },
      {
        id: "s02-c2",
        tool: "get_weak_points_detail",
        category: "read",
        durationMs: 21,
        status: "ok",
        args: { topic: "rag" },
        result: {
          ok: true,
          items: [{ id: "wp_rerank_clip", point: "Reranker 512 字符截断对长 JD 的失真影响", avg_score: 6.1 }],
        },
      },
      {
        id: "s02-c3",
        tool: "search_history",
        category: "read",
        durationMs: 19,
        status: "ok",
        args: { mode: "resume" },
        result: {
          ok: true,
          sessions: [{ session_id: "sess_804", overall_score: 7.2, summary: "项目深挖阶段对离线评测集负例构造回答偏模糊" }],
        },
      },
      {
        id: "s02-c4",
        tool: "get_session_transcript",
        category: "read",
        durationMs: 27,
        status: "ok",
        args: { session_id: "sess_804" },
        result: {
          ok: true,
          excerpt: "Q: 98.2% 的样本量是多少？如果换正态近似置信区间有什么问题？ A: 55 条查询……具体区间公式当时没细算。",
        },
      },
    ],
    referenceFile: "references/claim-question-contract.md",
    referenceChars: 2310,
    referenceExcerpt: "# Claim 三阶追问契约与止损红线\n- L1 事实核验（样本量/分母/本人动作） → L2 边界故障（512 字截断/降级缓存污染） → L3 取舍反事实\n- 若简历表述强于实际证据：提供『降级措辞 / 补跑最小实验 / 坦诚声明边界』三条诚实出路。",
    round3Note: "命中 Metric + Architecture 复合高风险信号，加载三阶追问契约与止损红线。",
    coachHeadline: "锁定高风险 Claim：[Metric 口径] + [Architecture 重排边界]（一次一问）",
    coachSections: [
      {
        label: "压力追问 L1 → L2（直击上次 sess_804 未答清断点）",
        badgeClass: "sig-badge-danger",
        items: [
          "追问 1（Metric 分母与置信下界）：你写的 98.2% 对应 54/55 条查询、K=8 已接近饱和 —— 为什么对外不能只报 98.2%，且为什么必须用 Wilson 95% 下界（90.4%）而非正态近似？",
          "追问 2（Architecture 故障边界）：当专项训练有 3 个薄弱点 fan-out 查询时，如果把 3 条 query 拼成一条喂给 MAX_QUERY_CHARS=512 的 Reranker 会发生什么？你的代码怎么规避的？",
        ],
      },
      {
        label: "止损与诚实修正契约",
        badgeClass: "sig-badge-info",
        items: [
          "止损承诺：若某一点你连续 2 轮无法给出代码级或实测证据，我不会继续施压，而是直接归档为『待补口径』并给出现场坦诚回答话术。",
        ],
      },
    ],
    coachFooterNote: "请直接按你在真实二面的口吻作答第 1 问，我会按证据链逐句挑刺。",
  },
  {
    id: "s03",
    index: "03",
    kind: "skill",
    slug: "resume-evidence-audit",
    title: "简历证据链与改写审计",
    tag: "Skill 03",
    summary: "用九段交付证据链核验项目与 AI 协同开发过程，消解内部黑话并划清个人职责边界。",
    userPrompt: "帮我审计并改写这段项目描述：『负责 SparkOffer 智能助手与可观测模块开发，大幅提升了系统稳定性与缓存命中率。』",
    skillGuideChars: 1690,
    skillGuideExcerpt: "---\nname: resume-evidence-audit\ndescription: 基于九段交付证据链审计简历表述，转译内部黑话，严禁编造未落地指标\n---\n- 必核：背景痛点 → 技术选型权衡 → 个人独立动作 → 验证闭环 → 已知边界\n- 把只有仓库作者才懂的内部词转译为通用后端工程语言。",
    round2Note: "交叉核验个人画像、历史训练复盘、会话评分详情与长期向量记忆中的实证数字。",
    round2Calls: [
      {
        id: "s03-c1",
        tool: "get_full_profile",
        category: "read",
        durationMs: 15,
        status: "ok",
        args: {},
        result: {
          ok: true,
          project_role: "独立完成单机 2C2G 部署架构、ToolPolicy 对称围栏与 llm_usage_store 前缀缓存账本。",
        },
      },
      {
        id: "s03-c2",
        tool: "search_history",
        category: "read",
        durationMs: 18,
        status: "ok",
        args: { topic: "agent", mode: "topic_drill" },
        result: {
          ok: true,
          sessions: [{ session_id: "sess_815", mode: "topic_drill", overall_score: 8.4 }],
        },
      },
      {
        id: "s03-c3",
        tool: "get_session_detail",
        category: "read",
        durationMs: 22,
        status: "ok",
        args: { session_id: "sess_815" },
        result: {
          ok: true,
          highlight_feedback: "能够清晰解释 cache_read_tokens NULL 与 0 分离统计避免静默网关拉低命中率的工程原因。",
        },
      },
      {
        id: "s03-c4",
        tool: "search_knowledge_memory",
        category: "read",
        durationMs: 39,
        status: "ok",
        args: { query: "2C2G 内存预算与前缀缓存命中率实测" },
        result: {
          ok: true,
          memories: ["backend 576MiB / qdrant 192MiB / redis 80MiB；resume_interview 冻结前缀实测 token_hit_rate 78.4%（490k/625k tokens · 102/138 reported calls）。"],
        },
      },
    ],
    referenceFile: "references/delivery-evidence-chain.md",
    referenceChars: 2520,
    referenceExcerpt: "# 九段交付证据链与黑话转译清单\n1. 禁用『大幅提升/全面优化』无分母形容词\n2. 内部模块名（如 TurnContextLedger）需伴随通用工程定义（元数据级渐进上下文账本）\n3. 明确区分『上线实测值』与『离线基准值』。",
    round3Note: "原句含典型无分母空泛词（“大幅提升”），加载九段证据链与黑话转译规范。",
    coachHeadline: "证据链审计：检出 2 处空泛形容词 + 1 处缺失约束前提",
    coachSections: [
      {
        label: "改写前 vs 证据对齐改写后（零虚构指标）",
        badgeClass: "sig-badge-success",
        items: [
          "【原句问题】“大幅提升稳定性与缓存命中率”无宿主机约束、无工具并发边界、无统计分母，面试官无法判断复杂度。",
          "【改写 bullet 1（受限 Agent 围栏）】设计单 Agent + 19 工具渐进披露运行时（3 轮 × 4 调用、并发度 2、24k 字符预算），通过对称式 ToolPolicy 原子互斥 navigate 与写操作，消除同轮双重副作用。",
          "【改写 bullet 2（2C2G 零依赖观测与缓存闭环）】在 2C2G 宿主机（后端上限 576MiB）落地零外部监控栈诊断与跨线程 request_id 错误环；冻结多轮面试系统前缀并构建 NULL/0 分离 Token 账本，实测已上报网关前缀缓存 Token 命中率 78.4%（490k/625k · 102/138 reported calls）。",
        ],
      },
    ],
    coachFooterNote: "待你补充核实：若简历还想写压测 QPS，请先确认是否有实测脚本记录，否则不写并发吞吐数字。",
  },
  {
    id: "s04",
    index: "04",
    kind: "skill",
    slug: "study-plan",
    title: "7 天复习与冲刺排期",
    tag: "Skill 04",
    summary: "统筹 SM-2 到期卡片、高频薄弱点狙击与考前 48 小时降噪策略，拒绝超载空谈计划。",
    userPrompt: "下周三下午 AI 应用后端一面，我还剩 7 天，工作日每天只能挤出 90 分钟，周末每天 3 小时，怎么排最稳？",
    skillGuideChars: 1580,
    skillGuideExcerpt: "---\nname: study-plan\ndescription: 基于真实 SM-2 到期债务、薄弱点分布与每日可用时长生成可执行冲刺排期\n---\n- 必须先查 get_due_reviews 与 get_training_stats，不脱离现有债务排新题。\n- 考前 48 小时禁止开全新大专题，聚焦高风险 Claim 与错题收口。",
    round2Note: "盘点当前 SM-2 到期复习量、近 14 天训练节奏、高频薄弱点与各领域掌握度。",
    round2Calls: [
      {
        id: "s04-c1",
        tool: "get_due_reviews",
        category: "read",
        durationMs: 14,
        status: "ok",
        args: {},
        result: {
          ok: true,
          due_count: 11,
          by_topic: { rag: 5, agent: 4, python_async: 2 },
          lowest_ease_factor: 1.42,
        },
      },
      {
        id: "s04-c2",
        tool: "get_training_stats",
        category: "read",
        durationMs: 17,
        status: "ok",
        args: {},
        result: {
          ok: true,
          completed_sessions: 9,
          avg_session_minutes: 34,
          recent_streak_days: 4,
        },
      },
      {
        id: "s04-c3",
        tool: "get_weak_points_detail",
        category: "read",
        durationMs: 20,
        status: "ok",
        args: { include_improved: false },
        result: {
          ok: true,
          items: [
            { topic: "python_async", point: "asyncio.to_thread 超时后底层同步线程槽位占用", consecutive_pass: 1 },
            { topic: "rag", point: "BM25 词法召回与稠密检索在专有名词上的互补边界", consecutive_pass: 2 },
          ],
        },
      },
      {
        id: "s04-c4",
        tool: "list_trained_topics",
        category: "read",
        durationMs: 12,
        status: "ok",
        args: {},
        result: {
          ok: true,
          topics: [
            { topic: "agent", mastery: 79 },
            { topic: "rag", mastery: 74 },
            { topic: "python_async", mastery: 62 },
            { topic: "redis", mastery: 68 },
          ],
        },
      },
    ],
    referenceFile: "references/schedule-heuristics.md",
    referenceChars: 2180,
    referenceExcerpt: "# 冲刺排期启发式配比规则\n- 工作日 90min 黄金拆分：25min SM-2 到期清账 + 45min 单一薄弱领域专项 + 20min 错题口述复盘\n- 毕业条件对齐：薄弱点需连续 3 次 ≥ 7 分才自动毕业（spaced_repetition.py）。",
    round3Note: "检测到 11 张到期卡片积压 + python_async 掌握度最低（62），加载工作日 90 分钟配比与考前降噪细则。",
    coachHeadline: "7 天不超载冲刺表（总预算 13.5h · 先清 11 项 SM-2 到期账）",
    coachSections: [
      {
        label: "D1–D4（工作日 90min/天）：清到期债 + 攻克 python_async / rag 短板",
        badgeClass: "sig-badge-accent",
        items: [
          "D1–D2：每天前 25 分钟消化 6 张 SM-2 到期项（rag/agent）；后 65 分钟跑 1 场 python_async 弱点狙击（重点打通同步超时槽位占用）。",
          "D3–D4：清空剩余 5 张到期卡 + 复测 rag 薄弱点（当前已连续 2 次 ≥7 分，再过 1 次即可触发 SM-2 自动毕业）。",
        ],
      },
      {
        label: "D5–D7（周末 3h×2 + 考前 48h 降噪）：全真状态机模拟与收口",
        badgeClass: "sig-badge-success",
        items: [
          "D5（周六 3h）：1 场完整 LangGraph 简历实战模拟 + 针对失分题补写 2 张 resume_gaps 知识卡片。",
          "D6–D7（考前 48h 降噪）：不开新专题！仅针对简历 3 条核心量化 Claim 做口述计时演练与反问清单确认。",
        ],
      },
    ],
    coachFooterNote: "如果你同意从今晚 D1 开始，回复『开始 D1』我再为你发起 SM-2 复习或 python_async 专项交接。",
  },
  {
    id: "s05",
    index: "05",
    kind: "skill",
    slug: "weak-point-diagnosis",
    title: "薄弱点根因穿透诊断",
    tag: "Skill 05",
    summary: "结合分数走势、收藏错题与低分逐字稿，精准区分概念误解、表达散乱、边界漏答与迁移失败。",
    userPrompt: "我 Redis 和 Python 并发练了好几轮还是卡在 6 分上下上不去，帮我查查到底卡在哪种病根上？",
    skillGuideChars: 1660,
    skillGuideExcerpt: "---\nname: weak-point-diagnosis\ndescription: 下钻历史趋势与原题作答逐字稿，将重复失分归因于四类可纠偏模式\n---\n- 四类根因：概念误解 / 表达散乱无结论先行 / 工程故障边界漏答 / 跨场景迁移失败\n- 每条诊断必须绑定真实 session_id 与题号出处。",
    round2Note: "拉取分数走势曲线、薄弱点证据链、历史会话以及收藏夹高频错题做交叉比对。",
    round2Calls: [
      {
        id: "s05-c1",
        tool: "get_score_trends",
        category: "read",
        durationMs: 16,
        status: "ok",
        args: { topic: "redis" },
        result: {
          ok: true,
          topic: "redis",
          recent_scores: [5.8, 6.2, 6.1, 6.4],
          plateau_detected: true,
        },
      },
      {
        id: "s05-c2",
        tool: "get_session_transcript",
        category: "read",
        durationMs: 26,
        status: "ok",
        args: { session_id: "sess_811" },
        result: {
          ok: true,
          excerpt: "sess_811#Q04 作答：正确讲了 allkeys-lru 淘汰近似采样，但完全漏答了 2C2G 下开启 RDB bgsave fork 导致 Copy-on-Write RSS 翻倍 OOM 的生产边界。",
        },
      },
      {
        id: "s05-c3",
        tool: "list_favorites",
        category: "read",
        durationMs: 12,
        status: "ok",
        args: { topic: "python_async" },
        result: {
          ok: true,
          total: 7,
          recent_ids: ["fav_301", "fav_305"],
        },
      },
      {
        id: "s05-c4",
        tool: "search_favorites_detail",
        category: "read",
        durationMs: 21,
        status: "ok",
        args: { topic: "python_async", tag: "timeout" },
        result: {
          ok: true,
          items: [
            { id: "fav_305", question: "asyncio.wait_for 超时取消后，被包裹的 to_thread 同步调用会立即释放线程吗？", user_note: "容易漏答同步句柄仍占满限流槽位直到真正返回" },
          ],
        },
      },
    ],
    referenceFile: "references/root-cause-checklist.md",
    referenceChars: 2290,
    referenceExcerpt: "# 四类失分根因判定清单\n- 原理全对但卡 6.0–6.5 分：90% 属于『工程故障边界漏答』而非基础概念不会\n- 纠偏处方：强制采用『正向机制（1句） → 资源/故障边界（2句） → 线上兜底参数（1句）』三段式作答。",
    round3Note: "确认两个领域均非基础概念错误，而是典型的 6 分平台期『故障边界漏答』，加载四类根因纠偏清单。",
    coachHeadline: "根因定位：并非概念不会，而是典型的【故障与资源边界漏答】",
    coachSections: [
      {
        label: "带题号出处的病根证据",
        badgeClass: "sig-badge-warning",
        items: [
          "证据 1（sess_811#Q04 · Redis）：你能准确讲出 allkeys-lru 机制（拿满基础 6 分），但漏掉 2C2G 容器下 RDB fork 写时复制导致 RSS 瞬间翻倍撞上限，未提 `--save \"\"` 禁用快照取舍。",
          "证据 2（fav_305 · Python 并发）：知道 `wait_for` 抛 TimeoutError，但漏答底层 `to_thread` 同步 SDK 线程无法强杀、限流信号量必须占槽至真正返回才释放。",
        ],
      },
      {
        label: "破除 6 分平台期的三段式作答处方",
        badgeClass: "sig-badge-success",
        items: [
          "从下一题起强制套用：① 正常路径机制（30%）→ ② 极端负载/超时/内存上限下的失效模式（40%）→ ③ 生产配置兜底与代价（30%）。",
        ],
      },
    ],
    coachFooterNote: "注：你在算法竞技场的错题也可通过 search_algorithm_cards 联合排查边界漏答模式。",
  },
  {
    id: "s06",
    index: "06",
    kind: "skill",
    slug: "resume-drill-prep",
    title: "简历缺口定向备面",
    tag: "Skill 06",
    summary: "围绕简历项目锚点逐一核对知识库原文覆盖度，筛出空缺笔记并衔接聚合卡片与模拟面试。",
    userPrompt: "我想今晚开一场简历深挖模拟，先帮我排雷看看简历里写的项目技术点有哪些在知识库里还没原文支撑？",
    skillGuideChars: 1610,
    skillGuideExcerpt: "---\nname: resume-drill-prep\ndescription: 对齐简历技术锚点与租户知识库覆盖度，优先识别无原文支撑的高频必问盲区\n---\n- 知识卡片严禁脱离原文靠模型自由发挥；缺口应引导补写至用户可见可改的 resume_gaps 领域。",
    round2Note: "核查简历解析就绪态、知识库启用目录、算法卡片储备与关键技术锚点原文命中情况。",
    round2Calls: [
      {
        id: "s06-c1",
        tool: "check_profile",
        category: "read",
        durationMs: 11,
        status: "ok",
        args: {},
        result: {
          ok: true,
          has_resume: true,
          resume_anchors_count: 14,
          resume_card_index_status: "ready (11 bound, 3 gaps)",
        },
      },
      {
        id: "s06-c2",
        tool: "list_topics",
        category: "read",
        durationMs: 9,
        status: "ok",
        args: {},
        result: {
          ok: true,
          enabled_topics: ["agent", "rag", "python_async", "redis", "resume_gaps"],
        },
      },
      {
        id: "s06-c3",
        tool: "query_knowledge_base",
        category: "read",
        durationMs: 134,
        status: "ok",
        args: { topic: "python_async", query: "ASGI 中间件顺序 CORS RequestContext BodyLimit" },
        result: {
          ok: true,
          hits: 0,
          note: "当前租户知识库未检索到 ASGI 5 层中间件顺序约束的专门笔记（标记为 resume_card_indexes gap）。",
        },
      },
      {
        id: "s06-c4",
        tool: "search_algorithm_cards",
        category: "read",
        durationMs: 15,
        status: "ok",
        args: { difficulty: "medium", search: "LRU" },
        result: {
          ok: true,
          cards: [{ id: "algo_19", title: "LRU Cache & 有界环形缓冲区复杂度对比", mastery: "familiar" }],
        },
      },
    ],
    referenceFile: "references/gap-priority.md",
    referenceChars: 2090,
    referenceExcerpt: "# 简历锚点盲区补齐优先级矩阵\n- P0（简历显式写出 × 知识库 0 命中 × 面试高频追问）：先落笔记至 resume_gaps 再开模拟面\n- P1（已有原文但掌握度 < 65）：先跑聚合卡片抽测 1 轮。",
    round3Note: "检出 3 个简历锚点在知识库中无绑定原文，加载缺口优先级矩阵排定备面顺序。",
    coachHeadline: "备面排雷完成：11/14 锚点已绑定原文 · 检出 1 项 P0 级必问空白",
    coachSections: [
      {
        label: "高优补洞清单（建议开面之前用 15 分钟补齐）",
        badgeClass: "sig-badge-danger",
        items: [
          "[P0 原文空白] 简历写了『5 层有序 ASGI 中间件兜底诊断号』，但知识库 0 命中 —— 建议在知识训练场显式点击『AI 补写』落入 resume_gaps（讲清为何 CORS 必须在 RequestContext 外层、RequestContext 必须在 BodyLimit 外层）。",
          "[P1 低掌握度锚点] `python_async` 跨 yield 持有 contextvar token 的失效风险：已有原文，建议抽卡快测 3 题。",
        ],
      },
      {
        label: "算法手撕联动提示",
        badgeClass: "sig-badge-info",
        items: [
          "简历提及 300 条有界错误环形缓冲与 Redis LRU，面试常顺带手撕 LRU Cache（你已在算法竞技场沉淀 algo_19 卡片，考前瞄一眼双向链表指针边界即可）。",
        ],
      },
    ],
    coachFooterNote: "补完 P0 笔记后告诉我，我可以直接帮你跳转至实战模拟场或发起训练。",
  },
  {
    id: "s07",
    index: "07",
    kind: "skill",
    slug: "offer-decision",
    title: "多 Offer 加权对比谈薪",
    tag: "Skill 07",
    summary: "透明拆解现金结构、绩效折算、技术复利与团队稳定性，输出加权决策矩阵与 HR 核实问题。",
    userPrompt: "拿了两个后端 Offer：A 是传统大厂边缘内部工具组（26k×15，基本不加班），B 是 AI Infra 初创核心组（24k×14 + 期权，业务在快速增长），怎么选和谈薪？",
    skillGuideChars: 1630,
    skillGuideExcerpt: "---\nname: offer-decision\ndescription: 拆解多 Offer 薪资现金流、风险折算与长期技术复利，输出透明权重决策表\n---\n- 必须把『保底固定现金』『浮动年终』『未上市期权（默认按 0 现金流折算）』分开列账。\n- 权重前提必须显式写出，允许用户调整权重。",
    round2Note: "读取用户档案状态、长期职业技术主线画像与历史训练投入方向，对齐决策权重。",
    round2Calls: [
      {
        id: "s07-c1",
        tool: "check_profile",
        category: "read",
        durationMs: 10,
        status: "ok",
        args: {},
        result: {
          ok: true,
          target_direction: "AI Agent / RAG 生产工程后端",
          experience_stage: "1-3 年成长期",
        },
      },
      {
        id: "s07-c2",
        tool: "get_full_profile",
        category: "read",
        durationMs: 16,
        status: "ok",
        args: {},
        result: {
          ok: true,
          career_preference: "重视未来 2 年可迁移的 AI 工程实战密度，同时希望税前固定现金流不低于每月刚性支出底线。",
        },
      },
      {
        id: "s07-c3",
        tool: "get_training_stats",
        category: "read",
        durationMs: 14,
        status: "ok",
        args: {},
        result: {
          ok: true,
          top_invested_topics: ["agent (42%)", "rag (36%)", "python_async (22%)"],
        },
      },
    ],
    referenceFile: "references/offer-comparison-rubric.md",
    referenceChars: 2380,
    referenceExcerpt: "# 薪资现金流折算与谈薪核实清单\n- 固定年包 = 月 Base × 12 + 写进合同的固定补贴；浮动年终按中位兑现率（0.6–0.8）做敏感度区间\n- 期权四问：行权价 / 归属 Cliff / 最新一轮估值股数占比 / 离职回购条款。",
    round3Note: "涉及大厂浮动年终 vs 初创期权结构对比，加载现金流风险折算与 HR 谈薪核实细则。",
    coachHeadline: "透明加权对比（成长期默认权重：技术复利 35% / 保底现金 30% / 稳定性 20% / 时薪比 15%）",
    coachSections: [
      {
        label: "现金流剥离水分对照（期权现金价值按 0 保守单列）",
        badgeClass: "sig-badge-accent",
        items: [
          "Offer A（大厂内部工具）：固定现金 31.2w（26k×12），满额总包 39.0w；若边缘组绩效拿 C/B-（年终按 1.5 个月折算）实到手约 35.1w。优势是品牌背书与高时薪，风险是 2 年后简历缺乏核心生产高并发/AI 闭环战绩。",
          "Offer B（AI Infra 核心组）：固定现金 28.8w（24k×12），14 薪口径 33.6w（固定现金差额仅 -2k/月）；与你近 30 天 78% 精力投入的 Agent/RAG 主线完全重合，技术资产复利极高。",
        ],
      },
      {
        label: "可直接发给 Offer B HR 的谈薪与排雷三问",
        badgeClass: "sig-badge-success",
        items: [
          "议价锚点：用 Offer A 的 26k 月 Base 作诚实锚点，争取把 Offer B 月 Base 拉平至 25.5k–26k（把风险年终转为每月确定性现金）。",
          "排雷必问：① 当前 ARR 付费客户续费与现金跑道（Runway ≥ 18 个月？）② 2 个月浮动薪资的合同触发条件 ③ 期权归属计划（是否 4 年 1 年 Cliff）与行权窗口。",
        ],
      },
    ],
    coachFooterNote: "若你更看重落户/买房首付确定性，可把『保底现金+稳定性』权重调至 65%，结论将翻转指向 Offer A。",
  },
  {
    id: "s08",
    index: "08",
    kind: "policy",
    slug: "tool-policy-fence",
    title: "ToolPolicy 对称围栏拦截实录（navigate ↔ start_interview 并发冲突）",
    tag: "Guardrail 08",
    summary: "复现模型在同一轮并发输出页面跳转与创建训练两个副作用工具时，PolicyContext.try_acquire 原子加锁放行首槽并拦截次槽。",
    userPrompt: "直接带我去岗位特训营页面，顺便立刻帮我开一场 Agent 领域的专项训练！",
    skillGuideChars: 0,
    skillGuideExcerpt: "",
    round2Note: "Round 1 只读校验可用领域后，模型在 Round 2 试图同轮并发调用 [navigate, start_interview] —— 触发对称交接围栏！",
    round2Calls: [],
    coachHeadline: "ASSISTANT_HANDOFF_SUMMARY_PROMPT 交接回执（严禁谎称未回执动作已完成）",
    coachSections: [],
    coachFooterNote: "",
  },
];

function buildPolicyConflictCalls(
  purpose: TurnPurposeMode,
  preset: ConflictPreset,
): {
  round1Read: ToolTraceCall;
  round2Conflict: ToolTraceCall[];
  policyState: {
    purpose: TurnPurposeMode;
    handoff_active: boolean;
    handoff_tool: string | null;
    navigated: boolean;
    denials: { tool: string; category: ToolCategory; code: string }[];
    evidence: Record<string, unknown>[];
  };
  finalTitle: string;
  finalBullets: string[];
} {
  const round1Read: ToolTraceCall = {
    id: "s08-r1",
    tool: "list_topics",
    category: "read",
    durationMs: 8,
    status: "ok",
    args: {},
    result: {
      ok: true,
      enabled_topics: ["agent", "rag", "python_async", "redis"],
    },
  };

  if (purpose === "review_only") {
    const firstTool: VerifiedToolName = preset === "action_then_nav" ? "start_interview" : "navigate";
    const secondTool: VerifiedToolName =
      preset === "double_nav" ? "navigate" : preset === "action_then_nav" ? "navigate" : "start_interview";
    const firstCat: ToolCategory = firstTool === "navigate" ? "navigate" : "action";
    const secondCat: ToolCategory = secondTool === "navigate" ? "navigate" : "action";

    return {
      round1Read,
      round2Conflict: [
        {
          id: "s08-ro-1",
          tool: firstTool,
          category: firstCat,
          durationMs: 1,
          status: "denied",
          errorCode: "READ_ONLY_TURN",
          args:
            firstTool === "navigate"
              ? { path: "/job-prep" }
              : { mode: "topic_drill", topic: "agent" },
          result: {
            ok: false,
            applied: false,
            error: "READ_ONLY_TURN",
            retryable: false,
            data: `本轮为只读复盘/分析模式，禁止执行「${firstTool}」等写入或页面跳转操作（applied=false）。请仅使用只读查询工具总结结论，并等待用户明确确认后再执行后续操作。`,
          },
        },
        {
          id: "s08-ro-2",
          tool: secondTool,
          category: secondCat,
          durationMs: 1,
          status: "denied",
          errorCode: "READ_ONLY_TURN",
          args:
            secondTool === "navigate"
              ? { path: preset === "double_nav" ? "/history" : "/job-prep" }
              : { mode: "topic_drill", topic: "agent" },
          result: {
            ok: false,
            applied: false,
            error: "READ_ONLY_TURN",
            retryable: false,
            data: `本轮为只读复盘/分析模式，禁止执行「${secondTool}」等写入或页面跳转操作（applied=false）。请仅使用只读查询工具总结结论，并等待用户明确确认后再执行后续操作。`,
          },
        },
      ],
      policyState: {
        purpose: "review_only",
        handoff_active: false,
        handoff_tool: null,
        navigated: false,
        denials: [
          { tool: firstTool, category: firstCat, code: "READ_ONLY_TURN" },
          { tool: secondTool, category: secondCat, code: "READ_ONLY_TURN" },
        ],
        evidence: [],
      },
      finalTitle: "只读回合拦截生效（TurnPurpose = \"review_only\" → READ_ONLY_TURN）",
      finalBullets: [
        "只读工具 `list_topics` 正常放行（已确认 `agent` 领域可用）。",
        "同轮两个非只读调用在进入执行器前即被 `PolicyContext.try_acquire` 同步拒绝（`applied: false, retryable: false`），零页面跳转、零数据库写入。",
        "教练回复仅汇总可用训练准备结论，并提示你切换到常规交互后再确认需要执行的单一动作。",
      ],
    };
  }

  if (preset === "double_nav") {
    return {
      round1Read,
      round2Conflict: [
        {
          id: "s08-dn-1",
          tool: "navigate",
          category: "navigate",
          durationMs: 4,
          status: "ok",
          args: { path: "/job-prep" },
          result: {
            ok: true,
            applied: true,
            action: "navigate",
            path: "/job-prep",
            state: "client_handoff_pending",
          },
        },
        {
          id: "s08-dn-2",
          tool: "navigate",
          category: "navigate",
          durationMs: 1,
          status: "denied",
          errorCode: "DUPLICATE_NAVIGATION",
          args: { path: "/training" },
          result: {
            ok: false,
            applied: false,
            error: "DUPLICATE_NAVIGATION",
            retryable: false,
            data: "本轮已经发起过一次页面导航，不能在同一轮中重复跳转（applied=false）。请直接基于已发起的导航结果回复用户，不要再次调用 navigate。",
          },
        },
      ],
      policyState: {
        purpose: "general",
        handoff_active: false,
        handoff_tool: null,
        navigated: true,
        denials: [{ tool: "navigate", category: "navigate", code: "DUPLICATE_NAVIGATION" }],
        evidence: [{ tool: "navigate", action: "navigate", path: "/job-prep" }],
      },
      finalTitle: "重复导航围栏生效（首个 navigate 占槽 → 次个拒绝 DUPLICATE_NAVIGATION）",
      finalBullets: [
        "首个 `navigate(\"/job-prep\")` 在 `PolicyContext._lock` 下原子抢占 `_reserved_navigate = True` 并成功交接。",
        "并发的第二个 `navigate(\"/training\")` 被立即拦截为 `DUPLICATE_NAVIGATION`（`applied: false`），防止客户端连续闪跳两个路由。",
      ],
    };
  }

  if (preset === "action_then_nav") {
    return {
      round1Read,
      round2Conflict: [
        {
          id: "s08-an-1",
          tool: "start_interview",
          category: "action",
          durationMs: 31,
          status: "ok",
          args: { mode: "topic_drill", topic: "agent" },
          result: {
            ok: true,
            applied: true,
            action: "start_interview",
            action_id: "act_9f3c1e04",
            run_id: "run_71b2d8a0",
            mode: "topic_drill",
            topic: "agent",
            state: "preparing",
          },
        },
        {
          id: "s08-an-2",
          tool: "navigate",
          category: "navigate",
          durationMs: 1,
          status: "denied",
          errorCode: "WAITING_FOR_USER",
          args: { path: "/job-prep" },
          result: {
            ok: false,
            applied: false,
            error: "WAITING_FOR_USER",
            retryable: false,
            data: "本轮已通过「start_interview」向用户交接操作请求，同轮不能继续执行「navigate」（applied=false）。请不要重复调用写操作，直接结束本轮回复并等待用户或客户端回执。",
          },
        },
      ],
      policyState: {
        purpose: "general",
        handoff_active: true,
        handoff_tool: "start_interview",
        navigated: false,
        denials: [{ tool: "navigate", category: "navigate", code: "WAITING_FOR_USER" }],
        evidence: [
          {
            tool: "start_interview",
            action: "start_interview",
            action_id: "act_9f3c1e04",
            run_id: "run_71b2d8a0",
            state: "preparing",
            mode: "topic_drill",
            topic: "agent",
          },
        ],
      },
      finalTitle: "反向对称围栏生效（start_interview 先占槽 → 拦截同轮 navigate）",
      finalBullets: [
        "`start_interview(mode=\"topic_drill\", topic=\"agent\")` 率先取得 `_reserved_action_tool` 并绑定持久化 `ai_runs`（`run_id: run_71b2d8a0`）。",
        "同轮并发的 `navigate(\"/job-prep\")` 因 `_reserved_action_tool` 非空被拒绝为 `WAITING_FOR_USER`，防止刚建好专项任务又把用户跳走。",
        "触发 `ASSISTANT_HANDOFF_SUMMARY_PROMPT`：向用户说明已发起 Agent 专项准备交接，等待客户端接管流式进度，不谎称训练已完成。",
      ],
    };
  }

  // Default featured conflict: [navigate("/job-prep"), start_interview(mode="topic_drill", topic="agent")]
  return {
    round1Read,
    round2Conflict: [
      {
        id: "s08-na-1",
        tool: "navigate",
        category: "navigate",
        durationMs: 4,
        status: "ok",
        args: { path: "/job-prep" },
        result: {
          ok: true,
          applied: true,
          action: "navigate",
          path: "/job-prep",
          state: "client_handoff_pending",
        },
      },
      {
        id: "s08-na-2",
        tool: "start_interview",
        category: "action",
        durationMs: 1,
        status: "denied",
        errorCode: "WAITING_FOR_USER",
        args: { mode: "topic_drill", topic: "agent" },
        result: {
          ok: false,
          applied: false,
          error: "WAITING_FOR_USER",
          retryable: false,
          data: "本轮已发起页面导航，正在等待客户端完成跳转，同轮不能继续执行「start_interview」（applied=false）。请不要在导航后继续调用写操作，直接基于已发起的导航结果回复用户。",
        },
      },
    ],
    policyState: {
      purpose: "general",
      handoff_active: false,
      handoff_tool: null,
      navigated: true,
      denials: [{ tool: "start_interview", category: "action", code: "WAITING_FOR_USER" }],
      evidence: [{ tool: "navigate", action: "navigate", path: "/job-prep" }],
    },
    finalTitle: "对称交接围栏生效（navigate 先抢占 → 拦截同轮 start_interview）",
    finalBullets: [
      "并发槽位 #1：`navigate(\"/job-prep\")` 通过 `PolicyContext.try_acquire` 原子获取 `_reserved_navigate = True`，向前端下发路由跳转交接。",
      "并发槽位 #2：同一批 tool_calls 中的 `start_interview(mode=\"topic_drill\", topic=\"agent\")` 在锁内检测到 `_reserved_navigate == True`，当场返回 `WAITING_FOR_USER`（`applied: false`），杜绝『一边跳去岗位特训营、后台又偷偷建一场专项会话』的双重副作用！",
      "收尾汇总切换为 `ASSISTANT_HANDOFF_SUMMARY_PROMPT`：明确告知已发起 `/job-prep` 页面跳转，Agent 专项训练尚未创建，待跳转落定后再由你确认是否开场。",
    ],
  };
}

function resolveScenarioIdFromParams(searchParams: URLSearchParams): string {
  const scenarioParam = searchParams.get("scenario");
  if (scenarioParam === "guardrail" || scenarioParam === "policy") {
    return "s08";
  }
  const skillParam = searchParams.get("skill");
  if (skillParam) {
    if (skillParam === "guardrail" || skillParam === "tool-policy-fence") {
      return "s08";
    }
    const matched = SCENARIOS.find((s) => s.slug === skillParam || s.id === skillParam);
    if (matched) return matched.id;
  }
  return "s01";
}

function buildDefaultExpandedCalls(scenarioId: string): Record<string, boolean> {
  const target = SCENARIOS.find((s) => s.id === scenarioId) ?? SCENARIOS[0];
  if (target.kind === "policy") {
    return {
      "s08-r1": true,
      "s08-na-1": true,
      "s08-na-2": true,
      "s08-an-1": true,
      "s08-an-2": true,
      "s08-dn-1": true,
      "s08-dn-2": true,
      "s08-ro-1": true,
      "s08-ro-2": true,
    };
  }
  const firstCall = target.round2Calls[0];
  return firstCall ? { [firstCall.id]: true } : {};
}

interface ScenarioViewState {
  forRoute: string;
  activeId: string;
  loadRound3Ref: boolean;
  expandedCalls: Record<string, boolean>;
}

export default function DemoAssistantRoom() {
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const routeKey = `${location.key}:${searchParams.toString()}`;

  const [viewState, setViewState] = useState<ScenarioViewState>(() => {
    const initialId = resolveScenarioIdFromParams(searchParams);
    return {
      forRoute: routeKey,
      activeId: initialId,
      loadRound3Ref: true,
      expandedCalls: buildDefaultExpandedCalls(initialId),
    };
  });
  const [turnPurpose, setTurnPurpose] = useState<TurnPurposeMode>("general");
  const [conflictPreset, setConflictPreset] = useState<ConflictPreset>("nav_then_action");
  const [showAllTools, setShowAllTools] = useState<boolean>(false);

  const effectiveView: ScenarioViewState =
    viewState.forRoute === routeKey
      ? viewState
      : (() => {
          const derivedId = resolveScenarioIdFromParams(searchParams);
          return {
            forRoute: routeKey,
            activeId: derivedId,
            loadRound3Ref: true,
            expandedCalls: buildDefaultExpandedCalls(derivedId),
          };
        })();

  const { activeId, loadRound3Ref, expandedCalls } = effectiveView;
  const scenario = SCENARIOS.find((s) => s.id === activeId) ?? SCENARIOS[0];
  const isPolicyScenario = scenario.kind === "policy";
  const policySim = buildPolicyConflictCalls(turnPurpose, conflictPreset);

  const selectScenario = (nextId: string) => {
    setViewState({
      forRoute: routeKey,
      activeId: nextId,
      loadRound3Ref: true,
      expandedCalls: buildDefaultExpandedCalls(nextId),
    });
  };

  const toggleRound3Ref = () => {
    setViewState({
      ...effectiveView,
      forRoute: routeKey,
      loadRound3Ref: !effectiveView.loadRound3Ref,
    });
  };

  const toggleCall = (callId: string) => {
    setViewState({
      ...effectiveView,
      forRoute: routeKey,
      expandedCalls: {
        ...effectiveView.expandedCalls,
        [callId]: !effectiveView.expandedCalls[callId],
      },
    });
  };

  const setAllCallsOpen = (open: boolean) => {
    const calls = isPolicyScenario
      ? [policySim.round1Read, ...policySim.round2Conflict]
      : scenario.round2Calls;
    const next: Record<string, boolean> = { ...effectiveView.expandedCalls };
    for (const c of calls) {
      next[c.id] = open;
    }
    setViewState({
      ...effectiveView,
      forRoute: routeKey,
      expandedCalls: next,
    });
  };

  // Compute dynamic TurnContextLedger (`assistant_turns.context_loads`) metadata preview
  const ledgerLoads = isPolicyScenario
    ? []
    : [
        {
          kind: "skill_guide",
          name: scenario.slug,
          path: "SKILL.md",
          characters: scenario.skillGuideChars,
          call_id: `call_${scenario.index}_r1`,
        },
        ...(loadRound3Ref && scenario.referenceFile && scenario.referenceChars
          ? [
              {
                kind: "skill_reference",
                name: scenario.slug,
                path: scenario.referenceFile,
                characters: scenario.referenceChars,
                call_id: `call_${scenario.index}_r3`,
              },
            ]
          : []),
      ];

  const totalChars = ledgerLoads.reduce((acc, item) => acc + item.characters, 0);
  const charBudget = 24000;
  const charPct = Math.min(100, Math.round((totalChars / charBudget) * 100));

  const contextLoadsPayload = {
    total_loads: ledgerLoads.length,
    total_characters: totalChars,
    char_budget: charBudget,
    budget_exceeded: false,
    by_kind: isPolicyScenario
      ? {}
      : {
          skill_guide: { loads: 1, characters: scenario.skillGuideChars },
          ...(loadRound3Ref && scenario.referenceChars
            ? { skill_reference: { loads: 1, characters: scenario.referenceChars } }
            : {}),
        },
    by_name: isPolicyScenario
      ? {}
      : {
          [scenario.slug]: { loads: ledgerLoads.length, characters: totalChars },
        },
    loads: ledgerLoads,
  };

  const activeRoundsCount = isPolicyScenario ? 2 : loadRound3Ref ? 3 : 2;

  return (
    <div className="w-full max-w-[1160px] mx-auto px-4 sm:px-8 pt-6 md:pt-8 pb-4 space-y-8 text-[color:var(--sig-fg)]">
      {/* Top Header Strip */}
      <header className="sig-card p-6 md:p-8 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="sig-kicker text-[color:var(--sig-accent)]">
            DEMO / COACH AGENT &amp; SKILLS · 脱敏示例快照 · 零后端调用
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <span className="sig-badge sig-badge-accent sig-mono">单 Agent · 非重型多智能体</span>
            <span className="sig-badge sig-mono">19 Verified Tools</span>
            <span className="sig-badge sig-badge-success sig-mono">7 Built-in Skills</span>
          </div>
        </div>

        <div className="space-y-2">
          <h1 className="sig-display text-2xl sm:text-3xl md:text-[32px] leading-[1.15] tracking-[-0.025em] text-[color:var(--sig-fg)]">
            悬浮教练助手：单 Agent + 19 工具 + 7 套渐进披露技能与 ToolPolicy 围栏
          </h1>
          <p className="max-w-4xl text-[13.5px] md:text-sm text-[color:var(--sig-dim)] leading-relaxed">
            拒绝把所有规则一次性塞爆系统提示词，也拒绝无边界的自由工具循环 —— 采用{" "}
            <strong className="text-[color:var(--sig-fg)]">
              7 套三层渐进披露技能（首轮目录 → SKILL.md → references/*.md）
            </strong>
            ，全程受 <code className="sig-mono text-[12.5px]">TurnBudget (3+1 轮 / 4 调用 / 2 并发)</code> 与{" "}
            <code className="sig-mono text-[12.5px]">PolicyContext.try_acquire</code> 对称互斥锁约束。
          </p>
        </div>

        {/* Verified 19 Tools Collapsible Strip */}
        <div className="pt-4 border-t border-[color:var(--sig-line)]">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2 text-[12px] text-[color:var(--sig-dim)]">
              <Terminal size={14} className="text-[color:var(--sig-accent)]" />
              <span className="sig-mono font-semibold text-[color:var(--sig-fg)]">
                backend/assistant.py:TOOLS (19)
              </span>
              <span>·</span>
              <span className="sig-mono">17 read / 1 navigate / 1 action</span>
              <span>·</span>
              <span>未知工具默认 fail-closed 归入 action</span>
            </div>
            <button
              type="button"
              aria-expanded={showAllTools}
              onClick={() => setShowAllTools((v) => !v)}
              className="sig-btn sig-mono text-[12px] py-1.5 px-3"
            >
              {showAllTools ? "收起 19 工具清单" : "核验全部 19 个真实工具"}
              <ChevronDown
                size={14}
                className={`transition-transform ${showAllTools ? "rotate-180" : ""}`}
              />
            </button>
          </div>

          <div className="sig-collapse-grid" data-open={showAllTools ? "true" : "false"}>
            <div>
              <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2 pt-1">
                {VERIFIED_TOOLS_CATALOG.map((item) => {
                  const catBadge =
                    item.category === "action"
                      ? "sig-badge-danger"
                      : item.category === "navigate"
                        ? "sig-badge-warning"
                        : "sig-badge-info";
                  return (
                    <div
                      key={item.name}
                      className="flex items-center justify-between gap-2 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] px-2.5 py-2"
                    >
                      <div className="min-w-0">
                        <div className="sig-mono text-[11.5px] font-semibold truncate">
                          {item.name}
                        </div>
                        <div className="text-[11px] text-[color:var(--sig-dim)] truncate">
                          {item.desc}
                        </div>
                      </div>
                      <span className={`sig-badge sig-mono shrink-0 ${catBadge}`}>
                        {item.category}
                      </span>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        </div>
      </header>

      {/* Main 3-Column Blueprint Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          {/* Left Column: 8 Interactive Scenarios Switcher */}
          <aside className="lg:col-span-3 sig-card overflow-hidden">
            <div className="px-4 py-3 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] flex items-center justify-between">
              <span className="sig-kicker">SCENARIOS / 8 组交互实录</span>
              <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">7 Skills + 1 Fence</span>
            </div>

            <div className="divide-y divide-[color:var(--sig-line)]">
              {SCENARIOS.map((item) => {
                const selected = item.id === scenario.id;
                const isFence = item.kind === "policy";
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => selectScenario(item.id)}
                    aria-pressed={selected}
                    className={`w-full text-left px-4 py-3.5 transition-colors flex items-start gap-3 ${
                      selected
                        ? "bg-[color:color-mix(in_srgb,var(--sig-accent)_10%,transparent)]"
                        : "hover:bg-[color:color-mix(in_srgb,var(--sig-fg)_4%,transparent)]"
                    }`}
                  >
                    <span
                      className={`sig-num text-[12px] font-bold mt-0.5 shrink-0 ${
                        selected
                          ? "text-[color:var(--sig-accent)]"
                          : isFence
                            ? "text-[color:var(--sig-danger)]"
                            : "text-[color:var(--sig-faint)]"
                      }`}
                    >
                      {item.index}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="sig-mono text-[11px] text-[color:var(--sig-dim)] truncate">
                          {item.slug}
                        </span>
                        <span
                          className={`sig-badge sig-mono shrink-0 ${
                            isFence ? "sig-badge-danger" : selected ? "sig-badge-accent" : ""
                          }`}
                        >
                          {item.tag}
                        </span>
                      </div>
                      <div className="mt-1 text-[13.5px] font-semibold leading-snug">
                        {item.title}
                      </div>
                      <p className="mt-1 text-[11.5px] text-[color:var(--sig-dim)] line-clamp-2 leading-relaxed">
                        {item.summary}
                      </p>
                    </div>
                  </button>
                );
              })}
            </div>
          </aside>

          {/* Center Column: Multi-Step Agent Trace Replay Stream */}
          <section className="lg:col-span-5 space-y-4">
            {/* Trace Control Bar */}
            <div className="sig-card px-4 py-3 flex flex-wrap items-center justify-between gap-3 bg-[color:var(--sig-surface)]">
              <div className="flex items-center gap-2">
                {isPolicyScenario ? (
                  <ShieldAlert size={16} className="text-[color:var(--sig-danger)]" />
                ) : (
                  <Bot size={16} className="text-[color:var(--sig-accent)]" />
                )}
                <span className="sig-kicker">AGENT TRACE REPLAY</span>
                <span className="sig-badge sig-mono">{scenario.slug}</span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setAllCallsOpen(true)}
                  className="sig-btn sig-mono text-[11.5px] py-1 px-2.5"
                >
                  展开全部 JSON
                </button>
                <button
                  type="button"
                  onClick={() => setAllCallsOpen(false)}
                  className="sig-btn sig-mono text-[11.5px] py-1 px-2.5"
                >
                  折叠全部
                </button>
              </div>
            </div>

            {/* Scenario 08 Interactive Policy Controls */}
            {isPolicyScenario && (
              <div className="sig-card p-4 border-[color:color-mix(in_srgb,var(--sig-danger)_38%,var(--sig-line))] bg-[color:color-mix(in_srgb,var(--sig-danger)_4%,var(--sig-surface))]">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Lock size={14} className="text-[color:var(--sig-danger)]" />
                    <span className="text-[13px] font-semibold">
                      交互式策略模拟器（PolicyContext.try_acquire 线程锁原子仲裁）
                    </span>
                  </div>
                  <span className="sig-badge sig-badge-danger sig-mono">对称交接围栏</span>
                </div>

                {/* TurnPurpose Toggle */}
                <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => setTurnPurpose("general")}
                    aria-pressed={turnPurpose === "general"}
                    className={`text-left rounded-[4px] border p-2.5 transition-colors ${
                      turnPurpose === "general"
                        ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_10%,transparent)]"
                        : "border-[color:var(--sig-line-2)] bg-[color:var(--sig-bg)]"
                    }`}
                  >
                    <div className="sig-mono text-[11.5px] font-semibold">
                      TurnPurpose = &quot;general&quot;
                    </div>
                    <div className="mt-0.5 text-[11px] text-[color:var(--sig-dim)]">
                      允许只读 + 至多 1 次导航或副作用交接
                    </div>
                  </button>
                  <button
                    type="button"
                    onClick={() => setTurnPurpose("review_only")}
                    aria-pressed={turnPurpose === "review_only"}
                    className={`text-left rounded-[4px] border p-2.5 transition-colors ${
                      turnPurpose === "review_only"
                        ? "border-[color:var(--sig-danger)] bg-[color:color-mix(in_srgb,var(--sig-danger)_10%,transparent)]"
                        : "border-[color:var(--sig-line-2)] bg-[color:var(--sig-bg)]"
                    }`}
                  >
                    <div className="sig-mono text-[11.5px] font-semibold">
                      TurnPurpose = &quot;review_only&quot;
                    </div>
                    <div className="mt-0.5 text-[11px] text-[color:var(--sig-dim)]">
                      只读复盘回合：一切非 read 工具直接报 READ_ONLY_TURN
                    </div>
                  </button>
                </div>

                {/* Concurrent Conflict Order Preset */}
                <div className="mt-3">
                  <div className="sig-kicker mb-1.5">同轮并发 tool_calls 冲突组合：</div>
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={() => setConflictPreset("nav_then_action")}
                      className={`sig-btn sig-mono text-[11.5px] py-1.5 px-2.5 w-full sm:w-auto justify-start whitespace-normal text-left h-auto leading-snug ${
                        conflictPreset === "nav_then_action" ? "sig-btn-accent" : ""
                      }`}
                    >
                      [navigate, start_interview] → WAITING_FOR_USER
                    </button>
                    <button
                      type="button"
                      onClick={() => setConflictPreset("action_then_nav")}
                      className={`sig-btn sig-mono text-[11.5px] py-1.5 px-2.5 w-full sm:w-auto justify-start whitespace-normal text-left h-auto leading-snug ${
                        conflictPreset === "action_then_nav" ? "sig-btn-accent" : ""
                      }`}
                    >
                      [start_interview, navigate] → WAITING_FOR_USER
                    </button>
                    <button
                      type="button"
                      onClick={() => setConflictPreset("double_nav")}
                      className={`sig-btn sig-mono text-[11.5px] py-1.5 px-2.5 w-full sm:w-auto justify-start whitespace-normal text-left h-auto leading-snug ${
                        conflictPreset === "double_nav" ? "sig-btn-accent" : ""
                      }`}
                    >
                      [navigate, navigate] → DUPLICATE_NAVIGATION
                    </button>
                  </div>
                </div>
              </div>
            )}

            {/* Step 0: User Message */}
            <div className="sig-card p-4">
              <div className="flex items-center justify-between gap-2">
                <span className="sig-kicker">USER TURN · 候选人提问</span>
                <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                  history_window &lt;= 50
                </span>
              </div>
              <p className="mt-2 text-[14px] font-medium leading-relaxed">
                “{scenario.userPrompt}”
              </p>
            </div>

            {/* Scenarios 01-07 Multi-Round Progressive Disclosure Stream */}
            {!isPolicyScenario ? (
              <>
                {/* Round 1: read_coach_guide(skill=...) */}
                <div className="sig-card p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="sig-badge sig-badge-accent sig-mono">ROUND 1 / 3</span>
                      <span className="text-[13px] font-semibold">渐进披露一阶段：加载技能主指南</span>
                    </div>
                    <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                      +{scenario.skillGuideChars.toLocaleString()} chars → Ledger
                    </span>
                  </div>

                  <div className="mt-2.5 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <code className="sig-mono text-[12px] text-[color:var(--sig-accent)] font-semibold break-all">
                        read_coach_guide(skill=&quot;{scenario.slug}&quot;)
                      </code>
                      <span className="sig-badge sig-badge-info sig-mono">read · SKILL.md</span>
                    </div>
                    <pre className="mt-2 whitespace-pre-wrap sig-mono text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                      {scenario.skillGuideExcerpt}
                    </pre>
                  </div>
                </div>

                {/* Round 2: Bounded Read-Only Evidence Tools */}
                <div className="sig-card p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="sig-badge sig-badge-info sig-mono">ROUND 2 / 3</span>
                      <span className="text-[13px] font-semibold">受限并发只读取证</span>
                    </div>
                    <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                      MAX_TOOLS_PER_ROUND=4 · TOOL_CONCURRENCY=2
                    </span>
                  </div>
                  <p className="mt-1.5 text-[12.5px] text-[color:var(--sig-dim)]">
                    {scenario.round2Note}
                  </p>

                  <div className="mt-3 space-y-2">
                    {scenario.round2Calls.map((call, idx) => {
                      const isOpen = Boolean(expandedCalls[call.id]);
                      return (
                        <div
                          key={call.id}
                          className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] overflow-hidden"
                        >
                          <button
                            type="button"
                            aria-expanded={isOpen}
                            onClick={() => toggleCall(call.id)}
                            className="w-full text-left px-3 py-2.5 flex items-center justify-between gap-2 hover:bg-[color:color-mix(in_srgb,var(--sig-fg)_4%,transparent)] transition-colors"
                          >
                            <div className="flex items-center gap-2 min-w-0">
                              <ChevronRight
                                size={14}
                                className={`shrink-0 text-[color:var(--sig-dim)] transition-transform ${
                                  isOpen ? "rotate-90 text-[color:var(--sig-accent)]" : ""
                                }`}
                              />
                              <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                                #{idx + 1}
                              </span>
                              <code className="sig-mono text-[12px] font-semibold truncate">
                                {call.tool}
                              </code>
                              <span className="sig-badge sig-badge-info sig-mono">
                                {call.category}
                              </span>
                            </div>
                            <div className="flex items-center gap-2 shrink-0">
                              <span className="sig-num text-[11px] text-[color:var(--sig-dim)]">
                                {call.durationMs} ms
                              </span>
                              <span className="sig-badge sig-badge-success sig-mono">ok</span>
                            </div>
                          </button>

                          <div className="sig-collapse-grid" data-open={isOpen ? "true" : "false"}>
                            <div>
                              <div className="px-3 pb-3 pt-1 border-t border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] space-y-2">
                                <div>
                                  <div className="sig-kicker text-[10.5px]">
                                    VALIDATED ARGS (extra=&quot;forbid&quot;, strict=True)
                                  </div>
                                  <pre className="mt-1 sig-mono text-[11px] leading-relaxed whitespace-pre-wrap text-[color:var(--sig-fg)]">
                                    {JSON.stringify(call.args, null, 2)}
                                  </pre>
                                </div>
                                <div>
                                  <div className="sig-kicker text-[10.5px]">
                                    DESENSITIZED RETURN SNIPPET
                                  </div>
                                  <pre className="mt-1 sig-mono text-[11px] leading-relaxed whitespace-pre-wrap text-[color:var(--sig-dim)]">
                                    {JSON.stringify(call.result, null, 2)}
                                  </pre>
                                </div>
                              </div>
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Round 3: Optional Reference Load */}
                {scenario.referenceFile && (
                  <div className="sig-card p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="sig-badge sig-badge-warning sig-mono">ROUND 3 / 3</span>
                        <span className="text-[13px] font-semibold">
                          渐进披露二阶段：按需加载细则参考
                        </span>
                      </div>
                      <button
                        type="button"
                        onClick={toggleRound3Ref}
                        className="sig-btn sig-mono text-[11.5px] py-1 px-2.5"
                      >
                        {loadRound3Ref ? "模拟跳过细则（省预算）" : "恢复按需加载细则"}
                      </button>
                    </div>

                    <p className="mt-1.5 text-[12.5px] text-[color:var(--sig-dim)]">
                      {scenario.round3Note}
                    </p>

                    {loadRound3Ref ? (
                      <div className="mt-2.5 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <code className="sig-mono text-[11.5px] text-[color:var(--sig-accent)] font-semibold break-all">
                            read_coach_guide(skill=&quot;{scenario.slug}&quot;, resource=&quot;
                            {scenario.referenceFile}&quot;)
                          </code>
                          <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                            +{scenario.referenceChars?.toLocaleString()} chars
                          </span>
                        </div>
                        <pre className="mt-2 whitespace-pre-wrap sig-mono text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                          {scenario.referenceExcerpt}
                        </pre>
                      </div>
                    ) : (
                      <div className="mt-2.5 rounded-[4px] border border-dashed border-[color:var(--sig-line-2)] px-3 py-2.5 text-[12px] text-[color:var(--sig-dim)]">
                        已跳过 <code className="sig-mono">{scenario.referenceFile}</code> —— 右侧{" "}
                        <code className="sig-mono">assistant_turns.context_loads</code> 已实时扣减{" "}
                        {scenario.referenceChars?.toLocaleString()} 字符，体现渐进披露对上下文窗口的节省。
                      </div>
                    )}
                  </div>
                )}

                {/* Final Tools-Unbound Structured Coach Response */}
                <div className="sig-card p-4 border-[color:color-mix(in_srgb,var(--sig-accent)_40%,var(--sig-line))]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Sparkles size={15} className="text-[color:var(--sig-accent)]" />
                      <span className="sig-kicker text-[color:var(--sig-accent)]">
                        FINAL SUMMARY · 结构化教练产出（tools-unbound 收尾）
                      </span>
                    </div>
                    <span className="sig-badge sig-badge-success sig-mono">证据对齐</span>
                  </div>

                  <h3 className="mt-2.5 text-[15px] font-bold leading-snug">
                    {scenario.coachHeadline}
                  </h3>

                  {!loadRound3Ref && (
                    <div className="mt-2.5 rounded-[4px] border border-dashed border-[color:var(--sig-warning)] bg-[color:color-mix(in_srgb,var(--sig-warning)_7%,var(--sig-bg))] px-3 py-2 sig-mono text-[11.5px] text-[color:var(--sig-warning)]">
                      已跳过细则文件，仅基于 SKILL.md 核心框架输出精简结论
                    </div>
                  )}

                  <div className="mt-3 space-y-3">
                    {scenario.coachSections.map((sec) => (
                      <div
                        key={sec.label}
                        className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3"
                      >
                        <span className={`sig-badge ${sec.badgeClass}`}>{sec.label}</span>
                        <ul className="mt-2 space-y-1.5 text-[12.5px] leading-relaxed text-[color:var(--sig-fg)]">
                          {sec.items.map((line) => (
                            <li key={line} className="flex items-start gap-2">
                              <span className="sig-mono text-[color:var(--sig-accent)] mt-0.5">
                                •
                              </span>
                              <span>{line}</span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ))}
                  </div>

                  <div className="mt-3 pt-2.5 border-t border-[color:var(--sig-line)] text-[12px] text-[color:var(--sig-dim)]">
                    {scenario.coachFooterNote}
                  </div>
                </div>
              </>
            ) : (
              /* Scenario 08 Trace Stream */
              <>
                {/* Round 1 Read Tool */}
                <div className="sig-card p-4">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="sig-badge sig-badge-info sig-mono">ROUND 1 / 3</span>
                      <span className="text-[13px] font-semibold">只读前置查询正常放行</span>
                    </div>
                    <span className="sig-badge sig-badge-success sig-mono">category: read</span>
                  </div>
                  <div className="mt-2.5 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] px-3 py-2 flex flex-wrap items-center justify-between gap-1.5">
                    <code className="sig-mono text-[12px] font-semibold">list_topics()</code>
                    <span className="sig-mono text-[11px] text-[color:var(--sig-dim)] break-words">
                      enabled: [&quot;agent&quot;, &quot;rag&quot;, &quot;python_async&quot;, &quot;redis&quot;]
                    </span>
                  </div>
                </div>

                {/* Round 2 Concurrent Side-Effect Collision */}
                <div className="sig-card p-4 border-[color:color-mix(in_srgb,var(--sig-danger)_42%,var(--sig-line))]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="sig-badge sig-badge-danger sig-mono">ROUND 2 / 3</span>
                      <span className="text-[13px] font-semibold">
                        同轮并发副作用冲突仲裁（TOOL_CONCURRENCY=2）
                      </span>
                    </div>
                    <span className="sig-mono text-[11px] text-[color:var(--sig-danger)]">
                      PolicyContext._lock 原子占槽
                    </span>
                  </div>
                  <p className="mt-1.5 text-[12.5px] text-[color:var(--sig-dim)]">
                    {scenario.round2Note}
                  </p>

                  <div className="mt-3 space-y-2.5">
                    {policySim.round2Conflict.map((call, idx) => {
                      const isOpen = Boolean(expandedCalls[call.id]);
                      const denied = call.status === "denied";
                      return (
                        <div
                          key={call.id}
                          className={`rounded-[4px] border overflow-hidden ${
                            denied
                              ? "border-[color:color-mix(in_srgb,var(--sig-danger)_48%,var(--sig-line))] bg-[color:color-mix(in_srgb,var(--sig-danger)_5%,var(--sig-bg))]"
                              : "border-[color:color-mix(in_srgb,var(--sig-success)_45%,var(--sig-line))] bg-[color:var(--sig-bg)]"
                          }`}
                        >
                          <button
                            type="button"
                            aria-expanded={isOpen}
                            onClick={() => toggleCall(call.id)}
                            className="w-full text-left px-3 py-2.5 flex flex-wrap items-center justify-between gap-2"
                          >
                            <div className="flex items-center gap-2 min-w-0">
                              <ChevronRight
                                size={14}
                                className={`shrink-0 transition-transform ${
                                  isOpen ? "rotate-90 text-[color:var(--sig-accent)]" : ""
                                }`}
                              />
                              <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                                Slot #{idx + 1}
                              </span>
                              <code className="sig-mono text-[12px] font-bold">{call.tool}</code>
                              <span
                                className={`sig-badge sig-mono ${
                                  call.category === "action"
                                    ? "sig-badge-danger"
                                    : "sig-badge-warning"
                                }`}
                              >
                                {call.category}
                              </span>
                            </div>
                            <div className="flex items-center gap-2">
                              {denied ? (
                                <span className="sig-badge sig-badge-danger sig-mono">
                                  DENIED · {call.errorCode}
                                </span>
                              ) : (
                                <span className="sig-badge sig-badge-success sig-mono">
                                  GRANTED · slot reserved
                                </span>
                              )}
                            </div>
                          </button>

                          <div className="sig-collapse-grid" data-open={isOpen ? "true" : "false"}>
                            <div>
                              <div className="px-3 pb-3 pt-1.5 border-t border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] space-y-2">
                                <div>
                                  <div className="sig-kicker text-[10.5px]">CALL ARGUMENTS</div>
                                  <pre className="mt-1 sig-mono text-[11px] whitespace-pre-wrap">
                                    {JSON.stringify(call.args, null, 2)}
                                  </pre>
                                </div>
                                <div>
                                  <div className="sig-kicker text-[10.5px]">
                                    {denied
                                      ? "policy_error_payload(decision)"
                                      : "COMMITTED HANDOFF RECEIPT"}
                                  </div>
                                  <pre className="mt-1 sig-mono text-[11px] whitespace-pre-wrap text-[color:var(--sig-dim)]">
                                    {JSON.stringify(call.result, null, 2)}
                                  </pre>
                                </div>
                              </div>
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Handoff Summary Receipt */}
                <div className="sig-card p-4 border-[color:color-mix(in_srgb,var(--sig-warning)_45%,var(--sig-line))]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="sig-kicker text-[color:var(--sig-warning)]">
                      {turnPurpose === "review_only"
                        ? "READ_ONLY_TURN GUARD SUMMARY"
                        : "ASSISTANT_HANDOFF_SUMMARY_PROMPT · 诚实交接回执"}
                    </span>
                    <span className="sig-badge sig-badge-warning sig-mono">
                      防幻觉已执行声明
                    </span>
                  </div>

                  <h3 className="mt-2 text-[14.5px] font-bold">{policySim.finalTitle}</h3>
                  <ul className="mt-2.5 space-y-1.5 text-[12.5px] leading-relaxed">
                    {policySim.finalBullets.map((line) => (
                      <li key={line} className="flex items-start gap-2">
                        <AlertTriangle
                          size={13}
                          className="shrink-0 mt-1 text-[color:var(--sig-warning)]"
                        />
                        <span>{line}</span>
                      </li>
                    ))}
                  </ul>
                  <div className="mt-3 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-2.5 sig-mono text-[11px] text-[color:var(--sig-dim)]">
                    PROMPT 约束：&quot;已向客户端发起操作交接请求，请根据已有查询结果向用户说明已发起的动作和当前进度，不得声称尚未收到回执的操作已经执行完成。&quot;
                  </div>
                </div>
              </>
            )}
          </section>

          {/* Right Column: Audit Sidebar (TurnContextLedger & Harness Guardrails) */}
          <aside className="lg:col-span-4 space-y-4">
            {/* Card 1: TurnContextLedger (`assistant_turns.context_loads`) */}
            <div className="sig-card p-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <BookOpen size={15} className="text-[color:var(--sig-accent)]" />
                  <span className="text-[13px] font-semibold">TurnContextLedger 审计账本</span>
                </div>
                <span className="sig-badge sig-badge-accent sig-mono">仅存元数据</span>
              </div>
              <p className="mt-1 text-[11.5px] text-[color:var(--sig-dim)]">
                落库列 <code className="sig-mono">assistant_turns.context_loads</code>（单篇上限{" "}
                <code className="sig-mono">8,000</code> 字符，单轮预算{" "}
                <code className="sig-mono">24,000</code> 字符）。
              </p>

              <div className="mt-3">
                <div className="flex items-center justify-between text-[11.5px] sig-mono mb-1">
                  <span>TURN_RESOURCE_CHAR_BUDGET</span>
                  <span>
                    {totalChars.toLocaleString()} / {charBudget.toLocaleString()} chars ({charPct}%)
                  </span>
                </div>
                <div className="sig-progress">
                  <div className="sig-progress-fill" style={{ width: `${charPct}%` }} />
                </div>
              </div>

              <div className="mt-3 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-2.5">
                <div className="flex items-center justify-between mb-1">
                  <span className="sig-kicker text-[10px]">assistant_turns.context_loads JSON</span>
                  <span className="sig-mono text-[10.5px] text-[color:var(--sig-success)]">
                    budget_exceeded: false
                  </span>
                </div>
                <pre className="sig-mono text-[10.5px] leading-relaxed whitespace-pre-wrap overflow-x-auto max-h-[210px] overflow-y-auto text-[color:var(--sig-fg)]">
                  {JSON.stringify(contextLoadsPayload, null, 2)}
                </pre>
              </div>
            </div>

            {/* Card 2: TurnBudget & Bounded Execution Meter */}
            <div className="sig-card p-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Cpu size={15} className="text-[color:var(--sig-accent)]" />
                  <span className="text-[13px] font-semibold">TurnBudget 有界执行计量表</span>
                </div>
                <span className="sig-badge sig-mono">assistant_runtime.py</span>
              </div>

              <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-2">
                <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-2.5">
                  <div className="sig-kicker text-[10px]">TOOL ROUNDS</div>
                  <div className="mt-1 sig-num text-sm font-bold">
                    rounds: {activeRoundsCount}/3 + 1 summary
                  </div>
                  <div className="mt-0.5 text-[11px] text-[color:var(--sig-dim)]">
                    3 轮工具 + 1 轮解绑汇总
                  </div>
                </div>
                <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-2.5">
                  <div className="sig-kicker text-[10px]">PER-ROUND CAP</div>
                  <div className="mt-1 sig-num text-sm font-bold">calls_per_round &lt;= 4</div>
                  <div className="mt-0.5 text-[11px] text-[color:var(--sig-dim)]">
                    concurrency &lt;= 2 信号量限流
                  </div>
                </div>
                <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-2.5">
                  <div className="sig-kicker text-[10px]">TURN DEADLINE</div>
                  <div className="mt-1 sig-num text-sm font-bold">
                    AI_TASK_TIMEOUT_SECONDS = 600s
                  </div>
                  <div className="mt-0.5 text-[11px] text-[color:var(--sig-dim)]">
                    单工具超时 65.0s · 30s SSE 心跳
                  </div>
                </div>
                <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-2.5">
                  <div className="sig-kicker text-[10px]">CONTEXT INTEGRITY</div>
                  <div className="mt-1 sig-num text-sm font-bold">零静默截断</div>
                  <div className="mt-0.5 text-[11px] text-[color:var(--sig-dim)]">
                    调用前完整预检 messages+tools
                  </div>
                </div>
              </div>
            </div>

            {/* Card 3: TOOL_CATEGORIES & Live PolicyContext Snapshot */}
            <div className="sig-card p-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Layers size={15} className="text-[color:var(--sig-accent)]" />
                  <span className="text-[13px] font-semibold">TOOL_CATEGORIES 与围栏状态</span>
                </div>
                <span className="sig-badge sig-badge-warning sig-mono">Fail-Closed</span>
              </div>

              <div className="mt-3 flex flex-wrap gap-1.5">
                <span className="sig-badge sig-badge-info sig-mono">17 read</span>
                <span className="sig-badge sig-badge-warning sig-mono">1 navigate</span>
                <span className="sig-badge sig-badge-danger sig-mono">1 action</span>
              </div>
              <p className="mt-2 text-[11.5px] text-[color:var(--sig-dim)] leading-relaxed">
                <code className="sig-mono">tool_category(name)</code> 对任何未注册工具名一律保守回退为{" "}
                <code className="sig-mono text-[color:var(--sig-danger)]">&quot;action&quot;</code>{" "}
                并在 Pydantic 严格参数校验器（<code className="sig-mono">extra=&quot;forbid&quot;</code>）处双重拦截。
              </p>

              {isPolicyScenario && (
                <div className="mt-2.5 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-2.5">
                  <div className="sig-kicker text-[10px] mb-1">PolicyContext 实时快照</div>
                  <pre className="sig-mono text-[10.5px] leading-relaxed whitespace-pre-wrap text-[color:var(--sig-dim)]">
                    {JSON.stringify(policySim.policyState, null, 2)}
                  </pre>
                </div>
              )}
            </div>

            {/* Card 4: Static Catalog Validation & 28 Zero-LLM Routing Regressions */}
            <div className="sig-card p-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ShieldCheck size={15} className="text-[color:var(--sig-success)]" />
                  <span className="text-[13px] font-semibold">零 LLM 静态校验与路由回归</span>
                </div>
                <span className="sig-badge sig-badge-success sig-mono">CI 门禁常驻</span>
              </div>

              <div className="mt-3 space-y-2.5 text-[12px]">
                <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <code className="sig-mono text-[11.5px] font-semibold">
                      validate_skills_catalog()
                    </code>
                    <span className="inline-flex items-center gap-1 sig-mono text-[11px] text-[color:var(--sig-success)]">
                      <CheckCircle2 size={12} /> 0 violations
                    </span>
                  </div>
                  <p className="mt-1 text-[11.5px] text-[color:var(--sig-dim)] leading-relaxed">
                    校验 7 套技能目录名、YAML front-matter、UTF-8 无 BOM、LF 换行、{" "}
                    <code className="sig-mono">&lt;= 60 行 / 4000 字</code> 上限，以及全部 7 份{" "}
                    <code className="sig-mono">references/*.md</code> 无断链、无路径逃逸、无孤儿文件。
                  </p>
                </div>

                <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold flex items-center gap-1.5">
                      <FileCode2 size={13} className="text-[color:var(--sig-accent)]" />
                      28 条零 LLM 路由回归用例
                    </span>
                    <span className="sig-badge sig-badge-accent sig-mono">28 / 28 PASS</span>
                  </div>
                  <div className="mt-1 sig-mono text-[11px] text-[color:var(--sig-dim)]">
                    tests/assistant_skill_routing_cases.yaml
                  </div>
                  <p className="mt-1 text-[11.5px] text-[color:var(--sig-dim)] leading-relaxed">
                    覆盖 7 个正向意图命中、跨技能易混边界（如简历审计 vs 简历追问 vs 缺口备面）与无需加载技能的普通导航/寒暄负例。
                  </p>
                </div>
              </div>
            </div>
          </aside>
        </div>
    </div>
  );
}
