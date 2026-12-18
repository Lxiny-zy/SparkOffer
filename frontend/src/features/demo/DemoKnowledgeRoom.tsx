import { useEffect, useMemo, useState } from "react";
import type { KeyboardEvent } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import { scrollToElement } from "@/lib/utils";
import {
  ArrowRight,
  BookOpen,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Database,
  Eye,
  EyeOff,
  FileCode2,
  FileText,
  FolderTree,
  HelpCircle,
  Layers,
  AlertTriangle,
  RotateCcw,
  Sparkles,
  Terminal,
} from "lucide-react";

/* ─────────────────────────────────────────────────────────────
   DemoKnowledgeRoom — 知识训练场：散落/简历聚合双模式 & Shared-Seed 展台
   - 脱敏示例快照 · 零后端调用
   - 严格复用 sig 瑞士编辑 × 终端蓝图设计系统，兼容亮/暗双主题
   ───────────────────────────────────────────────────────────── */

type CardMode = "resume" | "scatter";
type BindingKind = "verified" | "lexical" | "gap" | "ai_supplement";
type CardDepth = "概念辨析" | "场景应用" | "系统设计";
type ScatterTopicId = "all" | "rag" | "storage" | "async" | "gaps";

interface SrState {
  intervalDays: number;
  easeFactor: number;
  repetitions: number;
  consecutiveHigh: number;
  lastScore: number | null;
}

interface ResumeAnchorItem {
  id: string;
  title: string;
  resumeExcerpt: string;
  kindLabel: string;
  priority: "HIGH" | "MEDIUM";
  cardsGenerated: number;
  baseBinding: "verified" | "lexical" | "gap";
  boundPath: string;
  boundSection: string;
  lexicalScore: string;
  verificationNote: string;
  linkedCardId: string;
}

interface FlashcardItem {
  id: string;
  topicId: Exclude<ScatterTopicId, "all">;
  topicLabel: string;
  depth: CardDepth;
  anchorId: string;
  resumeLink: string;
  bindingKind: Exclude<BindingKind, "gap">;
  sourceFile: string;
  sourceHeading: string;
  question: string;
  hint: string;
  keyPoints: string[];
  pitfalls: string[];
  markdownQuote: string;
  initialSr: SrState;
  requiresSupplement?: boolean;
}

const PIPELINE_STEPS: {
  step: string;
  title: string;
  detail: string;
}[] = [
  {
    step: "01",
    title: "简历 PDF 全文",
    detail: "解析 <=40 页 / 40,000 字符简历原文，保留项目上下文与量化主张",
  },
  {
    step: "02",
    title: "LLM 拆解锚点 → 追问知识点",
    detail: "从项目/经历/技能提炼面试官高概率深挖的技术追问点与优先级",
  },
  {
    step: "03",
    title: "跨全部 Topic 确定性词法召回",
    detail: "0 Embedding 成本，numpy 与 Qdrant 两种部署行为逐字节一致",
  },
  {
    step: "04",
    title: "LLM 校验绑定",
    detail: "失败退回高门槛 lexical 标记（score >= 4.0），绝不冒充已校验",
  },
  {
    step: "05",
    title: "按「出卡少 → 优先级高」抽卡",
    detail: "持久化至 resume_card_indexes；失败重建绝不覆盖上次成功快照",
  },
];

const RESUME_ANCHORS: ResumeAnchorItem[] = [
  {
    id: "anchor-qdrant",
    title: "Qdrant on-disk + int8 量化内存治理",
    resumeExcerpt:
      "在 2C2G 生产主机上将向量与 HNSW 索引置为 on_disk，配合 ScalarQuantization int8 常驻 RAM 控制多租户集合内存水位。",
    kindLabel: "PROJECT // 向量检索基础设施",
    priority: "HIGH",
    cardsGenerated: 1,
    baseBinding: "verified",
    boundPath: "rag_vector/qdrant_tuning.md",
    boundSection: "§2 on_disk 与 Scalar int8 内存画像及存量 Retrofit",
    lexicalScore: "7.8",
    verificationNote: "LLM 校验通过：章节完整覆盖 RAM 粗排 + 磁盘 rescore 延迟交换与分片重整条件",
    linkedCardId: "card-qdrant-quant",
  },
  {
    id: "anchor-sqlite",
    title: "SQLite WAL busy_timeout 与 SAVEPOINT 重入写事务",
    resumeExcerpt:
      "基于单库 SQLite WAL 模式 + 5s busy_timeout 承载会话与卡片落库，使用命名 SAVEPOINT 隔离嵌套更新回滚边界。",
    kindLabel: "PROJECT // 存储与事务一致性",
    priority: "HIGH",
    cardsGenerated: 1,
    baseBinding: "lexical",
    boundPath: "storage/sqlite_wal.md",
    boundSection: "§3 单写者锁争用、DEFERRED 升级死锁与 SAVEPOINT 嵌套",
    lexicalScore: "6.4",
    verificationNote:
      "校验批次超时，自动退回高门槛词法绑定（6.4 >= 4.0 降级线），显式标记 lexical，不冒充 verified",
    linkedCardId: "card-sqlite-wal",
  },
  {
    id: "anchor-kafka",
    title: "Kafka 分区重平衡与消费幂等",
    resumeExcerpt:
      "熟悉分布式消息队列解耦方案，掌握 Consumer Group 分区重平衡机制与至少一次投递下的消费端幂等去重设计。",
    kindLabel: "SKILL // 简历拓展技能声明",
    priority: "HIGH",
    cardsGenerated: 0,
    baseBinding: "gap",
    boundPath: "data/users/{uid}/knowledge_overlay/resume_gaps/kafka_rebalance.md",
    boundSection: "§1 Cooperative Sticky 重平衡与幂等落库围栏",
    lexicalScore: "1.2",
    verificationNote:
      "跨全部 Topic 最高词法分 1.2 < 2.0 候选线，判定为知识库缺口；禁止大模型凭参数记忆脑补直接出卡",
    linkedCardId: "card-kafka-gap",
  },
  {
    id: "anchor-rerank",
    title: "Dense + BM25 混合召回与 512 字符按路重排",
    resumeExcerpt:
      "实现共享种子 + 租户 Overlay 双层 BM25 词法索引，经 RRF 融合后按子查询独立 Rerank，消除长拼接截断失真。",
    kindLabel: "PROJECT // Hybrid RAG 检索管线",
    priority: "MEDIUM",
    cardsGenerated: 1,
    baseBinding: "verified",
    boundPath: "rag_vector/hybrid_rrf_rerank.md",
    boundSection: "§4 MAX_QUERY_CHARS=512 约束与多路单意图 RRF 融合",
    lexicalScore: "8.3",
    verificationNote: "LLM 校验通过：章节精确对应多路 fan-out 按路重排与降级跳过 Redis 缓存策略",
    linkedCardId: "card-hybrid-rerank",
  },
  {
    id: "anchor-async",
    title: "asyncio.to_thread 与长驻队列跨边界 request_id 追踪",
    resumeExcerpt:
      "实现贯穿中间件、同步检索线程池与后台 EmbeddingTaskQueue 长驻 worker 的全链路 request_id 追踪轴。",
    kindLabel: "PROJECT // Python 异步与可观测",
    priority: "MEDIUM",
    cardsGenerated: 1,
    baseBinding: "verified",
    boundPath: "python_async/contextvars_threadpool.md",
    boundSection: "§2 ContextVar 在 to_thread 与长驻 Worker 队列的传播差异",
    lexicalScore: "7.6",
    verificationNote: "LLM 校验通过：章节精确对应 copy_context() 线程池传播与 origin_request_id 显式快照机制",
    linkedCardId: "card-async-contextvar",
  },
];

const DEFAULT_GAP_NOTE_MARKDOWN = `# Kafka 分区重平衡与消费幂等（AI 补写笔记 · 用户可审阅修订）

## 1. 重平衡协议演进：Eager vs Cooperative Sticky
- **Eager Rebalance（全量停顿）**：新消费者加入或心跳超时触发重平衡时，Group 内所有实例先放弃全部分区（Stop-the-World），再重新分配，窗口期内消费吞吐归零。
- **Cooperative Sticky（增量协作）**：仅回收需要迁移的分区子集，未迁移分区保持连续消费，显著缩短再均衡抖动窗口。

## 2. 为什么重平衡必然放大重复消费？
- 若前任消费者已处理完消息但尚未提交 offset（或自动提交间隔尚未到达）即发生分区吊销，接管该分区的新消费者会从上次已提交位点重新拉取。
- 因此客户端必须按 **At-Least-Once（至少一次）** 假设设计下游副作用：**业务唯一键幂等表 / 状态机单向跃迁 + Fencing Token（或 generation_id）**，严禁依赖“恰好一次网络投递”幻觉。`;

