import { useState } from "react";
import type { ComponentType } from "react";
import {
  Target,
  FileText,
  BriefcaseBusiness,
  Brain,
  Code2,
  MessageSquare,
  ChevronDown,
  ArrowRight,
  ArrowDown,
  Shield,
  Workflow,
  Database,
  HardDrive,
  Activity,
  Terminal,
} from "lucide-react";

/* ─────────────────────────────────────────────────────────────
   LandingExtraSections — 访客首页增强交互模块
   1. InteractiveScenesExplorer：六种训练场景 .sig-row 索引 + .sig-collapse-grid 蓝图抽屉
   2. ArchitectureBlueprint：5 层端到端 2C2G 生产架构蓝图
   - 脱敏示例快照 · 零后端调用
   - 内部不包含滚动入场观察类名（外层由 Landing.tsx 统一包裹）
   ───────────────────────────────────────────────────────────── */

interface ArenaSceneItem {
  id: string;
  index: string;
  title: string;
  tag: string;
  desc: string;
  icon: ComponentType<{ size?: number; className?: string }>;
  inputContext: string[];
  coreEngine: string[];
  outputLoop: string[];
  demoPath: string;
  demoLabel: string;
}

const ARENA_SCENES: ArenaSceneItem[] = [
  {
    id: "scene-01",
    index: "01",
    title: "弱点狙击站",
    tag: "精准打击",
    desc: "选定领域走异步出题流水线，前几题精准命中历史薄弱点并按掌握度动态配难；支持流式逐题预览、按稳定题号原地修复与零 LLM 准备回放。",
    icon: Target,
    inputContext: [
      "当前领域 0–100 掌握度与难度带（概念辨析 / 场景应用 / 系统设计）",
      "排除用户已争议项后的历史高频薄弱点（带精确题号证据）",
      "Shared-Seed + 租户覆盖层知识库原文 & 最近 20 题语义去重",
    ],
    coreEngine: [
      "DrillPipeline 异步流式生成（set_stage 无 token 跨 yield 追踪）",
      "多薄弱点查询按路独立重排再 RRF 融合（突破 512 字符截断）",
      "单次共享修复预算按稳定题号 question_update 原地替换，ai_runs 幂等绑定",
    ],
    outputLoop: [
      "逐题 0–10 评分与结构化参考反馈，确定性加权更新领域掌握度",
      "新增薄弱点写入长期画像并纳入 SM-2 调度（连续 3 次 ≥7 分自动毕业）",
      "冻结最终题组快照，再次打开直接零 LLM 物化回放",
    ],
    demoPath: "/demo/profile",
    demoLabel: "画像与薄弱点闭环展台",
  },
  {
    id: "scene-02",
    index: "02",
    title: "实战模拟场",
    tag: "状态机模拟",
    desc: "简历面试由 LangGraph 状态机驱动（自我介绍、技术问答、项目深挖、反问收尾），围绕 5 类 Claim 逐层核验，连续 2 轮无新证据自动止损切换。",
    icon: FileText,
    inputContext: [
      "init_interview 一次性构建并字节级冻结的「简历 + 知识库 + 长期画像」系统前缀",
      "从项目经历提取的 5 类待核验 Claim（归属权 / 量化指标 / 技术实现 / 架构权衡 / 业务结果）",
      "technical / project_deep_dive 阶段有界动态检索注入独立 turn_ctx",
    ],
    coreEngine: [
      "LangGraph 5 个交互阶段（6 枚举态，含终态 end）有向状态机 + SqliteSaver（checkpoints.db 跨重启可恢复）",
      "三阶追问阶梯：事实核验 → 故障与资源边界 → 架构反事实取舍",
      "卡壳自动降阶给提示脚手架；连续 2 轮无新证据立即止损切下一锚点",
    ],
    outputLoop: [
      "多维胜任力总评 + 逐阶段证据核验单 + 逐字稿复盘定位",
      "Mem0 风格二阶段画像合并（ADD / UPDATE / IMPROVE / NOOP）与向量入库",
      "命中网关前缀缓存的调用实时记入 llm_usage_store 审计账本",
    ],
    demoPath: "/demo/interview",
    demoLabel: "状态机模拟面试展台",
  },
  {
    id: "scene-03",
    index: "03",
    title: "岗位特训营",
    tag: "定向突破",
    desc: "贴入目标岗位 JD，硬性门槛独立单列，缺口拆分为表达、证据不足与真实缺口三层并输出四档定性结论，联动简历与知识库生成定制考题。",
    icon: BriefcaseBusiness,
    inputContext: [
      "完整目标岗位 JD 文本（_jd_signal_excerpt 蒸馏技术要求，避免前缀截在公司简介）",
      "候选人个人简历锚点、长期能力画像与历史失分热区",
      "Dense + BM25 RRF 混合召回的岗位对口知识库原文快照",
    ],
    coreEngine: [
      "硬性门槛独立审核表（拒绝缺乏依据的“78% 伪精确匹配度”）",
      "expression_gaps / evidence_gaps / capability_gaps 三层结构化拆解",
      "出题成功 create_session 后延迟执行 save_jd_rag_metrics 跨过 EXISTS 围栏",
    ],
    outputLoop: [
      "四档定性投递建议 + 8 道紧贴岗位技术栈与个人盲区的定向考题",
      "同一会话评分严格复用出题阶段锁定的服务端知识快照，防标准漂移",
      "暴露出的真实能力缺口无缝交接至教练助手排定冲刺补强计划",
    ],
    demoPath: "/demo/job-prep",
    demoLabel: "岗位缺口拆解展台",
  },
  {
    id: "scene-04",
    index: "04",
    title: "知识训练场",
    tag: "散落 / 聚合",
    desc: "支持按领域散落抽卡与基于简历锚点的全库聚合出卡；严格基于知识库原文生成，缺口可显式 AI 补写进独立笔记，并接入 SM-2 到期复习。",
    icon: Brain,
    inputContext: [
      "散落模式：自选启用 topic 原文语料（Shared-Seed 只读种子 + 个人覆盖层）",
      "聚合模式：简历 PDF 拆解『经历锚点 → 追问知识点』全库词法确定性召回",
      "SM-2 到期复习队列（ease_factor ≥ 1.3）与各锚点已出卡频次",
    ],
    coreEngine: [
      "严格基于知识库原文出卡，零原文命中标为缺口，绝不靠模型幻觉硬编",
      "聚合构建脱离 HTTP 请求生命周期，失败重建不覆盖上次成功 payload",
      "空白锚点支持显式『AI 补写』落入用户可见可改的 resume_gaps 领域后再绑定",
    ],
    outputLoop: [
      "带 resume_point_id / resume_link 或 ai_supplement 溯源标签的知识闪卡",
      "自评掌握程度实时驱动 SM-2 下次复习间隔计算",
      "编辑或软删除内置语料通过 POSIX 墓碑与 overlay 增量触发索引重建",
    ],
    demoPath: "/demo/knowledge",
    demoLabel: "知识库与聚合卡片展台",
  },
  {
    id: "scene-05",
    index: "05",
    title: "算法竞技场",
    tag: "错题闭环",
    desc: "刷题收藏、错题回顾、AI 解题陪练 —— 反复出错的题自动进入高频复习队列，与助手检索工具打通。",
    icon: Code2,
    inputContext: [
      "高频手撕算法题单、个人解题思路记录与边界条件易错笔记",
      "历史错题重试次数、时间/空间复杂度卡点与熟练度标记",
      "与项目工程场景关联的数据结构考点（如 LRU 环形缓冲、最小堆调度）",
    ],
    coreEngine: [
      "结构化算法卡片沉淀（核心不变量、边界用例、复杂度权衡）",
      "反复出错条目自动汇入高频错题热区，拒绝刷完即忘",
      "向悬浮教练助手暴露只读工具 search_algorithm_cards 实现跨场景联查",
    ],
    outputLoop: [
      "个人可检索算法错题本与考前速览卡片清单",
      "教练在排定 7 天冲刺计划或备面排雷时自动联动提醒对应手撕考点",
      "形成『八股原理 + 项目工程边界 + 手撕代码不变量』三位一体复盘",
    ],
    demoPath: "/demo/assistant",
    demoLabel: "教练联动检索展台",
  },
  {
    id: "scene-06",
    index: "06",
    title: "问答演练场",
    tag: "知识回流",
    desc: "自由追问任意技术点；好答案一键沉淀为知识卡片，回流进你的知识库覆盖层参与后续出题。",
    icon: MessageSquare,
    inputContext: [
      "日常复盘或阅读源码时随时产生的技术追问与架构对比疑惑",
      "当前会话多轮追问上下文与个人代码实验笔记",
      "目标归属知识库 topic 目录（支持直接关联既有专题）",
    ],
    coreEngine: [
      "30s 空闲心跳保活的流式技术深挖问答（兼容外层 Nginx 反代长连接）",
      "一键提炼核心问答并写入 data/users/{uid}/knowledge_overlay 租户覆盖层",
      "写入同时登记 pending_index_rebuilds 意图日志，后台队列增量向量化",
    ],
    outputLoop: [
      "个人专属 Markdown 知识笔记与可复习知识卡片",
      "新沉淀笔记即刻参与下一轮专项、岗位特训与简历深挖的 Hybrid RAG 召回",
      "真正打通『自由提问解惑 → 沉淀私有语料 → 后续考题检验』闭环",
    ],
    demoPath: "/demo/knowledge",
    demoLabel: "知识回流与覆盖层展台",
  },
];

