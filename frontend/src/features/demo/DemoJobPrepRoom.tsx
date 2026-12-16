import { useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Database,
  FileText,
  GitCommitHorizontal,
  Layers,
  Lock,
  ShieldAlert,
  Sparkles,
  Wrench,
  XCircle,
} from "lucide-react";

/* ─────────────────────────────────────────────────────────────
   DemoJobPrepRoom — /demo/job-prep 岗位特训营 & 物化准备回放展台
   - 脱敏示例快照 · 零后端调用
   - 严格遵循 sig Swiss-editorial × Terminal Blueprint 设计系统，适配亮/暗双模式
   ───────────────────────────────────────────────────────────── */

type RolePresetId = "agent-backend" | "python-retrieval";
type HardReqStatus = "met" | "pending" | "unmet";
type GapTier = "all" | "expression_gaps" | "evidence_gaps" | "capability_gaps";

interface HardRequirementItem {
  id: string;
  requirement: string;
  status: HardReqStatus;
  statusLabel: "明确满足" | "待确认" | "明确不满足";
  evidenceNote: string;
}

interface ResumeEvidenceItem {
  id: string;
  anchor: string;
  detail: string;
  sourceTag: string;
}

interface GapItem {
  id: string;
  tier: Exclude<GapTier, "all">;
  tierLabel: "表达缺口" | "证据不足" | "真实缺口";
  badgeClass: string;
  title: string;
  diagnosis: string;
  nextStepTag: string;
  nextStepDetail: string;
}

interface QuestionRepairDiff {
  badgeLabel: string;
  beforeTitle: string;
  rejectReason: string;
  afterTitle: string;
  budgetNote: string;
}

interface TailoredQuestionItem {
  code: string;
  difficulty: number;
  targetDimension: string;
  title: string;
  intent: string;
  kbSourcePath: string;
  kbExcerpt: string;
  rubricPoints: string[];
  repair?: QuestionRepairDiff;
}

interface ReplayStageStep {
  index: string;
  stageCall: string;
  label: string;
  duration: string;
  seqRange: string;
  detail: string;
  highlightTag?: string;
}

interface RolePresetData {
  id: RolePresetId;
  shortLabel: string;
  roleTitle: string;
  orgContext: string;
  verdict: "建议投递" | "补充材料后投递" | "谨慎投递" | "暂不建议投递";
  verdictBadgeClass: "sig-badge-warning" | "sig-badge-success";
  verdictRationale: string;
  jdIntroSkipped: string;
  jdSignalExcerpt: string;
  jdSignalCharCount: number;
  matchingEvidence: ResumeEvidenceItem[];
  missingEvidence: ResumeEvidenceItem[];
  hardRequirements: HardRequirementItem[];
  gaps: GapItem[];
  questions: TailoredQuestionItem[];
  replayMeta: {
    runId: string;
    requestKey: string;
    leaseStatus: string;
    readPolicy: string;
    artifactSha: string;
    cursorWindow: string;
    attemptLabel: string;
  };
  replaySteps: ReplayStageStep[];
}