const FLASHCARDS: FlashcardItem[] = [
  {
    id: "card-qdrant-quant",
    topicId: "rag",
    topicLabel: "Hybrid RAG",
    depth: "系统设计",
    anchorId: "anchor-qdrant",
    resumeLink: "Qdrant on-disk + int8 量化内存治理",
    bindingKind: "verified",
    sourceFile: "rag_vector/qdrant_tuning.md",
    sourceHeading: "§2 on_disk 与 Scalar int8 内存画像及存量 Retrofit",
    question:
      "在 2C2G 主机上为 Qdrant 开启 vectors/HNSW on_disk=True + ScalarQuantization(int8, always_ram=True) 时，查询链路是如何兼顾内存上限与召回精度的？为什么存量 Collection 不能靠改环境变量自动生效？",
    hint: "拆成「RAM 内 int8 量化向量粗排 → 磁盘 mmap 原精度 float32 向量 rescore」两步，并考虑 Qdrant segment 存储布局。",
    keyPoints: [
      "两阶段检索交换：HNSW 图遍历与初筛在常驻 RAM 的 int8 量化向量上完成（体积约为 float32 的 1/4），仅对 Top-K×oversampling 候选回读磁盘 float32 原向量做精确重打分（rescore）。",
      "知识库与记忆库共用同一份 qdrant_tuning.py 画像，防止双侧参数漂移导致单边撑爆容器 RSS。",
      "存量 Collection 的向量与索引已在现有 segment 中按旧布局落盘，必须显式触发 update_collection retrofit 让后台 optimizer 重整分片，启动期静默自动改会引发不可控的 I/O 尖峰。",
    ],
    pitfalls: [
      "误以为开启 int8 量化后磁盘原向量不再被读取（开启 rescore 时仍会产生少量随机读，冷页下 P99 延迟略升）。",
      "把新 Collection 默认建表参数当成对既有持久化分片的即时覆盖。",
    ],
    markdownQuote:
      "> 向量与 HNSW 图结构统一落盘（`on_disk=True`），仅保留 `ScalarQuantization(int8, always_ram=True)` 常驻内存承担近似粗排；存量 collection 需经运维诊断页显式执行 retrofit 触发后台分片重整。",
    initialSr: {
      intervalDays: 3,
      easeFactor: 2.5,
      repetitions: 2,
      consecutiveHigh: 2,
      lastScore: 8,
    },
  },
  {
    id: "card-sqlite-wal",
    topicId: "storage",
    topicLabel: "SQLite/存储事务",
    depth: "概念辨析",
    anchorId: "anchor-sqlite",
    resumeLink: "SQLite WAL busy_timeout 与 SAVEPOINT 重入写事务",
    bindingKind: "lexical",
    sourceFile: "storage/sqlite_wal.md",
    sourceHeading: "§3 单写者锁争用、DEFERRED 升级死锁与 SAVEPOINT 嵌套",
    question:
      "SQLite 开启 WAL 模式并配置 busy_timeout=5000ms 后，为什么两个并发连接在默认 DEFERRED 事务内「先 SELECT 再 UPDATE」仍可能立即抛出 SQLITE_BUSY 而完全不等待 5 秒超时？",
    hint: "回想 WAL「多读者 + 单写者」快照隔离规则：当连接 A 持有旧读快照试图升级写锁，而连接 B 已提交或正持有写锁时会发生什么？",
    keyPoints: [
      "WAL 允许读写并发，但同一时刻仍严格只有一个写事务（Single Writer）。",
      "DEFERRED 事务以读快照起步；若期间另一连接已推进了 WAL 写提交，当前连接尝试升级为写锁时会触发快照冲突（死锁风险），SQLite 为避免互锁会直接立即返回 SQLITE_BUSY，跳过 busy_timeout 重试。",
      "确定要写的临界区应显式使用 BEGIN IMMEDIATE 提前排队获取写锁（此时 busy_timeout 正常生效），嵌套子步骤用命名 SAVEPOINT 实现局部原子回滚。",
    ],
    pitfalls: [
      "认为只要设了 busy_timeout=5000，任何 SQLITE_BUSY 都会自动重试满 5 秒。",
      "在持有写事务期间夹杂同步远程 LLM / Embedding 网络调用，把毫秒级锁放大成秒级阻塞。",
    ],
    markdownQuote:
      "> WAL 消除了读写互斥，但未改变单写者本质。读事务升级写锁遇到过期快照会立即快速失败而不走 `busy_timeout`；已知写路径应使用 `BEGIN IMMEDIATE`，重入子操作使用 `SAVEPOINT`。",
    initialSr: {
      intervalDays: 1,
      easeFactor: 2.36,
      repetitions: 1,
      consecutiveHigh: 0,
      lastScore: 6,
    },
  },
  {
    id: "card-hybrid-rerank",
    topicId: "rag",
    topicLabel: "Hybrid RAG",
    depth: "场景应用",
    anchorId: "anchor-rerank",
    resumeLink: "Dense + BM25 混合召回与 512 字符按路重排",
    bindingKind: "verified",
    sourceFile: "rag_vector/hybrid_rrf_rerank.md",
    sourceHeading: "§4 MAX_QUERY_CHARS=512 约束与多路单意图 RRF 融合",
    question:
      "专项特训同时针对 3 个历史薄弱点做多路检索 fan-out 时，为什么严禁把 3 个子查询拼接成一条长字符串统一送入 Reranker？对于超长 JD 文本又该如何构造 rerank_query？",
    hint: "上游重排模型存在 MAX_QUERY_CHARS=512 硬截断，且 Cross-Encoder 对复合多主题 query 的相关性分布会偏向排在前面的意图。",
    keyPoints: [
      "上游 Reranker 接口受 MAX_QUERY_CHARS=512 硬约束，拼接多路 query 极易直接截断尾部薄弱点，且多意图混叠会破坏 Cross-Encoder 单一语义对齐，导致单个高频词霸榜 Top-K。",
      "正确做法是「按路独立重排（每路保持单意图）→ 再用 RRF（Reciprocal Rank Fusion）跨路融合」，兼顾精准排序与多薄弱点覆盖率。",
      "JD 备面属于单调用方，但 JD 开头通常是企业宣传、末尾才是核心技术栈要求；因此不能简单取前 512 字截短，必须通过 _jd_signal_excerpt 蒸馏技术信号段传入 rerank_query。",
    ],
    pitfalls: [
      "把「文本蒸馏（signal extraction）」偷懒实现成 `jd_text[:512]` 前缀截断，恰好保留了信息密度最低的公司简介。",
      "在向量或稀疏某一路发生降级失败时仍将残缺结果写入 Redis 缓存，把瞬时故障固化成 1 小时脏命中。",
    ],
    markdownQuote:
      "> `reranker.py` 的 `MAX_QUERY_CHARS=512` 是硬约束：多路 fan-out 必须按路重排后再做 RRF 融合；长 JD 调用方需传入 `_jd_signal_excerpt` 蒸馏信号而非前缀截短。",
    initialSr: {
      intervalDays: 1,
      easeFactor: 2.5,
      repetitions: 0,
      consecutiveHigh: 0,
      lastScore: null,
    },
  },
  {
    id: "card-async-contextvar",
    topicId: "async",
    topicLabel: "Python 异步并发",
    depth: "场景应用",
    anchorId: "anchor-async",
    resumeLink: "asyncio.to_thread 与后台队列跨边界 request_id 追踪",
    bindingKind: "verified",
    sourceFile: "python_async/contextvars_threadpool.md",
    sourceHeading: "§2 ContextVar 在 to_thread 与长驻 Worker 队列的传播差异",
    question:
      "在 FastAPI 中用 ContextVar 绑定 request_id 后，为什么 `await asyncio.to_thread(sync_retrieve)` 能自动继承该 request_id，而投递到启动期常驻 `EmbeddingTaskQueue` worker 的任务却会丢失追踪号？",
    hint: "对比 `asyncio.to_thread` 每次调用时的 `contextvars.copy_context()` 快照机制，与 lifespan 启动时 `asyncio.create_task(worker_loop())` 捕获的初始上下文。",
    keyPoints: [
      "`asyncio.to_thread` 内部在当前协程栈上调用 `contextvars.copy_context()`，并在工作线程内 `ctx.run(func, *args)`，因此单次请求的 `request_id` 会天然穿透到同步 LlamaIndex 检索线程。",
      "相反，`EmbeddingTaskQueue` 的后台 worker 是在应用 `lifespan` 启动期 `create_task` 创建的长驻协程，它继承的是 lifespan 的空上下文；请求处理函数只是往 `asyncio.Queue` 塞入数据对象，并非 per-request spawn 子任务。",
      "必须在 `submit()` 入队瞬间于调用方栈显式读取当前 `request_id` 存入 `EmbeddingTask.origin_request_id`，由 worker 消费前手动 `bind(request_id=..., stage='bg:*')` 恢复链路。",
    ],
    pitfalls: [
      "误以为 Python `ContextVar` 会跟随放进 `asyncio.Queue` 的 payload 对象自动跨协程传递。",
      "在异步生成器中跨 `yield` 持有 ContextVar `Token` 并在另一 Task 恢复时调用 `reset(token)`，引发 `ValueError: token created in a different Context`。",
    ],
    markdownQuote:
      "> 长驻队列 worker 继承的是 lifespan 空 context，队列入参不会携带调用方 ContextVar；`submit()` 必须显式快照 `origin_request_id`，否则「上传成功但检索不到」恰恰成为唯一查不到日志的盲区。",
    initialSr: {
      intervalDays: 3,
      easeFactor: 2.5,
      repetitions: 2,
      consecutiveHigh: 1,
      lastScore: 8,
    },
  },
  {
    id: "card-kafka-gap",
    topicId: "gaps",
    topicLabel: "简历补充知识 (resume_gaps)",
    depth: "系统设计",
    anchorId: "anchor-kafka",
    resumeLink: "Kafka 分区重平衡与消费幂等",
    bindingKind: "ai_supplement",
    sourceFile: "data/users/{uid}/knowledge_overlay/resume_gaps/kafka_rebalance.md",
    sourceHeading: "§1-§2 AI 补写笔记（用户可见可改 · 显式标注 ai_supplement）",
    question:
      "Consumer Group 从 Eager 切换到 Cooperative Sticky 重平衡解决了什么吞吐问题？为什么即便采用增量重平衡，下游数据库写入依然不能省去业务唯一键与代际围栏（Fencing）？",
    hint: "区分「未迁移分区不断流」与「被吊销分区在未提交 offset 窗口内的重复拉取 + 旧消费者长 GC 迟到回写」。",
    keyPoints: [
      "Cooperative Sticky 仅吊销需要跨实例迁移的分区子集，避免 Eager 模式下全组 Stop-the-World 造成的全局消费断流。",
      "但对于发生迁移的分区，若旧实例已完成业务处理却因崩溃/超时未能提交 offset，新接管实例仍会从旧 offset 重放消息（At-Least-Once 本质未变）。",
      "若旧实例仅因长耗时阻塞假死，苏醒后可能与新实例并发写同一业务实体，必须靠单调递增的 generation / fencing token 结合唯一幂等键拒绝迟到回写。",
    ],
    pitfalls: [
      "把增量重平衡误当成 Exactly-Once 端到端事务保证。",
      "仅在内存 Set 做消费去重，进程重启或分区漂移到其他节点后去重状态瞬间失效。",
    ],
    markdownQuote:
      "> 摘自租户可编辑 `resume_gaps/kafka_rebalance.md`：客户端必须按 At-Least-Once 假设设计下游副作用——业务唯一键幂等表 + Fencing Token，严禁依赖网络层恰好一次投递。",
    initialSr: {
      intervalDays: 1,
      easeFactor: 2.5,
      repetitions: 0,
      consecutiveHigh: 0,
      lastScore: null,
    },
    requiresSupplement: true,
  },
];

