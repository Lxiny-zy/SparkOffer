import { useState } from "react";
import type { KeyboardEvent } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import {
  Activity,
  Cpu,
  Database,
  HardDrive,
  ShieldCheck,
  AlertTriangle,
  CheckCircle2,
  Terminal,
  Search,
  BarChart3,
  Layers,
  Lock,
  FlaskConical,
  Gauge,
} from "lucide-react";

/* ─────────────────────────────────────────────────────────────
   DemoDiagnosticsRoom (/demo/diagnostics)
   生产底座：2C2G 零外部监控栈诊断面板、阴性对照探针与双轨 RAG 评测
   - 脱敏示例快照 · 零后端调用（不引入任何后端接口请求或外部图表依赖）
   - 全部指标与 baseline.json / diagnostics.py / METRIC_SPEC 严格对齐
   ───────────────────────────────────────────────────────────── */

type DiagTabId = "ops" | "rag";
type ProbeGatewayId = "gateway_a" | "gateway_b" | "gateway_c";

const TABS: { id: DiagTabId; label: string; sub: string }[] = [
  {
    id: "ops",
    label: "01 · 运维诊断面板 (/diagnostics)",
    sub: "owner-only 独立容错快照 · 2C2G 容器上限 · 双 Outbox · 阴性探针 · 错误环",
  },
  {
    id: "rag",
    label: "02 · 双轨 RAG 质量看板 (/rag-dashboard)",
    sub: "METRIC_SPEC 双体系隔离 · 在线零 LLM 健康度 vs 离线冻结评测 baseline.json",
  },
];

const CONTAINER_BUDGETS: {
  service: string;
  usedMiB: number;
  limitMiB: number;
  specBadge: string;
  detail: string;
  tone: "accent" | "info" | "success" | "warning";
}[] = [
  {
    service: "backend",
    usedMiB: 308,
    limitMiB: 576,
    specBadge: "0.50 CPU · /proc/self/statm",
    detail: "FastAPI + LangGraph + LlamaIndex 进程内索引缓存（TTL 1h，compose 上限 8）+ 300 条内存错误环，零 psutil 依赖直接读取内核 statm。",
    tone: "accent",
  },
  {
    service: "qdrant",
    usedMiB: 136,
    limitMiB: 192,
    specBadge: "on-disk vectors/HNSW + int8 RAM",
    detail: "原始浮点向量与 HNSW 图结构落盘（on_disk=True），仅 int8 标量量化常驻内存；知识库与长期记忆库共用 qdrant_tuning.py 防配置漂移。",
    tone: "info",
  },
  {
    service: "redis",
    usedMiB: 28,
    limitMiB: 80,
    specBadge: 'maxmemory 48mb · allkeys-lru · --save ""',
    detail: 'maxmemory 48mb + allkeys-lru 淘汰；显式传 --save "" 禁用 RDB fork 快照，彻底杜绝 2C2G 下 Copy-on-Write 导致瞬时 RSS 翻倍 OOM。',
    tone: "success",
  },
  {
    service: "frontend",
    usedMiB: 11,
    limitMiB: 32,
    specBadge: "Nginx 静态构建产物 · 30s SSE 保活",
    detail: "本地预构建 dist 注入轻量 Nginx 镜像（避免宿主机 npm build 撞内存顶），反代配置对齐 30s 空闲心跳防长流式连接被掐断。",
    tone: "warning",
  },
];

const OUTBOX_METRICS: {
  key: string;
  value: string;
  module: string;
  status: string;
  desc: string;
}[] = [
  {
    key: "pending_index_rebuilds",
    value: "0",
    module: "rebuild_queue.py",
    status: "HEALTHY",
    desc: "索引重建崩溃安全意图日志：弥补内存队列重启即丢缺陷，启动时自动 requeue_pending()，消除『上传成功却检索不到』的静默黑洞。",
  },
  {
    key: "pending_memory_sync",
    value: "0",
    module: "memory_sync_outbox.py",
    status: "HEALTHY",
    desc: "长期画像→向量库同步 Outbox（require_complete=True 完整性门控），保证 SQLite 画像提交与 Qdrant 向量入库最终一致。",
  },
  {
    key: "embedding_runtime",
    value: "workers: 2 · batch: 32 · admission: 3/3/3/2",
    module: "embedding_runtime.py",
    status: "ISOLATED",
    desc: "embed_num_workers: 2，EMBED_BATCH_SIZE: 32，admission: 3/3/3/2；后台建索引触发的 429 与前台交互检索 60s 全局冷却严格隔离。",
  },
  {
    key: "Qdrant collections",
    value: "22 (含 kb_seed_* 自动退役与 ABA 防护)",
    module: "indexer.py",
    status: "ACTIVE",
    desc: "全局只读共享种子 kb_seed_<ns>_<hash32> + 租户增量覆盖层 kb_<uid>_<topic>；种子版本升级后自动退役旧 collection 并带世代 ABA 防护。",
  },
];

interface ProbeGatewayCase {
  id: ProbeGatewayId;
  name: string;
  tag: string;
  verdict: string;
  verdictBadge: string;
  requestsSent: number;
  step1Payload: string;
  step1HttpStatus: string;
  step1Code: string;
  step1Response: Record<string, unknown>;
  step1Analysis: string;
  step2Executed: boolean;
  step2Summary: string;
  engineeringWhy: string;
}

