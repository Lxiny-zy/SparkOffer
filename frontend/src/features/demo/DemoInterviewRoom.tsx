import { useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Award,
  CheckCircle2,
  Cpu,
  Eye,
  EyeOff,
  GitBranch,
  Layers,
  Lock,
  MessageSquare,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Terminal,
} from "lucide-react";

/* ─────────────────────────────────────────────────────────────
   DemoInterviewRoom — /demo/interview LangGraph 实战模拟面试 & 5 类 Claim 压力追问展台
   - 脱敏示例快照 · 零后端调用
   - 严格遵循 sig Swiss-editorial × Terminal Blueprint 设计系统，适配亮/暗双模式
   ───────────────────────────────────────────────────────────── */

type InterviewPhaseId =
  | "greeting"
  | "self_intro"
  | "technical"
  | "project_deep_dive"
  | "reverse_qa"
  | "end";

type PhaseFilter = "all" | InterviewPhaseId;
type ArcFilter = "none" | "arc1" | "arc2";

interface PhaseNodeSpec {
  id: InterviewPhaseId;
  stepNum: string;
  label: string;
  turnCount: number;
  stateSummary: string;
  turnCtxPolicy: string;
}

interface InternalEvalAnnotation {
  score: string;
  shouldAdvance: boolean;
  nextPhase?: InterviewPhaseId;
  claimCategory?: string;
  riskSignal?: string;
  ladderStage: string;
  cacheTelemetry: string;
  reasoning: string;
  verdictBanner?: {
    tone: "stop-loss" | "sufficient";
    code: string;
    headline: string;
    detail: string;
  };
}

interface TranscriptTurn {
  id: string;
  turnLabel: string;
  phase: InterviewPhaseId;
  phaseBadge: string;
  arcId?: "arc1" | "arc2";
  arcHeader?: {
    arcTag: string;
    claimType: string;
    quotedClaim: string;
    riskBadge: string;
    riskTone: "warning" | "accent";
  };
  dynamicRagNotice?: string;
  interviewerText: string;
  candidateText?: string;
  evalAnnotation: InternalEvalAnnotation;
}

const PHASE_NODES: PhaseNodeSpec[] = [
  {
    id: "greeting",
    stepNum: "01",
    label: "greeting",
    turnCount: 1,
    stateSummary: "init_interview 构建并冻结 state[\"system_prompt\"]（简历 + 长期画像 + 6 个匹配种子领域）",
    turnCtxPolicy: "首轮 cache_write: 4,812 tokens · 建立面试纪律",
  },
  {
    id: "self_intro",
    stepNum: "02",
    label: "self_intro",
    turnCount: 1,
    stateSummary: "提取候选人自述中的可核验简历主张，按 5 类 Claim 与 6 类高风险信号排定深挖队列",
    turnCtxPolicy: "cache_read: 4,812 tokens（逐字节命中前缀缓存）",
  },
  {
    id: "technical",
    stepNum: "03",
    label: "technical",
    turnCount: 2,
    stateSummary: "按需动态检索底层并发与中间件考点（至少完成 count >= 2 问才评估流转），写入 phase_knowledge_contexts[\"technical\"]",
    turnCtxPolicy: "注入易失 turn_ctx SystemMessage（已清洗 XML / 评估伪标记）",
  },
  {
    id: "project_deep_dive",
    stepNum: "04",
    label: "project_deep_dive",
    turnCount: 4,
    stateSummary: "核心项目深挖双弧线：Arc 1（Metric 连续 2 轮无新证据自动止损）+ Arc 2（Technical/Ownership 1 题反事实收束）",
    turnCtxPolicy: "注入 phase_knowledge_contexts[\"project_deep_dive\"] · 严格执行止损契约",
  },
  {
    id: "reverse_qa",
    stepNum: "05",
    label: "reverse_qa",
    turnCount: 1,
    stateSummary: "反问环节考察工程问题意识，准备汇总 eval_history 进入终态检查点",
    turnCtxPolicy: "保持冻结前缀不变 · 校验阶段转换条件 should_advance=true",
  },
  {
    id: "end",
    stepNum: "06",
    label: "end",
    turnCount: 1,
    stateSummary: "SqliteSaver 写入 is_finished=true 检查点，移交受保护的 _persist_resume() 终态落库链路",
    turnCtxPolicy: "save_review 回退保护 + pending_memory_sync Outbox 入队",
  },
];

