# SparkOffer

**一个会记住你、跨会话持续追踪薄弱点的 AI 面试训练系统。**

[![CI](https://github.com/Lxiny-zy/SparkOffer/actions/workflows/checks.yml/badge.svg)](https://github.com/Lxiny-zy/SparkOffer/actions/workflows/checks.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11-3776AB.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-19-61DAFB.svg)](https://react.dev/)
[![LangGraph](https://img.shields.io/badge/LangGraph-StateGraph-1C3C3C.svg)](https://www.langchain.com/langgraph)

简体中文 | [English](README.en.md)

![SparkOffer](docs/images/landing.png)

## 在线体验

- 免登录演示展厅：**https://offer.lxinyer.com/demo**（页面数据均为脱敏的静态快照，不调用后端，不消耗模型额度）
- 在线站点：https://offer.lxinyer.com（未开放公开注册）

## 简介

SparkOffer 面向技术岗求职者。它不把面试练习当成一次性问答，而是把每次训练串成一个跨会话的闭环：

```text
训练 → LLM 逐题评估 → 长期画像更新 → 记忆向量入库 → SM-2 复习调度 → 下一次出题融合历史上下文
```

出题时会综合三类上下文：长期画像（强弱项、表达习惯）、领域掌握度与到期复习项，以及基于你自己知识库的检索结果（RAG）。练得越多，题目越贴近你当前真正的薄弱点。

## 核心特点

### 🔁 跨会话训练闭环：每次练习都会被记住

- 每道题由 LLM 评分并提取薄弱点，掌握度更新和 SM-2 复习排期由确定性代码完成。
- 长期画像用两阶段合并（先抽取新发现，再逐条决定 ADD / UPDATE / NOOP）。薄弱点要**连续 3 次 ≥ 7 分**才算掌握。
- 下次出题时，优先追问历史薄弱点和到期复习项，难度随掌握度自动调整。

### 🎯 面向求职，而不是泛泛刷题

- **简历深挖**：模拟面试按 5 个阶段推进，基于 LangGraph 状态机，可断点续接。面试官会追问简历中的说法（归属、指标、实现、架构取舍、业务结果）；**连续 2 轮拿不到新证据就止损换题**，不会原地车轮战。
- **岗位匹配**：硬性门槛单独列出，不会被加分项抵消。差距分为表达缺口、证据缺口和真实能力缺口，不给出没有依据的"匹配度百分比"。
- **知识卡片只基于原文**：知识库里找不到对应内容的知识点会标记为缺口，不用模型自由发挥来凑卡片。

### 🧑‍⚖️ 模型判断可以质疑，原始评分不会被篡改

- 对模型判定的薄弱点有异议，可以标记质疑。被质疑的条目立即退出推荐、复习和后续出题的上下文。
- 原始评分和历史记录保持不变，学习证据与模型评分分开存放。

### 🔍 可复核的混合检索

- Dense 向量与 BM25 双路召回，经 RRF 融合后按路重排。
- 内置知识库以**共享种子 + 用户覆盖层（写时复制）**的方式提供：多个用户共用同一份只读种子索引，个人的修改和新增只影响自己。
- 冻结检索评测基线入库（[`baseline.json`](backend/eval/reports/baseline.json)，55 条查询，top-k = 8）：**Hit@8 = 98.2%（54/55）**，Wilson 95% 置信下界 **90.4%**，**MRR = 0.8465**。指标下降或评测集漂移时，回归测试会失败。

### 🤖 受控的教练 Agent

- 单 Agent + **19 个工具**（17 个只读、1 个页面跳转、1 个创建训练）+ **7 套内置教练技能**。技能按需分层加载，不把所有说明一次性塞进系统提示词。
- 每轮对话最多 **3 轮工具调用，每轮最多 4 次调用（2 个并发）**，技能资源有字符预算，每轮加载了哪些内容都有审计记录。
- 工具按读 / 跳转 / 写分级，同一轮内不能既跳转页面又创建训练；未知工具默认按最高风险处理。

### 🛠️ 能在小机器上稳定跑

- Docker 默认配置按约 2 核 2 GB 的共享主机设计，容器内存上限为 backend 576 MiB / Qdrant 192 MiB / Redis 80 MiB / frontend 32 MiB。
- 训练任务幂等、可回放；索引重建和记忆同步都有崩溃恢复。多个模型渠道按优先级自动切换，失败的渠道会自动冷却。
- 内置运维诊断页，不依赖外部监控组件。每个请求都带 `request_id`，前端报错卡片可以直接对应到后端堆栈。
- 提示词集中管理，静态前缀跨请求逐字节一致，便于命中网关的前缀缓存，并有专门的命中率统计。
- 测试覆盖：1963 个后端 pytest 用例，63 个 Playwright 浏览器契约测试。

## 功能

| 模块 | 说明 |
| --- | --- |
| **模拟面试** | 围绕你的简历分阶段推进（开场 → 自我介绍 → 技术问答 → 项目深挖 → 反问），基于 LangGraph 状态机，支持断点续接；会针对简历中的说法连续追问并核验证据 |
| **专项训练** | 选定一个技术领域，按可用时间生成 5 / 10 / 15 道自适应题目，难度随掌握度调整，优先覆盖历史薄弱点和到期复习项 |
| **岗位备战** | 粘贴目标岗位 JD，单独列出硬性门槛，区分表达、证据和真实能力三类缺口，并生成定向面试题 |
| **知识训练场** | 从知识库原文抽取知识卡片，支持按领域抽卡和按简历锚点聚合出卡；按遗忘曲线安排复习 |
| **成长报告** | 掌握度雷达、成长趋势、薄弱点证据；不认同的模型判断可以标记质疑，质疑项不再参与推荐和复习 |
| **教练助手** | 悬浮侧栏助手，单 Agent + 工具调用，内置多套教练技能（岗位匹配、简历追问、学习计划等），执行轮数和调用数有上限 |
| **知识库** | 内置 Python / Java / AI Agent 等领域的种子语料，可上传自己的文档；向量 + BM25 混合检索 |
| **算法竞技场 / 问答演练场** | AI 解题陪练、错题收藏；围绕任意技术问题自由追问，优质问答可沉淀回知识库 |
| **运维诊断** | 管理员面板：模型渠道状态、任务队列、索引重建、缓存命中、错误追踪（按 `request_id` 定位后端堆栈） |

## 截图

| 首页 | 备战工作台 |
| --- | --- |
| ![首页](docs/images/home.png) | ![备战工作台](docs/images/workspace.png) |
| **成长报告** | **知识训练场** |
| ![成长报告](docs/images/profile.png) | ![知识训练场](docs/images/knowledge-training.png) |
| **模拟面试（演示）** | **岗位备战（演示）** |
| ![模拟面试](docs/images/demo-interview.png) | ![岗位备战](docs/images/demo-job-prep.png) |
| **教练助手（演示）** | **知识卡片（演示）** |
| ![教练助手](docs/images/demo-assistant.png) | ![知识卡片](docs/images/demo-knowledge.png) |

## 架构

```mermaid
flowchart LR
    FE["前端<br/>React 19 · Vite · Tailwind v4"] --> API["FastAPI"]
    API --> G["训练流程<br/>模拟面试（LangGraph）<br/>专项训练 · 岗位备战 · 复盘"]
    API --> AS["教练助手<br/>单 Agent + 工具"]
    G --> EV["评估与画像更新<br/>SM-2 复习调度"]
    G --> RAG["混合检索<br/>Dense + BM25 → RRF → 重排"]
    EV --> DB[("SQLite<br/>WAL")]
    EV --> VS[("Qdrant / numpy<br/>记忆向量")]
    RAG --> VS
    RAG --> RD[("Redis<br/>检索缓存")]
    API --> LLM["OpenAI 兼容<br/>LLM / Embedding / Reranker<br/>多渠道故障切换"]
```

- **后端**：FastAPI + LangGraph + LangChain + LlamaIndex。只有模拟面试是 LangGraph `StateGraph`（`SqliteSaver` 持久化），其余训练流程是显式的异步流水线。
- **存储**：SQLite（WAL）保存会话、画像和任务状态；向量存储在 Docker 部署下默认用 Qdrant，本地直接运行时默认用 numpy；Redis 用作检索缓存。
- **模型接入**：任意 OpenAI 兼容的 LLM / Embedding / Reranker 端点，可配置多个渠道，按优先级自动切换，失败渠道自动冷却。
- **提示词**：集中在 `backend/prompts/`，静态前缀跨请求字节级一致，以命中网关前缀缓存。

更多细节见 [docs/](docs/README.md)。

## 快速开始

### 准备

- Docker 与 Docker Compose（推荐方式），或 Python 3.11 + Node.js 22
- 一个 OpenAI 兼容的 LLM API，以及一个 Embedding API（Embedding 也可以在本地运行）

### 1. 配置

```bash
git clone https://github.com/Lxiny-zy/SparkOffer.git
cd SparkOffer
cp .env.example .env
```

在 `.env` 中至少填写模型配置：

```env
# LLM（任意 OpenAI 兼容端点）
API_BASE=https://your-llm-api-base/v1
API_KEY=sk-your-api-key
MODEL=your-model-name

# Embedding：api 或 local
EMBEDDING_BACKEND=api
EMBEDDING_API_BASE=https://your-embedding-api-base/v1
EMBEDDING_API_KEY=sk-your-embedding-key
EMBEDDING_API_MODEL=BAAI/bge-m3
```

启动后也可以在「设置」页面里管理模型渠道。

### 2. 用 Docker 运行

Docker 部署默认以生产模式启动，会拒绝空的或弱的安全配置。请在 `.env` 中补齐：

```env
APP_ENV=production
JWT_SECRET=<随机强密钥，可用 openssl rand -hex 32 生成>
DEFAULT_EMAIL=admin@example.com
DEFAULT_PASSWORD=<至少 12 位的强密码>
ALLOW_REGISTRATION=false
CORS_ALLOW_ORIGINS=https://your-domain.example
QDRANT_API_KEY=<另一份随机强密钥>
```

```bash
docker compose up -d --build
```

前端默认只监听宿主机 `127.0.0.1:9000`，后端只在容器内网暴露。对外访问请在前面放一个 Nginx / Caddy 反向代理并配置 HTTPS，详见 [DEPLOYMENT.md](DEPLOYMENT.md)。

### 3. 本地开发

后端（在仓库根目录）：

```bash
pip install -r requirements.txt
# 使用本地 Embedding 时：pip install -r requirements.local-embedding.txt
uvicorn backend.main:app --reload --port 8000
```

前端：

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173
```

本地开发时请在 `.env` 中设置 `APP_ENV=development`（开发模式下不安全的配置只给出警告，不会拒绝启动），并给 `DEFAULT_PASSWORD` 设一个密码。首次启动会用 `DEFAULT_EMAIL` / `DEFAULT_PASSWORD` 创建默认账号。

### 测试

```bash
pip install -r requirements-dev.txt
python -m pytest tests/

cd frontend
npm run lint
npm run build
npm run test:browser   # Playwright 浏览器契约测试，需先 npx playwright install chromium
```

## 项目结构

```text
SparkOffer/
├── backend/
│   ├── main.py              # FastAPI 入口与生命周期
│   ├── graphs/              # 训练流程：模拟面试、专项训练、岗位备战、复盘、混合检索
│   ├── prompts/             # 所有 LLM 提示词与角色卡
│   ├── routers/             # API 路由（按领域划分）
│   ├── storage/             # SQLite 仓储
│   ├── assistant*.py        # 教练助手：工具、策略、执行循环、技能加载
│   ├── assistant_skills/    # 内置教练技能
│   ├── memory.py            # 长期画像更新
│   ├── vector_memory.py     # 记忆向量
│   ├── indexer.py           # 知识库索引
│   ├── seed_knowledge.py    # 共享种子知识库（写时复制视图）
│   └── spaced_repetition.py # SM-2 复习调度
├── frontend/src/            # React 前端（pages / features / components / api）
├── data/knowledge/          # 内置种子知识库
├── tests/                   # 后端测试
├── docs/                    # 架构与设计文档
├── deploy/                  # 部署相关示例配置
├── docker-compose.yml
└── DEPLOYMENT.md
```

## 文档

- [docs/architecture.md](docs/architecture.md) — 模块地图、训练链路、检索管线与关键常量
- [docs/design/](docs/README.md) — 模型配置、知识卡片、共享种子与混合检索、教练助手、提示词架构
- [DEPLOYMENT.md](DEPLOYMENT.md) — Docker 部署、反向代理与 TLS、备份与健康检查

## 参与贡献

欢迎提交 Issue 和 Pull Request。开始之前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 和 [行为准则](CODE_OF_CONDUCT.md)。

发现安全问题请不要公开提 Issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## 致谢

本项目最初基于 [TechSpar](https://github.com/AnnaSuSu/TechSpar) 2026-03-25 版本（当时以 MIT 许可证发布）开发，感谢原作者的开源工作。相关版权与许可声明见 [NOTICE](NOTICE)。

## 许可证

[GNU Affero General Public License v3.0](LICENSE)（AGPL-3.0-only）。

你可以自由使用、修改和分发本项目，包括商业用途；但如果你修改后通过网络向他人提供服务，必须以同一许可证公开你的完整源代码。第三方代码的许可声明见 [NOTICE](NOTICE)。