export function InteractiveScenesExplorer({
  onOpenDemo,
}: {
  onOpenDemo: (subPath: string) => void;
}) {
  const [openId, setOpenId] = useState<string>("scene-01");

  const toggleScene = (id: string) => {
    setOpenId((prev) => (prev === id ? "" : id));
  };

  return (
    <div>
      {/* Subtle interactive hint bar */}
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <span className="sig-mono text-[11.5px] text-[color:var(--sig-dim)]">
          // 点击任一场景行展开「输入上下文 → 核心执行引擎 → 闭环产出」三栏蓝图
        </span>
        <span className="sig-badge sig-mono">脱敏示例快照 · 零后端调用</span>
      </div>

      <div className="sig-hr" />

      {ARENA_SCENES.map((scene) => {
        const Icon = scene.icon;
        const isOpen = openId === scene.id;

        return (
          <div key={scene.id}>
            <button
              type="button"
              aria-expanded={isOpen}
              aria-controls={`${scene.id}-drawer`}
              onClick={() => toggleScene(scene.id)}
              className={`sig-row group w-full text-left flex items-start sm:items-center gap-3 sm:gap-5 md:gap-10 py-5 sm:py-7 md:py-8 ${
                isOpen
                  ? "bg-[color:color-mix(in_srgb,var(--sig-accent)_5%,transparent)] pl-3 sm:pl-5"
                  : ""
              }`}
            >
              <span
                className={`sig-row-num sig-num text-sm md:text-base w-7 sm:w-10 pt-1 sm:pt-0 shrink-0 ${
                  isOpen
                    ? "text-[color:var(--sig-accent)] font-bold"
                    : "text-[color:var(--sig-faint)]"
                }`}
              >
                {scene.index}
              </span>

              <div className="flex-1 min-w-0">
                <div className="flex flex-wrap items-center gap-2 sm:gap-2.5">
                  <h3 className="text-lg md:text-2xl font-semibold tracking-[-0.01em]">
                    {scene.title}
                  </h3>
                  <span className="sig-badge sig-mono lg:hidden">{scene.tag}</span>
                </div>
                <p className="mt-1.5 text-[13px] sm:text-[13.5px] md:text-sm text-[color:var(--sig-dim)] max-w-2xl leading-relaxed">
                  {scene.desc}
                </p>
              </div>

              <span className="sig-kicker hidden lg:block shrink-0">{scene.tag}</span>

              <div className="flex items-center gap-2 sm:gap-3 shrink-0 pr-1 pt-1 sm:pt-0">
                <Icon
                  size={21}
                  className={`hidden sm:block transition-colors ${
                    isOpen
                      ? "text-[color:var(--sig-accent)]"
                      : "text-[color:var(--sig-faint)] group-hover:text-[color:var(--sig-accent)]"
                  }`}
                />
                <ChevronDown
                  size={17}
                  className={`text-[color:var(--sig-dim)] transition-transform duration-200 ${
                    isOpen ? "rotate-180 text-[color:var(--sig-accent)]" : ""
                  }`}
                />
              </div>
            </button>

            {/* Expandable Blueprint Drawer */}
            <div
              id={`${scene.id}-drawer`}
              className="sig-collapse-grid"
              data-open={isOpen ? "true" : "false"}
            >
              <div>
                <div className="pb-6 pt-1 px-1 md:px-4">
                  <div className="rounded-[6px] border border-[color:var(--sig-line-2)] bg-[color:var(--sig-surface)] overflow-hidden">
                    <div className="grid grid-cols-1 md:grid-cols-3 gap-px bg-[color:var(--sig-line)]">
                      {/* Column 1: 输入上下文 */}
                      <div className="bg-[color:var(--sig-surface)] p-4 md:p-5">
                        <div className="sig-kicker text-[11px] text-[color:var(--sig-info)]">
                          01 / 输入上下文
                        </div>
                        <ul className="mt-2.5 space-y-2 text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                          {scene.inputContext.map((line) => (
                            <li key={line} className="flex items-start gap-2">
                              <span className="sig-mono text-[color:var(--sig-info)]">▹</span>
                              <span>{line}</span>
                            </li>
                          ))}
                        </ul>
                      </div>

                      {/* Column 2: 核心执行引擎 */}
                      <div className="bg-[color:var(--sig-surface)] p-4 md:p-5">
                        <div className="sig-kicker text-[11px] text-[color:var(--sig-accent)]">
                          02 / 核心执行引擎
                        </div>
                        <ul className="mt-2.5 space-y-2 text-[12.5px] leading-relaxed text-[color:var(--sig-fg)]">
                          {scene.coreEngine.map((line) => (
                            <li key={line} className="flex items-start gap-2">
                              <span className="sig-mono text-[color:var(--sig-accent)]">▹</span>
                              <span>{line}</span>
                            </li>
                          ))}
                        </ul>
                      </div>

                      {/* Column 3: 真实产出与闭环回流 */}
                      <div className="bg-[color:var(--sig-surface)] p-4 md:p-5">
                        <div className="sig-kicker text-[11px] text-[color:var(--sig-success)]">
                          03 / 真实产出与闭环回流
                        </div>
                        <ul className="mt-2.5 space-y-2 text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
                          {scene.outputLoop.map((line) => (
                            <li key={line} className="flex items-start gap-2">
                              <span className="sig-mono text-[color:var(--sig-success)]">▹</span>
                              <span>{line}</span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    </div>

                    {/* Drawer Footer CTA */}
                    <div className="px-4 md:px-5 py-3 border-t border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] flex flex-wrap items-center justify-between gap-3">
                      <span className="sig-mono text-[11.5px] text-[color:var(--sig-dim)]">
                        关联展台：{scene.demoLabel}（{scene.demoPath}） · 脱敏示例快照 · 零后端调用
                      </span>
                      <button
                        type="button"
                        onClick={() => onOpenDemo(scene.demoPath)}
                        className="sig-btn sig-btn-accent sig-mono text-[12px] py-2 px-3.5"
                      >
                        进入该展台实操预览 →
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <div className="sig-hr" />
          </div>
        );
      })}
    </div>
  );
}