const SCATTER_TOPICS: { id: ScatterTopicId; label: string; dirHint: string }[] = [
  { id: "all", label: "全部领域", dirHint: "all_topics" },
  { id: "rag", label: "Hybrid RAG", dirHint: "rag_vector" },
  { id: "storage", label: "SQLite/存储事务", dirHint: "storage" },
  { id: "async", label: "Python 异步并发", dirHint: "python_async" },
  { id: "gaps", label: "简历补充知识 (resume_gaps)", dirHint: "resume_gaps" },
];

const SM2_RATINGS: {
  score: number;
  label: string;
  sublabel: string;
  toneClass: string;
}[] = [
  {
    score: 3,
    label: "3分 · 遗忘重来",
    sublabel: "quality=1 < 3 → 间隔重置 1 天",
    toneClass:
      "border-[color:color-mix(in_srgb,var(--sig-danger)_45%,transparent)] text-[color:var(--sig-danger)] hover:border-[color:var(--sig-danger)] hover:bg-[color:color-mix(in_srgb,var(--sig-danger)_9%,transparent)]",
  },
  {
    score: 6,
    label: "6分 · 勉强想起",
    sublabel: "quality=3 及格 · 高分连击归零",
    toneClass:
      "border-[color:color-mix(in_srgb,var(--sig-warning)_45%,transparent)] text-[color:var(--sig-warning)] hover:border-[color:var(--sig-warning)] hover:bg-[color:color-mix(in_srgb,var(--sig-warning)_9%,transparent)]",
  },
  {
    score: 8,
    label: "8分 · 掌握良好",
    sublabel: "quality=4 · 计入 ≥7 毕业连击",
    toneClass:
      "border-[color:color-mix(in_srgb,var(--sig-info)_45%,transparent)] text-[color:var(--sig-info)] hover:border-[color:var(--sig-info)] hover:bg-[color:color-mix(in_srgb,var(--sig-info)_9%,transparent)]",
  },
  {
    score: 9,
    label: "9分 · 脱口而出",
    sublabel: "稳固拉长间隔 · 推进自动毕业",
    toneClass:
      "border-[color:color-mix(in_srgb,var(--sig-success)_45%,transparent)] text-[color:var(--sig-success)] hover:border-[color:var(--sig-success)] hover:bg-[color:color-mix(in_srgb,var(--sig-success)_9%,transparent)]",
  },
];

function roundHalfToEven(value: number): number {
  const floor = Math.floor(value);
  const diff = value - floor;
  if (diff < 0.5) return floor;
  if (diff > 0.5) return floor + 1;
  return Math.abs(floor % 2) === 0 ? floor : floor + 1;
}

/** Deterministic mirror of backend/spaced_repetition.py `sm2_update` + graduation streak. */
function computeSm2Step(prev: SrState, score: number): SrState {
  const quality = Math.min(5, Math.floor(score / 2));
  let ef = prev.easeFactor;
  let reps = prev.repetitions;
  let interval: number;

  if (quality >= 3) {
    if (reps === 0) {
      interval = 1;
    } else if (reps === 1) {
      interval = 3;
    } else {
      interval = Math.max(1, roundHalfToEven(prev.intervalDays * ef));
    }
    reps += 1;
  } else {
    interval = 1;
    reps = 0;
  }

  ef = Math.max(1.3, ef + (0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)));
  const consecutiveHigh = score >= 7 ? prev.consecutiveHigh + 1 : 0;

  return {
    intervalDays: interval,
    easeFactor: Math.round(ef * 100) / 100,
    repetitions: reps,
    consecutiveHigh,
    lastScore: score,
  };
}

function depthBadgeClass(depth: CardDepth): string {
  if (depth === "系统设计") return "sig-badge-accent";
  if (depth === "场景应用") return "sig-badge-info";
  return "";
}

function bindingBadgeMeta(kind: BindingKind): { label: string; className: string } {
  switch (kind) {
    case "verified":
      return { label: "verified · 已校验绑定", className: "sig-badge-success" };
    case "lexical":
      return { label: "lexical · 词法降级绑定", className: "sig-badge-warning" };
    case "ai_supplement":
      return { label: "ai_supplement · AI 补写绑定", className: "sig-badge-accent" };
    case "gap":
      return { label: "知识库缺口 · 禁止模型脑补直接出卡", className: "sig-badge-danger" };
  }
}

function resolveModeFromParams(searchParams: URLSearchParams): CardMode {
  return searchParams.get("mode") === "scatter" ? "scatter" : "resume";
}

function resolveFirstCardId(
  targetMode: CardMode,
  targetScatterTopic: ScatterTopicId,
  targetAnchorId: string,
  supplemented: boolean,
): string {
  const base = FLASHCARDS.filter((c) => !c.requiresSupplement || supplemented);
  if (targetMode === "scatter") {
    const list =
      targetScatterTopic === "all"
        ? base
        : base.filter((c) => c.topicId === targetScatterTopic);
    return (list[0] ?? base[0] ?? FLASHCARDS[0]).id;
  }
  const list =
    targetAnchorId === "all" ? base : base.filter((c) => c.anchorId === targetAnchorId);
  return (list[0] ?? base[0] ?? FLASHCARDS[0]).id;
}

interface KnowledgeDeckState {
  forRoute: string;
  mode: CardMode;
  scatterTopic: ScatterTopicId;
  selectedAnchorId: string;
  activeCardId: string;
  isFlipped: boolean;
  showHint: boolean;
}