const TRANSCRIPT_TURNS: TranscriptTurn[] = [
  {
    id: "t-01",
    turnLabel: "TURN 01",
    phase: "greeting",
    phaseBadge: "greeting · 开场与前缀冻结",
    interviewerText:
      "你好，欢迎进入本次高级 AI Agent 后端模拟面试。我已经阅读了你的脱敏简历与历史训练画像，今天我们不背泛化概念定义，重点核验你在 FastAPI 异步运行时、Qdrant 混合检索以及持久化任务控制上的真实工程边界。请先用 90 秒介绍一下你最核心的一段项目职责。",
    evalAnnotation: {
      score: "— (开场建联)",
      shouldAdvance: true,
      nextPhase: "self_intro",
      ladderStage: "INIT // 冻结系统前缀与初始状态写入",
      cacheTelemetry: "state[\"system_prompt\"] frozen (4,812 tok, max_topics=6) → SqliteSaver ckpt #01",
      reasoning:
        "已完成简历锚点、历史高频薄弱点（检索指标口径）与 6 个已启用知识领域的静态前缀装配；后续轮次绝不改写 state[\"system_prompt\"] 一字，确保网关前缀缓存稳定命中。",
    },
  },
  {
    id: "t-02",
    turnLabel: "TURN 02",
    phase: "self_intro",
    phaseBadge: "self_intro · 自述与 Claim 采样",
    interviewerText: "请开始你的核心项目自述，重点讲清你亲自拍板落地的模块与量化收益。",
    candidateText:
      "我有两年多 Python 与 FastAPI 后端经验。最近半年独立负责了一套面向 2C2G 低资源部署的 AI 面试训练后端：检索侧通过 Qdrant 混合检索与重排把知识库召回率提升到了 98%；执行侧使用 FastAPI 异步包装模型调用，并设计了持久化 ai_runs 幂等租约来防止用户重复创建任务与超时 worker 迟到回写。",
    evalAnnotation: {
      score: "8 / 10",
      shouldAdvance: true,
      nextPhase: "technical",
      claimCategory: "采样队列：Technical + Metric + Ownership",
      riskSignal: "检出『孤立数字（98% 召回率）』与『待验失败路径（异步超时 / 租约过期）』",
      ladderStage: "ROUTING // 推进至 technical 先验 2 道运行时底座题，再入 project_deep_dive 打穿两处 Claim",
      cacheTelemetry: "prefix cache HIT (cache_read_tokens=4,812) · phase: self_intro → technical",
      reasoning:
        "候选人表达清晰且给出三处具体锚点：1) FastAPI 异步包装同步调用与中间件链路 → 放入 technical 阶段连验 2 题；2) 『召回率提升到 98%』无样本量与基线 → 列为 project_deep_dive 头号高风险 Metric Claim；3) 『ai_runs 幂等租约』→ 列为第二顺位 Ownership/Technical Claim。",
    },
  },
  {
    id: "t-03",
    turnLabel: "TURN 03",
    phase: "technical",
    phaseBadge: "technical · Q1/2 异步运行时底座",
    dynamicRagNotice:
      "动态检索命中 kb_seed_python_async :: asyncio.to_thread 超时槽位驻留 → 已清洗 XML 与 [EVAL] 标记后注入当轮易失 turn_ctx SystemMessage（state[\"system_prompt\"] 保持逐字节不变）",
    interviewerText:
      "我们先看底座技术细节（technical 第 1 问）：在 FastAPI 里用 asyncio.to_thread 配合 asyncio.wait_for 给同步 LlamaIndex 检索或厂商 SDK 加超时，当 wait_for 到点抛出 TimeoutError 并向前端返回超时后，线程池里的那个同步调用实际发生了什么？为什么高并发下依然会把 2C2G 进程拖垮，你在准入层是怎么防的？",
    candidateText:
      "这是个非常容易踩的坑：Python 标准线程不支持从外部安全强杀，asyncio.wait_for 超时只是取消了事件循环侧的等待 Future，底层 ThreadPoolExecutor 工作线程其实还在阻塞等待 socket 返回。如果并发信号量写在协程外层 finally 里一超时就释放，新请求会不断涌入把线程池彻底占满。所以我们在 ai_runtime.py 里把同步 SDK 并发槽位的释放绑定在线程函数真正退出的时机——等待者超时后槽位仍保持占用直至底层连接按 HTTP read timeout 返回，同时在进程/渠道/用户三级做硬准入快速拒单。",
    evalAnnotation: {
      score: "9 / 10",
      shouldAdvance: false,
      claimCategory: "Technical（异步并发与资源围栏）",
      ladderStage: "TECH Q1 VERIFIED // phase_question_count=1 < 2（route_after_answer 规定至少满 2 问才评估流转），继续 technical_q2",
      cacheTelemetry: "prefix cache HIT (4,812 tok) + volatile turn_ctx (618 tok) · ckpt #03 saved",
      reasoning:
        "准确答出『协程取消不终止底层 OS 线程』与『同步槽位须驻留至线程实际返回（slot retention）』两条关键不变量；因 technical 阶段需满足 count >= 2 门控，继续追问第 2 道 ASGI 中间件异常传播题。",
    },
  },
  {
    id: "t-03b",
    turnLabel: "TURN 04",
    phase: "technical",
    phaseBadge: "technical · Q2/2 ASGI 中间件与诊断号传播",
    interviewerText:
      "底座第 2 问（technical_q2）：你在 FastAPI 里挂载贯穿全链路的 X-Request-Id 与请求体限流时，为什么 CORSMiddleware、RequestContextMiddleware 和 RequestBodyLimitMiddleware 的注册顺序排错会导致跨域前端恰好看不到 500 或 413 报错里的诊断号？",
    candidateText:
      "因为 Starlette 中间件是洋葱嵌套：CORS 必须在 RequestContext 外层，否则 RequestContext 兜底生成的 500 JSON 响应经过内层直接返回时拿不到 CORS 响应头，浏览器会当场按跨域错误吞掉响应体；同时 RequestContext 又必须在 BodyLimit 外层，否则超大请求体触发 413 拒单时 request_id 还没来得及绑定到 contextvar。此外未捕获异常由 RequestContextMiddleware 自己兜底，而不是挂 @app.exception_handler(Exception)，避免被提到 ServerErrorMiddleware 层导致 contextvar 已解绑。",
    evalAnnotation: {
      score: "8 / 10",
      shouldAdvance: true,
      nextPhase: "project_deep_dive",
      claimCategory: "Technical（ASGI 洋葱栈与 ContextVar 生命周期）",
      ladderStage: "VERIFIED (count=2 >= 2) // route_after_answer 满足推进条件，进入 project_deep_dive",
      cacheTelemetry: "prefix cache HIT (4,812 tok) · phase: technical (count=2) → project_deep_dive",
      reasoning:
        "完整讲透 5 层中间件外→内约束与异常处理器提升陷阱，technical 阶段满 2 问且得分扎实，触发 Eval-driven advance 进入项目深挖。",
    },
  },
  {
    id: "t-04",
    turnLabel: "TURN 05",
    phase: "project_deep_dive",
    phaseBadge: "project_deep_dive · Arc 1 / L1",
    arcId: "arc1",
    arcHeader: {
      arcTag: "CLAIM GRILL ARC 01 // 连续无新证据止损演示",
      claimType: "Metric · 量化指标",
      quotedClaim: "“通过 Qdrant 混合检索把召回率提升到 98%”",
      riskBadge: "高风险信号：孤立数字 · 缺基线与样本口径",
      riskTone: "warning",
    },
    dynamicRagNotice:
      "动态检索命中 kb_seed_rag_eval :: 冻结评测 provenance 与 Wilson 95% 下界 → 注入易失 turn_ctx SystemMessage",
    interviewerText:
      "进入项目深挖。你简历和刚才自述都提到『通过 Qdrant 混合检索把召回率提升到 98%』。我们来锚定一下事实口径：这份评测集的样本量 n 是多少？上混合检索之前纯稠密向量的 baseline 是多少？命中判定是基于人工逐块标注的 IR 真值，还是关键词包含代理（keyword-proxy）？",
    candidateText:
      "当时我们主要是整理了几十道内部常见的技术面试题跑了个测试脚本。之前单用向量检索时，像一些具体的配置参数名或者错误码经常搜不准，印象里大概也就七八十左右；后来把 BM25 融合和重排加上去之后基本都能搜出来了，整体算下来差不多 98%。",
    evalAnnotation: {
      score: "6 / 10",
      shouldAdvance: false,
      claimCategory: "Metric（量化指标）",
      riskSignal: "孤立数字未消解（样本量仅答“几十道”、基线仅答“印象七八十”、未交代真值标注方式）",
      ladderStage: "L1 → L2 // 增量证据 Δ=0（连续无新证据计数 1 / 2），收窄范围核验 top-k 饱和与耗时",
      cacheTelemetry: "prefix cache HIT (4,812 tok) · phase_question_count=1",
      reasoning:
        "候选人未能给出精确分子分母、baseline 记录值与标注口径。按追问契约不直接否定，而是把问题收窄到具体脚本配置（top-k、小样本饱和置信下界与检索跳延迟代价）给第二次举证机会。",
    },
  },
  {
    id: "t-05",
    turnLabel: "TURN 06",
    phase: "project_deep_dive",
    phaseBadge: "project_deep_dive · Arc 1 / L2 → 止损",
    arcId: "arc1",
    interviewerText:
      "我们把颗粒度收窄到你的评测脚本输出：这个 98% 是在 top-k 等于几测出来的？几十条的小样本在 K ≥ 5 时点估计极易趋近饱和，你们有没有计算 Wilson 95% 置信下界（Wilson 95% lower bound）？另外加了双路召回和 Cross-Encoder 重排后，单次检索跳 P95 延迟增加了多少毫秒？",
    candidateText:
      "具体 top-k 设的是 5 还是 8 我现在记不太清了，当时跑完脚本主要看总命中百分比确实挺高就写上了，没有单独算过置信下界；延迟方面平时自己测体感还挺快的，没有专门统计重排前后的毫秒差值。",
    evalAnnotation: {
      score: "5 / 10",
      shouldAdvance: false,
      claimCategory: "Metric（量化指标）",
      riskSignal: "连续第 2 轮无新事实 / 无新数据 / 无新机制输出",
      ladderStage: "STOP-LOSS // 达到连续 2 轮无新证据阈值 → 立即停止追问该 Claim 并切换考点",
      cacheTelemetry: "prefix cache HIT (4,812 tok) · 记录薄弱点 wp_rag_metric_provenance",
      reasoning:
        "候选人连续两轮复述模糊体感，确认其尚未掌握冻结评测集的样本边界、Wilson 置信下界与重排延迟折中。严禁继续车轮战拷问拖垮整场节奏：将该 Claim 归档为『待核实』，平滑切入下一独立模块（ai_runs 幂等租约）。",
      verdictBanner: {
        tone: "stop-loss",
        code: "STOP-LOSS TRIGGERED // 连续 2 轮无新证据",
        headline: "已标记该 Metric Claim 为「待核实」，停止无效车轮战并平滑切入下一考点",
        detail:
          "契约动作：不再围绕 98% 召回率追问第 3 轮；将『检索评测基线、top-k 与 Wilson 95% 置信下界缺失』附带 Turn 05–06 原文证据记入复盘报告，复盘时提供补事实 / 降表述强度诚实路径。",
      },
    },
  },
  {
    id: "t-06",
    turnLabel: "TURN 07",
    phase: "project_deep_dive",
    phaseBadge: "project_deep_dive · Arc 2 / L1–L2",
    arcId: "arc2",
    arcHeader: {
      arcTag: "CLAIM GRILL ARC 02 // 证据充分 · 单题反事实收束演示",
      claimType: "Technical / Ownership · 技术实现与个人边界",
      quotedClaim: "“设计持久化 ai_runs 幂等租约防止重复创建与迟到回写”",
      riskBadge: "核验焦点：唯一键 + lease_token 单事务写围栏 + 个人设计归属",
      riskTone: "accent",
    },
    interviewerText:
      "明白，检索评测指标的基线口径我先记为待核实，复盘时建议回查评测脚本与报告。我们切到你独立设计的另一个模块：『设计持久化 ai_runs 幂等租约防止重复创建与迟到回写』。请讲清楚：表上的唯一幂等键怎么建？lease_token 在哪一步校验？怎么保证会话创建和结果落库不会出现半成功状态？",
    candidateText:
      "这部分表结构和状态机是我独立写完并补齐并发契约测试的。前端发起准备请求时生成幂等 request_key（或绑定助手侧 action_id），SQLite 的 ai_runs 表在 (user_id, request_key) 上建唯一索引拦截重复点击；worker 认领任务时递增 attempt 并签发不可复用的随机 lease_token。最关键的是终态回写：worker 必须在一个单 SQLite WAL 写事务里同时核对 run_id、attempt 和当前有效 lease_token，只有三者完全匹配才原子写入冻结题组 SHA-256、创建或关联 session_id 并把状态置为 succeeded。如果中途被新一代重试接管，旧 worker 事务受条件更新围栏拦截影响行数为 0，迟到数据直接丢弃。",
    evalAnnotation: {
      score: "9 / 10",
      shouldAdvance: false,
      claimCategory: "Technical / Ownership（技术实现与归属权）",
      ladderStage: "L2 → L3 // 证据充分！按契约仅补 1 个反事实极端边界题完成收束",
      cacheTelemetry: "prefix cache HIT (4,812 tok) · phase_question_count=3",
      reasoning:
        "候选人一次性给出了精确的唯一键元组 (user_id, request_key)、代际号 attempt、随机 lease_token 以及单 SQLite 事务条件更新围栏，个人拍板与实现证据极其扎实。按契约绝不拖泥带水，仅追加 1 道跨外部网关计费边界的反事实题验证架构诚实度。",
      verdictBanner: {
        tone: "sufficient",
        code: "EVIDENCE SUFFICIENT // 证据充分 → 仅补 1 个反事实边界题收束",
        headline: "核心机制与个人归属核验通过，不搞疲劳拉锯，仅追加 1 道外部计费反事实题收尾",
        detail:
          "契约动作：正向与并发接管机制已自洽，用 1 个极端时序问题（租约过期瞬间上游商业 LLM 恰好扣费返回）检验候选人是否诚实理解单机事务围栏的能力上限。",
      },
    },
  },
  {
    id: "t-07",
    turnLabel: "TURN 08",
    phase: "project_deep_dive",
    phaseBadge: "project_deep_dive · Arc 2 / L3 反事实收束",
    arcId: "arc2",
    interviewerText:
      "机制非常清晰。针对这个模块我只追问最后 1 个反事实边界题：如果某个 worker 执行极慢导致本地租约刚好过期、新重试 attempt 已经接管了，但旧 worker 发往外部商业大模型网关的 HTTP 请求其实已经在远端完成推演并扣费返回了，你的系统怎么处理？你能承诺模型调用也是 exactly-once 吗？",
    candidateText:
      "不能承诺外部大模型调用和扣费是 exactly-once，这一点我们在文档和设计上刻意划清了诚实边界：本地 lease_token 本质上是数据库持久化层的写围栏（local write fence），不可能跟第三方 LLM HTTP 网关做跨网络两阶段提交。如果上游已经推理返回，我们的 llm_usage_store 记账包装在结果返回点仍然会如实把这笔已发生的 Token 消耗落入成本账本，不掩盖真实开销；紧接着业务层尝试提交题组时，lease_token 校验失败会挡住过期业务结果，确保用户工作台和会话表绝对干净、不产生双份会话或脏覆盖。此外我们把租约有效窗口与共享 AI_TASK_TIMEOUT_SECONDS（600s）对齐，正常慢请求不会随意被抢占，只在进程崩溃或硬超时后才触发接管。",
    evalAnnotation: {
      score: "9 / 10",
      shouldAdvance: true,
      nextPhase: "reverse_qa",
      claimCategory: "Architecture（架构权衡与诚实边界）",
      ladderStage: "ARC CLOSED // 反事实边界满分开合，结束 project_deep_dive 推进至 reverse_qa",
      cacheTelemetry: "prefix cache HIT (4,812 tok) · phase: project_deep_dive → reverse_qa",
      reasoning:
        "非常成熟的工程回答：不吹嘘“分布式精确一次”，清晰拆开『业务状态本地写围栏强一致』与『外部网关已发生 Token 真实记账（llm_usage_store）』两条职责线，并补充了 600s 超时对齐降撞车策略。项目深挖阶段圆满收束。",
    },
  },
  {
    id: "t-08",
    turnLabel: "TURN 09",
    phase: "reverse_qa",
    phaseBadge: "reverse_qa · 候选人反问",
    interviewerText:
      "核心技术和项目深挖部分我们考察完了。接下来是反问环节，关于我们团队的 Agent 运行时或检索评测工程实践，你有什么想了解的？",
    candidateText:
      "我想请教一个评测落地的取舍问题：我们在项目里把零 LLM 开销的在线嵌入健康度指标和带真值的离线冻结评测严格拆成了两套标尺；在你们更大规模的生产线上，是怎么在不明显增加在线请求延迟与 Token 成本的前提下，及时捕捉长尾 Bad Case 回流到离线回归集里的？",
    evalAnnotation: {
      score: "8 / 10",
      shouldAdvance: true,
      nextPhase: "end",
      ladderStage: "WRAP-UP // 反问聚焦线上可观测与离线评测回流闭环，推进至 end 终态节点",
      cacheTelemetry: "prefix cache HIT (4,812 tok) · phase: reverse_qa → end",
      reasoning:
        "反问紧密结合生产成本约束与质量闭环，体现出真实的线上维护视角。回答其异步采样回流机制后即可结束会话并触发终态持久化。",
    },
  },
  {
    id: "t-09",
    turnLabel: "TURN 10",
    phase: "end",
    phaseBadge: "end · 终态落库与 Outbox 同步",
    interviewerText:
      "很好的问题——线上我们同样不在关键路径跑同步 LLM Judge，而是靠用户显式负反馈信号、空召回/低重排分触发异步低采样率入队，脱敏人工复核后再合入版本化 Golden Set。今天的模拟面试到此结束，系统正在为你固化复盘报告并异步更新长期能力画像。",
    evalAnnotation: {
      score: "总评 7.8 / 10",
      shouldAdvance: false,
      ladderStage: "TERMINAL // SqliteSaver 写入终态检查点 → 触发受保护的 _persist_resume()",
      cacheTelemetry: "9/9 后续轮次命中网关前缀缓存 · pending_memory_sync Outbox 已入队",
      reasoning:
        "会话进入 InterviewPhase.END：即使客户端此刻关闭页面，_persist_resume() 仍受屏蔽保护完成复盘落库；若二阶段画像 LLM 合并异常，自动回退执行 save_review 保住完整复盘与得分，长期向量记忆由 pending_memory_sync 崩溃安全异步同步。",
    },
  },
];