interface BlueprintLayer {
  id: string;
  index: string;
  code: string;
  title: string;
  icon: ComponentType<{ size?: number; className?: string }>;
  pills: string[];
  tradeoffTitle: string;
  tradeoffDetail: string;
  verifiedEvidence: string;
}

const BLUEPRINT_LAYERS: BlueprintLayer[] = [
  {
    id: "layer-1",
    index: "01",
    code: "INGRESS & SECURITY",
    title: "接入与安全层",
    icon: Shield,
    pills: [
      "Nginx X-Forwarded-Proto 白名单 + 30s SSE 保活",
      "5 层有序 ASGI 中间件",
      "IPv6 SSRF 纵深防御",
    ],
    tradeoffTitle: "为什么中间件注册顺序和异常兜底位置不能随便挪动？",
    tradeoffDetail:
      "最终外→内栈固定为 ServerError → CORS → RequestContext → BodyLimit → Exception。CORS 必须在 RequestContext 外层，否则兜底 500 响应丢失跨域头；RequestContext 必须在 BodyLimit 外层，否则 413 拒单时诊断号尚未绑定。出站探测同时拦截 IPv4/IPv6 私网、环回与映射地址防 SSRF。",
    verifiedEvidence: "deploy/nginx/offer-sse.conf · backend/main.py · backend/utils/outbound.py",
  },
  {
    id: "layer-2",
    index: "02",
    code: "BOUNDED ORCHESTRATION",
    title: "受限编排与引擎层",
    icon: Workflow,
    pills: [
      "LangGraph 简历状态机",
      "专项/JD 异步流水线",
      "单 Agent + 19 Tools + 7 渐进披露 Skills + ToolPolicy/TurnBudget",
    ],
    tradeoffTitle: "不滥用多智能体：只在真正需要状态持久化的地方用图编排",
    tradeoffDetail:
      "仅 5 个交互阶段（6 枚举态，含终态 end）的简历模拟面试使用 LangGraph StateGraph + SqliteSaver；专项与岗位特训采用轻量异步流水线并用裸 set_stage 避免跨 yield 持有 contextvar token 报错。悬浮助手采用单 Agent + 19 工具 + 7 套三层渐进披露技能（首轮目录 → SKILL.md → references/*.md），受 3+1 轮、单轮 ≤4 调用、并发 ≤2 与 PolicyContext 对称锁刚性约束。",
    verifiedEvidence: "graphs/resume_interview.py · assistant.py · assistant_policy.py · assistant_skills_loader.py",
  },
  {
    id: "layer-3",
    index: "03",
    code: "HYBRID RAG & FAILOVER",
    title: "混合检索与模型容错层",
    icon: Database,
    pills: [
      "Shared-Seed CoW + Qdrant on-disk/int8 + BM25 RRF + 按路重排",
      "多渠道冷却隔离 + 阴性对照推理探针",
    ],
    tradeoffTitle: "内置语料零重复占盘，后台限流绝不牵连前台提问",
    tradeoffDetail:
      "新账号共享只读种子 kb_seed_<ns>_<hash32> 并用租户 overlay + 墓碑文件实现写时复制；Qdrant 原始向量与 HNSW 落盘、int8 常驻 RAM 控制在 192MiB 内。多薄弱点按路独立重排再 RRF 融合；后台建索引遇到的 429 与前台 60s 渠道冷却严格隔离，并用阴性对照探针识破静默吞参数网关。",
    verifiedEvidence: "seed_knowledge.py · hybrid_retrieval.py · reranker.py · channel_manager.py · reasoning_probe.py",
  },
  {
    id: "layer-4",
    index: "04",
    code: "TRANSACTION & RECOVERY",
    title: "事务存储与崩溃恢复层",
    icon: HardDrive,
    pills: [
      "SQLite WAL 单库 + SAVEPOINT",
      "ai_runs 幂等键与租约",
      "pending_index_rebuilds & pending_memory_sync 双 Outbox",
    ],
    tradeoffTitle: "单进程有界持久态：浏览器刷新不丢进度，进程重启不丢索引意图",
    tradeoffDetail:
      "全部业务表收敛于单文件 SQLite（WAL 模式 + 5s busy_timeout + 嵌套 SAVEPOINT）。长耗时训练创建通过 ai_runs 幂等键与租约加锁，前端断连后双后台 worker 继续完结，重连按单调游标续读；双崩溃安全 Outbox 确保已上传文档与已更新画像在容器重启后自动补齐向量化。",
    verifiedEvidence: "storage/database.py · rebuild_queue.py · memory_sync_outbox.py · ai_runtime.py",
  },
  {
    id: "layer-5",
    index: "05",
    code: "ZERO-DEP OBSERVABILITY",
    title: "2C2G 零依赖可观测层",
    icon: Activity,
    pills: [
      "_USER_CELL 跨线程 request_id",
      "300 条脱敏错误环",
      "NULL/0 分离 Token 账本",
      "/diagnostics 独立容错",
    ],
    tradeoffTitle: "省下 300MB 外部监控栈内存，把排障闭环直接装进单进程",
    tradeoffDetail:
      "不引入 Prometheus / psutil / structlog：RSS 直接读 /proc/self/statm；request_id 经 _USER_CELL 与 EmbeddingTask.origin_request_id 穿透线程池及后台 worker；root logger 挂载 300 条脱敏错误环（约 1–2MB RAM，零写放大）；Token 账本严格分离 NULL 与 0 验证前缀缓存命中率，/diagnostics 逐区块独立容错。",
    verifiedEvidence: "utils/request_context.py · utils/error_store.py · storage/llm_usage_store.py · routers/diagnostics.py",
  },
];