const PROBE_CASES: ProbeGatewayCase[] = [
  {
    id: "gateway_a",
    name: "网关 A：真实支持推理档位",
    tag: "True Support",
    verdict: "支持（已核验 low / medium / high）",
    verdictBadge: "sig-badge-success",
    requestsSent: 4,
    step1Payload:
      '{\n  "model": "reasoning-pro",\n  "messages": [{ "role": "user", "content": "Reply with OK." }],\n  "reasoning_effort": "sparkoffer_invalid_effort_probe",\n  "max_completion_tokens": 16,\n  "stream": false\n}',
    step1HttpStatus: "HTTP 400 Bad Request",
    step1Code: "rejected_value (invalid_value)",
    step1Response: {
      error: {
        code: "invalid_value",
        param: "reasoning_effort",
        message: "Invalid value 'sparkoffer_invalid_effort_probe': must be one of ['low', 'medium', 'high'].",
      },
    },
    step1Analysis: "阴性对照通过！网关显式校验并拒绝了非法枚举值，证明它确实在解析 reasoning_effort 字段而非静默丢弃。",
    step2Executed: true,
    step2Summary:
      "Step 2 正向有界探测（max_completion_tokens=16，若网关不识别自动回退 max_tokens=16，15s 超时）：依次发送 low / medium / high 均返回 HTTP 200 OK → 解锁推理强度配置。",
    engineeringWhy: "只有先看到网关对非法枚举说『不』，随后的 200 OK 才能成为『支持』的真凭实据。",
  },
  {
    id: "gateway_b",
    name: "网关 B：静默忽略未知参数",
    tag: "Silent Drop Caught",
    verdict: "不支持（防虚假开关）",
    verdictBadge: "sig-badge-warning",
    requestsSent: 1,
    step1Payload:
      '{\n  "model": "relay-compat-v1",\n  "messages": [{ "role": "user", "content": "Reply with OK." }],\n  "reasoning_effort": "sparkoffer_invalid_effort_probe",\n  "max_completion_tokens": 16,\n  "stream": false\n}',
    step1HttpStatus: "HTTP 200 OK",
    step1Code: "silent_ignore_detected",
    step1Response: {
      id: "chatcmpl_relay_8821",
      object: "chat.completion",
      choices: [{ index: 0, message: { role: "assistant", content: "OK" }, finish_reason: "stop" }],
    },
    step1Analysis: "被阴性对照当场识破！传入故意构造的非法枚举值居然直接返回 200 OK，说明中转网关把未知参数静默剥离了。",
    step2Executed: false,
    step2Summary: "Step 2 已短路跳过（仅发 1 次请求即停止）：避免给用户渲染一个看似能切档、实则毫无作用的『安慰剂虚假开关』。",
    engineeringWhy: "大量第三方 OpenAI 兼容中转站会静默吞掉未识别字段，如果直接测 low/medium/high 会全部拿到 200 造成 100% 误判。",
  },
  {
    id: "gateway_c",
    name: "网关 C：直接拒绝字段",
    tag: "Field Rejected",
    verdict: "不支持",
    verdictBadge: "sig-badge-danger",
    requestsSent: 1,
    step1Payload:
      '{\n  "model": "standard-chat-v3",\n  "messages": [{ "role": "user", "content": "Reply with OK." }],\n  "reasoning_effort": "sparkoffer_invalid_effort_probe",\n  "max_completion_tokens": 16,\n  "stream": false\n}',
    step1HttpStatus: "HTTP 400 Bad Request",
    step1Code: "unsupported_param (extra_forbidden)",
    step1Response: {
      error: {
        code: "unsupported_parameter",
        param: "reasoning_effort",
        message: "Extra inputs are not permitted: unknown parameter 'reasoning_effort'.",
      },
    },
    step1Analysis: "网关在 schema 层直接拒绝了整个字段名（unsupported_param），判定该模型通道不支持推理强度调节。",
    step2Executed: false,
    step2Summary: "Step 2 已短路跳过（仅发 1 次请求即终止）：立即标记通道不支持，生产请求绝不附带该字段以防线上 400 故障。",
    engineeringWhy: "严格区分『拒绝字段名（unsupported_param）』与『拒绝枚举值（rejected_value）』，用 1 次极小请求完成无损定性。",
  },
];

interface RingErrorSample {
  reqId: string;
  stage: string;
  level: "WARNING" | "ERROR";
  timestamp: string;
  route: string;
  badge: string;
  summary: string;
  propagationPath: string;
  redactedPayload: Record<string, unknown>;
}

const ERROR_RING_SAMPLES: RingErrorSample[] = [
  {
    reqId: "9c41f08a2b7e11d3",
    stage: "bg:rebuild",
    level: "WARNING",
    timestamp: "2026-12-15T14:22:09.418Z",
    route: "",
    badge: "跨线程 origin_request_id 穿透",
    summary: "上游 Embedding 渠道瞬时 429，后台 worker 触发 AIMD 降并发并按 Retry-After 退避重试成功（未污染前台 60s 冷却）",
    propagationPath:
      "POST /knowledge/agent/upload (生成 req_id) → EmbeddingTaskQueue.submit() 捕获 EmbeddingTask.origin_request_id → 长驻 worker 执行前 bind(req_id, stage='bg:rebuild', route='') → ErrorCaptureHandler 入环",
    redactedPayload: {
      seq: 184,
      ts: 1765808529.418,
      ts_iso: "2026-12-15T14:22:09.418+00:00",
      level: "WARNING",
      logger_name: "backend.indexer",
      message:
        "Background embedding rate-limited (HTTP 429) on batch 2/4; stepping down workers 2->1 (isolated from interactive cooldown).",
      request_id: "9c41f08a2b7e11d3",
      user_id: "u_8f31a2",
      run_id: "",
      session_id: "",
      route: "",
      method: "",
      stage: "bg:rebuild",
      status: 429,
      error_type: "",
      traceback_tail: "",
      extra: {
        origin_request_id: "9c41f08a2b7e11d3",
        topic: "agent",
        collection: "kb_u8f31a2_agent",
        upstream_endpoint: "https://[REDACTED]@relay.example.com/v1/embeddings",
        api_key: "[REDACTED]",
        authorization: "[REDACTED]",
        payload_ref: "[CIRCULAR]",
        retry_after_seconds: 2.5,
      },
    },
  },
  {
    reqId: "4a19d3c08f21e604",
    stage: "rerank",
    level: "WARNING",
    timestamp: "2026-12-15T13:58:41.105Z",
    route: "/job-prep/stream",
    badge: "DrillPipeline set_stage 定位",
    summary: "Reranker 上游超时回退 RRF 融合序，因标记 degraded 自动跳过 Redis 缓存写入防脏数据驻留",
    propagationPath:
      "RequestContextMiddleware 绑定 X-Request-Id → DrillPipeline.run 裸调用 set_stage('rerank')（无跨 yield contextvar token 失效风险）→ ErrorCaptureHandler 脱敏入环",
    redactedPayload: {
      seq: 183,
      ts: 1765807121.105,
      ts_iso: "2026-12-15T13:58:41.105+00:00",
      level: "WARNING",
      logger_name: "backend.reranker",
      message:
        "Reranker channel timed out after 8.0s; falling back to Dense+BM25 RRF ranking and skipping Redis cache persistence.",
      request_id: "4a19d3c08f21e604",
      user_id: "u_8f31a2",
      run_id: "run_9f2a",
      session_id: "",
      route: "/job-prep/stream",
      method: "POST",
      stage: "rerank",
      status: null,
      error_type: "TimeoutException",
      traceback_tail: "",
      extra: {
        query_chars: 386,
        max_query_chars: 512,
        api_key: "[REDACTED]",
        redis_cache_skipped: true,
      },
    },
  },
  {
    reqId: "7e02b951c4d830a1",
    stage: "body_limit",
    level: "ERROR",
    timestamp: "2026-12-15T12:11:03.892Z",
    route: "/resume/upload",
    badge: "5 层有序 ASGI 中间件兜底",
    summary: "超大请求体被 RequestBodyLimitMiddleware 拦截，因 RequestContext 在其外层且 CORS 在最外层，前端完整拿到带 CORS 头与诊断号的响应",
    propagationPath:
      "ServerErrorMiddleware → CORSMiddleware → RequestContextMiddleware (绑定 req_id) → RequestBodyLimitMiddleware (413 拒绝并带出 X-Request-Id)",
    redactedPayload: {
      seq: 182,
      ts: 1765800663.892,
      ts_iso: "2026-12-15T12:11:03.892+00:00",
      level: "ERROR",
      logger_name: "backend.utils.request_middleware",
      message:
        "Request body exceeded configured limit; returning structured JSON error with bound request_id and CORS headers.",
      request_id: "7e02b951c4d830a1",
      user_id: "u_8f31a2",
      run_id: "",
      session_id: "",
      route: "/resume/upload",
      method: "POST",
      stage: "body_limit",
      status: 413,
      error_type: "RequestBodyTooLargeError",
      traceback_tail: "",
      extra: {
        authorization: "[REDACTED]",
        cors_header_preserved: true,
      },
    },
  },
];