const FIVE_CLAIM_CONTRACTS: {
  code: string;
  label: string;
  resumePattern: string;
  verifyFocus: string;
}[] = [
  {
    code: "01 · Ownership",
    label: "归属权",
    resumePattern: "“主导设计 / 独立负责 / 推进核心重构”",
    verifyFocus: "哪块表结构、协议或核心代码由你亲自拍板落地？方案评审谁把关，线上故障谁排障？",
  },
  {
    code: "02 · Metric",
    label: "量化指标",
    resumePattern: "“召回率 98% / P99 降 40% / QPS 翻倍”",
    verifyFocus: "优化前基线绝对值、样本量 n、测量环境、K 饱和置信下界（Wilson 95%）与分子分母口径？",
  },
  {
    code: "03 · Technical",
    label: "技术实现",
    resumePattern: "“混合检索 / 幂等租约 / 异步并发准入”",
    verifyFocus: "核心数据结构与关键阈值参数是什么？并发竞争、协程超时线程驻留与脏回写怎么防？",
  },
  {
    code: "04 · Architecture",
    label: "架构权衡",
    resumePattern: "“双存储引擎 / Copy-on-Write / 本地写围栏”",
    verifyFocus: "当时放弃了哪些备选方案？当前方案付出了什么一致性、延迟或非 exactly-once 代价？",
  },
  {
    code: "05 · Result",
    label: "业务结果",
    resumePattern: "“生产稳定运行 / 零故障支撑核心链路”",
    verifyFocus: "属于真实生产流量还是离线原型验证？上线后踩过哪些反例、降级或遗留限制？",
  },
];