const ROLE_PRESETS: Record<RolePresetId, RolePresetData> = {
  "agent-backend": {
    id: "agent-backend",
    shortLabel: "预设 A · AI Agent 后端",
    roleTitle: "高级 AI Agent 后端工程师（大模型应用平台）",
    orgContext: "某头部大模型应用平台 · Agent 运行时与知识引擎组（脱敏岗位快照）",
    verdict: "补充材料后投递",
    verdictBadgeClass: "sig-badge-warning",
    verdictRationale:
      "硬性主栈与 Agent/RAG 落地经历扎实，但存在 1 项分布式消息队列子方向门槛不满足（应用平台子方向可沟通豁免）、1 项表达缺口与 2 项量化证据缺口；建议先补齐冻结评测样本量与超时围栏细节后再投递。",
    jdIntroSkipped:
      "[开头常规企业宣传约 640 字已折叠：公司愿景、办公园区福利、扁平文化等低区分度文本 —— 机械截断前 512 字符会恰好丢掉末尾核心技术要求]",
    jdSignalExcerpt:
      "负责企业级 Agent 运行时与混合检索后端：1) Python/FastAPI 异步高可靠服务 ≥2 年，能排查事件循环阻塞与线程池超时泄漏；2) 落地过 Dense+BM25 混合召回、Cross-Encoder 重排及离线评测基线；3) 设计过长耗时异步 AI 任务的幂等防重、租约接管、断连续读与 Token 成本归因；4) 具备 Kafka/Celery 多节点任务队列与死信治理生产经验（基础设施子方向硬性要求，应用运行时子方向待确认）。",
    jdSignalCharCount: 214,
    matchingEvidence: [
      {
        id: "m-1",
        anchor: "FastAPI 异步底座 + 有界并发准入（ai_runtime.py）",
        detail:
          "实现进程/渠道/用户三级并发准入与 60s 3-strike 渠道故障冷却切换，后台批量嵌入 429 与在线交互流量隔离。",
        sourceTag: "matching_evidence · 已验证训练均分 8.6",
      },
      {
        id: "m-2",
        anchor: "Qdrant（on_disk + int8）+ 自研租户级 BM25 RRF 混合检索",
        detail:
          "落地 Shared-Seed Copy-on-Write 共享只读语料与租户 overlay 遮罩，配合多路独立重排后再 RRF 融合保住薄弱点覆盖度。",
        sourceTag: "matching_evidence · 简历核心项目 #1",
      },
      {
        id: "m-3",
        anchor: "持久化 ai_runs 幂等键 + lease_token 写围栏 + 零 LLM 物化回放",
        detail:
          "双进程内 worker 在浏览器断连后继续完结任务，单 SQLite WAL 事务原子绑定会话与题组摘要（sha256 校验）。",
        sourceTag: "matching_evidence · 架构亮点已核验",
      },
    ],
    missingEvidence: [
      {
        id: "x-1",
        anchor: "“混合检索召回率提升至 98%”缺少评测集条数 n 与置信下界",
        detail:
          "简历原句仅写孤立百分比，未标注 n=55 离线冻结集、top-k=8 及 Wilson 95% 置信下界（90.4%），极易在深挖轮被质疑口径。",
        sourceTag: "missing_evidence · 高风险 Claim",
      },
      {
        id: "x-2",
        anchor: "缺少多节点分布式队列（Kafka / Celery）分区重平衡与死信实战",
        detail:
          "当前系统面向 2C2G 单机部署，采用进程内双 worker + SQLite Outbox（pending_memory_sync / pending_index_rebuilds），无跨节点 Broker 运维记录。",
        sourceTag: "missing_evidence · 架构边界差异",
      },
      {
        id: "x-3",
        anchor: "同步 SDK 包装 asyncio.to_thread 超时后的底层槽位占用未写进简历",
        detail:
          "代码已做线程退出后才释放准入槽位，但简历只写了“支持异步流式响应”，漏掉了最体现工程深度的失败路径。",
        sourceTag: "missing_evidence · 正向路径偏重",
      },
    ],
    hardRequirements: [
      {
        id: "hr-a1",
        requirement: "Python / FastAPI 生产级异步后端开发经验 ≥ 2 年",
        status: "met",
        statusLabel: "明确满足",
        evidenceNote: "简历主项目与历史专项训练（FastAPI 中间件栈、SQLite WAL、SSE 心跳防断连）证据完整。",
      },
      {
        id: "hr-a2",
        requirement: "具备 RAG 混合检索与有界 Agent 工具调用（Tool-Use）落地实绩",
        status: "met",
        statusLabel: "明确满足",
        evidenceNote: "单 Agent + 工具策略围栏（3 轮 × 4 调用、2 并发）与 Dense/BM25 RRF 链路均可直接交叉核验。",
      },
      {
        id: "hr-a3",
        requirement: "全日制本科及以上学历，可接受北京/上海混合办公节奏",
        status: "pending",
        statusLabel: "待确认",
        evidenceNote: "脱敏简历快照未标注期望到岗城市与最快入职周期，按规则归入待确认而非默认通过。",
      },
      {
        id: "hr-a4",
        requirement: "基础设施子方向附加硬线：1 年以上 Kafka / Pulsar 多节点集群与死信治理经验",
        status: "unmet",
        statusLabel: "明确不满足",
        evidenceNote:
          "现有实绩为单机双 worker + SQLite 崩溃恢复意图日志；若投递基础设施子方向属一票否决（绝不用 RAG 加分项抵消），需锁定『应用运行时子方向』投递。",
      },
    ],
    gaps: [
      {
        id: "gap-a-exp-1",
        tier: "expression_gaps",
        tierLabel: "表达缺口",
        badgeClass: "sig-badge-info",
        title: "“优化知识库检索与上下文拼装”未对齐 JD 关注的前缀缓存与蒸馏重排术语",
        diagnosis:
          "实际已实现跨轮冻结 system_prompt 命中网关前缀缓存、按路独立 Cross-Encoder 重排及 _jd_signal_excerpt 尾部蒸馏，但简历写成笼统优化短句，初筛易被低估。",
        nextStepTag: "交接 resume-evidence-audit 改写 bullet",
        nextStepDetail: "按 JD 关键词重组既有实现动作与可核验指标，仅转译真实代码事实，不虚构任何未上线特性。",
      },
      {
        id: "gap-a-evi-1",
        tier: "evidence_gaps",
        tierLabel: "证据不足",
        badgeClass: "sig-badge-warning",
        title: "检索准确率与延迟收益缺少评测集 SHA-256、样本量 n 与 Wilson 95% 下界",
        diagnosis:
          "只报单一百分比会被面试官连续追问分子分母口径、K≥5 饱和效应以及增加重排跳后的 P95 耗时折中。",
        nextStepTag: "回查评测报告补齐基线与样本量",
        nextStepDetail: "核对 backend/eval/baseline.json 冻结记录（54/55 Hit@8=98.2%，Wilson 95% 下界 90.4%）并写明离线评测前提。",
      },
      {
        id: "gap-a-evi-2",
        tier: "evidence_gaps",
        tierLabel: "证据不足",
        badgeClass: "sig-badge-warning",
        title: "长耗时 AI 任务缺少『超时槽位驻留』与『上游计费非 exactly-once』失败边界佐证",
        diagnosis:
          "JD 高度重视异常链路鲁棒性；简历目前只讲了幂等防重成功路径，未交代租约过期撞车时的取舍边界。",
        nextStepTag: "回查评测报告补齐基线与样本量",
        nextStepDetail: "从设计文档补入 lease_token 本地写围栏与 llm_usage_store 真实记账边界，并在模拟场做反事实压测。",
      },
      {
        id: "gap-a-cap-1",
        tier: "capability_gaps",
        tierLabel: "真实缺口",
        badgeClass: "sig-badge-danger",
        title: "缺乏分布式 Broker（Kafka / Celery）消费者重平衡、幂等消费与死信队列实战",
        diagnosis:
          "单机 SQLite Outbox 能解决进程重启恢复，但未涉及多副本分区 Rebalance 期间的重复投递窗口与跨节点锁续期。",
        nextStepTag: "转入 topic_drill 专项补强",
        nextStepDetail: "严禁把单机队列包装成分布式集群；先转入分布式消息队列 topic_drill 补齐核心机制，面试中坦诚讲清 2C2G 架构取舍。",
      },
    ],
    questions: [
      {
        code: "Q01",
        difficulty: 4,
        targetDimension: "异步运行时 · 失败路径",
        title:
          "FastAPI 中使用 asyncio.to_thread + wait_for 包装同步检索或厂商 SDK 时，外层超时取消后底层线程与并发准入槽位会发生什么？如何避免雪崩？",
        intent: "核验候选人是否真正处理过 Python 协程取消无法强制终止工作线程的线上隐患，区分“会调 API”与“懂运行时资源边界”。",
        kbSourcePath: "kb_seed_python_async_8c21f0a4 :: 02_threadpool_cancellation_and_admission.md §3.1",
        kbExcerpt:
          "asyncio.wait_for 超时仅取消外层等待协程，ThreadPoolExecutor 中的同步阻塞调用仍会驻留直至底层 socket 返回；准入信号量必须在工作线程实际退出时释放。",
        rubricPoints: [
          "明确指出 Python 线程不可被协程 cancel 强杀，超时后线程与网络连接仍被占用",
          "说明准入槽位（Semaphore/Slot）生命周期必须绑定线程实际返回而非外层 await 退出",
          "给出底层 HTTP client 显式 connect/read timeout 与进程级最大排队拒绝策略",
        ],
      },
      {
        code: "Q02",
        difficulty: 4,
        targetDimension: "检索重排 · 512 字符硬约束",
        title:
          "上游 Cross-Encoder 重排接口存在 MAX_QUERY_CHARS=512 硬限制时，面对 2000 字长 JD 或多薄弱点查询，为什么不能直接取前 512 字或把多路 query 拼成一条？",
        intent: "考察检索管线最终裁判（Reranker）的意图一致性设计，验证候选人对 _jd_signal_excerpt 与按路重排再 RRF 的掌握深度。",
        kbSourcePath: "data/users/u_demo/knowledge_overlay/rag_rerank_and_rrf.md §1.4",
        kbExcerpt:
          "长 JD 开头多为企业介绍而末尾才是核心技术栈，前缀截断会丢失关键信号；多路薄弱点拼接会稀释单意图注意力，应按路独立重排后再做 RRF 融合。",
        rubricPoints: [
          "解释 JD 结构特征（前段公司背景噪音 vs 后段职责门槛），区分结构化信号蒸馏与机械截短",
          "说明多路 fan-out 拼接重排会导致单一强势话题挤占全部 top-k，破坏跨薄弱点 coverage",
          "交代重排降级或稀疏/稠密任一路退化时跳过 Redis 缓存以防污染后续请求",
        ],
      },
      {
        code: "Q03",
        difficulty: 5,
        targetDimension: "持久化任务 · 幂等与租约",
        title:
          "在单进程双 worker + SQLite WAL 架构下，如何设计 ai_runs 幂等键与 lease_token 写围栏，使得浏览器刷新断连不丢任务、重试接管不被迟到 worker 覆盖？",
        intent: "直接对齐 JD 长耗时 Agent 任务可靠性要求，抽查唯一约束、代际计数 attempt 与单事务回写细节。",
        kbSourcePath: "kb_seed_agent_runtime_9a4c1e8b :: 03_bounded_execution_and_leases.md §2.2",
        kbExcerpt:
          "观察者 SSE 连接与后台执行解耦；每次认领递增 attempt 并签发唯一 lease_token，终态持久化必须在同一数据库事务中校验 (run_id, attempt, lease_token)。",
        rubricPoints: [
          "区分请求幂等键（防重复点击双建会话）与执行租约 token（防超时重跑后的脑裂迟到写）",
          "强调会话创建/绑定、产物 SHA-256 摘要与 run 状态翻转在同一 SQLite 事务内提交",
          "诚实界定边界：本地事务围栏保护业务落库一致性，但不承诺外部商业 LLM 计费 exactly-once",
        ],
      },
      {
        code: "Q04",
        difficulty: 4,
        targetDimension: "前缀缓存 · 动态上下文隔离",
        title:
          "多轮 Agent 面试如何在动态注入每阶段 RAG 检索片段的同时，保证跨轮 system_prompt 逐字节一致以命中网关 Prompt Prefix Cache？如何防止检索文档夹带伪造评估指令？",
        intent: "结合 JD 成本归因与安全性要求，考察冻结前缀 + 易失 turn_ctx 注入架构，以及未上报缓存网关的统计分母陷阱。",
        kbSourcePath: "kb_seed_llm_gateway_4f18c3d2 :: 04_prefix_cache_and_prompt_hygiene.md §2.1",
        kbExcerpt:
          "将简历、长期画像与初始语料在会话初始化时冻结为不可变 system_prompt；阶段新增检索放入当轮易失 turn_ctx SystemMessage，并剥离 XML 容器闭合标签与 [EVAL] 伪标记。",
        rubricPoints: [
          "拆解不变前缀（Frozen System Prefix）与易失轮次上下文（Volatile turn_ctx）的双消息层隔离",
          "指出知识库原文属于不可信数据，注入前须清洗 XML 边界与内部评估控制标记（防间接提示注入）",
          "补充可观测闭环：llm_usage_store 中 cache_read_tokens=NULL 代表网关未上报而非 0% 命中，分母仅计 reported 调用",
        ],
        repair: {
          badgeLabel: "question_update · 有限预算原地语义修复",
          beforeTitle: "请介绍一下什么是大模型 Prompt Engineering，以及平时怎么减少大模型调用的 Token 费用？",
          rejectReason:
            "validate 阶段检出：初版题目退化为泛化概念问答，未命中 JD『Agent 运行时成本归因与安全隔离』焦点，也未关联候选人前缀缓存锚点。",
          afterTitle:
            "多轮 Agent 面试如何在动态注入每阶段 RAG 检索片段的同时，保证跨轮 system_prompt 逐字节一致以命中网关 Prompt Prefix Cache？如何防止检索文档夹带伪造评估指令？",
          budgetNote: "消耗 1/1 共享语义修复预算 · 按稳定题号 Q04 原地替换 SSE 预览并重验通过，无需重跑整批 10 题",
        },
      },
      {
        code: "Q05",
        difficulty: 4,
        targetDimension: "评测严谨度 · 证据补洞",
        title:
          "针对离线检索评测集（如 n=55），为什么在 K≥5 时点估计命中率容易给人“接近 100%”的错觉？为什么应汇报 Wilson 95% 置信下界而非正态近似区间？",
        intent: "针对候选人简历中的『证据不足（孤立 98% 数字）』定向设问，提前排雷面试官必追问的统计学口径。",
        kbSourcePath: "kb_seed_rag_eval_7d03e5b1 :: 01_frozen_benchmark_and_wilson_bound.md §4.3",
        kbExcerpt:
          "当样本量有限且命中率接近 p=1（如 55/55 或 54/55）时，Wald 正态近似区间退化为零宽度或越界；Wilson 区间在小样本极值处仍保持稳健下界。",
        rubricPoints: [
          "交代样本量 n、评测集 SHA-256、git SHA 与实际生效 vector_backend 的可复核 provenance 四要素",
          "解释 Wald 正态近似在 p→1 时方差项 p(1-p)/n 趋近 0 的数学缺陷，说明 Wilson score interval 的合理性",
          "区分在线零 LLM 嵌入健康度指标（0.45–0.65 量纲）与离线带真值评测指标，严禁混用同一阈值染色",
        ],
      },
      {
        code: "Q06",
        difficulty: 3,
        targetDimension: "多租户存储 · 内存预算",
        title:
          "在总内存仅 2GB 的单机宿主机上同时运行后端、Redis 与 Qdrant，如何设计共享种子语料与租户自定义文档的存储隔离，避免每注册一个新用户就复制一份向量索引？",
        intent: "检验资源受限环境下的存储架构设计能力，考察 Copy-on-Write 视图、墓碑屏蔽与 Qdrant 量化配置。",
        kbSourcePath: "kb_seed_vector_storage_2b91a6e0 :: 02_shared_seed_cow_and_int8.md §1.1",
        kbExcerpt:
          "全局只读种子集合 kb_seed_<ns>_<hash32> 全员共享，租户增改落 kb_<uid>_<topic> overlay，删除内置文档写 POSIX 相对路径墓碑并在合并检索层做结构化遮罩。",
        rubricPoints: [
          "讲清 kb_seed_* 全局共享集合 + kb_<uid>_<topic> 租户增量集合 + 墓碑文件（tombstone）的 CoW 读视图",
          "说明 Qdrant on_disk 原始向量/HNSW + RAM 常驻 int8 量化的低内存画像统一配置",
          "指出存量 legacy 账号不静默自动迁移、新版本种子集合构建切换后自动退役旧集合的向前兼容策略",
        ],
      },
      {
        code: "Q07",
        difficulty: 4,
        targetDimension: "Agent 护栏 · 有界工具循环",
        title:
          "设计面向用户的业务 Agent（含 18+ 工具）时，如何从循环轮次、单轮并发、参数校验与总时长四个维度做硬性收敛，避免模型陷入死循环或静默截断上下文？",
        intent: "考察生产级单 Agent 运行时工程边界，验证候选人是否理解“有界执行优于花哨多智能体编排”。",
        kbSourcePath: "kb_seed_agent_runtime_9a4c1e8b :: 01_bounded_tool_loop.md §1.3",
        kbExcerpt:
          "限制最多 3 轮工具调用 + 1 轮无工具收敛总结，每轮上限 4 次调用、最大并发 2，共享 600s 任务截止时间；调用前校验完整消息窗口，拒绝静默裁剪工具定义。",
        rubricPoints: [
          "给出明确的循环上界（如 3 轮工具 + 1 轮去工具绑定总结）避免无限 ReAct 自旋",
          "说明调用前按候选模型 context_window 校验完整输入，放不下的小窗口备用渠道直接跳过而非悄悄截断",
          "区分只读查询工具与触发持久副作用工具（如创建训练须绑定 action_id 走幂等网关）",
        ],
      },
      {
        code: "Q08",
        difficulty: 4,
        targetDimension: "分布式队列 · 真实缺口补防",
        title:
          "你当前项目使用 SQLite Outbox（pending_memory_sync / pending_index_rebuilds）做崩溃安全异步恢复；如果流量增长 50 倍迁移到 Kafka 多消费者组，哪些假设会立刻失效？",
        intent: "针对『真实缺口（分布式消息队列）』设计桥梁题：允许候选人从熟悉的单机 Outbox 出发，推导跨节点 Rebalance 与死信治理核心矛盾。",
        kbSourcePath: "kb_seed_distributed_mq_5e44d1c9 :: 03_outbox_to_kafka_migration.md §2.5",
        kbExcerpt:
          "单机进程内队列天然享有单写者事务顺序与本地锁可见性；迁移至多分区 Kafka 后，消费者再均衡（Rebalance）窗口会产生至少一次投递重复与跨分区乱序。",
        rubricPoints: [
          "准确识别失效假设：单 SQLite 文件锁原子性消失、消费者 Rebalance 导致提交偏移量前重复消费",
          "提出按 user_id / session_id 作为 Partition Key 保单租户局部顺序，配合下游版本号/幂等表去重",
          "给出超过最大指数退避次数后的 Dead-Letter Topic（DLQ）隔离与人工/诊断面板重放方案",
        ],
      },
      {
        code: "Q09",
        difficulty: 3,
        targetDimension: "可观测性 · 中间件语义",
        title:
          "在 Starlette / FastAPI 中实现贯穿全链路的 X-Request-Id 与有界内存错误环形缓冲时，为什么中间件洋葱顺序（CORS、RequestContext、BodyLimit）排错会导致前端恰好看不到最关键的 500 诊断号？",
        intent: "考察零重型监控栈前提下的Web框架底层掌控力，检验候选人对异常冒泡与 contextvar 生命周期的实战经验。",
        kbSourcePath: "kb_seed_python_async_8c21f0a4 :: 05_asgi_middleware_ordering.md §2.1",
        kbExcerpt:
          "CORSMiddleware 必须包在 RequestContextMiddleware 外层，否则兜底 500 响应缺失跨域头；RequestContext 必须包在 BodyLimit 外层以保证 413 拒单同样携带 request_id。",
        rubricPoints: [
          "讲清外→内顺序：ServerError → CORS → RequestContext → RequestBodyLimit → ExceptionMiddleware",
          "解释为什么不能只靠 @app.exception_handler(Exception)（会被提升至用户中间件外侧导致 contextvar 已解绑）",
          "说明后台长驻队列 worker 继承 lifespan 空上下文，必须在 submit 时显式捕获并重绑 origin_request_id",
        ],
      },
      {
        code: "Q10",
        difficulty: 4,
        targetDimension: "状态演进 · 异步生成器陷阱",
        title:
          "在 SSE 流式异步生成器（async generator）中追踪当前执行阶段（prepare/retrieve/generate/validate/finalize）时，为什么跨 yield 持有 contextvars Token 在复杂调度下会抛 ValueError？",
        intent: "深挖流式管道可观测性细节，区分死记语法与真正踩过异步生成器跨 Context 恢复坑的工程师。",
        kbSourcePath: "kb_seed_python_async_8c21f0a4 :: 04_asyncgen_contextvars.md §1.2",
        kbExcerpt:
          "异步生成器在 yield 挂起与恢复/关闭（aclose）时可能由不同 Task Context 驱动，调用 var.reset(token) 会触发 ValueError: token was created in a different Context。",
        rubricPoints: [
          "复现跨 yield 使用 with stage() 上下文管理器时 reset(token) 的跨 Context 异常机理",
          "给出稳健解法：每进新阶段使用无 token 依赖的裸 set_stage(name)，在 finally 出口显式清空",
          "联系线上排障价值：不仅前端时间线可见哪一步慢，后端单行崩溃日志也能直接定位死在哪个 stage",
        ],
      },
    ],
    replayMeta: {
      runId: "run_9f2a",
      requestKey: "幂等键 req_jd_04",
      leaseStatus: "lease_token 已校验",
      readPolicy: "单读事务 · 0 LLM calls on read",
      artifactSha: "sha256: 7c41…e9b2",
      cursorWindow: "seq 1..47 / 500 有界事件窗口",
      attemptLabel: "attempt #1 · status=succeeded",
    },
    replaySteps: [
      {
        index: "01",
        stageCall: "ai_runs.claim_lease",
        label: "意图登记、唯一幂等键防重与租约签发",
        duration: "12 ms",
        seqRange: "seq 1..3",
        detail:
          "校验 (user_id, req_jd_04) 唯一约束防止重复点击创建双场训练，签发 attempt=1 的不可复用 lease_token。",
      },
      {
        index: "02",
        stageCall: 'set_stage("prepare")',
        label: "三层上下文装配与 _jd_signal_excerpt 尾部蒸馏",
        duration: "34 ms",
        seqRange: "seq 4..9",
        detail:
          "读取脱敏简历锚点、长期薄弱点画像，跳过 JD 开头 640 字企业宣传，蒸馏末尾 214 字核心技术要求作为重排查询。",
      },
      {
        index: "03",
        stageCall: 'set_stage("retrieve")',
        label: "Dense + BM25 RRF 混合检索与知识快照锁定",
        duration: "418 ms",
        seqRange: "seq 10..18",
        highlightTag: "snapshot locked",
        detail:
          "合并召回 kb_seed_* 与租户 knowledge_overlay 共 12 段高相关原文，先暂存检索指标并锁定服务端出题知识快照供后续批改复用。",
      },
      {
        index: "04",
        stageCall: 'set_stage("generate")',
        label: "显式异步流水线流式逐题生成（Q01–Q10）",
        duration: "8,420 ms",
        seqRange: "seq 19..38",
        detail:
          "增量解析流式 JSON 并按稳定题号推送预览事件；即使浏览器中途关闭标签页，进程内双 worker 仍继续跑完。",
      },
      {
        index: "05",
        stageCall: 'set_stage("validate")',
        label: "有限预算校验与 Q04 原地语义修复替换",
        duration: "1,890 ms",
        seqRange: "seq 39..44",
        highlightTag: "question_update · Q04",
        detail:
          "检出 Q04 初版偏离 JD 焦点，在共享修复预算内下发 question_update 原地覆盖 Q04 预览并重检 meta.question_quality。",
      },
      {
        index: "06",
        stageCall: 'set_stage("finalize")',
        label: "单事务冻结题组、落库 JD 检索指标与物化快照",
        duration: "19 ms",
        seqRange: "seq 45..47",
        highlightTag: "sha256: 7c41…e9b2",
        detail:
          "校验 lease_token 后在同一事务创建 session、回填 save_jd_rag_metrics 并冻结产物摘要；此后任意回放仅走单读事务。",
      },
    ],
  },
  "python-retrieval": {
    id: "python-retrieval",
    shortLabel: "预设 B · Python 检索基础设施",
    roleTitle: "Python 检索与数据基础设施工程师",
    orgContext: "某企业级知识引擎团队 · 混合检索与评测基准组（脱敏岗位快照）",
    verdict: "建议投递",
    verdictBadgeClass: "sig-badge-success",
    verdictRationale:
      "4 项硬性门槛全部明确满足；候选人的 Qdrant 低内存量化、Shared-Seed Copy-on-Write、自研租户级 BM25 RRF 以及带 Wilson 95% 下界的冻结评测体系高度契合岗位核心痛点，仅需微调 1 处简历术语即可直接投递。",
    jdIntroSkipped:
      "[开头常规企业宣传约 580 字已折叠：融资历程、年度奖项与通用文化介绍 —— _jd_signal_excerpt 自动剥离非技术噪音]",
    jdSignalExcerpt:
      "负责知识检索底座与离线回归评测管线：1) 精通 Python 异步服务与 SQLite/PostgreSQL/Qdrant 存储调优；2) 深入理解稠密向量 + 稀疏词法（BM25）混合召回、RRF 融合与 Cross-Encoder 重排截断问题；3) 能构建可复核的离线检索评测基准（固定语料哈希、置信区间护栏、CI 防退化测试）；4) 有受限内存环境下的向量索引量化、增量构建与失败恢复经验。",
    jdSignalCharCount: 196,
    matchingEvidence: [
      {
        id: "mb-1",
        anchor: "冻结检索评测护栏（rag_recall.py + baseline.json + Wilson 95% 下界）",
        detail:
          "每次评测固化评测集 SHA-256、git SHA 与实际生效 vector_backend，tests/test_rag_baseline_guard.py 自动拦截召回退化与语料漂移。",
        sourceTag: "matching_evidence · 完全命中 JD 核心项",
      },
      {
        id: "mb-2",
        anchor: "租户级有界 BM25（LEXICAL_TOKENIZER_VERSION=v2）+ Dense RRF 融合",
        detail:
          "共享种子词法缓存与租户 overlay BM25 分层构建，SPARSE_MIN_SCORE=0.2 过滤低质长尾噪声，任一路退化自动跳过缓存写入。",
        sourceTag: "matching_evidence · 已验证训练均分 9.1",
      },
      {
        id: "mb-3",
        anchor: "崩溃安全索引重建队列（pending_index_rebuilds）+ AIMD 嵌入并发退避",
        detail:
          "解决进程重启导致“文档上传成功但检索不到”的静默丢任务问题，配合 JSONL 分阶段断点恢复（_embed_stage/）。",
        sourceTag: "matching_evidence · 生产运维实绩",
      },
    ],
    missingEvidence: [
      {
        id: "xb-1",
        anchor: "在线零 LLM 健康度指标与离线 RAGAS 真值评测的双标尺隔离未在简历显式点明",
        detail:
          "代码已严格拆分 rag_metrics.py 与 rag_eval.py，补充一句话说明“杜绝用查询块自评循环 precision”即可成为强差异化亮点。",
        sourceTag: "missing_evidence · 顺手可补表达",
      },
      {
        id: "xb-2",
        anchor: "亿级分片 Qdrant 跨节点水平扩缩容实战尚无生产记录",
        detail:
          "当前实绩聚焦单节点 ≤500 向量/租户与共享种子 int8 量化调优，需在面试中诚实定位数据规模量级。",
        sourceTag: "missing_evidence · 量级边界说明",
      },
    ],
    hardRequirements: [
      {
        id: "hr-b1",
        requirement: "Python 后端与数据/检索组件开发经验 ≥ 2 年",
        status: "met",
        statusLabel: "明确满足",
        evidenceNote: "Python 异步检索管线、LlamaIndex 索引生命周期锁与存储层代码证据充沛。",
      },
      {
        id: "hr-b2",
        requirement: "落地过 Dense + Sparse（BM25）混合检索与重排管线",
        status: "met",
        statusLabel: "明确满足",
        evidenceNote: "具备 TopicLexicalIndex / SharedOverlayLexicalIndex、RRF 融合与 512 字符蒸馏重排全链路实绩。",
      },
      {
        id: "hr-b3",
        requirement: "构建过可复现的离线检索评测集与自动化防退化回归测试",
        status: "met",
        statusLabel: "明确满足",
        evidenceNote: "入库 baseline.json + pytest 护栏测试 + Wilson 95% 下界口径可直接作为面试代表作展示。",
      },
      {
        id: "hr-b4",
        requirement: "掌握向量数据库（Qdrant / Milvus / pgvector 其一）内存与索引参数调优",
        status: "met",
        statusLabel: "明确满足",
        evidenceNote: "Qdrant HNSW/向量 on_disk + int8 量化常驻 RAM 及存量集合显式 retrofit 调优经历完全匹配。",
      },
    ],
    gaps: [
      {
        id: "gap-b-exp-1",
        tier: "expression_gaps",
        tierLabel: "表达缺口",
        badgeClass: "sig-badge-info",
        title: "未在简历首屏突出『消除循环自评 100% 假指标』与『双套 RAG 指标解耦』设计",
        diagnosis:
          "检索团队极反感把检索出的 chunk 当真值回评查询的伪指标；你实际已彻底清理该缺陷并建立双标尺，但简历未写这一关键重构决策。",
        nextStepTag: "交接 resume-evidence-audit 改写 bullet",
        nextStepDetail: "将“搭建 RAG 监控看板”改写为“解耦在线零 LLM 嵌入健康度与离线冻结真值评测，消除自评虚高并接入 pytest 基线门禁”。",
      },
      {
        id: "gap-b-evi-1",
        tier: "evidence_gaps",
        tierLabel: "证据不足",
        badgeClass: "sig-badge-warning",
        title: "Qdrant int8 量化前后的常驻 RSS 内存对比与召回损益未列具体对照表",
        diagnosis:
          "写明了 192M 容器上限能稳跑，但面试官会追问开启 on_disk + scalar int8 前后延迟与 Hit@8 的量化差值。",
        nextStepTag: "回查评测报告补齐基线与样本量",
        nextStepDetail: "整理 retrofit 前后 /diagnostics 采集的 Qdrant collection 画像与冻结集 Hit@8 对照数据备查。",
      },
      {
        id: "gap-b-cap-1",
        tier: "capability_gaps",
        tierLabel: "真实缺口",
        badgeClass: "sig-badge-danger",
        title: "缺少千万/亿级向量分布式 Qdrant 分片迁移与跨节点 Raft 共识排障经验",
        diagnosis:
          "现有系统刻意面向中轻量多租户规模（单用户 ≤500 记忆向量 + 共享种子知识库），未覆盖分布式集群分片重平衡。",
        nextStepTag: "转入 topic_drill 专项补强",
        nextStepDetail: "通过向量引擎分布式架构 topic_drill 补齐分片路由与 Write Consistency 原理，回答时严守真实单机量化实绩边界。",
      },
    ],
    questions: [
      {
        code: "Q01",
        difficulty: 4,
        targetDimension: "混合检索 · RRF 与过滤阈值",
        title:
          "在 Dense 向量与自研租户级 BM25 做 RRF（Reciprocal Rank Fusion）融合时，为什么要设置 SPARSE_MIN_SCORE=0.2 并记录分词器版本 LEXICAL_TOKENIZER_VERSION？",
        intent: "核验稀疏检索与稠密检索融合时的长尾噪声抑制与缓存失效一致性处理。",
        kbSourcePath: "kb_seed_rag_hybrid_3a72c9f1 :: 01_bm25_rrf_fusion.md §2.1",
        kbExcerpt:
          "RRF 仅按名次倒数加权而不看原始绝对分，若不对 BM25 施以最低分裁剪，偶然撞上停用词边缘的低分文档会凭高排位污染融合前排。",
        rubricPoints: [
          "解释 RRF 只看 rank 不看 raw score 的特性：无最低分门槛时，稀疏路弱相关尾巴会被抬进 top-k",
          "说明分词规则升级（如中英文混合切词 v1→v2）必须联动失效旧词法索引缓存，防止查询与倒排表切法不一致",
          "指出稀疏或稠密任一路发生降级失败时，本次结果不可写入 Redis 检索缓存",
        ],
      },
      {
        code: "Q02",
        difficulty: 4,
        targetDimension: "Copy-on-Write · 遮罩语义",
        title:
          "共享种子知识库（kb_seed_*）与租户私有覆盖层（knowledge_overlay）合并检索时，如果租户修改或删除了某篇内置同名文档，检索层如何保证旧内置分块绝不漏出？",
        intent: "考察多租户共享索引下的结构化遮罩（Structural Overlay Masking）与路径规范化安全。",
        kbSourcePath: "kb_seed_vector_storage_2b91a6e0 :: 02_shared_seed_cow_and_int8.md §2.3",
        kbExcerpt:
          "租户编辑同名文件写入 knowledge_overlay，删除内置文件记录 POSIX 相对路径 tombstone；检索合并器按规范化 relpath 过滤所有被覆盖或隐藏的 seed chunks。",
        rubricPoints: [
          "讲清不直接改写全局只读 kb_seed_* 集合（否则影响全部租户），而是在读视图按 POSIX relpath 遮罩",
          "考虑遮罩导致有效召回条数缩水时的候选过采样（over-fetch）补偿，确保最终返回足额 top-k",
          "提及恢复内置文档（restore）只需移除墓碑条目，零重新嵌入开销",
        ],
      },
      {
        code: "Q03",
        difficulty: 4,
        targetDimension: "崩溃恢复 · 意图日志",
        title:
          "文档上传成功后异步投递到进程内嵌入队列，若此刻容器重启或上游 Embedding 连续 5 次超时熔断，如何避免“文件在磁盘上但永远搜不到”的静默不一致？",
        intent: "直接检验候选人对进程内队列易失性与持久化意图日志（pending_index_rebuilds）配合的设计功底。",
        kbSourcePath: "kb_seed_index_lifecycle_6c19b4d8 :: 03_crash_safe_rebuild_queue.md §1.2",
        kbExcerpt:
          "触发重建前先写 SQLite pending_index_rebuilds 意图行；进程启动 lifespan 调 requeue_pending() 补投，超重试上限标 failed 暴露至 /diagnostics/rebuilds。",
        rubricPoints: [
          "明确进程内 asyncio 队列重启即丢，必须先落 SQLite 持久化重建意图再入内存队列",
          "配合三态断路器（CLOSED/OPEN/HALF_OPEN，5 次失败跳闸、60s 探测）与 AIMD 并发阶梯退避保护上游配额",
          "支持大语料构建中途的 JSONL 分阶段进度恢复（_embed_stage/），避免重启后从零重复消耗 Embedding 额度",
        ],
      },
      {
        code: "Q04",
        difficulty: 5,
        targetDimension: "评测体系 · 反循环自评与基线门禁",
        title:
          "为什么绝对不能在在线出题链路上“用检索召回的 chunks 作为真值来计算本次查询的 Precision/Recall”？如何设计互不混淆的在线检索健康度与离线冻结回归护栏？",
        intent: "考察检索评测方法论底线，验证候选人能否识别自我循环验证陷阱并落地工程化 CI 基线守卫。",
        kbSourcePath: "kb_seed_rag_eval_7d03e5b1 :: 02_online_gauges_vs_offline_golden.md §1.1",
        kbExcerpt:
          "无外部 ground truth 时拿召回块自评查询会导致指标恒定虚高在 ~100%；在线路径只算零 LLM 嵌入相似度/覆盖度/多样性，真值召回率由离线冻结集独立守卫。",
        rubricPoints: [
          "一针见血指出循环自评谬误（用检出结果当标准答案评判检出器），解释为何在线 relevance 自然分布在 0.45–0.65",
          "说明离线 baseline.json 锁定的元数据：语料哈希、git SHA、top-k、embedding 模型与解析后的 vector_backend_mode()",
          "强调无 baseline 环境下的测试应显式 skip 并提示生成命令，严禁为让 CI 变绿而编造兜底数字",
        ],
        repair: {
          badgeLabel: "question_update · 有限预算原地语义修复",
          beforeTitle: "你在项目里用过 RAGAS 吗？请列举 RAGAS 常见的几个评估指标名称和含义。",
          rejectReason:
            "validate 阶段检出：初版仅背诵名词定义，未触及 JD『可复核离线评测护栏与防退化测试』要求，也未结合候选人双标尺解耦实践。",
          afterTitle:
            "为什么绝对不能在在线出题链路上“用检索召回的 chunks 作为真值来计算本次查询的 Precision/Recall”？如何设计互不混淆的在线检索健康度与离线冻结回归护栏？",
          budgetNote: "消耗 1/1 共享语义修复预算 · 按稳定题号 Q04 原地覆盖预览并复核通过，保留其余 9 题不动",
        },
      },
      {
        code: "Q05",
        difficulty: 4,
        targetDimension: "并发锁语义 · 防死锁",
        title:
          "同一 topic 索引在后台增量重建期间同时收到多个并发子查询检索请求时，如何设计读写感知的索引锁（_acquire_index_lock）与维度预热以避免重入死锁或大面积 IndexBusy？",
        intent: "深挖索引构建与在线读取并发竞争细节，考察锁粒度与锁外预热技巧。",
        kbSourcePath: "kb_seed_index_lifecycle_6c19b4d8 :: 02_reader_aware_index_lock.md §3.2",
        kbExcerpt:
          "进入索引锁前先在锁外完成 _ensure_embed_dim_warm() 探测嵌入维度，防止持锁期间再发网络探测阻塞并发读者；读锁共享、写锁互斥并设 15s 有界等待。",
        rubricPoints: [
          "解释为何必须在获取索引锁之前预热探测 embedding 维度（避免持锁做慢网络 I/O 拖垮所有等待协程）",
          "说明多路并发子查询共享读权限、仅在底层存储结构切换瞬间互斥的设计",
          "交代超时未拿到锁时的优雅降级行为而非无限挂起请求线程",
        ],
      },
      {
        code: "Q06",
        difficulty: 3,
        targetDimension: "Qdrant 调优 · 低内存画像",
        title:
          "在 Qdrant 容器内存上限固定为 192MiB 时，向量原值 on_disk、HNSW 图 on_disk 与 int8 标量量化（Scalar Quantization）常驻 RAM 各自承担什么职责？存量集合为什么需要显式 retrofit？",
        intent: "核验 JD 第 4 条硬门槛，检验候选人是否亲手配置并运维过受限内存下的 Qdrant 参数。",
        kbSourcePath: "kb_seed_vector_storage_2b91a6e0 :: 03_qdrant_memory_profile.md §1.4",
        kbExcerpt:
          "int8 量化将 float32 向量体积压缩约 4 倍常驻内存用于快速粗筛，重打分阶段按需从磁盘读取 float32 原值；修改存量 collection 配置会触发后台分片重整，故仅通过显式运维动作执行。",
        rubricPoints: [
          "讲清粗排（RAM 内 int8 量化快速距离估算）+ 精排（oversampling 后回读磁盘原始 float32）的延迟/内存平衡",
          "指出记忆库与知识库必须复用同一份 qdrant_tuning 配置以防两侧参数漂移",
          "解释为何启动时不能对所有存量集合静默强制改参数（后台重整分片在 2C2G 上会产生瞬时 I/O 与内存尖峰）",
        ],
      },
      {
        code: "Q07",
        difficulty: 4,
        targetDimension: "确定性召回 · 词法 vs 向量选型",
        title:
          "在“从整份简历锚点反查用户账户下全部知识库 topic 覆盖缺口”这一场景中，为什么刻意选用纯词法召回 + LLM 校验绑定，而不是全部走向量相似度检索？",
        intent: "考察候选人是否具备“不滥用向量检索”的架构克制力，理解跨部署环境确定性与零嵌入成本取舍。",
        kbSourcePath: "data/users/u_demo/knowledge_overlay/resume_card_aggregation.md §2.1",
        kbExcerpt:
          "全账户跨 topic 缺口扫描用词法召回可做到零 Embedding API 消耗、结果确定可复现，且在本地 numpy 与线上 Qdrant 两种后端下行为严格一致；LLM 校验失败时退回更高门槛词法绑定并显式标 lexical。",
        rubricPoints: [
          "对比向量检索在专有名词精确匹配（如特定协议名、参数名）及跨全部 topic 批量扫描时的成本与漂移劣势",
          "说明失败保护机制：重建失败绝不覆盖上次成功的 resume_card_indexes payload；降级绑定诚实标注 lexical 不冒充已校验",
          "严守出卡底线：知识库无原文对应的锚点标为缺口，绝不让大模型凭自身参数知识凭空编卡",
        ],
      },
      {
        code: "Q08",
        difficulty: 3,
        targetDimension: "落库围栏 · 指标丢失排障",
        title:
          "如果 save_rag_metrics 内部带有 EXISTS (SELECT 1 FROM sessions WHERE id=?) 外键围栏且失败静默返回 False，在“先流式检索出题、出题成功才建 session 行”的 JD 备面链路上会导致什么隐蔽 Bug？",
        intent: "抽查真实线上排障经验：静默围栏 + 时序倒置如何让整条业务线从监控看板上无报错消失。",
        kbSourcePath: "kb_seed_rag_eval_7d03e5b1 :: 03_rag_metrics_persistence_order.md §1.2",
        kbExcerpt:
          "JD 备面检索发生在 create_session 之前，若在检索函数内联调用 save_rag_metrics 会因会话行尚不存在而 100% 静默丢弃；必须通过 metrics_out 先收集，待会话建行后再落库。",
        rubricPoints: [
          "精准还原时序矛盾：流式生成失败不落空会话 vs 检索发生在生成之前",
          "说明静默返回 False 无异常日志的危害——测试若只测主流程返回 200 根本发现不了看板漏数",
          "补充缓存命中场景：_stats_from_cache 复原历史检索质量来源并标记 from_cache=true，不把原耗时冒充本次检索耗时",
        ],
      },
      {
        code: "Q09",
        difficulty: 4,
        targetDimension: "记忆向量 · 衰减与去重",
        title:
          "针对用户长期训练记忆向量（单用户上限 ≤500 条），如何结合语义相似度去重（0.75 阈值）与 14 天半衰期时间衰减（封顶 30% 权重），既防止近期同质记录刷屏又不让核心老短板完全沉底？",
        intent: "考察小规模高价值个人记忆库的打分公式与容量上界治理。",
        kbSourcePath: "kb_seed_vector_storage_2b91a6e0 :: 04_memory_decay_and_dedup.md §2.2",
        kbExcerpt:
          "写入时余弦相似度 ≥0.75 走原地合并更新而非无限追加；检索综合分将时间衰减项权重封顶在 30%，确保高语义相关的早期关键失分点仍能被召回。",
        rubricPoints: [
          "解释为什么单用户限制 500 条并拒绝引入 Milvus/Pinecone 等超重组件（匹配真实领域问题规模）",
          "说明时间衰减封顶 30% 的数学意图：避免纯按时间指数衰减把一个月前暴露的致命底层短板彻底归零",
          "交代多租户 Qdrant 单 collection 下每次查询强制注入 user_id payload filter 的租户隔离底线",
        ],
      },
      {
        code: "Q10",
        difficulty: 4,
        targetDimension: "分布式演进 · 真实缺口推演",
        title:
          "假设知识库语料从当前单机百兆级扩展到亿级 chunk、多节点 Qdrant 集群部署，现有的“本地内存缓存 1h + 共享种子集合原子切换”方案需要做哪些改造？",
        intent: "针对候选人尚未亲历的亿级分片场景做架构推演考察，检验诚实边界与技术迁移视野。",
        kbSourcePath: "kb_seed_vector_storage_2b91a6e0 :: 05_distributed_sharding_tradeoffs.md §3.1",
        kbExcerpt:
          "跨多副本后端实例时，进程内字典缓存需配合 Redis 版本广播或 Collection Alias 原子切流，且单租户小增量与超大租户需按 Shard Key 分级路由。",
        rubricPoints: [
          "主动声明当前实绩在单机多租户量级，再推演多实例后端下进程内索引缓存的失效一致性通知",
          "提出利用 Qdrant Collection Alias 做新旧 kb_seed_* 零停机原子切换，替代单机进程内引用替换",
          "讨论 custom sharding key（共享大集合固定分片 vs 大租户独立分片）与写入 write_ordering 取舍",
        ],
      },
    ],
    replayMeta: {
      runId: "run_9f2a",
      requestKey: "幂等键 req_jd_04",
      leaseStatus: "lease_token 已校验",
      readPolicy: "单读事务 · 0 LLM calls on read",
      artifactSha: "sha256: 7c41…e9b2",
      cursorWindow: "seq 1..47 / 500 有界事件窗口",
      attemptLabel: "attempt #1 · status=succeeded",
    },
    replaySteps: [
      {
        index: "01",
        stageCall: "ai_runs.claim_lease",
        label: "意图登记、唯一幂等键防重与租约签发",
        duration: "11 ms",
        seqRange: "seq 1..3",
        detail:
          "校验 (user_id, req_jd_04) 唯一幂等键，签发不可复用 lease_token，确保刷新或重复点击不会并发启动两场生成。",
      },
      {
        index: "02",
        stageCall: 'set_stage("prepare")',
        label: "三层上下文装配与 _jd_signal_excerpt 尾部蒸馏",
        duration: "29 ms",
        seqRange: "seq 4..9",
        detail:
          "跳过 JD 前段 580 字融资与文化介绍，提取末尾 196 字混合检索与评测基线硬要求（严守 512 字符重排上界）。",
      },
      {
        index: "03",
        stageCall: 'set_stage("retrieve")',
        label: "Dense + BM25 RRF 混合检索与知识快照锁定",
        duration: "362 ms",
        seqRange: "seq 10..18",
        highlightTag: "snapshot locked",
        detail:
          "命中 kb_seed_rag_eval_* 与 kb_seed_vector_storage_* 共 14 段原文，暂存检索质量指标并锁定本场评分快照。",
      },
      {
        index: "04",
        stageCall: 'set_stage("generate")',
        label: "显式异步流水线流式逐题生成（Q01–Q10）",
        duration: "7,910 ms",
        seqRange: "seq 19..38",
        detail:
          "逐题流式写入有界事件环形窗口；浏览器仅作只读观察者，中途断连重连按单调游标续读。",
      },
      {
        index: "05",
        stageCall: 'set_stage("validate")',
        label: "有限预算校验与 Q04 原地语义修复替换",
        duration: "1,740 ms",
        seqRange: "seq 39..44",
        highlightTag: "question_update · Q04",
        detail:
          "检出 Q04 初版退化为名词背诵，触发单次语义修复预算下发 question_update 原地替换 Q04 并通过完整性终检。",
      },
      {
        index: "06",
        stageCall: 'set_stage("finalize")',
        label: "单事务冻结题组、落库 JD 检索指标与物化快照",
        duration: "17 ms",
        seqRange: "seq 45..47",
        highlightTag: "sha256: 7c41…e9b2",
        detail:
          "在单 SQLite 事务内校验 lease_token、落库 session 与 save_jd_rag_metrics，冻结物化快照供后续零 LLM 展开读取。",
      },
    ],
  },
};