const ONLINE_RAG_GAUGES: {
  key: string;
  name: string;
  value: number;
  band: string;
  excellent: number;
  tierLabel: string;
  badgeClass: string;
  compares: string;
  formula: string;
}[] = [
  {
    key: "relevance",
    name: "relevance（相关度）",
    value: 0.57,
    band: "健康正常带 0.45 – 0.65（优秀 ≥ 0.65）",
    excellent: 0.65,
    tierLabel: "正常（纠偏旧 0.7 全局黄灯误判）",
    badgeClass: "sig-badge-success",
    compares: "检索片段 ↔ 薄弱点查询",
    formula: "每条查询取与召回片段的最高余弦相似度再求均值；出题阶段查询短、原文长，余弦天然落在 ~0.45–0.65。",
  },
  {
    key: "coverage",
    name: "coverage（薄弱点覆盖度）",
    value: 0.84,
    band: "健康正常带 0.60 – 0.85（优秀 ≥ 0.85）",
    excellent: 0.85,
    tierLabel: "正常偏优（广度达标）",
    badgeClass: "sig-badge-info",
    compares: "每条薄弱点查询 ↔ 是否有最高余弦 ≥ 0.5 的达标片段",
    formula: "衡量多路薄弱点 fan-out 时是否每个考点都召回到原文支撑，配合按路重排防止单一热点吞没其余薄弱点。",
  },
  {
    key: "diversity",
    name: "diversity（片段多样性）",
    value: 0.76,
    band: "健康正常带 0.30 – 0.50（优秀 ≥ 0.50）",
    excellent: 0.5,
    tierLabel: "优秀（无近重复坍缩）",
    badgeClass: "sig-badge-accent",
    compares: "召回片段两两之间语义距离",
    formula: "1 − 片段间平均余弦相似度；数值过低代表 top-K 坍缩成同一段话的近重复切片。",
  },
];

const BASELINE_CAVEATS: { index: string; title: string; rawEn: string; detailZh: string }[] = [
  {
    index: "CAVEAT 01",
    title: "关键词代理相关性判定（非穷尽人工逐块标注）",
    rawEn:
      "Keyword-proxy relevance judgment, not exhaustive per-chunk IR labels; deltas across retrieval changes are meaningful, absolute values less so.",
    detailZh:
      "采用确定性关键词集合命中代理相关性，而非人工对知识库所有切片做穷尽式 IR 相关性打标；它的核心价值在于敏捷捕捉检索策略改动前后的相对退化（delta），绝不能脱离此前提把绝对值包装成通用榜单分数。",
  },
  {
    index: "CAVEAT 02",
    title: "高 K 命中率饱和 —— 必须读 Wilson 95% 置信下界而非裸点估计",
    rawEn:
      "Hit rate at this K may be saturated — read hit_rate_wilson95_lower, not the point estimate.",
    detailZh:
      "在 top_k=8、样本量 n=55 下，点估计 98.2%（54/55）已接近饱和（easy 子集更是 p=1.0，正态近似区间宽度会坍缩为 0）。因此工程对外口径强制并列汇报 Wilson 95% 置信下界 90.4% (0.9039)。",
  },
  {
    index: "CAVEAT 03",
    title: "延迟边界仅覆盖纯检索跳（不含融合、重排与出题生成）",
    rawEn:
      "latency covers the retrieval hop only (query embedding + vector search), not fusion/dedup/rerank/generation.",
    detailZh:
      "p50 = 369 ms / p95 = 931 ms 仅测量『查询向量化（api.moark.com 远端 text-embedding-v4）+ Qdrant 向量检索』这一跳，不包含多路 RRF 融合、去重、Reranker 重排及后续 LLM 流式生成耗时。",
  },
];

function resolveDiagTabFromParams(searchParams: URLSearchParams): DiagTabId {
  return searchParams.get("tab") === "rag" ? "rag" : "ops";
}