const SIX_HIGH_RISK_SIGNALS: { index: string; name: string; cue: string }[] = [
  { index: "S1", name: "大词空泛", cue: "密集出现“高并发/端到端深度重构”，却无机器规格与流量前提" },
  { index: "S2", name: "孤立数字", cue: "只报 98% 或提升比例，缺基线绝对值、样本量 n 与置信区间" },
  { index: "S3", name: "归属模糊", cue: "写“参与核心研发”，却把整条团队产线总指标挂在个人名下" },
  { index: "S4", name: "无代价选型", cue: "只夸引入重排/缓存的收益，答不出额外延迟与失效一致性成本" },
  { index: "S5", name: "只谈正向路径", cue: "只讲理想主流程，缺少超时槽位占用、断连与重试幂等边界" },
  { index: "S6", name: "历史反复失分", cue: "跨会话画像显示同一考点 times_seen ≥ 2 反复卡壳或临场改口" },
];

const THREE_HONEST_EXITS: {
  tag: "补事实" | "补知识" | "降表述强度";
  badgeClass: string;
  when: string;
  action: string;
}[] = [
  {
    tag: "补事实",
    badgeClass: "sig-badge-info",
    when: "工作确实亲手做过，但现场被问懵忘掉基线或参数细节",
    action:
      "回查代码库 PR、backend/eval/reports/baseline.json、监控与提交记录，把样本量 n=55、Hit@8=98.2% 与 Wilson 95% 下界 90.4% 补实后再复练。",
  },
  {
    tag: "补知识",
    badgeClass: "sig-badge-accent",
    when: "实际调过框架/组件，但底层并发或数学机理尚未吃透",
    action:
      "调用知识库检索核对原文原理，或转入 /knowledge-training 补齐聚合知识卡片与 topic_drill 专项训练。",
  },
  {
    tag: "降表述强度",
    badgeClass: "sig-badge-warning",
    when: "真实落地阶段或个人参与度低于简历上的满格措辞",
    action:
      "交接 resume-evidence-audit 主动诚实降级（如将“生产召回率 98%”改为“55 条离线冻结评测集验证 Hit@8 98.2%”），杜绝现场被追问反杀。",
  },
];