export default function DemoKnowledgeRoom() {
  const { token } = useAuth();
  const isAuthenticated = Boolean(token);
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const routeKey = `${location.key}:${searchParams.toString()}`;
  const highlightGapFromQuery = searchParams.get("gap") === "1";

  // Anchor 3 interactive AI supplement state
  const [gapSupplemented, setGapSupplemented] = useState<boolean>(false);
  const [gapNoteContent, setGapNoteContent] = useState<string>(DEFAULT_GAP_NOTE_MARKDOWN);

  const [deckState, setDeckState] = useState<KnowledgeDeckState>(() => {
    const initialMode = resolveModeFromParams(searchParams);
    return {
      forRoute: routeKey,
      mode: initialMode,
      scatterTopic: "all",
      selectedAnchorId: "all",
      activeCardId: resolveFirstCardId(initialMode, "all", "all", false),
      isFlipped: false,
      showHint: false,
    };
  });

  const effectiveDeck: KnowledgeDeckState =
    deckState.forRoute === routeKey
      ? deckState
      : (() => {
          const derivedMode = resolveModeFromParams(searchParams);
          return {
            forRoute: routeKey,
            mode: derivedMode,
            scatterTopic: "all",
            selectedAnchorId: "all",
            activeCardId: resolveFirstCardId(derivedMode, "all", "all", gapSupplemented),
            isFlipped: false,
            showHint: false,
          };
        })();

  const { mode, scatterTopic, selectedAnchorId, activeCardId, isFlipped, showHint } =
    effectiveDeck;

  useEffect(() => {
    if (!highlightGapFromQuery) return;
    const el = document.getElementById("knowledge-gap-anchor");
    if (el) {
      requestAnimationFrame(() => scrollToElement(el));
    }
  }, [highlightGapFromQuery, routeKey]);

  const [srByCardId, setSrByCardId] = useState<Record<string, SrState>>(() => {
    const init: Record<string, SrState> = {};
    for (const c of FLASHCARDS) {
      init[c.id] = { ...c.initialSr };
    }
    return init;
  });

  // Shared-Seed Copy-on-Write tombstone toggle state
  const [builtinHidden, setBuiltinHidden] = useState<boolean>(false);

  const availableCards = useMemo(() => {
    const base = FLASHCARDS.filter((c) => !c.requiresSupplement || gapSupplemented);
    if (mode === "scatter") {
      if (scatterTopic === "all") return base;
      const matching = base.filter((c) => c.topicId === scatterTopic);
      return matching.length > 0 ? matching : base;
    }
    if (selectedAnchorId === "all") return base;
    const matching = base.filter((c) => c.anchorId === selectedAnchorId);
    return matching.length > 0 ? matching : base;
  }, [mode, scatterTopic, selectedAnchorId, gapSupplemented]);

  const currentIndex = useMemo(() => {
    const idx = availableCards.findIndex((c) => c.id === activeCardId);
    return idx >= 0 ? idx : 0;
  }, [availableCards, activeCardId]);

  const currentCard = availableCards[currentIndex] ?? FLASHCARDS[0];
  const currentSr = srByCardId[currentCard.id] ?? currentCard.initialSr;

  const selectCard = (cardId: string) => {
    setDeckState({
      ...effectiveDeck,
      forRoute: routeKey,
      activeCardId: cardId,
      isFlipped: false,
      showHint: false,
    });
  };

  const switchMode = (nextMode: CardMode) => {
    setDeckState({
      ...effectiveDeck,
      forRoute: routeKey,
      mode: nextMode,
      activeCardId: resolveFirstCardId(
        nextMode,
        effectiveDeck.scatterTopic,
        effectiveDeck.selectedAnchorId,
        gapSupplemented,
      ),
      isFlipped: false,
      showHint: false,
    });
  };

  const switchScatterTopic = (nextTopic: ScatterTopicId) => {
    setDeckState({
      ...effectiveDeck,
      forRoute: routeKey,
      scatterTopic: nextTopic,
      activeCardId: resolveFirstCardId("scatter", nextTopic, effectiveDeck.selectedAnchorId, gapSupplemented),
      isFlipped: false,
      showHint: false,
    });
  };

  const switchAnchorFilter = (nextAnchorId: string, preferredCardId?: string) => {
    setDeckState({
      ...effectiveDeck,
      forRoute: routeKey,
      selectedAnchorId: nextAnchorId,
      activeCardId:
        preferredCardId ??
        resolveFirstCardId("resume", effectiveDeck.scatterTopic, nextAnchorId, gapSupplemented),
      isFlipped: false,
      showHint: false,
    });
  };

  const setFlipped = (nextFlipped: boolean) => {
    setDeckState({
      ...effectiveDeck,
      forRoute: routeKey,
      isFlipped: nextFlipped,
    });
  };

  const toggleHint = () => {
    setDeckState({
      ...effectiveDeck,
      forRoute: routeKey,
      showHint: !effectiveDeck.showHint,
    });
  };

  const handleToggleSupplement = () => {
    const next = !gapSupplemented;
    setGapSupplemented(next);
    if (next) {
      setDeckState({
        ...effectiveDeck,
        forRoute: routeKey,
        mode: "resume",
        selectedAnchorId: "anchor-kafka",
        activeCardId: "card-kafka-gap",
        isFlipped: false,
        showHint: false,
      });
    } else {
      const nextTopic = effectiveDeck.scatterTopic === "gaps" ? "all" : effectiveDeck.scatterTopic;
      const nextAnchor =
        effectiveDeck.selectedAnchorId === "anchor-kafka" ? "all" : effectiveDeck.selectedAnchorId;
      setDeckState({
        ...effectiveDeck,
        forRoute: routeKey,
        scatterTopic: nextTopic,
        selectedAnchorId: nextAnchor,
        activeCardId: resolveFirstCardId(effectiveDeck.mode, nextTopic, nextAnchor, false),
        isFlipped: false,
        showHint: false,
      });
    }
  };

  const handleModeTabKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const modes: CardMode[] = ["resume", "scatter"];
    const idx = modes.indexOf(mode);
    let nextIdx: number | null = null;
    if (event.key === "ArrowRight") nextIdx = (idx + 1) % modes.length;
    else if (event.key === "ArrowLeft") nextIdx = (idx - 1 + modes.length) % modes.length;
    else if (event.key === "Home") nextIdx = 0;
    else if (event.key === "End") nextIdx = modes.length - 1;
    if (nextIdx !== null) {
      event.preventDefault();
      switchMode(modes[nextIdx]);
      const tabs = event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]');
      tabs[nextIdx]?.focus();
    }
  };

  const handleCardTabKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (availableCards.length === 0) return;
    let nextIdx: number | null = null;
    if (event.key === "ArrowRight") nextIdx = (currentIndex + 1) % availableCards.length;
    else if (event.key === "ArrowLeft") {
      nextIdx = (currentIndex - 1 + availableCards.length) % availableCards.length;
    } else if (event.key === "Home") nextIdx = 0;
    else if (event.key === "End") nextIdx = availableCards.length - 1;
    if (nextIdx !== null) {
      event.preventDefault();
      selectCard(availableCards[nextIdx].id);
      const tabs = event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]');
      tabs[nextIdx]?.focus();
    }
  };

  const handleRateSm2 = (score: number) => {
    setSrByCardId((prev) => {
      const current = prev[currentCard.id] ?? currentCard.initialSr;
      return {
        ...prev,
        [currentCard.id]: computeSm2Step(current, score),
      };
    });
  };

  const handleResetCardSm2 = () => {
    setSrByCardId((prev) => ({
      ...prev,
      [currentCard.id]: { ...currentCard.initialSr },
    }));
  };

  const dynamicQuote = useMemo(() => {
    if (currentCard.id !== "card-kafka-gap") {
      return currentCard.markdownQuote;
    }
    const firstNonEmpty = gapNoteContent
      .split("\n")
      .map((line) => line.trim())
      .filter((line) => line.length > 0 && !line.startsWith("#"))
      .slice(0, 2)
      .join(" ");
    return firstNonEmpty
      ? `> [实时读取自 resume_gaps/kafka_rebalance.md] ${firstNonEmpty}`
      : currentCard.markdownQuote;
  }, [currentCard, gapNoteContent]);

  return (
    <div className="w-full max-w-[1160px] mx-auto px-4 sm:px-8 pt-6 md:pt-8 pb-4 space-y-8 text-[color:var(--sig-fg)]">
      {/* ── Top Editorial Header Strip ── */}
      <header className="sig-card p-6 md:p-8 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="sig-kicker text-[11.5px] text-[color:var(--sig-accent)]">
            DEMO / KNOWLEDGE &amp; CARDS · 脱敏示例快照 · 零后端调用
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="sig-badge sig-badge-accent sig-mono">
              脱敏示例快照 · 零后端调用
            </span>
            <span className="sig-badge sig-mono">
              两种模式均严格基于知识库原文出卡
            </span>
          </div>
        </div>

        <div className="flex flex-col lg:flex-row lg:items-end justify-between gap-5">
          <div className="space-y-2.5 max-w-4xl">
            <h1 className="sig-display text-2xl sm:text-3xl md:text-[32px] leading-[1.12] tracking-[-0.025em] text-[color:var(--sig-fg)]">
              知识训练场：简历锚点聚合出卡、SM-2 翻卡强化与 Shared-Seed 知识库
            </h1>
            <p className="text-[13.5px] md:text-sm leading-relaxed text-[color:var(--sig-dim)]">
              散落抽样与简历聚合双模式共用同一套卡片结构校验、SQLite 持久化与{" "}
              <code className="sig-mono text-[12.5px] text-[color:var(--sig-fg)]">spaced_repetition.py</code>{" "}
              SM-2 调度；底层语料通过{" "}
              <code className="sig-mono text-[12.5px] text-[color:var(--sig-fg)]">seed_knowledge.py</code>{" "}
              写时复制（Copy-on-Write）视图挂载，多租户共享全局只读种子、零重复向量化成本。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5 shrink-0">
            <Link
              to="/demo/profile"
              className="sig-btn sig-mono text-[12px]"
            >
              查看长期画像展台 <ArrowRight size={13} aria-hidden="true" />
            </Link>
            <Link
              to={isAuthenticated ? "/knowledge-training" : "/login"}
              className="sig-btn sig-btn-accent sig-mono text-[12px]"
            >
              {isAuthenticated ? "进入真实对应页面" : "登录真实系统"} <ArrowRight size={13} aria-hidden="true" />
            </Link>
          </div>
        </div>
      </header>

      {/* ── Section 1: Dual Mode Switcher (简历聚合模式 vs 领域散落模式) ── */}
      <section className="sig-card overflow-hidden" aria-label="出卡模式切换与知识绑定工作台">
        <div className="px-5 py-4 md:px-6 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Layers size={16} className="text-[color:var(--sig-accent)] shrink-0" aria-hidden="true" />
            <span className="sig-mono text-[12px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-fg)]">
              01 // DUAL CARD ENGINE · 双模式出卡引擎
            </span>
          </div>

          <div
            className="grid grid-cols-1 sm:inline-flex gap-1 sm:gap-0 w-full sm:w-auto rounded-[4px] border border-[color:var(--sig-line-2)] bg-[color:var(--sig-bg)] p-1 sm:p-0.5 self-start sm:self-auto"
            role="tablist"
            aria-label="知识卡片出卡模式"
            onKeyDown={handleModeTabKeyDown}
          >
            <button
              type="button"
              role="tab"
              id="knowledge-mode-tab-resume"
              aria-selected={mode === "resume"}
              aria-controls="knowledge-mode-panel-resume"
              tabIndex={mode === "resume" ? 0 : -1}
              onClick={() => switchMode("resume")}
              className={[
                "sig-mono text-[12px] px-3 sm:px-3.5 py-2 sm:py-1.5 rounded-[3px] transition-colors cursor-pointer whitespace-normal text-left sm:text-center break-words",
                mode === "resume"
                  ? "bg-[color:var(--sig-accent)] text-[color:var(--sig-accent-fg)] font-semibold"
                  : "text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)]",
              ].join(" ")}
            >
              简历聚合模式 · resume_card_index.py
            </button>
            <button
              type="button"
              role="tab"
              id="knowledge-mode-tab-scatter"
              aria-selected={mode === "scatter"}
              aria-controls="knowledge-mode-panel-scatter"
              tabIndex={mode === "scatter" ? 0 : -1}
              onClick={() => switchMode("scatter")}
              className={[
                "sig-mono text-[12px] px-3 sm:px-3.5 py-2 sm:py-1.5 rounded-[3px] transition-colors cursor-pointer whitespace-normal text-left sm:text-center break-words",
                mode === "scatter"
                  ? "bg-[color:var(--sig-accent)] text-[color:var(--sig-accent-fg)] font-semibold"
                  : "text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)]",
              ].join(" ")}
            >
              领域散落模式 · knowledge_training.py
            </button>
          </div>
        </div>

        <div
          role="tabpanel"
          id={mode === "resume" ? "knowledge-mode-panel-resume" : "knowledge-mode-panel-scatter"}
          aria-labelledby={mode === "resume" ? "knowledge-mode-tab-resume" : "knowledge-mode-tab-scatter"}
          className="p-5 md:p-6 space-y-6"
        >
          {mode === "resume" ? (
            <>
              {/* Visual 5-Step Pipeline Strip */}
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="sig-kicker text-[11px]">
                    RESUME CARD INDEX PIPELINE · 确定性词法召回 + 语义校验绑定流水线
                  </span>
                  <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                    脱离请求生命周期的进程内构建任务 · 失败绝不覆盖旧 payload
                  </span>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-5 gap-2.5">
                  {PIPELINE_STEPS.map((s, idx) => (
                    <div
                      key={s.step}
                      className="relative border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-3.5 flex flex-col justify-between gap-2"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                          STEP {s.step}
                        </span>
                        {idx < PIPELINE_STEPS.length - 1 && (
                          <span className="hidden md:inline sig-mono text-[12px] text-[color:var(--sig-faint)]">
                            →
                          </span>
                        )}
                      </div>
                      <div className="text-[13px] font-semibold leading-snug text-[color:var(--sig-fg)]">
                        {s.title}
                      </div>
                      <div className="text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                        {s.detail}
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* Interactive Resume Anchor List */}
              <div className="space-y-3.5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <div className="sig-mono text-[12px] font-semibold text-[color:var(--sig-fg)]">
                      简历拆解锚点与知识库章节绑定账本（点击锚点联动下方卡片组）
                    </div>
                    <p className="text-[12px] text-[color:var(--sig-dim)] mt-0.5">
                      抽卡调度优先挑选 <span className="sig-mono">cards_generated</span> 最少且优先级最高的已绑定锚点；缺口点严禁由模型参数知识直接编造卡片。
                    </p>
                  </div>

                  <button
                    type="button"
                    onClick={() => switchAnchorFilter("all")}
                    className={[
                      "sig-mono text-[11.5px] px-3 py-1.5 rounded-[4px] border transition-colors cursor-pointer",
                      selectedAnchorId === "all"
                        ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_12%,transparent)] text-[color:var(--sig-accent)] font-semibold"
                        : "border-[color:var(--sig-line-2)] text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)]",
                    ].join(" ")}
                  >
                    显示全部已解锁锚点卡片 ({FLASHCARDS.filter((c) => !c.requiresSupplement || gapSupplemented).length})
                  </button>
                </div>

                <div className="grid grid-cols-1 lg:grid-cols-2 gap-3.5">
                  {RESUME_ANCHORS.map((anchor) => {
                    const isGapAnchor = anchor.baseBinding === "gap";
                    const effectiveKind: BindingKind =
                      isGapAnchor && gapSupplemented ? "ai_supplement" : anchor.baseBinding;
                    const badge = bindingBadgeMeta(effectiveKind);
                    const isSelected = selectedAnchorId === anchor.id;
                    const canFocusCard = !isGapAnchor || gapSupplemented;
                    const highlightGapCard = isGapAnchor && highlightGapFromQuery;

                    return (
                      <div
                        key={anchor.id}
                        id={isGapAnchor ? "knowledge-gap-anchor" : undefined}
                        className={[
                          "border rounded-[4px] p-4 flex flex-col justify-between gap-3.5 transition-colors",
                          isSelected || highlightGapCard
                            ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_5%,var(--sig-bg))]"
                            : "border-[color:var(--sig-line)] bg-[color:var(--sig-bg)]",
                        ].join(" ")}
                      >
                        <div className="space-y-2.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="sig-mono text-[10.5px] uppercase tracking-[0.1em] text-[color:var(--sig-dim)]">
                              {anchor.kindLabel} · {anchor.priority}
                            </span>
                            <span className={`sig-badge sig-mono ${badge.className}`}>
                              {badge.label}
                            </span>
                          </div>

                          <div className="flex items-start justify-between gap-3">
                            <h3 className="text-[14.5px] font-semibold leading-snug text-[color:var(--sig-fg)]">
                              {anchor.title}
                            </h3>
                            <span className="sig-mono text-[11px] text-[color:var(--sig-faint)] shrink-0">
                              已出 {isGapAnchor && gapSupplemented ? 1 : anchor.cardsGenerated} 卡
                            </span>
                          </div>

                          <p className="text-[12.5px] leading-relaxed text-[color:var(--sig-dim)] border-l-2 border-[color:var(--sig-line-2)] pl-2.5">
                            简历原句：{anchor.resumeExcerpt}
                          </p>

                          <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-2.5 space-y-1">
                            <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px]">
                              <span className="sig-mono text-[color:var(--sig-fg)] flex items-start sm:items-center gap-1.5 min-w-0 break-all">
                                <FileCode2 size={13} className="text-[color:var(--sig-accent)] shrink-0 mt-0.5 sm:mt-0" aria-hidden="true" />
                                <span>{effectiveKind === "gap" ? "未命中任何本地知识章节" : anchor.boundPath}</span>
                              </span>
                              <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                                lexical_score={anchor.lexicalScore}
                              </span>
                            </div>
                            <div className="text-[11.5px] text-[color:var(--sig-dim)]">
                              {isGapAnchor && gapSupplemented
                                ? "已写入租户可见可改的 resume_gaps/kafka_rebalance.md 并完成绑定；生成卡片显式携带 ai_supplement 标签。"
                                : anchor.verificationNote}
                            </div>
                          </div>
                        </div>

                        <div className="pt-2.5 border-t border-[color:var(--sig-line)] flex flex-wrap items-center justify-between gap-2">
                          {isGapAnchor ? (
                            <button
                              type="button"
                              onClick={handleToggleSupplement}
                              className={
                                gapSupplemented
                                  ? "sig-btn sig-mono text-[12px]"
                                  : "sig-btn sig-btn-accent sig-mono text-[12px]"
                              }
                            >
                              <Sparkles size={13} aria-hidden="true" />
                              {gapSupplemented
                                ? "撤销补写（退回缺口禁出卡态）"
                                : "模拟「AI 补写」写入 resume_gaps"}
                            </button>
                          ) : (
                            <span className="sig-mono text-[11px] text-[color:var(--sig-dim)] break-all">
                              {anchor.boundSection}
                            </span>
                          )}

                          {canFocusCard && (
                            <button
                              type="button"
                              onClick={() => switchAnchorFilter(anchor.id, anchor.linkedCardId)}
                              className="sig-btn sig-mono text-[11.5px] py-1.5 px-2.5 cursor-pointer"
                            >
                              定位绑定卡片 <ArrowRight size={12} aria-hidden="true" />
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>

                {/* Live Editable resume_gaps Overlay Preview when Supplemented */}
                {gapSupplemented && (
                  <div
                    className="border rounded-[4px] p-4 md:p-5 space-y-3"
                    style={{
                      borderColor: "color-mix(in srgb, var(--sig-accent) 45%, transparent)",
                      background: "color-mix(in srgb, var(--sig-accent) 5%, var(--sig-bg))",
                    }}
                  >
                    <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                      <div className="space-y-0.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="sig-badge sig-badge-accent sig-mono">
                            ai_supplement · 显式落盘可审阅源
                          </span>
                          <code className="sig-mono text-[12px] font-semibold text-[color:var(--sig-fg)] break-all">
                            data/users/&#123;uid&#125;/knowledge_overlay/resume_gaps/kafka_rebalance.md
                          </code>
                        </div>
                        <p className="text-[12px] text-[color:var(--sig-dim)]">
                          AI 补写绝不绕过知识库暗箱出题：先写成用户可见、可编辑的普通 Markdown 笔记（≥300 字），同时供聚合出卡、散落复习与模拟面试 RAG 检索复用。试着修改下方正文，卡片背面的原文引用会同步更新：
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => setGapNoteContent(DEFAULT_GAP_NOTE_MARKDOWN)}
                        className="sig-btn sig-mono text-[11.5px] self-start sm:self-center shrink-0"
                      >
                        <RotateCcw size={12} aria-hidden="true" />
                        重置示例笔记
                      </button>
                    </div>

                    <textarea
                      aria-label="编辑 AI 补写知识库 Markdown 笔记"
                      rows={7}
                      value={gapNoteContent}
                      onChange={(e) => setGapNoteContent(e.target.value)}
                      className="sig-textarea sig-mono text-[12.5px] bg-[color:var(--sig-surface)]"
                    />
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] sig-mono text-[color:var(--sig-dim)]">
                      <span>当前字数：{gapNoteContent.length} chars（门槛 MIN_NOTE_CHARS = 300）</span>
                      <span className="text-[color:var(--sig-accent)]">
                        ✓ 已解锁卡片 #card-kafka-gap（带 ai_supplement 标记）
                      </span>
                    </div>
                  </div>
                )}
              </div>
            </>
          ) : (
            /* 领域散落模式 Topic Filter Pills */
            <div className="space-y-4">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div>
                  <div className="sig-mono text-[12px] font-semibold text-[color:var(--sig-fg)]">
                    按领域抽样出卡（Topic Scattered Sampling）
                  </div>
                  <p className="text-[12.5px] text-[color:var(--sig-dim)] mt-0.5">
                    用户任选单一技术领域随机抽样本地 Markdown 章节生成深水区闪卡；与简历聚合模式共用结构化校验与 SM-2 复习队列。
                  </p>
                </div>

                <div className="flex flex-wrap gap-2" role="group" aria-label="领域散落模式主题筛选">
                  {SCATTER_TOPICS.map((t) => {
                    const active = scatterTopic === t.id;
                    const count = FLASHCARDS.filter(
                      (c) =>
                        (!c.requiresSupplement || gapSupplemented) &&
                        (t.id === "all" || c.topicId === t.id),
                    ).length;
                    return (
                      <button
                        key={t.id}
                        type="button"
                        disabled={count === 0}
                        aria-pressed={active}
                        onClick={() => switchScatterTopic(t.id)}
                        className={[
                          "sig-mono text-[12px] px-3 py-1.5 rounded-[4px] border transition-colors",
                          count === 0
                            ? "border-[color:var(--sig-line)] text-[color:var(--sig-faint)] opacity-60 cursor-not-allowed"
                            : active
                              ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_12%,transparent)] text-[color:var(--sig-accent)] font-semibold cursor-pointer"
                              : "border-[color:var(--sig-line-2)] text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)] hover:border-[color:var(--sig-fg)] cursor-pointer",
                        ].join(" ")}
                      >
                        {t.label} ({count})
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* ── Section 2: Interactive Flashcard Flip Deck + Live SM-2 Calculator ── */}
      <section className="sig-card overflow-hidden" aria-label="交互式闪卡翻转与 SM-2 间隔重复计算器">
        <div className="px-5 py-4 md:px-6 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <BookOpen size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
            <span className="sig-mono text-[12px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-fg)]">
              02 // FLASHCARD DECK &amp; SM-2 SCHEDULER
            </span>
            <span className="sig-badge sig-mono">
              两种模式均严格基于知识库原文出卡
            </span>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={availableCards.length <= 1}
              onClick={() => {
                const prevIdx = (currentIndex - 1 + availableCards.length) % availableCards.length;
                selectCard(availableCards[prevIdx].id);
              }}
              className="sig-btn sig-mono text-[12px] py-1.5 px-2.5"
              aria-label="上一张知识卡"
            >
              <ChevronLeft size={14} aria-hidden="true" /> 上一卡
            </button>
            <span className="sig-mono sig-num text-[12px] px-2 text-[color:var(--sig-fg)]">
              {String(currentIndex + 1).padStart(2, "0")} /{" "}
              {String(availableCards.length).padStart(2, "0")}
            </span>
            <button
              type="button"
              disabled={availableCards.length <= 1}
              onClick={() => {
                const nextIdx = (currentIndex + 1) % availableCards.length;
                selectCard(availableCards[nextIdx].id);
              }}
              className="sig-btn sig-mono text-[12px] py-1.5 px-2.5"
              aria-label="下一张知识卡"
            >
              下一卡 <ChevronRight size={14} aria-hidden="true" />
            </button>
          </div>
        </div>

        <div className="p-5 md:p-6 space-y-6">
          {/* Card Selector Strip */}
          <div
            className="flex flex-wrap gap-2"
            role="tablist"
            aria-label="当前可用知识卡片列表"
            onKeyDown={handleCardTabKeyDown}
          >
            {availableCards.map((card, idx) => {
              const active = card.id === currentCard.id;
              return (
                <button
                  key={card.id}
                  type="button"
                  role="tab"
                  id={`flashcard-tab-${card.id}`}
                  aria-selected={active}
                  aria-controls={`flashcard-panel-${card.id}`}
                  tabIndex={active ? 0 : -1}
                  onClick={() => selectCard(card.id)}
                  className={[
                    "sig-mono text-[11.5px] px-3 py-1.5 rounded-[4px] border transition-colors flex items-center gap-1.5 cursor-pointer",
                    active
                      ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_12%,transparent)] text-[color:var(--sig-accent)] font-semibold"
                      : "border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)]",
                  ].join(" ")}
                >
                  <span>#{String(idx + 1).padStart(2, "0")}</span>
                  <span>{card.topicLabel}</span>
                  <span>·</span>
                  <span>{card.depth}</span>
                  {card.bindingKind === "ai_supplement" && (
                    <span className="sig-badge sig-badge-accent text-[10px] py-0.5 px-1.5">
                      ai_supplement
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          {/* Active Flashcard Frame */}
          <div
            role="tabpanel"
            id={`flashcard-panel-${currentCard.id}`}
            aria-labelledby={`flashcard-tab-${currentCard.id}`}
            className="border border-[color:var(--sig-line-2)] rounded-[6px] bg-[color:var(--sig-bg)] p-5 md:p-6 space-y-5"
          >
            {/* Card Metadata Header */}
            <div className="flex flex-col md:flex-row md:items-center justify-between gap-3 pb-4 border-b border-[color:var(--sig-line)]">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`sig-badge sig-mono ${depthBadgeClass(currentCard.depth)}`}>
                  深度：{currentCard.depth}
                </span>
                <span className="sig-badge sig-mono">
                  领域：{currentCard.topicLabel}
                </span>
                <span
                  className={`sig-badge sig-mono ${bindingBadgeMeta(currentCard.bindingKind).className}`}
                >
                  resume_link: {currentCard.resumeLink} ({currentCard.bindingKind})
                </span>
              </div>

              <div className="sig-mono text-[11.5px] text-[color:var(--sig-dim)] flex items-start sm:items-center gap-1.5 min-w-0">
                <FileText size={13} className="text-[color:var(--sig-accent)] shrink-0 mt-0.5 sm:mt-0" aria-hidden="true" />
                <span className="break-all">
                  原文出处：{currentCard.sourceFile} · {currentCard.sourceHeading}
                </span>
              </div>
            </div>

            {!isFlipped ? (
              /* ── FRONT SIDE ── */
              <div className="space-y-5 py-2">
                <div className="space-y-2">
                  <div className="sig-kicker text-[11px] text-[color:var(--sig-accent)]">
                    CARD FRONT // 面试追问题干
                  </div>
                  <h2 className="text-base md:text-[18px] font-semibold leading-relaxed text-[color:var(--sig-fg)]">
                    {currentCard.question}
                  </h2>
                </div>

                {showHint && (
                  <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-surface)] p-3.5 text-[13px] leading-relaxed text-[color:var(--sig-dim)]">
                    <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)] mr-2">
                      [HINT // 思考切入点]
                    </span>
                    {currentCard.hint}
                  </div>
                )}

                <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
                  <button
                    type="button"
                    onClick={toggleHint}
                    className="sig-btn sig-mono text-[12px]"
                  >
                    <HelpCircle size={14} aria-hidden="true" />
                    {showHint ? "收起思考提示" : "展开思考提示"}
                  </button>

                  <button
                    type="button"
                    onClick={() => setFlipped(true)}
                    className="sig-btn sig-btn-accent sig-mono text-[12.5px]"
                  >
                    点击翻看背面解析 <ArrowRight size={14} aria-hidden="true" />
                  </button>
                </div>
              </div>
            ) : (
              /* ── BACK SIDE ── */
              <div className="space-y-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="sig-kicker text-[11px] text-[color:var(--sig-accent)]">
                    CARD BACK // 结构化核验要点、踩坑边界与知识库原文引用
                  </div>
                  <button
                    type="button"
                    onClick={() => setFlipped(false)}
                    className="sig-btn sig-mono text-[11.5px] py-1.5 px-2.5"
                  >
                    <RotateCcw size={12} aria-hidden="true" /> 返回正面题干
                  </button>
                </div>

                <div className="text-[13.5px] font-medium text-[color:var(--sig-dim)] pb-2 border-b border-[color:var(--sig-line)]">
                  题干：{currentCard.question}
                </div>

                <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
                  {/* Key Points */}
                  <div className="lg:col-span-7 border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-surface)] p-4 space-y-2.5">
                    <div className="sig-mono text-[11.5px] font-semibold text-[color:var(--sig-success)] flex items-center gap-1.5">
                      <CheckCircle2 size={13} aria-hidden="true" />
                      核心机制与得分要点（KEY POINTS）
                    </div>
                    <ul className="space-y-2 text-[13px] leading-relaxed text-[color:var(--sig-fg)]">
                      {currentCard.keyPoints.map((pt, i) => (
                        <li key={pt} className="flex items-start gap-2">
                          <span className="sig-mono text-[11px] text-[color:var(--sig-accent)] mt-0.5 shrink-0">
                            0{i + 1}.
                          </span>
                          <span>{pt}</span>
                        </li>
                      ))}
                    </ul>
                  </div>

                  {/* Pitfalls */}
                  <div className="lg:col-span-5 border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-surface)] p-4 space-y-2.5">
                    <div className="sig-mono text-[11.5px] font-semibold text-[color:var(--sig-warning)] flex items-center gap-1.5">
                      <AlertTriangle size={13} aria-hidden="true" />
                      高频踩坑与边界误区（PITFALLS）
                    </div>
                    <ul className="space-y-2 text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                      {currentCard.pitfalls.map((pf) => (
                        <li key={pf} className="flex items-start gap-2">
                          <span className="sig-mono text-[11px] text-[color:var(--sig-warning)] mt-0.5 shrink-0">
                            !
                          </span>
                          <span>{pf}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>

                {/* Exact Markdown Source Quote */}
                <div
                  className="border-l-2 pl-3.5 py-2 rounded-r-[4px] space-y-1"
                  style={{
                    borderColor: "var(--sig-accent)",
                    background: "color-mix(in srgb, var(--sig-accent) 6%, var(--sig-surface))",
                  }}
                >
                  <div className="sig-mono text-[11px] text-[color:var(--sig-accent)] break-all">
                    SOURCE GROUNDING // {currentCard.sourceFile} ({currentCard.sourceHeading})
                  </div>
                  <p className="sig-mono text-[12px] leading-relaxed text-[color:var(--sig-fg)]">
                    {dynamicQuote}
                  </p>
                </div>
              </div>
            )}

            {/* ── Live Deterministic SM-2 Calculator (spaced_repetition.py) ── */}
            <div className="pt-4 border-t border-[color:var(--sig-line)] space-y-4">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                <div>
                  <div className="sig-mono text-[11.5px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-fg)]">
                    SM-2 确定性自评调度器 · spaced_repetition.py
                  </div>
                  <p className="text-[12px] text-[color:var(--sig-dim)] mt-0.5">
                    点击下方 4 档评分实时演练确定性间隔推算（<span className="sig-mono">ease_factor ≥ 1.3</span> 下界保护；薄弱点连续 3 次 ≥7 分自动毕业归入 <span className="sig-mono">strong_points</span>）。
                  </p>
                </div>

                <button
                  type="button"
                  onClick={handleResetCardSm2}
                  className="sig-btn sig-mono text-[11.5px] py-1.5 px-2.5 self-start sm:self-center shrink-0"
                >
                  <RotateCcw size={12} aria-hidden="true" /> 重置此卡状态
                </button>
              </div>

              {/* 4 Interactive SM-2 Rating Buttons */}
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
                {SM2_RATINGS.map((btn) => {
                  const preview = computeSm2Step(currentSr, btn.score);
                  return (
                    <button
                      key={btn.score}
                      type="button"
                      onClick={() => handleRateSm2(btn.score)}
                      className={`rounded-[4px] border bg-[color:var(--sig-surface)] p-3 text-left transition-colors ${btn.toneClass}`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="sig-mono text-[12.5px] font-semibold">
                          {btn.label}
                        </span>
                        <span className="sig-mono text-[11px] opacity-85">
                          → {preview.intervalDays} 天后
                        </span>
                      </div>
                      <div className="mt-1 text-[11px] text-[color:var(--sig-dim)]">
                        {btn.sublabel}
                      </div>
                    </button>
                  );
                })}
              </div>

              {/* Live SM-2 Telemetry Readout */}
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-surface)] p-3">
                  <div className="sig-kicker text-[10px]">EASE FACTOR (≥ 1.30)</div>
                  <div className="sig-stat text-xl mt-1 text-[color:var(--sig-fg)]">
                    {currentSr.easeFactor.toFixed(2)}
                  </div>
                  <div className="text-[11px] text-[color:var(--sig-dim)] mt-0.5">
                    上次自评：{currentSr.lastScore !== null ? `${currentSr.lastScore} 分` : "新卡未评"}
                  </div>
                </div>

                <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-surface)] p-3">
                  <div className="sig-kicker text-[10px]">REPETITIONS</div>
                  <div className="sig-stat text-xl mt-1 text-[color:var(--sig-fg)]">
                    {currentSr.repetitions}
                  </div>
                  <div className="text-[11px] text-[color:var(--sig-dim)] mt-0.5">
                    二轮间隔激进收紧为 3 天
                  </div>
                </div>

                <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-surface)] p-3">
                  <div className="sig-kicker text-[10px]">下次复习间隔</div>
                  <div className="sig-stat text-xl mt-1 text-[color:var(--sig-accent)]">
                    {currentSr.intervalDays} 天后
                  </div>
                  <div className="text-[11px] text-[color:var(--sig-dim)] mt-0.5">
                    roundHalfToEven 无截断偏置
                  </div>
                </div>

                <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-surface)] p-3">
                  <div className="sig-kicker text-[10px]">自动毕业连击 (≥7 分)</div>
                  <div className="flex items-center gap-2 mt-1">
                    <span
                      className="sig-stat text-xl"
                      style={{
                        color:
                          currentSr.consecutiveHigh >= 3
                            ? "var(--sig-success)"
                            : "var(--sig-fg)",
                      }}
                    >
                      {currentSr.consecutiveHigh} / 3
                    </span>
                    {currentSr.consecutiveHigh >= 3 && (
                      <span className="sig-badge sig-badge-success sig-mono">
                        已自动毕业
                      </span>
                    )}
                  </div>
                  <div className="text-[11px] text-[color:var(--sig-dim)] mt-0.5">
                    薄弱点连续 3 次 ≥7 分自动毕业
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* ── Section 3: Shared-Seed Copy-on-Write Blueprint Inspector (seed_knowledge.py) ── */}
      <section className="sig-card overflow-hidden" aria-label="Shared-Seed 写时复制三层文件树检视器">
        <div className="px-5 py-4 md:px-6 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <FolderTree size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
            <span className="sig-mono text-[12px] font-semibold uppercase tracking-[0.12em] text-[color:var(--sig-fg)]">
              03 // SHARED-SEED COPY-ON-WRITE INSPECTOR · seed_knowledge.py
            </span>
            <code className="sig-badge sig-badge-info sig-mono">
              &#123;&quot;mode&quot;:&quot;shared-seed&quot;,&quot;version&quot;:1&#125;
            </code>
          </div>

          <button
            type="button"
            onClick={() => setBuiltinHidden((v) => !v)}
            className={
              builtinHidden
                ? "sig-btn sig-btn-accent sig-mono text-[12px] self-start sm:self-auto"
                : "sig-btn sig-mono text-[12px] self-start sm:self-auto"
            }
          >
            {builtinHidden ? (
              <>
                <Eye size={14} aria-hidden="true" /> 从 tombstone 恢复内置文档
              </>
            ) : (
              <>
                <EyeOff size={14} aria-hidden="true" /> 软隐藏内置文档
              </>
            )}
          </button>
        </div>

        <div className="p-5 md:p-6 space-y-5">
          <p className="text-[13px] leading-relaxed text-[color:var(--sig-dim)]">
            新注册账号写入 <code className="sig-mono text-[12px] text-[color:var(--sig-fg)]">.seed_knowledge.json</code> 启用共享种子视图（存量 legacy 账号绝不静默自动迁移）：所有租户共享只读 <code className="sig-mono text-[12px] text-[color:var(--sig-fg)]">data/knowledge/</code> 与全局 Qdrant <code className="sig-mono text-[12px] text-[color:var(--sig-fg)]">kb_seed_&lt;ns&gt;_&lt;hash32&gt;</code> 向量集合；租户编辑自动落入 <code className="sig-mono text-[12px] text-[color:var(--sig-fg)]">knowledge_overlay/</code> 按相对路径遮蔽种子，删除内置文档仅写入 POSIX tombstone 墓碑而不触碰全局语料。
          </p>

          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
            {/* 3 Physical Storage Layers */}
            <div className="lg:col-span-7 space-y-3.5">
              {/* Layer 1 */}
              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="sig-mono text-[11.5px] font-semibold text-[color:var(--sig-fg)] flex items-start sm:items-center gap-1.5 min-w-0 break-all sm:break-normal">
                    <Database size={13} className="text-[color:var(--sig-info)] shrink-0 mt-0.5 sm:mt-0" aria-hidden="true" />
                    <span>LAYER 01 // 全局只读种子 data/knowledge/</span>
                  </span>
                  <span className="sig-badge sig-badge-info sig-mono">
                    kb_seed_agent_9a3f... · 0 租户重复 Embedding
                  </span>
                </div>
                <div className="sig-mono text-[12px] space-y-1.5 pl-2 border-l border-[color:var(--sig-line-2)]">
                  <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-[color:var(--sig-fg)]">
                    <span className="break-all">├─ rag_vector/qdrant_tuning.md</span>
                    <span className="text-[11px] text-[color:var(--sig-success)]">READ-ONLY 直通</span>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-[color:var(--sig-dim)]">
                    <span className="break-all">├─ rag_vector/rag_tuning.md</span>
                    <span className="text-[11px] text-[color:var(--sig-warning)]">被 Layer 02 同路径遮蔽</span>
                  </div>
                  <div
                    className={`flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 ${
                      builtinHidden
                        ? "line-through text-[color:var(--sig-faint)]"
                        : "text-[color:var(--sig-fg)]"
                    }`}
                  >
                    <span className="break-all">└─ rag_vector/legacy_chunking_v1.md</span>
                    <span
                      className={`text-[11px] ${
                        builtinHidden
                          ? "text-[color:var(--sig-danger)] no-underline"
                          : "text-[color:var(--sig-success)]"
                      }`}
                    >
                      {builtinHidden ? "被 Layer 03 Tombstone 遮蔽" : "READ-ONLY 直通"}
                    </span>
                  </div>
                </div>
              </div>

              {/* Layer 2 */}
              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="sig-mono text-[11.5px] font-semibold text-[color:var(--sig-fg)] flex items-start sm:items-center gap-1.5 min-w-0 break-all sm:break-normal">
                    <FileCode2 size={13} className="text-[color:var(--sig-accent)] shrink-0 mt-0.5 sm:mt-0" aria-hidden="true" />
                    <span>LAYER 02 // 租户写时复制层 data/users/&#123;uid&#125;/knowledge_overlay/</span>
                  </span>
                  <span className="sig-badge sig-badge-accent sig-mono">
                    kb_&#123;uid&#125;_rag_vector 增量索引
                  </span>
                </div>
                <div className="sig-mono text-[12px] space-y-1.5 pl-2 border-l border-[color:var(--sig-line-2)]">
                  <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-[color:var(--sig-fg)]">
                    <span className="break-all">├─ rag_vector/rag_tuning.md</span>
                    <span className="text-[11px] text-[color:var(--sig-accent)]">
                      用户修订版（结构化遮蔽内置同名文件）
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-[color:var(--sig-dim)]">
                    <span className="break-all">
                      └─ resume_gaps/kafka_rebalance.md
                    </span>
                    <span className="text-[11px]">
                      {gapSupplemented ? "已挂载 (ai_supplement)" : "(上方点击 AI 补写后自动落此目录)"}
                    </span>
                  </div>
                </div>
              </div>

              {/* Layer 3 */}
              <div className="border border-[color:var(--sig-line)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="sig-mono text-[11.5px] font-semibold text-[color:var(--sig-fg)] flex items-start sm:items-center gap-1.5 min-w-0 break-all sm:break-normal">
                    <Terminal size={13} className="text-[color:var(--sig-warning)] shrink-0 mt-0.5 sm:mt-0" aria-hidden="true" />
                    <span>LAYER 03 // POSIX 墓碑状态 data/users/&#123;uid&#125;/.seed_knowledge_state/</span>
                  </span>
                  <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                    rag_vector.json
                  </span>
                </div>
                <pre className="sig-mono text-[12px] rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-3 overflow-x-auto text-[color:var(--sig-fg)]">
                  {builtinHidden
                    ? `[\n  "legacy_chunking_v1.md"\n]`
                    : `// 恢复后空集自动 unlink 删除 rag_vector.json（等同 []）`}
                </pre>
              </div>
            </div>

            {/* Effective Merged View */}
            <div className="lg:col-span-5 border border-[color:var(--sig-line-2)] rounded-[4px] bg-[color:var(--sig-bg)] p-4 md:p-5 flex flex-col justify-between gap-4">
              <div className="space-y-3.5">
                <div className="space-y-1">
                  <div className="sig-kicker text-[11px] text-[color:var(--sig-accent)]">
                    MERGED TENANT FAÇADE // topic_read_files() 生效视图
                  </div>
                  <h3 className="text-[15px] font-semibold text-[color:var(--sig-fg)]">
                    当前租户检索与出卡实际可见文档
                  </h3>
                  <p className="text-[12px] text-[color:var(--sig-dim)]">
                    BM25 <span className="sig-mono">SharedOverlayLexicalIndex</span> 与 Qdrant 检索在读取期动态排除被遮蔽与墓碑隐藏的内置分块，其他租户完全无感。
                  </p>
                </div>

                <div className="divide-y divide-[color:var(--sig-line)] border-y border-[color:var(--sig-line)]">
                  <div className="py-2.5 flex items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="sig-mono text-[12.5px] font-medium text-[color:var(--sig-fg)] break-all">
                        rag_vector/qdrant_tuning.md
                      </div>
                      <div className="text-[11px] text-[color:var(--sig-dim)]">
                        来自全局只读种子 · 零拷贝共享
                      </div>
                    </div>
                    <span className="sig-badge sig-badge-info sig-mono shrink-0">SEED</span>
                  </div>

                  <div className="py-2.5 flex items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="sig-mono text-[12.5px] font-medium text-[color:var(--sig-fg)] break-all">
                        rag_vector/rag_tuning.md
                      </div>
                      <div className="text-[11px] text-[color:var(--sig-dim)]">
                        来自租户 knowledge_overlay · 覆盖同名种子
                      </div>
                    </div>
                    <span className="sig-badge sig-badge-accent sig-mono shrink-0">OVERLAY</span>
                  </div>

                  {!builtinHidden ? (
                    <div className="py-2.5 flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="sig-mono text-[12.5px] font-medium text-[color:var(--sig-fg)] break-all">
                          rag_vector/legacy_chunking_v1.md
                        </div>
                        <div className="text-[11px] text-[color:var(--sig-dim)]">
                          来自全局只读种子 · 当前可见
                        </div>
                      </div>
                      <span className="sig-badge sig-badge-info sig-mono shrink-0">SEED</span>
                    </div>
                  ) : (
                    <div className="py-2.5 flex items-center justify-between gap-2 opacity-75">
                      <div className="min-w-0">
                        <div className="sig-mono text-[12.5px] line-through text-[color:var(--sig-dim)] break-all">
                          rag_vector/legacy_chunking_v1.md
                        </div>
                        <div className="text-[11px] text-[color:var(--sig-danger)]">
                          已被 POSIX Tombstone 软隐藏 · 不参与当前租户检索与出卡
                        </div>
                      </div>
                      <span className="sig-badge sig-badge-danger sig-mono shrink-0">HIDDEN</span>
                    </div>
                  )}

                  {gapSupplemented && (
                    <div className="py-2.5 flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="sig-mono text-[12.5px] font-medium text-[color:var(--sig-fg)] break-all">
                          resume_gaps/kafka_rebalance.md
                        </div>
                        <div className="text-[11px] text-[color:var(--sig-dim)]">
                          AI 补写落盘笔记 · 仅当前租户可见可编辑
                        </div>
                      </div>
                      <span className="sig-badge sig-badge-accent sig-mono shrink-0">GAP_NOTE</span>
                    </div>
                  )}
                </div>
              </div>

              <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] p-3 flex items-center justify-between gap-3">
                <div className="text-[11.5px] text-[color:var(--sig-dim)]">
                  生效文档数：
                  <span className="sig-mono font-semibold text-[color:var(--sig-fg)] ml-1">
                    {(builtinHidden ? 2 : 3) + (gapSupplemented ? 1 : 0)} 篇
                  </span>
                  （物理落盘零冗余复制）
                </div>
                <button
                  type="button"
                  onClick={() => setBuiltinHidden((v) => !v)}
                  className="sig-btn sig-mono text-[11.5px] py-1 px-2.5 shrink-0"
                >
                  {builtinHidden ? "恢复内置文档" : "软隐藏内置文档"}
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