const GAP_FILTER_OPTIONS: { id: GapTier; label: string; code?: string }[] = [
  { id: "all", label: "全部" },
  { id: "expression_gaps", label: "表达缺口", code: "expression_gaps" },
  { id: "evidence_gaps", label: "证据不足", code: "evidence_gaps" },
  { id: "capability_gaps", label: "真实缺口", code: "capability_gaps" },
];

function renderHardStatusBadge(status: HardReqStatus, label: string) {
  if (status === "met") {
    return (
      <span className="sig-badge sig-badge-success sig-mono shrink-0">
        <CheckCircle2 size={11} aria-hidden="true" />
        {label}
      </span>
    );
  }
  if (status === "pending") {
    return (
      <span className="sig-badge sig-badge-warning sig-mono shrink-0">
        <AlertTriangle size={11} aria-hidden="true" />
        {label}
      </span>
    );
  }
  return (
    <span className="sig-badge sig-badge-danger sig-mono shrink-0">
      <XCircle size={11} aria-hidden="true" />
      {label}
    </span>
  );
}

export default function DemoJobPrepRoom() {
  const navigate = useNavigate();
  const [roleId, setRoleId] = useState<RolePresetId>("agent-backend");
  const [jdCardOpen, setJdCardOpen] = useState<boolean>(true);
  const [gapFilter, setGapFilter] = useState<GapTier>("all");
  const [expandedQuestions, setExpandedQuestions] = useState<Record<string, boolean>>({
    Q01: true,
    Q04: true,
  });
  const [replayOpen, setReplayOpen] = useState<boolean>(true);
  const [selectedReplayIdx, setSelectedReplayIdx] = useState<number>(4);

  const preset = ROLE_PRESETS[roleId];

  const handleSelectRole = (nextRole: RolePresetId) => {
    setRoleId(nextRole);
    setGapFilter("all");
    setExpandedQuestions({ Q01: true, Q04: true });
    setSelectedReplayIdx(4);
  };

  const filteredGaps =
    gapFilter === "all" ? preset.gaps : preset.gaps.filter((item) => item.tier === gapFilter);

  const countByGapTier = (tier: GapTier) =>
    tier === "all" ? preset.gaps.length : preset.gaps.filter((item) => item.tier === tier).length;

  const toggleQuestion = (code: string) => {
    setExpandedQuestions((prev) => ({ ...prev, [code]: !prev[code] }));
  };

  const setAllQuestionsOpen = (open: boolean) => {
    const next: Record<string, boolean> = {};
    for (const q of preset.questions) {
      next[q.code] = open;
    }
    setExpandedQuestions(next);
  };

  const activeReplayStep = preset.replaySteps[selectedReplayIdx] ?? preset.replaySteps[0];

  return (
    <div className="w-full max-w-[1160px] mx-auto px-5 sm:px-8 pt-6 md:pt-8 pb-4 space-y-6 md:space-y-7 text-[color:var(--sig-fg)]">
      {/* ── 1. Top Header Strip & Target Role Preset Switcher ── */}
      <header className="sig-card p-5 sm:p-6 md:p-7 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className="status-dot shrink-0"
              style={{ background: "var(--sig-accent)" }}
              aria-hidden="true"
            />
            <span className="sig-kicker">DEMO / JOB PREP · 脱敏示例快照 · 零后端调用</span>
          </div>
          <span className="sig-badge sig-badge-accent sig-mono">
            拒绝伪精确「78% 匹配度」 · 统一输出四档定性结论（建议投递 / 补充材料后投递 / 谨慎投递 / 暂不建议投递）
          </span>
        </div>

        <div className="space-y-2">
          <h1 className="sig-display text-2xl sm:text-3xl md:text-[32px] leading-[1.15] tracking-[-0.025em] text-[color:var(--sig-fg)]">
            岗位特训营：硬性门槛置顶、三层缺口拆解与持久准备回放
          </h1>
          <p className="text-[13.5px] leading-relaxed text-[color:var(--sig-dim)] max-w-4xl">
            切换下方两份真实工程岗脱敏快照，检视 SparkOffer 如何拒绝无统计依据的百分比打分：先单列审核一票否决硬门槛，再将差距拆解为可执行的表达缺口、证据不足与真实缺口，并通过有界异步流水线生成带原文出处的 10 道定制面试题。
          </p>
        </div>

        {/* Interactive 2-Role Preset Switcher */}
        <div className="pt-2 border-t border-[color:var(--sig-line)] space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="sig-mono text-[11.5px] uppercase tracking-[0.12em] text-[color:var(--sig-dim)]">
              SELECT TARGET ROLE SNAPSHOT // 切换示例目标岗位
            </span>
            <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
              脱敏示例快照 · 零后端调用
            </span>
          </div>

          <div
            className="grid grid-cols-1 md:grid-cols-2 gap-3"
            role="group"
            aria-label="选择示例目标岗位"
          >
            {(Object.keys(ROLE_PRESETS) as RolePresetId[]).map((key) => {
              const item = ROLE_PRESETS[key];
              const selected = roleId === key;
              return (
                <button
                  key={item.id}
                  type="button"
                  aria-pressed={selected}
                  onClick={() => handleSelectRole(item.id)}
                  className="text-left rounded-[5px] border p-4 transition-all cursor-pointer flex flex-col justify-between gap-3"
                  style={{
                    borderColor: selected ? "var(--sig-accent)" : "var(--sig-line-2)",
                    background: selected
                      ? "color-mix(in srgb, var(--sig-accent) 7%, var(--sig-surface))"
                      : "var(--sig-bg)",
                  }}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span
                      className="sig-mono text-[11px] font-semibold uppercase tracking-[0.1em]"
                      style={{ color: selected ? "var(--sig-accent)" : "var(--sig-dim)" }}
                    >
                      {item.shortLabel}
                    </span>
                    <span className={`sig-badge sig-mono ${item.verdictBadgeClass}`}>
                      {item.verdict === "建议投递" ? (
                        <CheckCircle2 size={11} aria-hidden="true" />
                      ) : (
                        <AlertTriangle size={11} aria-hidden="true" />
                      )}
                      {item.verdict}
                    </span>
                  </div>
                  <div>
                    <div className="text-[15px] font-semibold text-[color:var(--sig-fg)]">
                      {item.roleTitle}
                    </div>
                    <div className="mt-0.5 text-[12px] text-[color:var(--sig-dim)]">
                      {item.orgContext}
                    </div>
                  </div>
                </button>
              );
            })}
          </div>

          {/* Active Verdict Summary Strip */}
          <div
            className="rounded-[4px] border p-3.5 sm:p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
            style={{
              borderColor:
                preset.verdict === "建议投递"
                  ? "color-mix(in srgb, var(--sig-success) 40%, transparent)"
                  : "color-mix(in srgb, var(--sig-warning) 42%, transparent)",
              background:
                preset.verdict === "建议投递"
                  ? "color-mix(in srgb, var(--sig-success) 7%, var(--sig-bg))"
                  : "color-mix(in srgb, var(--sig-warning) 7%, var(--sig-bg))",
            }}
          >
            <div className="space-y-1 min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className="sig-mono text-[11px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-dim)]">
                  QUALITATIVE VERDICT // 定性投递建议
                </span>
                <span className={`sig-badge sig-mono ${preset.verdictBadgeClass}`}>
                  {preset.verdict}
                </span>
              </div>
              <p className="text-[13px] leading-relaxed text-[color:var(--sig-fg)]">
                {preset.verdictRationale}
              </p>
            </div>
          </div>
        </div>
      </header>

      {/* ── 2. Pinned hard_requirements (单列置顶，绝不用加分项抵消) ── */}
      <section aria-labelledby="hard-req-heading" className="sig-card p-5 sm:p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-[color:var(--sig-line)]">
          <div className="flex items-center gap-2">
            <ShieldAlert size={16} className="text-[color:var(--sig-accent)] shrink-0" aria-hidden="true" />
            <h2
              id="hard-req-heading"
              className="text-[15px] sm:text-base font-semibold tracking-[-0.01em] text-[color:var(--sig-fg)]"
            >
              硬性门槛独立审核 — 单列置顶，绝不用加分项抵消
            </h2>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="sig-mono text-[11px] text-[color:var(--sig-dim)] mr-1">
              hard_requirements
            </span>
            <span className="sig-badge sig-badge-success sig-mono">明确满足</span>
            <span className="sig-badge sig-badge-warning sig-mono">待确认</span>
            <span className="sig-badge sig-badge-danger sig-mono">明确不满足</span>
          </div>
        </div>

        <div className="divide-y divide-[color:var(--sig-line)]">
          {preset.hardRequirements.map((req) => (
            <div
              key={req.id}
              className="py-3.5 first:pt-0.5 last:pb-0 flex flex-col md:flex-row md:items-center justify-between gap-3"
            >
              <div className="space-y-1 min-w-0">
                <div className="text-[13.5px] font-semibold text-[color:var(--sig-fg)]">
                  {req.requirement}
                </div>
                <p className="text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                  {req.evidenceNote}
                </p>
              </div>
              <div className="self-start md:self-center">
                {renderHardStatusBadge(req.status, req.statusLabel)}
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* ── 3. JD × Desensitized Resume Side-by-Side Collapsible Card ── */}
      <section aria-labelledby="jd-resume-heading" className="sig-card overflow-hidden">
        <div className="px-5 sm:px-6 py-4 bg-[color:var(--sig-surface-2)] border-b border-[color:var(--sig-line)] flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <FileText size={16} className="text-[color:var(--sig-accent)] shrink-0" aria-hidden="true" />
            <div>
              <h2 id="jd-resume-heading" className="text-[14.5px] font-semibold text-[color:var(--sig-fg)]">
                目标 JD 核心蒸馏 × 脱敏简历证据双栏对照
              </h2>
              <p className="text-[11.5px] text-[color:var(--sig-dim)]">
                左侧展示重排信号蒸馏（_jd_signal_excerpt），右侧对照已匹配证据（matching_evidence）与缺失证据
              </p>
            </div>
          </div>
          <button
            type="button"
            aria-expanded={jdCardOpen}
            aria-controls="jd-resume-panel"
            onClick={() => setJdCardOpen((v) => !v)}
            className="sig-btn sig-mono text-[12px]"
          >
            {jdCardOpen ? (
              <>
                收起双栏对照 <ChevronUp size={14} aria-hidden="true" />
              </>
            ) : (
              <>
                展开双栏对照 <ChevronDown size={14} aria-hidden="true" />
              </>
            )}
          </button>
        </div>

        <div className="sig-collapse-grid" data-open={jdCardOpen ? "true" : "false"} id="jd-resume-panel">
          <div>
            <div className="p-5 sm:p-6 grid grid-cols-1 lg:grid-cols-12 gap-5">
              {/* Left: Target JD Excerpt & _jd_signal_excerpt Distillation */}
              <div className="lg:col-span-5 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-4 flex flex-col justify-between gap-4">
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="sig-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-fg)]">
                      TARGET JD // 信号蒸馏视图
                    </span>
                    <span className="sig-badge sig-badge-accent sig-mono">
                      _jd_signal_excerpt · {preset.jdSignalCharCount} / 512 chars
                    </span>
                  </div>

                  {/* Skipped low-signal intro */}
                  <div className="rounded-[3px] border border-dashed border-[color:var(--sig-line-2)] px-3 py-2 text-[12px] leading-relaxed text-[color:var(--sig-faint)]">
                    {preset.jdIntroSkipped}
                  </div>

                  {/* Extracted high-signal technical tail */}
                  <div
                    className="rounded-[4px] border p-3.5 space-y-1.5"
                    style={{
                      borderColor: "color-mix(in srgb, var(--sig-accent) 42%, transparent)",
                      background: "color-mix(in srgb, var(--sig-accent) 6%, var(--sig-surface))",
                    }}
                  >
                    <div className="sig-mono text-[10.5px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-accent)]">
                      RERANK_QUERY // 末尾高密度技术要求蒸馏结果
                    </div>
                    <p className="text-[12.5px] leading-relaxed text-[color:var(--sig-fg)]">
                      {preset.jdSignalExcerpt}
                    </p>
                  </div>
                </div>

                {/* Required Architectural Distillation Note */}
                <div className="pt-3 border-t border-[color:var(--sig-line)] text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                  <span className="sig-mono font-semibold text-[color:var(--sig-accent)] mr-1.5">
                    [蒸馏原则]
                  </span>
                  重排最大 512 字符约束下，蒸馏末尾核心技术要求而非机械截断开头公司介绍（对应{" "}
                  <code className="sig-mono text-[11px] text-[color:var(--sig-fg)]">
                    reranker.py :: MAX_QUERY_CHARS=512
                  </code>{" "}
                  与{" "}
                  <code className="sig-mono text-[11px] text-[color:var(--sig-fg)]">
                    _jd_signal_excerpt
                  </code>
                  ）。
                </div>
              </div>

              {/* Right: Candidate Matched Evidence vs Missing Evidence */}
              <div className="lg:col-span-7 space-y-4">
                {/* matching_evidence */}
                <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="sig-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-success)]">
                      已匹配证据 · matching_evidence
                    </span>
                    <span className="sig-badge sig-badge-success sig-mono">
                      {preset.matchingEvidence.length} 项实证锚点
                    </span>
                  </div>
                  <div className="space-y-2.5">
                    {preset.matchingEvidence.map((ev) => (
                      <div
                        key={ev.id}
                        className="rounded-[3px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-3 space-y-1"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[13px] font-semibold text-[color:var(--sig-fg)]">
                            {ev.anchor}
                          </span>
                          <span className="sig-mono text-[10.5px] text-[color:var(--sig-success)]">
                            {ev.sourceTag}
                          </span>
                        </div>
                        <p className="text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                          {ev.detail}
                        </p>
                      </div>
                    ))}
                  </div>
                </div>

                {/* missing_evidence */}
                <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="sig-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-warning)]">
                      缺失或待核实证据 · missing_evidence
                    </span>
                    <span className="sig-badge sig-badge-warning sig-mono">
                      {preset.missingEvidence.length} 项待补齐盲区
                    </span>
                  </div>
                  <div className="space-y-2.5">
                    {preset.missingEvidence.map((ev) => (
                      <div
                        key={ev.id}
                        className="rounded-[3px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-3 space-y-1"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[13px] font-semibold text-[color:var(--sig-fg)]">
                            {ev.anchor}
                          </span>
                          <span className="sig-mono text-[10.5px] text-[color:var(--sig-warning)]">
                            {ev.sourceTag}
                          </span>
                        </div>
                        <p className="text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                          {ev.detail}
                        </p>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* ── 4. Filterable 3-Tier Gaps (表达缺口 / 证据不足 / 真实缺口) ── */}
      <section aria-labelledby="three-tier-gaps-heading" className="sig-card p-5 sm:p-6 space-y-5">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pb-4 border-b border-[color:var(--sig-line)]">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <Layers size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
              <h2
                id="three-tier-gaps-heading"
                className="text-[15px] sm:text-base font-semibold text-[color:var(--sig-fg)]"
              >
                三层缺口精细拆解与闭环交接动作
              </h2>
            </div>
            <p className="text-[12.5px] text-[color:var(--sig-dim)]">
              不把所有不匹配笼统归为“能力不行”：区分会做没写对（expression_gaps）、写了缺基线佐证（evidence_gaps）与真没做过（capability_gaps）。
            </p>
          </div>

          <div className="flex flex-wrap gap-1.5" role="group" aria-label="按三层缺口类型筛选">
            {GAP_FILTER_OPTIONS.map((opt) => {
              const active = gapFilter === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setGapFilter(opt.id)}
                  className="sig-mono text-[11.5px] px-3 py-1.5 rounded-[4px] border transition-colors cursor-pointer"
                  style={{
                    borderColor: active ? "var(--sig-accent)" : "var(--sig-line-2)",
                    background: active
                      ? "color-mix(in srgb, var(--sig-accent) 12%, transparent)"
                      : "transparent",
                    color: active ? "var(--sig-accent)" : "var(--sig-dim)",
                    fontWeight: active ? 600 : 500,
                  }}
                >
                  {opt.label}
                  {opt.code ? ` ${opt.code}` : ""} ({countByGapTier(opt.id)})
                </button>
              );
            })}
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {filteredGaps.map((gap) => (
            <article
              key={gap.id}
              className="rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-4 flex flex-col justify-between gap-3.5"
            >
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className={`sig-badge ${gap.badgeClass}`}>{gap.tierLabel}</span>
                  <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                    {gap.tier}
                  </span>
                </div>
                <h3 className="text-[14px] font-semibold leading-snug text-[color:var(--sig-fg)]">
                  {gap.title}
                </h3>
                <p className="text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                  {gap.diagnosis}
                </p>
              </div>

              <div className="pt-3 border-t border-[color:var(--sig-line)] space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                    NEXT ACTION →
                  </span>
                  <span className="sig-badge sig-badge-accent sig-mono">{gap.nextStepTag}</span>
                </div>
                <p className="text-[12px] leading-relaxed text-[color:var(--sig-fg)]">
                  {gap.nextStepDetail}
                </p>
              </div>
            </article>
          ))}
        </div>
      </section>

      {/* ── 5. 10 Tailored Interview Questions (Q01–Q10) + Q04 question_update ── */}
      <section aria-labelledby="tailored-questions-heading" className="sig-card p-5 sm:p-6 space-y-5">
        <div className="flex flex-col lg:flex-row lg:items-start justify-between gap-4 pb-4 border-b border-[color:var(--sig-line)]">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <BookOpen size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
              <h2
                id="tailored-questions-heading"
                className="text-[15px] sm:text-base font-semibold text-[color:var(--sig-fg)]"
              >
                10 道定制备面考题（Q01–Q10 · 点击任意题目展开考察意图、知识库原文出处与核验要点）
              </h2>
            </div>
            {/* Mandatory Pipeline Note */}
            <div
              className="rounded-[4px] border px-3.5 py-2.5 text-[12.5px] leading-relaxed text-[color:var(--sig-fg)]"
              style={{
                borderColor: "color-mix(in srgb, var(--sig-info) 38%, transparent)",
                background: "color-mix(in srgb, var(--sig-info) 7%, var(--sig-bg))",
              }}
            >
              <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-info)] mr-2">
                [PIPELINE ARCHITECTURE]
              </span>
              注意：专项与岗位备面走显式异步出题流水线（非 LangGraph），同一会话后续评分沿用服务端锁定的出题知识快照。
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => setAllQuestionsOpen(true)}
              className="sig-btn sig-mono text-[11.5px] py-1.5 px-2.5"
            >
              展开全部 10 题
            </button>
            <button
              type="button"
              onClick={() => setAllQuestionsOpen(false)}
              className="sig-btn sig-mono text-[11.5px] py-1.5 px-2.5"
            >
              收起全部
            </button>
          </div>
        </div>

        <div className="space-y-3">
          {preset.questions.map((q) => {
            const isOpen = Boolean(expandedQuestions[q.code]);
            const hasRepair = Boolean(q.repair);
            return (
              <div
                key={q.code}
                className="rounded-[5px] border transition-colors overflow-hidden"
                style={{
                  borderColor: hasRepair
                    ? "color-mix(in srgb, var(--sig-accent) 52%, var(--sig-line))"
                    : "var(--sig-line)",
                  background: hasRepair
                    ? "color-mix(in srgb, var(--sig-accent) 3%, var(--sig-bg))"
                    : "var(--sig-bg)",
                }}
              >
                <button
                  type="button"
                  aria-expanded={isOpen}
                  aria-controls={`question-detail-${q.code}`}
                  onClick={() => toggleQuestion(q.code)}
                  className="w-full text-left px-4 py-3.5 flex items-start justify-between gap-3 cursor-pointer hover:bg-[color:color-mix(in_srgb,var(--sig-fg)_3%,transparent)] transition-colors"
                >
                  <div className="space-y-1.5 min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="sig-mono text-[12px] font-bold text-[color:var(--sig-accent)]">
                        {q.code}
                      </span>
                      <span className="sig-badge sig-mono">难度 {q.difficulty}/5</span>
                      <span className="sig-badge">{q.targetDimension}</span>
                      {q.repair && (
                        <span className="sig-badge sig-badge-accent sig-mono">
                          <Wrench size={10} aria-hidden="true" />
                          {q.repair.badgeLabel}
                        </span>
                      )}
                    </div>
                    <div className="text-[13.5px] sm:text-[14px] font-semibold leading-snug text-[color:var(--sig-fg)]">
                      {q.title}
                    </div>
                  </div>
                  <span className="pt-1 text-[color:var(--sig-dim)] shrink-0">
                    {isOpen ? (
                      <ChevronUp size={16} aria-hidden="true" />
                    ) : (
                      <ChevronDown size={16} aria-hidden="true" />
                    )}
                  </span>
                </button>

                <div
                  id={`question-detail-${q.code}`}
                  className="sig-collapse-grid"
                  data-open={isOpen ? "true" : "false"}
                >
                  <div>
                    <div className="px-4 pb-4 pt-3 border-t border-[color:var(--sig-line)] space-y-3.5 bg-[color:var(--sig-surface)]">
                      {/* Special Q04 question_update before vs after repair box */}
                      {q.repair && (
                        <div
                          className="rounded-[4px] border p-3.5 space-y-3"
                          style={{
                            borderColor: "color-mix(in srgb, var(--sig-accent) 44%, transparent)",
                            background: "color-mix(in srgb, var(--sig-accent) 6%, var(--sig-bg))",
                          }}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="sig-mono text-[11px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-accent)]">
                              BOUNDED IN-PLACE SEMANTIC REPAIR // Q04 原地语义修复前后对照
                            </span>
                            <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                              {q.repair.budgetNote}
                            </span>
                          </div>

                          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                            <div className="rounded-[3px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-3 space-y-1.5">
                              <div className="flex items-center justify-between gap-2">
                                <span className="sig-badge sig-badge-warning sig-mono">
                                  BEFORE REPAIR · 初版生成已拦截
                                </span>
                              </div>
                              <p className="text-[12.5px] line-through text-[color:var(--sig-dim)] leading-relaxed">
                                {q.repair.beforeTitle}
                              </p>
                              <p className="text-[11.5px] text-[color:var(--sig-warning)] leading-relaxed">
                                {q.repair.rejectReason}
                              </p>
                            </div>

                            <div className="rounded-[3px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-3 space-y-1.5">
                              <div className="flex items-center justify-between gap-2">
                                <span className="sig-badge sig-badge-success sig-mono">
                                  AFTER REPAIR · question_update 定稿
                                </span>
                              </div>
                              <p className="text-[12.5px] font-medium text-[color:var(--sig-fg)] leading-relaxed">
                                {q.repair.afterTitle}
                              </p>
                              <p className="text-[11.5px] text-[color:var(--sig-dim)] leading-relaxed">
                                按稳定题号 <code className="sig-mono">id=&quot;Q04&quot;</code> 对齐替换前端流式预览并在持久化前重验完整批次。
                              </p>
                            </div>
                          </div>
                        </div>
                      )}

                      <div className="grid grid-cols-1 lg:grid-cols-12 gap-3.5">
                        {/* 考察意图 */}
                        <div className="lg:col-span-4 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-3.5 space-y-1.5">
                          <div className="sig-mono text-[11px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-dim)]">
                            01 // 考察意图
                          </div>
                          <p className="text-[12.5px] leading-relaxed text-[color:var(--sig-fg)]">
                            {q.intent}
                          </p>
                        </div>

                        {/* 命中知识库原文出处 */}
                        <div className="lg:col-span-4 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-3.5 space-y-1.5">
                          <div className="flex items-center gap-1.5 sig-mono text-[11px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-accent)]">
                            <Database size={12} aria-hidden="true" />
                            02 // 命中知识库原文出处（kb_seed_* / knowledge_overlay）
                          </div>
                          <div className="sig-mono text-[11px] break-all text-[color:var(--sig-fg)] font-medium">
                            {q.kbSourcePath}
                          </div>
                          <p className="text-[12px] leading-relaxed text-[color:var(--sig-dim)] border-l-2 border-[color:var(--sig-accent)] pl-2.5">
                            “{q.kbExcerpt}”
                          </p>
                        </div>

                        {/* 高分回答核验要点 */}
                        <div className="lg:col-span-4 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-3.5 space-y-1.5">
                          <div className="sig-mono text-[11px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-success)]">
                            03 // 高分回答核验要点
                          </div>
                          <ul className="space-y-1.5">
                            {q.rubricPoints.map((pt) => (
                              <li
                                key={pt}
                                className="text-[12px] leading-relaxed text-[color:var(--sig-fg)] flex items-start gap-2"
                              >
                                <CheckCircle2
                                  size={13}
                                  className="text-[color:var(--sig-success)] shrink-0 mt-0.5"
                                  aria-hidden="true"
                                />
                                <span>{pt}</span>
                              </li>
                            ))}
                          </ul>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* ── 6. Interactive Materialized Replay Panel (modeling TrainingRunReplay) ── */}
      <section aria-labelledby="materialized-replay-heading" className="sig-card overflow-hidden">
        <div className="px-5 sm:px-6 py-4 bg-[color:var(--sig-surface-2)] border-b border-[color:var(--sig-line)] flex flex-col lg:flex-row lg:items-center justify-between gap-3">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <GitCommitHorizontal size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
              <h2
                id="materialized-replay-heading"
                className="text-[15px] font-semibold text-[color:var(--sig-fg)]"
              >
                物化准备过程回放（TrainingRunReplay 快照模型）
              </h2>
              <span className="sig-badge sig-mono">{preset.replayMeta.attemptLabel}</span>
            </div>
            <p className="text-[12px] text-[color:var(--sig-dim)]">
              已保存的准备记录 · 展开读取直接消费 SQLite 物化快照，绝不重新触发任何大模型出题调用
            </p>
          </div>

          <button
            type="button"
            aria-expanded={replayOpen}
            aria-controls="training-run-replay-panel"
            onClick={() => setReplayOpen((v) => !v)}
            className={`sig-btn sig-mono text-[12px] self-start lg:self-center ${
              replayOpen ? "sig-btn-accent" : ""
            }`}
          >
            <Sparkles size={13} aria-hidden="true" />
            {replayOpen ? "查看准备过程回放（已展开 · 点击收起）" : "查看准备过程回放"}
          </button>
        </div>

        <div
          id="training-run-replay-panel"
          className="sig-collapse-grid"
          data-open={replayOpen ? "true" : "false"}
        >
          <div>
            <div className="p-5 sm:p-6 space-y-5">
              {/* Required Replay Metadata Badges */}
              <div className="flex flex-wrap items-center gap-2 pb-4 border-b border-[color:var(--sig-line)]">
                <span className="sig-badge sig-mono">{preset.replayMeta.runId}</span>
                <span className="sig-badge sig-mono">{preset.replayMeta.requestKey}</span>
                <span className="sig-badge sig-badge-info sig-mono">
                  <Lock size={10} aria-hidden="true" />
                  {preset.replayMeta.leaseStatus}
                </span>
                <span className="sig-badge sig-badge-success sig-mono">
                  {preset.replayMeta.readPolicy}
                </span>
                <span className="sig-badge sig-badge-accent sig-mono">
                  {preset.replayMeta.artifactSha}
                </span>
                <span className="sig-badge sig-mono">{preset.replayMeta.cursorWindow}</span>
              </div>

              {/* 6-step timeline + interactive step inspector */}
              <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
                <ol className="lg:col-span-7 space-y-2.5" aria-label="6 步准备流水线阶段记录">
                  {preset.replaySteps.map((step, idx) => {
                    const active = selectedReplayIdx === idx;
                    return (
                      <li key={step.index}>
                        <button
                          type="button"
                          onClick={() => setSelectedReplayIdx(idx)}
                          aria-pressed={active}
                          className="w-full text-left rounded-[4px] border p-3.5 transition-colors cursor-pointer flex items-start gap-3"
                          style={{
                            borderColor: active ? "var(--sig-accent)" : "var(--sig-line)",
                            background: active
                              ? "color-mix(in srgb, var(--sig-accent) 7%, var(--sig-bg))"
                              : "var(--sig-bg)",
                          }}
                        >
                          <span className="sig-mono text-[11.5px] font-bold text-[color:var(--sig-accent)] pt-0.5 w-6 shrink-0">
                            {step.index}
                          </span>
                          <div className="flex-1 min-w-0 space-y-1">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-2">
                                <code className="sig-mono text-[11.5px] font-semibold text-[color:var(--sig-fg)]">
                                  {step.stageCall}
                                </code>
                                {step.highlightTag && (
                                  <span className="sig-badge sig-badge-accent sig-mono text-[10.5px]">
                                    {step.highlightTag}
                                  </span>
                                )}
                              </div>
                              <div className="flex items-center gap-2 sig-mono text-[11px] text-[color:var(--sig-dim)]">
                                <span>{step.seqRange}</span>
                                <span>·</span>
                                <span className="font-semibold text-[color:var(--sig-fg)]">
                                  {step.duration}
                                </span>
                              </div>
                            </div>
                            <div className="text-[13px] font-medium text-[color:var(--sig-fg)]">
                              {step.label}
                            </div>
                          </div>
                        </button>
                      </li>
                    );
                  })}
                </ol>

                {/* Step Inspector & Architectural Boundary Card */}
                <div className="lg:col-span-5 flex flex-col justify-between gap-4 rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-4">
                  <div className="space-y-3">
                    <div className="flex items-center justify-between gap-2 pb-2.5 border-b border-[color:var(--sig-line)]">
                      <span className="sig-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-accent)]">
                        STAGE INSPECTOR // 阶段游标快照
                      </span>
                      <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                        {activeReplayStep.seqRange}
                      </span>
                    </div>

                    <div className="space-y-1">
                      <div className="sig-mono text-[12px] font-bold text-[color:var(--sig-fg)]">
                        STEP {activeReplayStep.index} · {activeReplayStep.stageCall}
                      </div>
                      <div className="text-[14px] font-semibold text-[color:var(--sig-fg)]">
                        {activeReplayStep.label}
                      </div>
                    </div>

                    <p className="text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                      {activeReplayStep.detail}
                    </p>

                    <div className="rounded-[3px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-3 space-y-1.5 sig-mono text-[11px]">
                      <div className="flex justify-between gap-2">
                        <span className="text-[color:var(--sig-dim)]">stage_duration</span>
                        <span className="text-[color:var(--sig-fg)] font-semibold">
                          {activeReplayStep.duration}
                        </span>
                      </div>
                      <div className="flex justify-between gap-2">
                        <span className="text-[color:var(--sig-dim)]">contextvar_binding</span>
                        <span className="text-[color:var(--sig-fg)]">
                          裸 set_stage（无跨 yield token 异常）
                        </span>
                      </div>
                      <div className="flex justify-between gap-2">
                        <span className="text-[color:var(--sig-dim)]">artifact_digest</span>
                        <span className="text-[color:var(--sig-accent)]">
                          {preset.replayMeta.artifactSha}
                        </span>
                      </div>
                    </div>
                  </div>

                  {/* Mandatory Architectural Boundary Note */}
                  <div
                    className="rounded-[4px] border p-3 text-[12px] leading-relaxed text-[color:var(--sig-fg)]"
                    style={{
                      borderColor: "color-mix(in srgb, var(--sig-warning) 42%, transparent)",
                      background: "color-mix(in srgb, var(--sig-warning) 7%, var(--sig-surface))",
                    }}
                  >
                    <div className="sig-mono text-[10.5px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-warning)] mb-1">
                      ARCHITECTURAL BOUNDARY // 诚实系统边界
                    </div>
                    浏览器仅作观察者，断连不取消后台双 worker；非完整 event sourcing，不承诺模型调用 exactly-once（事件环形窗口有界保留最近 500 条，
                    <code className="sig-mono text-[11px]">lease_token</code> 仅做本地 SQLite 写围栏）。
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* ── Bottom Cross-Showroom Navigation CTA ── */}
      <footer className="sig-card p-4 sm:p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="space-y-0.5">
          <div className="sig-mono text-[11px] uppercase tracking-[0.12em] text-[color:var(--sig-dim)]">
            NEXT SHOWROOM // 下一步体验
          </div>
          <p className="text-[13px] text-[color:var(--sig-fg)]">
            看完异步 JD 备面流水线，继续体验基于 LangGraph 状态机与 5 类简历 Claim 压力追问的实战模拟场。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5 shrink-0">
          <button
            type="button"
            onClick={() => navigate("/demo/interview")}
            className="sig-btn sig-mono text-[12px]"
          >
            前往 LangGraph 模拟面试展台 <ArrowRight size={14} aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={() => navigate("/login")}
            className="sig-btn sig-btn-accent sig-mono text-[12px]"
          >
            登录分析我的真实 JD <ArrowRight size={14} aria-hidden="true" />
          </button>
        </div>
      </footer>
    </div>
  );
}
