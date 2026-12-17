# SparkOffer

> **点燃你的 Offer：AI 驱动的自适应面试训练与能力成长闭环。**

[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-19-61DAFB.svg)](https://react.dev/)
[![LangGraph](https://img.shields.io/badge/LangGraph-StateGraph-1C3C3C.svg)](https://www.langchain.com/langgraph)
[![Qdrant](https://img.shields.io/badge/Qdrant-on--disk%2Bint8-DC244C.svg)](https://qdrant.tech/)
[![Tests](https://img.shields.io/badge/Tests-1%2C858%2B%20pytest%20%7C%2058%20Playwright-2EA043.svg)](#已核验工程证据摘要)
[![Docker](https://img.shields.io/badge/Docker-2C2G%20Ready-2496ED.svg)](DEPLOYMENT.md)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[English](README.en.md)

### 在线体验

- **在线首页**：https://offer.lxinyer.com
- **免登录 6 展台交互展厅**：**https://offer.lxinyer.com/demo**
  > *注：生产环境默认关闭公开注册（`ALLOW_REGISTRATION=false`），访客与面试官可直接进入 `/demo` 免账号实操全部 6 大核心模块（岗位特训与准备回放、实战面试与 Claim 追问、知识聚合闪卡、画像证据质疑、7 技能教练助手围栏、2C2G 零依赖诊断看板），全链路零后端调用、0 Token 消耗。*

---

## 项目介绍

SparkOffer 是一个面向技术岗求职者的 **自适应 AI 面试训练与跨会话能力建模系统**。

市面上的面试工具大多停留在“答完即结束”的一次性问答——题目随机、匹配度给一个没有统计依据的百分比、下次再来又从零开始。SparkOffer 把每一次训练沉淀为**可追溯、可纠偏、按遗忘曲线持续收敛的能力闭环**：结合目标岗位 JD、个人简历与自有知识库定向出题，评估后完成 Mem0 风格二阶段长期画像合并、崩溃安全向量入库与 SM-2 间隔复习调度，驱动下一轮精准追击短板。

### 普通 AI 面试工具 vs SparkOffer

| 维度 | 普通 AI 面试工具 | SparkOffer |
| --- | --- | --- |
| **训练连续性** | 单次会话答完归零，重复刷已会概念 | 三层上下文融合（长期画像 + 0–100 领域掌握度 + 会话/RAG）+ SM-2 间隔复习，薄弱点需 **连续 3 次 `≥7` 分** 才毕业 |
| **岗位匹配与追问** | 输出伪精确“匹配度 78%”；追问浅尝辄止或卡壳时车轮战 | **硬性门槛独立置顶**（绝不用加分项抵消）+ **表达 / 证据 / 真实三层缺口** + 四档投递建议；简历面试覆盖 **5 类 Claim 核验与连续 2 轮无新证据止损** |
| **知识库与闪卡** | 纯靠模型参数记忆，或每用户重复切块建库 | **Shared-Seed Copy-on-Write** 共享种子库 + **Dense & 租户级 BM25 `v2` RRF 混合检索** + 按路重排；**简历锚点聚合闪卡**仅基于原文出卡，缺口显式隔离 |
| **Agent 与副作用治理** | 超长系统提示词堆砌，或重型多 Agent 不可控跳转 | **单 Agent + 19 工具 + 7 套三级渐进披露教练技能** + `ToolPolicy` 对称互斥围栏 + `ai_runs` 幂等租约与 **单读事务 0-LLM 物化回放** |
| **记忆纠偏与生产运维** | 模型误判标签自我强化；异步写库静默丢失；依赖重型监控栈 | **学习证据与模型原始评分分离**（用户可质疑剔除调度、不篡改历史分数）+ **双 Outbox 崩溃恢复** + 共享 **2C2G（后端 576 MiB）** 零外部监控栈 `/diagnostics` |

---

## 系统架构

```mermaid
flowchart TB
    subgraph FE["前端 · React 19 + Vite 8 + Tailwind CSS v4"]
        Landing["访客首页 / 与免登录 6 展台展厅 /demo/*<br/>(零后端调用 · 0 Token)"]
        Workspaces["流式训练工作台<br/>/job-prep · /interview · /training · /knowledge-training · /profile"]
        CoachUI["悬浮教练面板 & 零依赖诊断页 /diagnostics"]
    end

    subgraph Engines["核心编排与受限 Agent 层 (FastAPI)"]
        LG["实战模拟面试 · resume_interview.py<br/>唯一 LangGraph StateGraph (5 交互阶段 / 6 枚举态)<br/>SqliteSaver 断点续接 · 冻结前缀缓存 + turn_ctx 动态检索"]
        Pipelines["显式异步训练流水线<br/>topic_drill.py (10 题自适应 + question_update 原地修复)<br/>job_prep.py (8 题定向 4..8 + 硬门槛置顶 & 三层缺口)"]
        Coach["悬浮教练助手 · assistant.py<br/>单 Agent + 19 工具 (17 read / 1 navigate / 1 action)<br/>7 套三级渐进披露 Skills · 3 轮×4 调用 · ToolPolicy 对称围栏"]
    end

    subgraph Loop["跨会话能力闭环与混合检索"]
        Eval["LLM 逐题评估 → 确定性加权掌握度 & SM-2 调度<br/>Mem0 风格二阶段画像合并 (ADD / UPDATE / NOOP)<br/>WeakPointEvidence 证据与评分分离"]
        HybridRAG["Shared-Seed CoW 知识库 + Hybrid RAG<br/>kb_seed 全局只读种子 + 租户 overlay + POSIX tombstone<br/>Dense ∥ 租户级 BM25 v2 → RRF → 0.85 去重 → 按路重排"]
    end

    subgraph Infra["持久化可靠性与 2C2G 资源治理 (576 / 192 / 80 / 32 MiB)"]
        SQLite["SQLite WAL (interviews.db + checkpoints.db)<br/>ai_runs 幂等键/租约/500 事件 0-LLM 物化回放<br/>双 Outbox: pending_index_rebuilds + pending_memory_sync"]
        Qdrant["Qdrant (on-disk + int8 量化)<br/>知识库索引 + 单 collection 多租户记忆向量 (≤500/用户)"]
        Redis["Redis 7 (allkeys-lru, --save '')<br/>检索快照缓存 (降级自动旁路)"]
    end

    FE --> Engines
    LG --> Eval
    Pipelines --> Eval
    Engines --> HybridRAG
    Eval --> SQLite
    Eval --> Qdrant
    HybridRAG --> Qdrant
    HybridRAG --> Redis
    Coach --> SQLite
```

---

## 核心亮点

### 1. 三层上下文融合与差异化编排引擎

不从固定题库随机抽题，也不为套框架而将所有流程硬塞进状态机：

```text
┌─ Layer 3 · 长期画像 ──────────────────────────────────────┐
│  跨领域强弱项 · 思维与表达模式 · 已排除争议项的活跃薄弱点  │
├─ Layer 2 · 领域掌握度与复习队列 ──────────────────────────┤
│  0–100 掌握度 · SM-2 到期项 · 历史题号级学习证据          │
├─ Layer 1 · 会话实时上下文 ────────────────────────────────┤
│  简历原文切片 · JD 尾部高信号蒸馏 · Hybrid RAG · 近 20 题去重 │
└───────────────────────────────────────────────────────────┘
         ├─→ 专项训练异步流水线 (DrillPipeline)：10 题自适应 + 按稳定题号原地替换预览
         ├─→ 岗位备面异步流水线 (job_prep)：硬性门槛单列 + 三层缺口 + 8 道定向考题 (4..8)
         └─→ 实战面试状态机 (唯一 LangGraph StateGraph)：5 交互阶段 + 5 类 Claim 2 轮止损
```

- **难度随掌握度自适应**：掌握度 `0–30` 聚焦概念辨析，`30–60` 进入场景应用，`60–100` 拉升至系统设计与架构权衡；前 3 题优先狙击历史薄弱点与到期复习项。
- **字节级前缀缓存隔离**：`resume_interview.py` 在开场构建并跨轮冻结 `state["system_prompt"]` 逐字节一致以命中网关前缀缓存；技术面与项目深挖阶段的动态补充检索经 XML/评估标记转义后注入每轮末尾易失的 `turn_ctx`。

### 2. 训练 → LLM 评估 → 确定性调度 → 崩溃安全记忆闭环

```text
作答 → LLM 逐题打分与薄弱点提取
     → 确定性加权掌握度更新（confidence = 难度/5 × 得分/10）与 SM-2 复习排期
     → Mem0 风格二阶段画像合并（Extract → ADD / UPDATE / NOOP；毕业门控交由 SM-2 连续 3 次 ≥7）
     → pending_memory_sync Outbox 崩溃安全向量入库（require_complete=True 校验完整性）
     → 证据与评分分离（用户质疑即时剔除推荐与复习，保留原始评分不篡改）
```

- **打分与调度的职责边界**：单题评分与画像语义归并由 LLM 完成；掌握度加权更新、SM-2 `ease_factor ≥ 1.3` 排期及“连续 3 次 `≥7` 分毕业”均由确定性代码执行。

### 3. 单 Agent + 19 工具 + 7 套三级渐进披露教练技能

- **三级渐进披露（Progressive Disclosure）**：悬浮教练助手拒绝将 7 套长 SOP 硬塞进系统提示词——首轮仅暴露精简技能目录 → Round 1 按需调 `read_coach_guide` 加载目标 `SKILL.md` → Round 2 并发调用只读工具取证 → Round 3 按需读取 `references/*.md` 评分细则，全程受 `MAX_TOOL_ROUNDS=3`、`MAX_TOOLS_PER_ROUND=4`、`TOOL_CONCURRENCY=2`、`TURN_RESOURCE_CHAR_BUDGET=24000` 约束，并由 `TurnContextLedger` 写入 `assistant_turns` 审计。
- **`ToolPolicy` 对称围栏**：19 个工具严格划分为 `17 read + 1 navigate + 1 action`（未知工具默认 fail-closed 归为 `action`），单轮禁止同时触发页面跳转与创建训练（`WAITING_FOR_USER` / `DUPLICATE_NAVIGATION` / `READ_ONLY_TURN`）。

### 4. 六大核心训练场景

| 场景 | 核心机制 |
| --- | --- |
| **弱点狙击站** | 选定技术领域，`DrillPipeline` 动态生成 **10 道**自适应题目，有限修复预算内支持 `question_update` 原地替换预览 |
| **实战模拟场** | **唯一 LangGraph `StateGraph`** 驱动（`greeting → self_intro → technical → project_deep_dive → reverse_qa → end`），支持 SQLite 断点续接与 5 类 Claim 2 轮止损 |
| **岗位特训营** | 独立置顶 `hard_requirements`，拆解表达/证据/真实三层缺口与四档结论，联动简历与知识快照生成 **8 道**岗位定制题（`4..8`） |
| **知识训练场** | 支持按领域抽样的**散落模式**与按简历锚点跨全库词法召回绑定的**聚合模式**；严格基于原文出卡，未覆盖项标为缺口并支持显式补写进 `resume_gaps` |
| **算法竞技场** | 算法题目收藏、错题复盘、AI 解题思路陪练 |
| **问答演练场** | 围绕任意技术疑点自由深挖，优质问答一键沉淀回个人知识库并触发增量索引 |

---

## 已核验工程证据摘要

以下指标与实现边界均可直接从仓库源码、冻结评测报告与自动化测试套件复核（详见 [19_当前架构基准.md](项目技术文档/19_当前架构基准.md) 与 [面试5分钟演示与简历表达_20261216.md](项目技术文档/34_项目展示与面试讲解_20261216/面试5分钟演示与简历表达_20261216.md)）：

- **受限教练 Agent（`19 Tools + 7 Skills`）**：`17 read + 1 navigate + 1 action`，`3` 轮工具上限 × 每轮 `4` 调用（`2` 并发），单轮技能资源预算 `24,000` 字符，配套 **28 条**零 LLM 技能路由回归用例（`tests/assistant_skill_routing_cases.yaml`）。
- **求职特化建模**：JD 备面单列硬性门槛、输出三层缺口与四档定性投递建议；简历面试覆盖 5 类 Claim（归属权 / 量化指标 / 技术实现 / 架构权衡 / 业务结果），连续 2 轮无新证据即止损切换；聚合闪卡采用确定性词法召回，零模型脑补出卡。
- **Shared-Seed CoW + Hybrid RAG 冻结基线**：全局只读种子 `kb_seed_<ns>_<hash32>` + 租户 `knowledge_overlay/` + `.seed_knowledge_state/` POSIX tombstone（含 `A → B → A` ABA 退役防护）；Dense + 租户级 BM25 `v2` RRF 融合 + 按路重排 + `_jd_signal_excerpt` 尾部需求蒸馏。入库冻结报告 [baseline.json](backend/eval/reports/baseline.json)（`n=55`，`easy 10 / hard 45`，`text-embedding-v4`，`qdrant`，`topic_context`，`top_k=8`）：**`Hit@8 = 98.2%`（`54/55`）**、**Wilson 95% 置信下界 `90.4%`**、`MRR = 0.8465`、检索跳延迟 `p50 = 369 ms / p95 = 931 ms`（注：基于关键词代理相关性判定，由 `tests/test_rag_baseline_guard.py` 门禁防漂移）。
- **持久任务幂等、零 LLM 回放与双 Outbox**：`ai_runs` 唯一幂等键、单次有效 lease token 防迟到回写、500 条有界事件与物化快照实现单读事务 **0-LLM 回放**；同步 SDK 超时后并发槽位维持占用直至底层线程真正退出；`pending_index_rebuilds` 与 `pending_memory_sync`（`require_complete=True`）保障重启与半截失败可恢复。
- **2C2G（576 MiB）零外部监控栈生产治理**：共享 2C2G 主机容器硬限额 `backend 576 MiB / qdrant 192 MiB / redis 80 MiB / frontend 32 MiB`；Qdrant `on-disk + int8` 量化、Redis `--save ""` 禁用 RDB fork；内置 `/diagnostics` 直接读取 `/proc/self/statm`、300 条脱敏错误环形缓冲、严格区分网关未上报（`NULL`）与未命中（`0`）的被动 token 账本、阴性对照 `reasoning_effort` 探针与多层 IPv6 SSRF 防护。
- **自动化契约测试**：**1,858+ 项**后端 `pytest` 测试（`0 failed`）+ **58 项** Playwright 生产构建浏览器契约测试。

---

## 快速开始

### 1. 配置环境变量

```bash
cp .env.example .env
```

**模型配置必填**：LLM + Embedding（Embedding 支持 `api` 或 `local` 二选一）。

```env
# LLM（任意 OpenAI 兼容端点）
API_BASE=https://your-llm-api-base/v1
API_KEY=sk-your-api-key
MODEL=your-model-name

# Embedding
EMBEDDING_BACKEND=api          # api | local
EMBEDDING_API_BASE=https://your-embedding-api-base/v1
EMBEDDING_API_KEY=sk-your-embedding-key
EMBEDDING_API_MODEL=BAAI/bge-m3
```

**Docker / 生产安全配置必填**：生产模式会拒绝空值、公开弱口令和不安全的跨域来源。以下均为待替换占位符：

```env
APP_ENV=production
FRONTEND_BIND_ADDRESS=127.0.0.1
JWT_SECRET=<独立生成的随机强密钥>
DEFAULT_EMAIL=admin@sparkoffer.local
DEFAULT_PASSWORD=<至少12字符的唯一强密码>
ALLOW_REGISTRATION=false
CORS_ALLOW_ORIGINS=https://app.example.com
QDRANT_API_KEY=<另一份独立生成的随机强密钥>
```

可用 `openssl rand -hex 32` 分别生成 `JWT_SECRET` 和 `QDRANT_API_KEY`。HTTPS 证书、宿主反向代理、可信代理链和完整生产检查清单见 [DEPLOYMENT.md](DEPLOYMENT.md)。

### 2. Docker 启动（推荐）

```bash
docker compose up -d --build
```

Compose 默认只把前端 HTTP 监听绑定到宿主回环地址 `127.0.0.1:9000`（后端在内部网络 `expose: 8000`），供宿主 Nginx / Caddy 反代并终结 TLS。配置 TLS 后请通过 `https://你的域名` 访问，不要把 9000 明文端口直接暴露到公网。详见 [DEPLOYMENT.md](DEPLOYMENT.md)。

### 3. 本地开发与测试

后端（仓库根目录）：
```bash
pip install -r requirements.txt
# 如需本地 embedding：pip install -r requirements.local-embedding.txt
uvicorn backend.main:app --reload --port 8000

# 运行后端测试套件
python -m pytest tests/
```

前端（`frontend/` 目录）：
```bash
cd frontend
npm install
npm run dev           # http://localhost:5173
npm run build         # tsc --noEmit && vite build
npm run test:browser  # Playwright 浏览器契约测试
```

---

## 技术栈

| 层 | 技术选型 |
| --- | --- |
| **后端与编排** | FastAPI · LangGraph（`resume_interview` 状态机 + `SqliteSaver`）· LangChain · LlamaIndex |
| **前端与交互** | React 19 · TypeScript · React Router v7 · Vite 8 · Tailwind CSS v4 · Radix UI · Recharts · KaTeX / Mermaid |
| **关系存储与可靠性** | SQLite（WAL 模式，单库持久化会话、`ai_runs` 租约回放、双 Outbox、被动 token 账本） |
| **向量与混合检索** | Qdrant（Docker 默认，`on-disk + int8` 量化，Shared-Seed CoW）/ numpy（本地裸跑默认）+ 租户级 BM25 `v2` RRF |
| **缓存与会话保护** | Redis 7（`allkeys-lru`，`--save ""` 无 fork 快照尖峰，检索降级自动旁路） |
| **安全、鉴权与观测** | JWT（HS256）· bcrypt · 多层 IPv6 SSRF 校验 · 零外部监控栈 `/diagnostics`（`/proc/self/statm` + `X-Request-Id`） |
| **模型接入** | 任意 OpenAI 兼容 LLM / Embedding / Reranker 多渠道池（优先级故障切换、后台 429 冷却隔离、阴性对照推理探针） |

---

## 项目结构

```text
SparkOffer/
├── backend/
│   ├── main.py                    # FastAPI 入口、生命周期与有序中间件栈
│   ├── auth.py                    # JWT + bcrypt 鉴权（新注册默认启用 shared-seed）
│   ├── assistant.py               # 单 Agent + 19 工具定义
│   ├── assistant_policy.py        # ToolPolicy 分类与 navigate ↔ start_interview 对称围栏
│   ├── assistant_runtime.py       # 3 轮 × 4 调用（2 并发）有界执行循环
│   ├── assistant_skills_loader.py # 三级渐进披露技能加载器与 TurnContextLedger
│   ├── assistant_skills/          # 7 套内置教练技能（SKILL.md + references/*.md）
│   ├── training_runs.py           # 训练任务幂等登记、lease token 与后台双 worker
│   ├── ai_runtime.py              # 共享 deadline 与进程/渠道/用户并发准入控制
│   ├── memory.py                  # Mem0 风格二阶段长期画像合并
│   ├── memory_evidence.py         # 薄弱点稳定 ID、题号证据绑定与用户质疑分离
│   ├── vector_memory.py           # 长期记忆向量检索、14 天半衰期衰减与完整性校验
│   ├── seed_knowledge.py          # Shared-Seed Copy-on-Write 叠加视图与 tombstone
│   ├── indexer.py                 # LlamaIndex 增量索引、AIMD 退避与旧种子安全退役
│   ├── knowledge_training.py      # 散落 / 简历锚点聚合双模式闪卡引擎
│   ├── spaced_repetition.py       # SM-2 复习调度与连续 3 次 ≥7 毕业判定
│   ├── reasoning_probe.py         # 阴性对照 reasoning_effort 网关能力探针
│   ├── graphs/                    # 训练编排工作流
│   │   ├── resume_interview.py    # 唯一 LangGraph StateGraph（5 交互阶段 / 6 枚举态）
│   │   ├── job_prep.py            # 岗位备面异步流水线（硬门槛 + 三层缺口 + 8 题定制）
│   │   ├── topic_drill.py         # 专项训练入口（驱动 DrillPipeline 10 题自适应流水线）
│   │   ├── drill_pipeline.py      # 专项检索、生成、校验修复与难度校准流水线
│   │   ├── hybrid_retrieval.py    # 共享种子 + 租户 overlay BM25 v2 稀疏检索
│   │   ├── rag_retrieval.py       # Dense + Sparse RRF 融合、去重与按路重排
│   │   └── review.py              # 会话复盘评估生成器
│   ├── eval/reports/baseline.json # 入库冻结检索评测基线（Hit@8 98.2%, Wilson 90.4%）
│   ├── prompts/                   # 集中式角色卡与提示词模板（sha256 契约锁定）
│   ├── routers/                   # 领域路由（含 owner-only diagnostics.py）
│   ├── storage/                   # SQLite WAL 仓储（ai_runs / assistant_turns / 双 Outbox 等）
│   └── utils/                     # request_id 上下文、错误环形缓冲、SSE 心跳与 SSRF 防护
├── frontend/src/
│   ├── pages/
│   │   ├── Landing.tsx            # 未登录产品首页
│   │   ├── DemoShowroom.tsx       # 免登录 6 展台自路由交互展厅（/demo/*，0 Token）
│   │   └── ...                    # JobPrep / Interview / Training / KnowledgeTraining / Profile / Diagnostics
│   ├── features/demo/             # 6 大免登录交互展台室组件与跨模块深链状态
│   ├── components/                # UI 原语、TrainingRunReplay、WeakPointEvidence、图表
│   └── api/                       # 带鉴权与 X-Request-Id 透传的流式 API 客户端
├── data/                          # 运行时数据（用户目录 gitignored）
│   ├── knowledge/                 # 全局只读共享种子语料
│   └── users/{user_id}/           # 租户隔离根目录
│       ├── knowledge_overlay/     # 租户新增/改写文档（按相对路径覆盖种子）
│       ├── .seed_knowledge_state/ # 隐藏内置文档的 POSIX 相对路径 tombstone
│       ├── resume/                # 个人简历原文与切片
│       └── profile/               # 长期画像 JSON 与本地向量备份
├── tests/                         # 1,858+ pytest 契约测试与技能路由回归集
├── DEPLOYMENT.md                  # Docker 与 2C2G 生产部署手册
├── docker-compose.yml
└── LICENSE                        # MIT License
```

---

## 延伸阅读

- [DEPLOYMENT.md](DEPLOYMENT.md) — Docker Compose、宿主反向代理与 TLS、健康检查与备份恢复指南
- [项目技术文档/19_当前架构基准.md](项目技术文档/19_当前架构基准.md) — 按“文件 + 符号名”索引的当前代码架构基准与关键常量表
- [项目技术文档/34_项目展示与面试讲解_20261216/面试5分钟演示与简历表达_20261216.md](项目技术文档/34_项目展示与面试讲解_20261216/面试5分钟演示与简历表达_20261216.md) — 5 分钟演示脚本、工程亮点深挖与技术边界说明

---

## 适合谁

- 准备 **AI Agent、RAG、Python/Java 后端、全栈** 等技术岗位面试的求职者
- 已经刷过大量八股/题单，但缺乏**跨会话连续追踪与定向复练闭环**的人
- 想围绕个人真实简历 Claim 与目标岗位 JD 差距做针对性压力演练的人

---

## License

[MIT](LICENSE)