export default function DemoInterviewRoom() {
  const [phaseFilter, setPhaseFilter] = useState<PhaseFilter>("all");
  const [arcFilter, setArcFilter] = useState<ArcFilter>("none");
  const [showEval, setShowEval] = useState<boolean>(true);

  const handleSelectPhase = (phaseId: InterviewPhaseId) => {
    setArcFilter("none");
    setPhaseFilter((prev) => (prev === phaseId ? "all" : phaseId));
  };

  const handleSelectArc = (nextArc: ArcFilter) => {
    if (arcFilter === nextArc) {
      setArcFilter("none");
      setPhaseFilter("all");
      return;
    }
    setArcFilter(nextArc);
    setPhaseFilter("project_deep_dive");
  };

  const visibleTurns = TRANSCRIPT_TURNS.filter((turn) => {
    if (arcFilter !== "none") {
      return turn.arcId === arcFilter;
    }
    if (phaseFilter === "all") return true;
    return turn.phase === phaseFilter;
  });

  const activePhaseSpec =
    phaseFilter === "all" ? null : PHASE_NODES.find((node) => node.id === phaseFilter) ?? null;

  return (
    <div className="w-full max-w-[1160px] mx-auto px-4 sm:px-8 pt-6 md:pt-8 pb-4 space-y-8 text-[color:var(--sig-fg)]">
      {/* ── 1. Top Header Strip ── */}
      <header className="sig-card p-5 sm:p-6 md:p-7 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className="status-dot shrink-0"
              style={{ background: "var(--sig-accent)" }}
              aria-hidden="true"
            />
            <span className="sig-kicker">
              DEMO / LANGGRAPH INTERVIEW · 脱敏示例快照 · 零后端调用
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="sig-badge sig-mono">SqliteSaver · data/checkpoints.db</span>
            <span className="sig-badge sig-badge-success sig-mono">
              <Lock size={10} aria-hidden="true" />
              system_prompt 冻结 · 前缀缓存 9/9 命中
            </span>
          </div>
        </div>

        <div className="space-y-2">
          <h1 className="sig-display text-2xl sm:text-3xl md:text-[32px] leading-[1.15] tracking-[-0.025em] text-[color:var(--sig-fg)]">
            实战模拟场：LangGraph 状态机与 5 类简历 Claim 压力追问
          </h1>
          <p className="text-[13.5px] leading-relaxed text-[color:var(--sig-dim)] max-w-4xl">
            完整还原一场高级 AI Agent 后端简历深挖模拟面试：点击上方 5 个交互阶段（6 枚举态，含终态 end）节点可筛选对应轮次，打开内部{" "}
            <code className="sig-mono text-[12px] text-[color:var(--sig-fg)]">[EVAL]</code>{" "}
            推理图层可检视面试官如何在指标口径模糊时触发「连续 2 轮无新证据自动止损」，又如何在证据充分时「仅补 1 道反事实边界题收束」。
          </p>
        </div>
      </header>

      {/* ── 2. LangGraph StateGraph 6-Enum Interactive Phase Bar ── */}
      <section aria-labelledby="stategraph-heading" className="sig-card p-5 sm:p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <GitBranch size={16} className="text-[color:var(--sig-accent)] shrink-0" aria-hidden="true" />
            <h2
              id="stategraph-heading"
              className="text-[15px] sm:text-base font-semibold text-[color:var(--sig-fg)]"
            >
              LangGraph <code className="sig-mono text-[14px]">StateGraph</code> 5 个交互阶段（6 枚举态，含终态 end · 点击过滤）
            </h2>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              aria-pressed={phaseFilter === "all" && arcFilter === "none"}
              onClick={() => {
                setPhaseFilter("all");
                setArcFilter("none");
              }}
              className={`sig-btn sig-mono text-[11.5px] py-1.5 px-3 ${
                phaseFilter === "all" && arcFilter === "none" ? "sig-btn-accent" : ""
              }`}
            >
              全部阶段 ({TRANSCRIPT_TURNS.length} 轮)
            </button>
          </div>
        </div>

        {/* 6-Enum Stepper */}
        <div
          className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5"
          role="group"
          aria-label="InterviewPhase 六阶段状态机节点"
        >
          {PHASE_NODES.map((node, index) => {
            const isSelected = phaseFilter === node.id;
            return (
              <button
                key={node.id}
                type="button"
                aria-pressed={isSelected}
                onClick={() => handleSelectPhase(node.id)}
                className="relative text-left rounded-[5px] border p-3 transition-all cursor-pointer flex flex-col justify-between gap-2"
                style={{
                  borderColor: isSelected ? "var(--sig-accent)" : "var(--sig-line-2)",
                  background: isSelected
                    ? "color-mix(in srgb, var(--sig-accent) 10%, var(--sig-surface))"
                    : "var(--sig-bg)",
                }}
              >
                <div className="flex items-center justify-between gap-1">
                  <span
                    className="sig-mono text-[10.5px] font-bold"
                    style={{ color: isSelected ? "var(--sig-accent)" : "var(--sig-faint)" }}
                  >
                    {node.stepNum}
                  </span>
                  <span className="sig-mono text-[10.5px] text-[color:var(--sig-dim)]">
                    {node.turnCount} 轮
                  </span>
                </div>
                <div className="flex items-center justify-between gap-1">
                  <span className="sig-mono text-[12px] font-semibold text-[color:var(--sig-fg)] truncate">
                    {node.label}
                  </span>
                  {index < PHASE_NODES.length - 1 && (
                    <ArrowRight
                      size={12}
                      className="text-[color:var(--sig-faint)] hidden lg:inline shrink-0"
                      aria-hidden="true"
                    />
                  )}
                </div>
              </button>
            );
          })}
        </div>

        {/* Selected Phase Node State Readout */}
        {activePhaseSpec && (
          <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-3.5 flex flex-col md:flex-row md:items-center justify-between gap-2.5">
            <div className="space-y-0.5">
              <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                NODE STATE // InterviewPhase.{activePhaseSpec.label.toUpperCase()}
              </div>
              <p className="text-[12.5px] text-[color:var(--sig-fg)]">
                {activePhaseSpec.stateSummary}
              </p>
            </div>
            <span className="sig-badge sig-mono self-start md:self-center shrink-0">
              {activePhaseSpec.turnCtxPolicy}
            </span>
          </div>
        )}

        {/* Mandatory Architecture Callout */}
        <div
          className="rounded-[4px] border p-3.5 flex items-start gap-3"
          style={{
            borderColor: "color-mix(in srgb, var(--sig-accent) 38%, transparent)",
            background: "color-mix(in srgb, var(--sig-accent) 6%, var(--sig-bg))",
          }}
        >
          <Cpu size={16} className="text-[color:var(--sig-accent)] shrink-0 mt-0.5" aria-hidden="true" />
          <p className="text-[12.5px] leading-relaxed text-[color:var(--sig-fg)]">
            仅简历模拟面试使用 LangGraph <code className="sig-mono text-[11.5px]">StateGraph</code>（
            <code className="sig-mono text-[11.5px]">SqliteSaver</code> 持久化至{" "}
            <code className="sig-mono text-[11.5px]">data/checkpoints.db</code>）；跨轮冻结{" "}
            <code className="sig-mono text-[11.5px]">state[&quot;system_prompt&quot;]</code>{" "}
            逐字节一致以命中网关前缀缓存，动态检索注入易失{" "}
            <code className="sig-mono text-[11.5px]">turn_ctx</code>{" "}
            <code className="sig-mono text-[11.5px]">SystemMessage</code> 并做 XML/评估标记清洗。
          </p>
        </div>
      </section>

      {/* ── 3. Main Workspace Grid: Left Multi-Turn Transcript (8 cols) + Right Contract & Summary Sidebar (4 cols) ── */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-6 items-start">
        {/* Left Column: Multi-Turn Transcript + Toggleable [EVAL] */}
        <section
          aria-labelledby="transcript-heading"
          className="xl:col-span-8 sig-card overflow-hidden"
        >
          {/* Transcript Toolbar */}
          <div className="px-5 py-4 bg-[color:var(--sig-surface-2)] border-b border-[color:var(--sig-line)] space-y-3">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div className="flex items-center gap-2">
                <MessageSquare
                  size={16}
                  className="text-[color:var(--sig-accent)] shrink-0"
                  aria-hidden="true"
                />
                <h2 id="transcript-heading" className="text-[15px] font-semibold text-[color:var(--sig-fg)]">
                  多轮实战逐字稿（共展示 {visibleTurns.length} / {TRANSCRIPT_TURNS.length} 轮）
                </h2>
              </div>

              {/* Mandatory Toggle Button (default true) */}
              <button
                type="button"
                aria-pressed={showEval}
                onClick={() => setShowEval((v) => !v)}
                className={`sig-btn sig-mono text-[12px] w-full sm:w-auto justify-center whitespace-normal h-auto py-2 ${
                  showEval ? "sig-btn-accent" : ""
                }`}
              >
                {showEval ? (
                  <Eye size={14} aria-hidden="true" />
                ) : (
                  <EyeOff size={14} aria-hidden="true" />
                )}
                显示面试官内部 EVAL 推理与策略
              </button>
            </div>

            {/* Quick Spotlight Arcs */}
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                快速聚焦深挖弧线：
              </span>
              <button
                type="button"
                aria-pressed={arcFilter === "arc1"}
                onClick={() => handleSelectArc("arc1")}
                className="sig-mono text-[11px] px-2.5 py-1 rounded-[3px] border transition-colors cursor-pointer inline-flex items-center gap-1.5"
                style={{
                  borderColor:
                    arcFilter === "arc1" ? "var(--sig-warning)" : "var(--sig-line-2)",
                  background:
                    arcFilter === "arc1"
                      ? "color-mix(in srgb, var(--sig-warning) 12%, transparent)"
                      : "var(--sig-surface)",
                  color: arcFilter === "arc1" ? "var(--sig-warning)" : "var(--sig-fg)",
                }}
              >
                <Sparkles size={11} aria-hidden="true" />
                Arc 1 · Metric 连续 2 轮止损
              </button>
              <button
                type="button"
                aria-pressed={arcFilter === "arc2"}
                onClick={() => handleSelectArc("arc2")}
                className="sig-mono text-[11px] px-2.5 py-1 rounded-[3px] border transition-colors cursor-pointer inline-flex items-center gap-1.5"
                style={{
                  borderColor:
                    arcFilter === "arc2" ? "var(--sig-accent)" : "var(--sig-line-2)",
                  background:
                    arcFilter === "arc2"
                      ? "color-mix(in srgb, var(--sig-accent) 12%, transparent)"
                      : "var(--sig-surface)",
                  color: arcFilter === "arc2" ? "var(--sig-accent)" : "var(--sig-fg)",
                }}
              >
                <Sparkles size={11} aria-hidden="true" />
                Arc 2 · Technical/Ownership 反事实收束
              </button>
              {(phaseFilter !== "all" || arcFilter !== "none") && (
                <button
                  type="button"
                  onClick={() => {
                    setPhaseFilter("all");
                    setArcFilter("none");
                  }}
                  className="sig-mono text-[11px] px-2 py-1 text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)] underline cursor-pointer"
                >
                  重置过滤
                </button>
              )}
            </div>
          </div>

          {/* Transcript Turns List */}
          <div className="p-5 space-y-5">
            {visibleTurns.map((turn) => (
              <article key={turn.id} className="space-y-3">
                {/* Optional Claim Grill Arc Header Banner */}
                {turn.arcHeader && (
                  <div
                    className="rounded-[5px] border p-4 space-y-2"
                    style={{
                      borderColor:
                        turn.arcHeader.riskTone === "warning"
                          ? "color-mix(in srgb, var(--sig-warning) 48%, transparent)"
                          : "color-mix(in srgb, var(--sig-accent) 48%, transparent)",
                      background:
                        turn.arcHeader.riskTone === "warning"
                          ? "color-mix(in srgb, var(--sig-warning) 7%, var(--sig-bg))"
                          : "color-mix(in srgb, var(--sig-accent) 7%, var(--sig-bg))",
                    }}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span
                        className="sig-mono text-[11px] font-bold uppercase tracking-[0.1em]"
                        style={{
                          color:
                            turn.arcHeader.riskTone === "warning"
                              ? "var(--sig-warning)"
                              : "var(--sig-accent)",
                        }}
                      >
                        {turn.arcHeader.arcTag}
                      </span>
                      <span
                        className={`sig-badge sig-mono ${
                          turn.arcHeader.riskTone === "warning"
                            ? "sig-badge-warning"
                            : "sig-badge-accent"
                        }`}
                      >
                        {turn.arcHeader.riskBadge}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-baseline gap-2">
                      <span className="sig-badge sig-mono">{turn.arcHeader.claimType}</span>
                      <span className="text-[14px] font-semibold text-[color:var(--sig-fg)]">
                        抽查简历原句：{turn.arcHeader.quotedClaim}
                      </span>
                    </div>
                  </div>
                )}

                {/* Turn Card */}
                <div className="rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-4 space-y-3.5">
                  {/* Turn Header & Phase Badge */}
                  <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-[color:var(--sig-line)]">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="sig-mono text-[11.5px] font-bold text-[color:var(--sig-accent)]">
                        {turn.turnLabel}
                      </span>
                      <span className="sig-badge sig-mono">{turn.phaseBadge}</span>
                    </div>
                    <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                      phase=&quot;{turn.phase}&quot;
                    </span>
                  </div>

                  {/* Volatile turn_ctx Dynamic RAG Injection Notice */}
                  {turn.dynamicRagNotice && (
                    <div className="rounded-[3px] border border-dashed border-[color:var(--sig-line-2)] bg-[color:var(--sig-surface)] px-3 py-2 text-[11.5px] sig-mono text-[color:var(--sig-dim)]">
                      [turn_ctx 注入] {turn.dynamicRagNotice}
                    </div>
                  )}

                  {/* Interviewer Utterance */}
                  <div className="space-y-1">
                    <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-dim)]">
                      [INTERVIEWER // 面试官提问]
                    </div>
                    <p className="text-[13.5px] leading-relaxed text-[color:var(--sig-fg)]">
                      {turn.interviewerText}
                    </p>
                  </div>

                  {/* Candidate Utterance */}
                  {turn.candidateText && (
                    <div className="pl-3.5 border-l-2 border-[color:var(--sig-accent)] space-y-1">
                      <div className="sig-mono text-[11px] font-semibold text-[color:var(--sig-accent)]">
                        [CANDIDATE // 候选人作答（脱敏）]
                      </div>
                      <p className="text-[13px] leading-relaxed text-[color:var(--sig-fg)]">
                        {turn.candidateText}
                      </p>
                    </div>
                  )}

                  {/* Toggleable Internal [EVAL] Diagnostic State */}
                  {showEval && (
                    <div className="rounded-[4px] border border-[color:var(--sig-line-2)] bg-[color:var(--sig-surface)] p-3.5 space-y-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 sig-mono text-[11px] font-bold text-[color:var(--sig-accent)]">
                          <Terminal size={12} aria-hidden="true" />
                          [EVAL] 面试官内部隐藏诊断状态（对候选人不可见）
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="sig-badge sig-mono">
                            score: {turn.evalAnnotation.score}
                          </span>
                          <span
                            className={`sig-badge sig-mono ${
                              turn.evalAnnotation.shouldAdvance
                                ? "sig-badge-success"
                                : "sig-badge-info"
                            }`}
                          >
                            should_advance: {String(turn.evalAnnotation.shouldAdvance)}
                            {turn.evalAnnotation.nextPhase
                              ? ` → ${turn.evalAnnotation.nextPhase}`
                              : ""}
                          </span>
                        </div>
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11.5px] sig-mono">
                        <div className="text-[color:var(--sig-dim)]">
                          策略阶梯:{" "}
                          <span className="text-[color:var(--sig-fg)]">
                            {turn.evalAnnotation.ladderStage}
                          </span>
                        </div>
                        <div className="text-[color:var(--sig-dim)]">
                          前缀缓存:{" "}
                          <span className="text-[color:var(--sig-fg)]">
                            {turn.evalAnnotation.cacheTelemetry}
                          </span>
                        </div>
                        {turn.evalAnnotation.claimCategory && (
                          <div className="text-[color:var(--sig-dim)]">
                            核验类别:{" "}
                            <span className="text-[color:var(--sig-fg)]">
                              {turn.evalAnnotation.claimCategory}
                            </span>
                          </div>
                        )}
                        {turn.evalAnnotation.riskSignal && (
                          <div className="text-[color:var(--sig-dim)]">
                            风险信号:{" "}
                            <span className="text-[color:var(--sig-warning)]">
                              {turn.evalAnnotation.riskSignal}
                            </span>
                          </div>
                        )}
                      </div>

                      <p className="text-[12px] leading-relaxed text-[color:var(--sig-dim)] pt-1 border-t border-[color:var(--sig-line)]">
                        {turn.evalAnnotation.reasoning}
                      </p>

                      {/* Stop-Loss or Evidence-Sufficient Special Verdict Banner */}
                      {turn.evalAnnotation.verdictBanner && (
                        <div
                          className="rounded-[4px] border p-3 space-y-1.5"
                          style={{
                            borderColor:
                              turn.evalAnnotation.verdictBanner.tone === "stop-loss"
                                ? "color-mix(in srgb, var(--sig-warning) 55%, transparent)"
                                : "color-mix(in srgb, var(--sig-success) 50%, transparent)",
                            background:
                              turn.evalAnnotation.verdictBanner.tone === "stop-loss"
                                ? "color-mix(in srgb, var(--sig-warning) 10%, var(--sig-bg))"
                                : "color-mix(in srgb, var(--sig-success) 10%, var(--sig-bg))",
                          }}
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <span
                              className={`sig-badge sig-mono ${
                                turn.evalAnnotation.verdictBanner.tone === "stop-loss"
                                  ? "sig-badge-warning"
                                  : "sig-badge-success"
                              }`}
                            >
                              {turn.evalAnnotation.verdictBanner.tone === "stop-loss" ? (
                                <AlertTriangle size={11} aria-hidden="true" />
                              ) : (
                                <CheckCircle2 size={11} aria-hidden="true" />
                              )}
                              {turn.evalAnnotation.verdictBanner.code}
                            </span>
                          </div>
                          <div className="text-[12.5px] font-semibold text-[color:var(--sig-fg)]">
                            {turn.evalAnnotation.verdictBanner.headline}
                          </div>
                          <p className="text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                            {turn.evalAnnotation.verdictBanner.detail}
                          </p>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              </article>
            ))}
          </div>
        </section>

        {/* Right / Bottom Sidebar Cards (4 cols on xl) */}
        <aside className="xl:col-span-4 space-y-5">
          {/* Card 1: 本场面试终态评估摘要 */}
          <section aria-labelledby="terminal-summary-heading" className="sig-card p-5 space-y-4">
            <div className="flex items-center justify-between gap-2 pb-3 border-b border-[color:var(--sig-line)]">
              <div className="flex items-center gap-2">
                <Award size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
                <h2
                  id="terminal-summary-heading"
                  className="text-[14.5px] font-semibold text-[color:var(--sig-fg)]"
                >
                  本场面试终态评估摘要
                </h2>
              </div>
              <span className="sig-badge sig-badge-accent sig-mono">FINAL REVIEW</span>
            </div>

            {/* Score Display */}
            <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-4 flex items-baseline justify-between gap-3">
              <div>
                <div className="sig-mono text-[10.5px] uppercase tracking-[0.12em] text-[color:var(--sig-dim)]">
                  OVERALL SCORE // 综合得分
                </div>
                <div className="mt-1 text-[12px] text-[color:var(--sig-dim)]">
                  技术与架构诚实度优秀，指标口径失分
                </div>
              </div>
              <div className="sig-stat text-3xl text-[color:var(--sig-accent)]">
                7.8 <span className="text-sm font-normal text-[color:var(--sig-dim)]">/ 10</span>
              </div>
            </div>

            {/* Strengths */}
            <div className="space-y-2">
              <div className="sig-mono text-[11px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-success)]">
                STRENGTHS // 已核验亮点（带轮次引用）
              </div>
              <ul className="space-y-2 text-[12px] leading-relaxed text-[color:var(--sig-fg)]">
                <li className="rounded-[3px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2.5">
                  <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-success)] mr-1.5">
                    [Turn 03–04]
                  </span>
                  精准剖析 <code className="sig-mono text-[11px]">asyncio.to_thread</code> 超时槽位持续占用与 5 层 ASGI 中间件洋葱顺序边界。
                </li>
                <li className="rounded-[3px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2.5">
                  <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-success)] mr-1.5">
                    [Turn 07–08]
                  </span>
                  清晰讲透 <code className="sig-mono text-[11px]">ai_runs</code> 唯一键 +{" "}
                  <code className="sig-mono text-[11px]">lease_token</code> 单 SQLite 事务写围栏，并诚实区分上游 LLM 计费非{" "}
                  <code className="sig-mono text-[11px]">exactly-once</code>。
                </li>
              </ul>
            </div>

            {/* Exposed Weak Points */}
            <div className="space-y-2">
              <div className="sig-mono text-[11px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-warning)]">
                EXPOSED WEAK POINTS // 暴露短板与止损归档
              </div>
              <div className="rounded-[3px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2.5 space-y-1.5 text-[12px] leading-relaxed">
                <div className="flex flex-wrap items-center justify-between gap-1">
                  <span className="sig-mono text-[11px] font-semibold text-[color:var(--sig-warning)]">
                    [Turn 05–06 · Arc 1 触发 2 轮止损]
                  </span>
                  <span className="sig-badge sig-badge-warning sig-mono">待核实</span>
                </div>
                <p className="text-[color:var(--sig-fg)]">
                  检索指标 Claim「召回率 98%」缺少样本量 <code className="sig-mono">n</code>、优化前基线、
                  <code className="sig-mono">top-k</code> 及 Wilson 95% 置信下界；已按精确轮次证据记入长期薄弱点（支持用户发起证据质疑且不篡改原始模型评分）。
                </p>
              </div>
            </div>

            {/* _persist_resume Fallback & pending_memory_sync Outbox */}
            <div className="pt-3 border-t border-[color:var(--sig-line)] space-y-2.5">
              <div className="sig-mono text-[10.5px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-dim)]">
                TERMINAL PERSISTENCE GUARANTEES // 终态持久化保障
              </div>
              <div className="flex flex-wrap gap-1.5">
                <span className="sig-badge sig-badge-info sig-mono">
                  <ShieldCheck size={11} aria-hidden="true" />
                  _persist_resume 保底契约
                </span>
                <span className="sig-badge sig-badge-accent sig-mono">
                  pending_memory_sync · Outbox 已入队
                </span>
              </div>
              <p className="text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                <strong className="text-[color:var(--sig-fg)]">_persist_resume 回退保证</strong>：画像合并异常时仍回退{" "}
                <code className="sig-mono text-[11px] text-[color:var(--sig-fg)]">save_review</code>{" "}
                保住复盘（客户端中途断连亦受屏蔽保护跑完）；长期记忆向量通过{" "}
                <code className="sig-mono text-[11px] text-[color:var(--sig-fg)]">
                  pending_memory_sync
                </code>{" "}
                Outbox 表崩溃安全异步入库。
              </p>
            </div>
          </section>

          {/* Card 2: 5 类 Claim 核验契约与 6 类高风险信号 */}
          <section aria-labelledby="claim-contract-heading" className="sig-card p-5 space-y-4">
            <div className="flex items-center gap-2 pb-3 border-b border-[color:var(--sig-line)]">
              <Layers size={16} className="text-[color:var(--sig-accent)]" aria-hidden="true" />
              <h2
                id="claim-contract-heading"
                className="text-[14.5px] font-semibold text-[color:var(--sig-fg)]"
              >
                5 类 Claim 核验契约与 6 类高风险信号
              </h2>
            </div>

            <div className="space-y-2">
              <div className="sig-mono text-[10.5px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-dim)]">
                5 VERIFIABLE CLAIM TYPES // 五类可核验主张
              </div>
              <div className="divide-y divide-[color:var(--sig-line)] rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] px-3">
                {FIVE_CLAIM_CONTRACTS.map((item) => (
                  <div key={item.code} className="py-2.5 space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="sig-mono text-[11px] font-bold text-[color:var(--sig-accent)]">
                        {item.code}
                      </span>
                      <span className="text-[12px] font-semibold text-[color:var(--sig-fg)]">
                        {item.label}
                      </span>
                    </div>
                    <div className="text-[11px] text-[color:var(--sig-faint)]">
                      常见写法：{item.resumePattern}
                    </div>
                    <p className="text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                      {item.verifyFocus}
                    </p>
                  </div>
                ))}
              </div>
            </div>

            <div className="space-y-2">
              <div className="sig-mono text-[10.5px] font-semibold uppercase tracking-[0.1em] text-[color:var(--sig-warning)]">
                6 HIGH-RISK SIGNALS // 六类优先追问信号
              </div>
              <div className="grid grid-cols-1 gap-1.5">
                {SIX_HIGH_RISK_SIGNALS.map((sig) => (
                  <div
                    key={sig.index}
                    className="rounded-[3px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] px-2.5 py-2 text-[11.5px] leading-snug"
                  >
                    <span className="sig-mono font-bold text-[color:var(--sig-warning)] mr-1.5">
                      {sig.index} · {sig.name}：
                    </span>
                    <span className="text-[color:var(--sig-dim)]">{sig.cue}</span>
                  </div>
                ))}
              </div>
            </div>
          </section>

          {/* Card 3: “简历写强了”的三条诚实出路 */}
          <section aria-labelledby="honest-exits-heading" className="sig-card p-5 space-y-4">
            <div className="space-y-2 pb-3 border-b border-[color:var(--sig-line)]">
              <div className="flex items-center gap-2">
                <ShieldAlert
                  size={16}
                  className="text-[color:var(--sig-danger)] shrink-0"
                  aria-hidden="true"
                />
                <h2
                  id="honest-exits-heading"
                  className="text-[14.5px] font-semibold text-[color:var(--sig-fg)]"
                >
                  “简历写强了”的三条诚实出路
                </h2>
              </div>
              <div
                className="rounded-[3px] border px-2.5 py-1.5 text-[11.5px] font-medium"
                style={{
                  borderColor: "color-mix(in srgb, var(--sig-danger) 42%, transparent)",
                  background: "color-mix(in srgb, var(--sig-danger) 8%, var(--sig-bg))",
                  color: "var(--sig-danger)",
                }}
              >
                红线原则：严禁教用户编造压测数据、虚构线上故障或假装主导他人工作
              </div>
            </div>

            <div className="space-y-2.5">
              {THREE_HONEST_EXITS.map((exit) => (
                <div
                  key={exit.tag}
                  className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-3 space-y-1.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className={`sig-badge sig-mono ${exit.badgeClass}`}>{exit.tag}</span>
                    <span className="text-[11px] text-[color:var(--sig-faint)]">诚实修复路径</span>
                  </div>
                  <div className="text-[12px] font-medium text-[color:var(--sig-fg)]">
                    适用情境：{exit.when}
                  </div>
                  <p className="text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                    {exit.action}
                  </p>
                </div>
              ))}
            </div>
          </section>
        </aside>
      </div>
    </div>
  );
}