export default function DemoDiagnosticsRoom() {
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const routeKey = `${location.key}:${searchParams.toString()}`;

  const [tabState, setTabState] = useState<{ forRoute: string; tab: DiagTabId }>(() => ({
    forRoute: routeKey,
    tab: resolveDiagTabFromParams(searchParams),
  }));
  const [selectedGateway, setSelectedGateway] = useState<ProbeGatewayId>("gateway_b");
  const [selectedReqId, setSelectedReqId] = useState<string>("9c41f08a2b7e11d3");
  const [simulateWrongNullDenominator, setSimulateWrongNullDenominator] = useState<boolean>(false);

  const activeTab: DiagTabId =
    tabState.forRoute === routeKey ? tabState.tab : resolveDiagTabFromParams(searchParams);

  const selectTab = (nextTab: DiagTabId) => {
    setTabState({ forRoute: routeKey, tab: nextTab });
  };

  const probe = PROBE_CASES.find((c) => c.id === selectedGateway) ?? PROBE_CASES[1];
  const activeError =
    ERROR_RING_SAMPLES.find((e) => e.reqId === selectedReqId) ?? ERROR_RING_SAMPLES[0];

  const handleTabListKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const idx = TABS.findIndex((t) => t.id === activeTab);
    if (idx === -1) return;
    let nextIdx: number | null = null;
    if (event.key === "ArrowRight") nextIdx = (idx + 1) % TABS.length;
    else if (event.key === "ArrowLeft") nextIdx = (idx - 1 + TABS.length) % TABS.length;
    else if (event.key === "Home") nextIdx = 0;
    else if (event.key === "End") nextIdx = TABS.length - 1;
    if (nextIdx !== null) {
      event.preventDefault();
      selectTab(TABS[nextIdx].id);
      const tabs = event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]');
      tabs[nextIdx]?.focus();
    }
  };

  const totalUsedMiB = CONTAINER_BUDGETS.reduce((acc, c) => acc + c.usedMiB, 0);
  const totalLimitMiB = CONTAINER_BUDGETS.reduce((acc, c) => acc + c.limitMiB, 0);

  return (
    <div className="w-full max-w-[1160px] mx-auto px-4 sm:px-8 pt-6 md:pt-8 pb-4 space-y-8 text-[color:var(--sig-fg)]">
      {/* Top Header Strip */}
      <header className="sig-card p-6 md:p-8 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="sig-kicker text-[color:var(--sig-accent)]">
            DEMO / OPS &amp; RAG QUALITY · 脱敏示例快照 · 零后端调用
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <span className="sig-badge sig-badge-success sig-mono">2C2G 阿里云生产同构</span>
            <span className="sig-badge sig-mono">零外部监控栈 (0MB Sidecar)</span>
            <span className="sig-badge sig-badge-accent sig-mono">test_rag_baseline_guard.py</span>
          </div>
        </div>

        <div className="space-y-2">
          <h1 className="sig-display text-2xl sm:text-3xl md:text-[32px] leading-[1.15] tracking-[-0.025em] text-[color:var(--sig-fg)]">
            生产底座：2C2G 零外部监控栈诊断面板、阴性对照探针与双轨 RAG 评测
          </h1>
          <p className="max-w-4xl text-[13.5px] md:text-sm text-[color:var(--sig-dim)] leading-relaxed">
            在 2GB 内存宿主机上，一套 Prometheus + Grafana + ELK 自身就要吃掉 300–500MB，比它监控的业务更贵。SparkOffer 用
            60 行格式化器、内核 <code className="sig-mono text-[12.5px]">/proc/self/statm</code>、300 条脱敏内存错误环、NULL/0
            分离 Token 账本与双轨隔离 RAG 评测，实现零额外依赖的全链路可核验运维。
          </p>
        </div>

        {/* 2-Tab Switcher */}
        <div
          role="tablist"
          aria-label="运维诊断与双轨 RAG 质量切换"
          onKeyDown={handleTabListKeyDown}
          className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1"
        >
          {TABS.map((tab) => {
            const selected = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                id={`diag-tab-${tab.id}`}
                aria-selected={selected}
                aria-controls={`diag-panel-${tab.id}`}
                tabIndex={selected ? 0 : -1}
                onClick={() => selectTab(tab.id)}
                className={`text-left rounded-[6px] border p-4 transition-all cursor-pointer ${
                  selected
                    ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_9%,var(--sig-bg))] shadow-[2px_2px_0_var(--sig-fg)]"
                    : "border-[color:var(--sig-line-2)] bg-[color:var(--sig-bg)] hover:border-[color:var(--sig-fg)]"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="sig-mono text-[13px] md:text-sm font-bold">{tab.label}</span>
                  <span
                    className={`sig-badge sig-mono ${
                      selected ? "sig-badge-accent" : ""
                    }`}
                  >
                    {selected ? "当前视图" : "点击切换"}
                  </span>
                </div>
                <p className="mt-1 text-[12px] text-[color:var(--sig-dim)]">{tab.sub}</p>
              </button>
            );
          })}
        </div>
      </header>

      {/* Main Content */}
      <div>
        {activeTab === "ops" ? (
          <div
            role="tabpanel"
            id="diag-panel-ops"
            aria-labelledby="diag-tab-ops"
            className="space-y-6"
          >
            {/* Owner-only & Fault Isolation Banner */}
            <div className="sig-card px-4 py-3 flex flex-wrap items-center justify-between gap-3 bg-[color:var(--sig-surface-2)]">
              <div className="flex items-center gap-2.5 text-[12.5px]">
                <Lock size={15} className="text-[color:var(--sig-accent)] shrink-0" />
                <span>
                  <strong className="font-semibold">Owner-Only 运维快照</strong> ·{" "}
                  <code className="sig-mono text-[11.5px]">routers/diagnostics.py:_collect()</code>{" "}
                  为全部 20 个分区提供<strong>独立容错隔离</strong> —— 任一子系统（如 Qdrant 或 Redis）超时异常仅在该卡片局部标红降级，绝不导致整页 500 白屏。
                </span>
              </div>
              <span className="sig-badge sig-badge-success sig-mono">8 / 20 核心分区摘录</span>
            </div>

            {/* Section 1: 2C2G Container Memory Ceilings & RSS (/proc/self/statm) */}
            <section className="sig-card p-5">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-4 border-b border-[color:var(--sig-line)]">
                <div>
                  <div className="flex items-center gap-2">
                    <Cpu size={16} className="text-[color:var(--sig-accent)]" />
                    <h2 className="text-base md:text-lg font-bold">
                      2C2G 四容器内存硬顶与实时常驻 RSS（/proc/self/statm）
                    </h2>
                  </div>
                  <p className="mt-1 text-[12.5px] text-[color:var(--sig-dim)]">
                    阿里云 2C2G 宿主机与其他服务共存，Compose 显式钉死四容器内存硬上限（总配额{" "}
                    <span className="sig-mono font-semibold text-[color:var(--sig-fg)]">
                      {totalLimitMiB} MiB
                    </span>
                    ，当前实占{" "}
                    <span className="sig-mono font-semibold text-[color:var(--sig-accent)]">
                      {totalUsedMiB} MiB
                    </span>
                    ）。
                  </p>
                </div>
                <span className="sig-badge sig-badge-accent sig-mono">
                  Total RSS: {totalUsedMiB} / {totalLimitMiB} MiB
                </span>
              </div>

              <div className="mt-4 grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
                {CONTAINER_BUDGETS.map((item) => {
                  const pct = Math.round((item.usedMiB / item.limitMiB) * 100);
                  const fillColor =
                    item.tone === "accent"
                      ? "var(--sig-accent)"
                      : item.tone === "info"
                        ? "var(--sig-info)"
                        : item.tone === "success"
                          ? "var(--sig-success)"
                          : "var(--sig-warning)";
                  return (
                    <div
                      key={item.service}
                      className="rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-4 flex flex-col justify-between"
                    >
                      <div>
                        <div className="flex items-center justify-between gap-2">
                          <span className="sig-mono text-sm font-bold">{item.service}</span>
                          <span className="sig-num text-xs font-semibold text-[color:var(--sig-dim)]">
                            {pct}%
                          </span>
                        </div>
                        <div className="mt-2 flex items-baseline gap-1.5">
                          <span className="sig-stat text-2xl">{item.usedMiB}</span>
                          <span className="sig-mono text-xs text-[color:var(--sig-dim)]">
                            / {item.limitMiB} MiB
                          </span>
                        </div>
                        <div className="mt-2.5 sig-progress">
                          <div
                            className="sig-progress-fill"
                            style={{ width: `${pct}%`, background: fillColor }}
                          />
                        </div>
                        <div className="mt-2.5">
                          <span className="sig-badge sig-mono text-[10.5px]">{item.specBadge}</span>
                        </div>
                      </div>
                      <p className="mt-2.5 text-[11.5px] leading-relaxed text-[color:var(--sig-dim)]">
                        {item.detail}
                      </p>
                    </div>
                  );
                })}
              </div>
            </section>

            {/* Section 2 + Section 3 Grid: Dual Outboxes & Prefix-Cache Token Ledger */}
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
              {/* Dual Crash-Safe Outboxes & Queues */}
              <section className="lg:col-span-6 sig-card p-5">
                <div className="flex items-center justify-between gap-2 pb-3.5 border-b border-[color:var(--sig-line)]">
                  <div className="flex items-center gap-2">
                    <Database size={16} className="text-[color:var(--sig-accent)]" />
                    <h2 className="text-base font-bold">双崩溃安全 Outbox、嵌入并发与集合治理</h2>
                  </div>
                  <span className="sig-badge sig-badge-success sig-mono">0 Debt</span>
                </div>

                <div className="mt-4 space-y-3">
                  {OUTBOX_METRICS.map((m) => (
                    <div
                      key={m.key}
                      className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <code className="sig-mono text-[12px] font-bold text-[color:var(--sig-accent)] break-words">
                            {m.key}: {m.value}
                          </code>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="sig-badge sig-mono">{m.module}</span>
                          <span className="sig-badge sig-badge-success sig-mono">{m.status}</span>
                        </div>
                      </div>
                      <p className="mt-1.5 text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                        {m.desc}
                      </p>
                    </div>
                  ))}
                </div>
              </section>

              {/* Prefix-Cache Token Ledger (`llm_usage_store.py`) */}
              <section className="lg:col-span-6 sig-card p-5 flex flex-col justify-between">
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2 pb-3.5 border-b border-[color:var(--sig-line)]">
                    <div className="flex items-center gap-2">
                      <HardDrive size={16} className="text-[color:var(--sig-accent)]" />
                      <h2 className="text-base font-bold">
                        前缀缓存 Token 账本（llm_usage_store.py）
                      </h2>
                    </div>
                    <span className="sig-badge sig-badge-accent sig-mono">NULL / 0 严格分离</span>
                  </div>

                  <div className="mt-4 rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="sig-kicker">
                        STAGE: resume_interview · 字节级冻结系统前缀命中率
                      </span>
                      <button
                        type="button"
                        onClick={() => setSimulateWrongNullDenominator((v) => !v)}
                        className="sig-btn sig-mono text-[11px] whitespace-normal text-left h-auto py-1.5 px-2.5"
                      >
                        {simulateWrongNullDenominator
                          ? "切回正确口径（仅 reported 作分母）"
                          : "对比错误口径（若把 NULL 混作 0）"}
                      </button>
                    </div>

                    <div className="mt-3 flex flex-wrap items-end justify-between gap-4">
                      <div>
                        <div
                          className={`sig-stat text-4xl ${
                            simulateWrongNullDenominator
                              ? "text-[color:var(--sig-danger)]"
                              : "text-[color:var(--sig-success)]"
                          }`}
                        >
                          {simulateWrongNullDenominator ? "58.0%" : "78.4%"}
                        </div>
                        <div className="mt-1.5 sig-mono text-[12px] text-[color:var(--sig-dim)]">
                          {simulateWrongNullDenominator
                            ? "❌ 失真 Token 分母：490,000 / 844,828 total_input_tokens（误将 36 条未上报网关调用当作 0 缓存命中压入分母）"
                            : "✓ token_hit_rate = reported_cache_read_tokens (490,000) / reported_input_tokens (625,000) · 102 / 138 reported calls"}
                        </div>
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        <span className="sig-badge sig-badge-success sig-mono">
                          102 / 138 reported calls
                        </span>
                        <span className="sig-badge sig-badge-warning sig-mono">
                          NULL (36 条未上报网关)
                        </span>
                        <span className="sig-badge sig-mono">490k / 625k tokens</span>
                      </div>
                    </div>
                  </div>

                  <div className="mt-4 space-y-2.5 text-[12px] leading-relaxed">
                    <div className="rounded-[4px] border border-[color:var(--sig-line)] p-3 bg-[color:var(--sig-bg)]">
                      <strong className="font-semibold">
                        1. 为什么 <code className="sig-mono">cache_read_tokens IS NULL</code> 绝不能合并成{" "}
                        <code className="sig-mono">0</code>？
                      </strong>
                      <p className="mt-1 text-[color:var(--sig-dim)]">
                        <code className="sig-mono">resume_interview</code> 在{" "}
                        <code className="sig-mono">init_interview</code> 一次性冻结「简历+知识库+画像」系统前缀以命中上游网关前缀缓存，动态阶段检索改走独立{" "}
                        <code className="sig-mono">turn_ctx</code>。多渠道池中部分中转网关不返回缓存字段（记为{" "}
                        <code className="sig-mono">NULL</code>）；若把沉默网关当成{" "}
                        <code className="sig-mono">0</code> 计入分母，会把真实的{" "}
                        <span className="sig-mono font-semibold text-[color:var(--sig-fg)]">78.4%</span>{" "}
                        拉低成虚假的 58.0%，掩盖前缀冻结是否真正生效。
                      </p>
                    </div>

                    <div className="rounded-[4px] border border-[color:var(--sig-line)] p-3 bg-[color:var(--sig-bg)]">
                      <strong className="font-semibold">
                        2. 为什么严禁强制注入 <code className="sig-mono">stream_options.include_usage</code>？
                      </strong>
                      <p className="mt-1 text-[color:var(--sig-dim)]">
                        部分 OpenAI 兼容网关遇到未知的 <code className="sig-mono">stream_options</code>{" "}
                        字段会直接返回 HTTP 400 拒绝请求。为了采集一段非关键遥测而打断候选人正在进行的流式面试是本末倒置 —— 系统仅在流式 chunk 的{" "}
                        <code className="sig-mono">try</code> 保护块内被动吸收网关主动附带的 usage。
                      </p>
                    </div>
                  </div>
                </div>
              </section>
            </div>

            {/* Section 4: Interactive Negative-Control reasoning_effort Probe Simulator */}
            <section className="sig-card p-5">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-4 border-b border-[color:var(--sig-line)]">
                <div>
                  <div className="flex items-center gap-2">
                    <FlaskConical size={16} className="text-[color:var(--sig-accent)]" />
                    <h2 className="text-base md:text-lg font-bold">
                      交互式阴性对照探针模拟器（reasoning_probe.py）
                    </h2>
                  </div>
                  <p className="mt-1 text-[12.5px] text-[color:var(--sig-dim)]">
                    点击下方三种典型 OpenAI 兼容网关行为，观察二阶段有界探针如何用故意构造的非法枚举值{" "}
                    <code className="sig-mono text-[11.5px] text-[color:var(--sig-accent)]">
                      &quot;sparkoffer_invalid_effort_probe&quot;
                    </code>{" "}
                    揪出「静默吞参数」的伪兼容中转站。
                  </p>
                </div>
                <span className="sig-badge sig-mono">
                  max_completion_tokens = 16 · TIMEOUT = 15s
                </span>
              </div>

              {/* 3 Clickable Gateway Behavior Selectors */}
              <div className="mt-4 grid grid-cols-1 md:grid-cols-3 gap-3">
                {PROBE_CASES.map((item) => {
                  const active = item.id === probe.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      aria-pressed={active}
                      onClick={() => setSelectedGateway(item.id)}
                      className={`text-left rounded-[5px] border p-3.5 transition-all ${
                        active
                          ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_9%,var(--sig-bg))]"
                          : "border-[color:var(--sig-line-2)] bg-[color:var(--sig-bg)] hover:border-[color:var(--sig-fg)]"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                          {item.tag}
                        </span>
                        <span className={`sig-badge sig-mono ${item.verdictBadge}`}>
                          {item.verdict}
                        </span>
                      </div>
                      <div className="mt-1.5 text-[13.5px] font-bold">{item.name}</div>
                      <div className="mt-1 sig-mono text-[11px] text-[color:var(--sig-dim)]">
                        总探测请求数：{item.requestsSent} 次 · Step 1 → {item.step1HttpStatus}
                      </div>
                    </button>
                  );
                })}
              </div>

              {/* Active Probe Two-Step Trace */}
              <div className="mt-4 grid grid-cols-1 lg:grid-cols-12 gap-4">
                <div className="lg:col-span-7 min-w-0 rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="sig-badge sig-badge-accent sig-mono">
                      STEP 1 · 阴性对照请求（Negative Control）
                    </span>
                    <span className="sig-mono text-[11.5px] font-semibold">
                      {probe.step1HttpStatus} · {probe.step1Code}
                    </span>
                  </div>
                  <div>
                    <div className="sig-kicker text-[10.5px]">OUTBOUND PROBE PAYLOAD</div>
                    <pre className="mt-1 sig-mono text-[11px] whitespace-pre-wrap overflow-x-auto break-words rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2.5">
                      {probe.step1Payload}
                    </pre>
                  </div>
                  <div>
                    <div className="sig-kicker text-[10.5px]">GATEWAY RESPONSE</div>
                    <pre className="mt-1 sig-mono text-[11px] whitespace-pre-wrap overflow-x-auto break-words rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2.5 text-[color:var(--sig-dim)]">
                      {JSON.stringify(probe.step1Response, null, 2)}
                    </pre>
                  </div>
                </div>

                <div className="lg:col-span-5 min-w-0 rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-4 flex flex-col justify-between space-y-3">
                  <div className="space-y-3">
                    <div>
                      <span className="sig-kicker text-[10.5px]">STEP 1 判定解析</span>
                      <p className="mt-1 text-[12.5px] leading-relaxed font-medium">
                        {probe.step1Analysis}
                      </p>
                    </div>

                    <div className="pt-3 border-t border-[color:var(--sig-line)]">
                      <div className="flex items-center justify-between gap-2">
                        <span className="sig-kicker text-[10.5px]">STEP 2 · 正向档位枚举探测</span>
                        <span
                          className={`sig-badge sig-mono ${
                            probe.step2Executed ? "sig-badge-success" : "sig-badge-warning"
                          }`}
                        >
                          {probe.step2Executed ? "EXECUTED (low/medium/high)" : "SHORT-CIRCUITED"}
                        </span>
                      </div>
                      <p className="mt-1.5 text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                        {probe.step2Summary}
                      </p>
                    </div>
                  </div>

                  <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="sig-kicker text-[10.5px]">最终结论</span>
                      <span className={`sig-badge sig-mono ${probe.verdictBadge}`}>
                        {probe.verdict}
                      </span>
                    </div>
                    <p className="mt-1.5 text-[11.5px] text-[color:var(--sig-dim)] leading-relaxed">
                      {probe.engineeringWhy}
                    </p>
                  </div>
                </div>
              </div>
            </section>

            {/* Section 5: Interactive X-Request-Id End-to-End Error Lookup (`error_store.py`) */}
            <section className="sig-card p-5">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-4 border-b border-[color:var(--sig-line)]">
                <div>
                  <div className="flex items-center gap-2">
                    <Search size={16} className="text-[color:var(--sig-accent)]" />
                    <h2 className="text-base md:text-lg font-bold">
                      交互式 X-Request-Id 端到端错误反查（error_store.py · 300 条有界环形缓冲）
                    </h2>
                  </div>
                  <p className="mt-1 text-[12.5px] text-[color:var(--sig-dim)]">
                    <code className="sig-mono text-[11.5px]">ErrorCaptureHandler</code> 挂载于 root
                    logger，约占 1–2 MB 内存、零 SQLite 写放大；点击报错卡片上的{" "}
                    <code className="sig-mono text-[11.5px]">req_id</code>{" "}
                    无需 SSH 翻容器日志即可直达已脱敏后端现场（sensitive keys &amp; circular refs redacted）。
                  </p>
                </div>
                <span className="sig-badge sig-mono">Ring Buffer: 3 / 300 items</span>
              </div>

              <div className="mt-4 grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
                {/* Left: Ring Buffer Entries */}
                <div className="lg:col-span-5 min-w-0 space-y-2.5">
                  {ERROR_RING_SAMPLES.map((err) => {
                    const selected = err.reqId === activeError.reqId;
                    return (
                      <button
                        key={err.reqId}
                        type="button"
                        aria-pressed={selected}
                        onClick={() => setSelectedReqId(err.reqId)}
                        className={`w-full text-left rounded-[5px] border p-3.5 transition-all ${
                          selected
                            ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_9%,var(--sig-bg))]"
                            : "border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] hover:border-[color:var(--sig-fg)]"
                        }`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <code className="sig-mono text-[12px] font-bold text-[color:var(--sig-accent)]">
                            req_id: {err.reqId}
                          </code>
                          <span
                            className={`sig-badge sig-mono ${
                              err.level === "ERROR" ? "sig-badge-danger" : "sig-badge-warning"
                            }`}
                          >
                            {err.level} · stage: {err.stage}
                          </span>
                        </div>
                        <div className="mt-1.5">
                          <span className="sig-badge sig-mono text-[10.5px]">{err.badge}</span>
                        </div>
                        <p className="mt-1.5 text-[12px] leading-relaxed text-[color:var(--sig-dim)]">
                          {err.summary}
                        </p>
                      </button>
                    );
                  })}
                </div>

                {/* Right: Inspected Redacted Log Entry */}
                <div className="lg:col-span-7 min-w-0 rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <Terminal size={14} className="text-[color:var(--sig-accent)] shrink-0" />
                      <span className="sig-mono text-xs font-bold break-all">
                        /diagnostics/errors?request_id={activeError.reqId}
                      </span>
                    </div>
                    <span className="sig-badge sig-badge-success sig-mono">
                      sensitive keys &amp; circular refs redacted
                    </span>
                  </div>

                  <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2.5 text-[11.5px] text-[color:var(--sig-dim)] leading-relaxed break-words">
                    <strong className="text-[color:var(--sig-fg)]">跨边界传播链：</strong>{" "}
                    {activeError.propagationPath}
                  </div>

                  <pre className="sig-mono text-[11px] leading-relaxed whitespace-pre-wrap break-words rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-3 overflow-x-auto">
                    {JSON.stringify(activeError.redactedPayload, null, 2)}
                  </pre>
                </div>
              </div>
            </section>
          </div>
        ) : (
          /* Tab 2: Dual-Track RAG Quality Dashboard (/rag-dashboard) */
          <div
            role="tabpanel"
            id="diag-panel-rag"
            aria-labelledby="diag-tab-rag"
            className="space-y-6"
          >
            {/* Non-Comparable Systems Banner */}
            <div className="sig-card p-4 border-[color:color-mix(in_srgb,var(--sig-accent)_40%,var(--sig-line))] bg-[color:var(--sig-surface-2)]">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Layers size={16} className="text-[color:var(--sig-accent)]" />
                  <span className="text-[13.5px] font-bold">
                    双轨指标严格隔离契约（frontend/src/lib/metrics.ts · METRIC_SPEC）
                  </span>
                </div>
                <span className="sig-badge sig-badge-warning sig-mono">
                  严禁混用标尺 · 严禁全局 0.7 一刀切着色
                </span>
              </div>
              <p className="mt-1.5 text-[12.5px] text-[color:var(--sig-dim)] leading-relaxed">
                系统 A（在线出题阶段零 LLM 成本健康度）与 系统 B（离线带标准答案/关键词代理的冻结基准评测）测量对象与数值分布完全不同：在线短查询对长文档余弦{" "}
                <code className="sig-mono">relevance</code> 天然落在{" "}
                <code className="sig-mono">0.45–0.65</code>，而冻结召回{" "}
                <code className="sig-mono">Hit@8</code> 落在{" "}
                <code className="sig-mono">90%+</code>。两套体系各自按独立健康色带渲染，绝不横向拼表比较。
              </p>
            </div>

            {/* Side-by-Side Blueprint Cards: System A vs System B */}
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-stretch">
              {/* System A: Online Zero-LLM Retrieval Gauges (`rag_metrics.py`) */}
              <section className="lg:col-span-5 sig-card p-5 flex flex-col justify-between">
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2 pb-3.5 border-b border-[color:var(--sig-line)]">
                    <div>
                      <span className="sig-kicker text-[color:var(--sig-info)]">
                        SYSTEM A · ONLINE GAUGES
                      </span>
                      <h2 className="mt-1 text-lg font-bold">
                        在线零 LLM 检索健康度（rag_metrics.py）
                      </h2>
                    </div>
                    <span className="sig-badge sig-badge-info sig-mono">
                      Embedding-Only · 0 Ground Truth
                    </span>
                  </div>

                  {/* 3 Gauges */}
                  <div className="mt-4 space-y-3.5">
                    {ONLINE_RAG_GAUGES.map((g) => {
                      const barPct = Math.min(100, Math.round((g.value / g.excellent) * 100));
                      return (
                        <div
                          key={g.key}
                          className="rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3.5"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="sig-mono text-[13px] font-bold">{g.name}</span>
                            <span className={`sig-badge sig-mono ${g.badgeClass}`}>
                              {g.tierLabel}
                            </span>
                          </div>

                          <div className="mt-2 flex items-baseline justify-between gap-2">
                            <span className="sig-stat text-2xl">{g.value.toFixed(2)}</span>
                            <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                              {g.band}
                            </span>
                          </div>

                          <div className="mt-2 sig-progress">
                            <div
                              className="sig-progress-fill"
                              style={{ width: `${barPct}%` }}
                            />
                          </div>

                          <div className="mt-2 text-[11.5px] text-[color:var(--sig-dim)] leading-relaxed">
                            <div>
                              <strong className="text-[color:var(--sig-fg)]">对比维度：</strong>
                              {g.compares}
                            </div>
                            <div className="mt-0.5">{g.formula}</div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* System A Engineering Safeguards */}
                <div className="mt-4 pt-4 border-t border-[color:var(--sig-line)] space-y-2 text-[12px]">
                  <div className="sig-kicker">在线采集三条工程铁律</div>
                  <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2.5 leading-relaxed text-[color:var(--sig-dim)]">
                    <strong className="text-[color:var(--sig-fg)]">1. 废除自循环伪 100% 指标：</strong>
                    早期版本把召回切片再拿去和检索它的原 query 算 precision/recall，导致恒定虚高 ~100%，现已彻底移除。
                  </div>
                  <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2.5 leading-relaxed text-[color:var(--sig-dim)]">
                    <strong className="text-[color:var(--sig-fg)]">2. 降级检索拒写 Redis 缓存：</strong>
                    当 Dense 或 BM25 Sparse 任一路径发生降级，自动跳过 Redis 缓存落盘；缓存命中时由{" "}
                    <code className="sig-mono">_stats_from_cache</code> 标注{" "}
                    <code className="sig-mono">from_cache: true</code>，绝不把首次检索耗时冒充本次耗时。
                  </div>
                  <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] p-2.5 leading-relaxed text-[color:var(--sig-dim)]">
                    <strong className="text-[color:var(--sig-fg)]">
                      3. JD 路径延迟落库过 EXISTS 围栏：
                    </strong>
                    <code className="sig-mono">save_rag_metrics</code> 受{" "}
                    <code className="sig-mono">EXISTS (SELECT 1 FROM sessions …)</code>{" "}
                    保护，未建行时静默返回 False。JD 特训在流式出题阶段先暂存指标，等{" "}
                    <code className="sig-mono">create_session</code> 提交后再由{" "}
                    <code className="sig-mono">save_jd_rag_metrics</code> 落库，防止整条 JD 链路从看板静默消失。
                  </div>
                </div>
              </section>

              {/* System B: Frozen Recall Baseline (`baseline.json` + `test_rag_baseline_guard.py`) */}
              <section className="lg:col-span-7 sig-card p-5 flex flex-col justify-between">
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2 pb-3.5 border-b border-[color:var(--sig-line)]">
                    <div>
                      <span className="sig-kicker text-[color:var(--sig-accent)]">
                        SYSTEM B · FROZEN RECALL BASELINE
                      </span>
                      <h2 className="mt-1 text-lg font-bold">
                        离线冻结召回基准（backend/eval/reports/baseline.json）
                      </h2>
                    </div>
                    <span className="sig-badge sig-badge-success sig-mono">
                      test_rag_baseline_guard.py 守护
                    </span>
                  </div>

                  {/* Headline Metrics Grid */}
                  <div className="mt-4 grid grid-cols-2 sm:grid-cols-3 gap-3">
                    <div className="rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3.5">
                      <div className="sig-kicker text-[10.5px]">HIT@8 (POINT ESTIMATE)</div>
                      <div className="mt-1.5 sig-stat text-2xl">98.2%</div>
                      <div className="mt-1 sig-mono text-[11.5px] text-[color:var(--sig-dim)]">
                        54 / 55 queries 命中
                      </div>
                    </div>

                    <div className="rounded-[5px] border-2 border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_9%,var(--sig-bg))] p-3.5">
                      <div className="sig-kicker text-[10.5px] text-[color:var(--sig-accent)]">
                        WILSON 95% 置信下界（主口径）
                      </div>
                      <div className="mt-1.5 sig-stat text-2xl text-[color:var(--sig-accent)]">
                        90.4%
                      </div>
                      <div className="mt-1 sig-mono text-[11.5px] text-[color:var(--sig-dim)]">
                        exact: 0.9039 · 防饱和高估
                      </div>
                    </div>

                    <div className="rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3.5">
                      <div className="sig-kicker text-[10.5px]">MRR (MEAN RECIPROCAL RANK)</div>
                      <div className="mt-1.5 sig-stat text-2xl">0.8465</div>
                      <div className="mt-1 sig-mono text-[11.5px] text-[color:var(--sig-dim)]">
                        首个命中平均排位靠前
                      </div>
                    </div>

                    <div className="rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3.5">
                      <div className="sig-kicker text-[10.5px]">KW_COVERAGE &amp; PRECISION</div>
                      <div className="mt-1.5 sig-num text-base font-bold">
                        cov 0.8791 · prec 0.5409
                      </div>
                      <div className="mt-1 text-[11px] text-[color:var(--sig-dim)]">
                        关键词覆盖率与 Top-8 块精度
                      </div>
                    </div>

                    <div className="rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3.5">
                      <div className="sig-kicker text-[10.5px]">RETRIEVAL-HOP LATENCY</div>
                      <div className="mt-1.5 sig-num text-base font-bold">
                        p50 = 369 ms / p95 = 931 ms
                      </div>
                      <div className="mt-1 text-[11px] text-[color:var(--sig-dim)]">
                        仅含查询向量化 + Qdrant 检索跳
                      </div>
                    </div>

                    <div className="rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3.5">
                      <div className="sig-kicker text-[10.5px]">SINGLE FULL MISS</div>
                      <div className="mt-1.5 sig-mono text-base font-bold text-[color:var(--sig-danger)]">
                        hard-agent-24
                      </div>
                      <div className="mt-1 text-[11px] text-[color:var(--sig-dim)]">
                        55 题中唯一未命中样本（诚实保留）
                      </div>
                    </div>
                  </div>

                  {/* Difficulty Breakdown Strip */}
                  <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] px-3.5 py-2.5 flex items-center justify-between">
                      <span className="sig-mono text-[12px] font-semibold">easy 子集 (n=10)</span>
                      <span className="sig-badge sig-badge-success sig-mono">
                        Hit 100% / MRR 1.000
                      </span>
                    </div>
                    <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-bg)] px-3.5 py-2.5 flex items-center justify-between">
                      <span className="sig-mono text-[12px] font-semibold">hard 子集 (n=45)</span>
                      <span className="sig-badge sig-badge-info sig-mono">
                        Hit 97.8% (0.9778) / MRR 0.8124
                      </span>
                    </div>
                  </div>

                  {/* Provenance Strip */}
                  <div className="mt-4 rounded-[5px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] p-3.5">
                    <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                      <span className="sig-kicker flex items-center gap-1.5">
                        <ShieldCheck size={13} className="text-[color:var(--sig-success)]" />
                        PROVENANCE · 可复核溯源指纹（评测集漂移或跌破阈值时 pytest 自动失败）
                      </span>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      <span className="sig-badge sig-mono">generated: 2026-12-06</span>
                      <span className="sig-badge sig-badge-accent sig-mono">
                        embedding: text-embedding-v4
                      </span>
                      <span className="sig-badge sig-badge-info sig-mono">
                        vector_backend: qdrant
                      </span>
                      <span className="sig-badge sig-mono">path: topic_context</span>
                      <span className="sig-badge sig-mono">top_k=8</span>
                      <span className="sig-badge sig-mono">eval_set_sha256: e32d4215…</span>
                      <span className="sig-badge sig-mono">git_sha: efb2e3ef…</span>
                    </div>
                  </div>
                </div>

                {/* 3 Mandatory Caveats Prominently Listed */}
                <div className="mt-4 pt-4 border-t border-[color:var(--sig-line)] space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="sig-kicker text-[color:var(--sig-warning)] flex items-center gap-1.5">
                      <AlertTriangle size={13} />
                      MANDATORY CAVEATS · 引用 baseline.json 必须附带的三条方法学前提
                    </span>
                    <span className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                      3 / 3 Verbatim Bound
                    </span>
                  </div>

                  {BASELINE_CAVEATS.map((c) => (
                    <div
                      key={c.index}
                      className="rounded-[4px] border border-[color:color-mix(in_srgb,var(--sig-warning)_36%,var(--sig-line))] bg-[color:color-mix(in_srgb,var(--sig-warning)_4%,var(--sig-bg))] p-3"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-[12.5px] font-bold">{c.title}</span>
                        <span className="sig-badge sig-badge-warning sig-mono">{c.index}</span>
                      </div>
                      <p className="mt-1 text-[12px] leading-relaxed text-[color:var(--sig-fg)]">
                        {c.detailZh}
                      </p>
                      <div className="mt-1.5 sig-mono text-[10.5px] text-[color:var(--sig-dim)]">
                        baseline.json: &quot;{c.rawEn}&quot;
                      </div>
                    </div>
                  ))}
                </div>
              </section>
            </div>

            {/* Bottom Summary Strip */}
            <div className="sig-card px-4 py-3 flex flex-wrap items-center justify-between gap-3 bg-[color:var(--sig-surface)] text-[12px] text-[color:var(--sig-dim)]">
              <div className="flex items-center gap-2">
                <Gauge size={14} className="text-[color:var(--sig-accent)]" />
                <span>
                  重排器一致性保障：<code className="sig-mono">MAX_QUERY_CHARS=512</code>{" "}
                  硬约束下，多薄弱点查询采用<strong>按路独立重排再 RRF 融合</strong>，JD 长文本采用{" "}
                  <code className="sig-mono">_jd_signal_excerpt</code> 信号蒸馏而非前缀硬截断。
                </span>
              </div>
              <div className="flex items-center gap-3 sig-mono text-[11px]">
                <span className="inline-flex items-center gap-1 text-[color:var(--sig-success)]">
                  <CheckCircle2 size={12} /> 零后端请求
                </span>
                <span className="inline-flex items-center gap-1">
                  <Activity size={12} /> 脱敏示例快照
                </span>
                <span className="inline-flex items-center gap-1">
                  <BarChart3 size={12} /> 双轨标尺独立
                </span>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