export function ArchitectureBlueprint({
  onOpenDemo,
}: {
  onOpenDemo: (subPath: string) => void;
}) {
  const [selectedLayerId, setSelectedLayerId] = useState<string>("layer-2");
  const activeLayer =
    BLUEPRINT_LAYERS.find((l) => l.id === selectedLayerId) ?? BLUEPRINT_LAYERS[1];

  return (
    <div className="space-y-5">
      {/* Top Meta Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2 text-[12px] text-[color:var(--sig-dim)]">
          <Terminal size={14} className="text-[color:var(--sig-accent)]" />
          <span className="sig-mono font-semibold text-[color:var(--sig-fg)]">
            END-TO-END PRODUCTION TOPOLOGY (2C2G HOST · 880 MiB TOTAL CONTAINER CAP)
          </span>
        </div>
        <span className="sig-badge sig-mono">脱敏示例快照 · 零后端调用</span>
      </div>

      {/* Main 12-Col Grid: 5-Layer Stack on Left (7 cols) + Active Layer Deep-Dive on Right (5 cols) */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
        {/* Left: 5-Layer Blueprint Stack */}
        <div className="lg:col-span-7 space-y-2">
          {BLUEPRINT_LAYERS.map((layer, idx) => {
            const Icon = layer.icon;
            const selected = layer.id === activeLayer.id;

            return (
              <div key={layer.id}>
                {idx > 0 && (
                  <div className="flex justify-center py-0.5">
                    <ArrowDown
                      size={14}
                      className={
                        selected
                          ? "text-[color:var(--sig-accent)]"
                          : "text-[color:var(--sig-faint)]"
                      }
                    />
                  </div>
                )}

                <button
                  type="button"
                  aria-pressed={selected}
                  onClick={() => setSelectedLayerId(layer.id)}
                  className={`w-full text-left rounded-[6px] border p-4 transition-all ${
                    selected
                      ? "border-[color:var(--sig-accent)] bg-[color:color-mix(in_srgb,var(--sig-accent)_8%,var(--sig-surface))] shadow-[3px_3px_0_var(--sig-fg)]"
                      : "border-[color:var(--sig-line-2)] bg-[color:var(--sig-surface)] hover:border-[color:var(--sig-fg)]"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2.5">
                      <span
                        className={`sig-num text-xs font-bold ${
                          selected
                            ? "text-[color:var(--sig-accent)]"
                            : "text-[color:var(--sig-faint)]"
                        }`}
                      >
                        L{layer.index}
                      </span>
                      <Icon
                        size={16}
                        className={
                          selected
                            ? "text-[color:var(--sig-accent)]"
                            : "text-[color:var(--sig-dim)]"
                        }
                      />
                      <span className="text-sm md:text-[15px] font-bold tracking-[-0.01em]">
                        {layer.title}
                      </span>
                    </div>
                    <span className="sig-kicker text-[10.5px]">{layer.code}</span>
                  </div>

                  <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                    {layer.pills.map((pill, pillIdx) => (
                      <span key={pill} className="inline-flex items-center gap-1.5">
                        {pillIdx > 0 && layer.id === "layer-1" && (
                          <span className="sig-mono text-[11px] text-[color:var(--sig-accent)]">
                            →
                          </span>
                        )}
                        <span
                          className={`sig-badge sig-mono text-[11px] ${
                            selected ? "sig-badge-accent" : ""
                          }`}
                        >
                          {pill}
                        </span>
                      </span>
                    ))}
                  </div>
                </button>
              </div>
            );
          })}
        </div>

        {/* Right: Active Layer Engineering Tradeoff & Jump Panel */}
        <div className="lg:col-span-5 lg:sticky lg:top-20 space-y-4">
          <div className="sig-card p-5 border-[color:var(--sig-line-2)]">
            <div className="flex items-center justify-between gap-2">
              <span className="sig-kicker text-[color:var(--sig-accent)]">
                LAYER {activeLayer.index} · {activeLayer.code}
              </span>
              <span className="sig-badge sig-badge-accent sig-mono">{activeLayer.title}</span>
            </div>

            <h3 className="mt-3 text-base md:text-lg font-bold leading-snug">
              {activeLayer.tradeoffTitle}
            </h3>

            <p className="mt-2.5 text-[13px] leading-relaxed text-[color:var(--sig-dim)]">
              {activeLayer.tradeoffDetail}
            </p>

            <div className="mt-4 pt-3.5 border-t border-[color:var(--sig-line)]">
              <div className="sig-kicker text-[10.5px] mb-1.5">CODEBASE EVIDENCE / 对应实现模块</div>
              <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface-2)] px-3 py-2 sig-mono text-[11.5px] text-[color:var(--sig-fg)] break-words">
                {activeLayer.verifiedEvidence}
              </div>
            </div>
          </div>

          {/* Quick Jump Buttons */}
          <div className="sig-card p-4 bg-[color:var(--sig-surface-2)] space-y-3">
            <div className="sig-kicker text-[11px]">
              VISITOR SHOWROOM · 免登录直达交互展厅
            </div>
            <p className="text-[12.5px] text-[color:var(--sig-dim)] leading-relaxed">
              无需注册账号，直接进入零后端调用的全功能脱敏展厅，逐层核验教练工具围栏、2C2G 容器诊断与冻结 RAG 评测报告。
            </p>
            <div className="flex flex-wrap gap-2.5">
              <button
                type="button"
                onClick={() => onOpenDemo("/demo")}
                className="sig-btn sig-btn-accent sig-mono text-[12px] py-2.5 px-3.5 w-full sm:w-auto justify-center"
              >
                浏览完整交互展厅 (/demo) <ArrowRight size={14} />
              </button>
              <button
                type="button"
                onClick={() => onOpenDemo("/demo/diagnostics")}
                className="sig-btn sig-mono text-[12px] py-2.5 px-3.5 w-full sm:w-auto justify-center"
              >
                查看 2C2G 运维与 RAG 看板 →
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
