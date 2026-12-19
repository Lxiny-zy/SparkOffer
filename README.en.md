# SparkOffer

**An AI interview coach that remembers you and keeps tracking your weak points across sessions.**

[![CI](https://github.com/Lxiny-zy/SparkOffer/actions/workflows/checks.yml/badge.svg)](https://github.com/Lxiny-zy/SparkOffer/actions/workflows/checks.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11-3776AB.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-19-61DAFB.svg)](https://react.dev/)
[![LangGraph](https://img.shields.io/badge/LangGraph-StateGraph-1C3C3C.svg)](https://www.langchain.com/langgraph)

[简体中文](README.md) | English

![SparkOffer](docs/images/landing.png)

> The UI is currently Chinese-only.

## Try it

- No-login demo showroom: **https://offer.lxinyer.com/demo** (static, anonymized snapshots; no backend calls, no model usage)
- Live site: https://offer.lxinyer.com (public registration is closed)

## Overview

SparkOffer is built for people preparing for technical job interviews. Instead of one-off Q&A, every practice session feeds a loop that spans sessions:

```text
practice → per-question LLM evaluation → long-term profile update → memory vectors → SM-2 review scheduling → next questions use that history
```

Question generation combines three layers of context: a long-term profile (strengths, weak points, communication habits), per-domain mastery plus due review items, and retrieval (RAG) over your own knowledge base. The more you practice, the more the questions target your actual weak spots.

## Highlights

### 🔁 A practice loop that spans sessions

- An LLM scores every answer and extracts weak points. Deterministic code then updates mastery and schedules SM-2 reviews.
- The long-term profile is merged in two stages: new findings are extracted first, then each one is resolved as ADD / UPDATE / NOOP. A weak point only counts as mastered after **3 consecutive scores ≥ 7**.
- The next session goes after earlier weak points and due reviews first, with difficulty following your mastery.

### 🎯 Built for job hunting, not random drilling

- **Resume deep-dives**: the mock interview runs through 5 phases on a resumable LangGraph state machine. The interviewer probes the claims on your resume (ownership, metrics, implementation, architecture trade-offs, business results), and **moves on after 2 rounds without new evidence** instead of grinding in circles.
- **Job matching**: hard requirements are listed on their own and can't be offset by nice-to-haves. Gaps are split into presentation, evidence and real-skill gaps, with no unfounded "match percentage".
- **Cards come only from source text**: knowledge points with no matching content in your knowledge base are flagged as gaps instead of being filled in by the model.

### 🧑‍⚖️ You can dispute the model; raw scores stay intact

- Disagree with a weak point the model assigned? Dispute it, and it immediately drops out of recommendations, reviews and future question context.
- Original scores and history are never rewritten. Learning evidence is stored separately from model scores.

### 🔍 Hybrid retrieval you can verify

- Dense and BM25 retrieval run in parallel, are fused with RRF, and are reranked per query.
- The built-in knowledge base is served as a **shared seed plus a per-user copy-on-write overlay**: users share one read-only seed index, and personal edits and additions only affect their own view.
- A frozen retrieval benchmark is checked in ([`baseline.json`](backend/eval/reports/baseline.json), 55 queries, top-k = 8): **Hit@8 = 98.2% (54/55)**, Wilson 95% lower bound **90.4%**, **MRR = 0.8465**. A regression test fails if the metrics drop or the eval set drifts.

### 🤖 A bounded coaching agent

- A single agent with **19 tools** (17 read-only, 1 navigation, 1 that starts a training session) and **7 built-in coaching skills**. Skills load progressively on demand instead of being stuffed into the system prompt.
- Each turn allows at most **3 tool rounds, 4 calls per round and 2 concurrent calls**. Skill resources have a character budget, and what each turn loaded is recorded for auditing.
- Tools are classified as read / navigate / write. A single turn can't both navigate and start a training session, and unknown tools are treated as the highest-risk category.

### 🛠️ Runs reliably on a small box

- The default Docker setup targets a shared host of roughly 2 cores / 2 GB, with container memory limits of backend 576 MiB / Qdrant 192 MiB / Redis 80 MiB / frontend 32 MiB.
- Training tasks are idempotent and replayable. Index rebuilds and memory syncs recover after crashes. Multiple model channels fail over by priority, and failing channels cool down automatically.
- A built-in diagnostics page needs no external monitoring stack. Every request carries a `request_id`, so an error card in the UI maps straight to the backend stack trace.
- Prompts are centralized, and static prefixes stay byte-identical across requests so gateway prefix caching can hit; the hit rate is measured.
- Tests: 1963 backend pytest cases and 63 Playwright browser contract tests.

## Features

| Module | What it does |
| --- | --- |
| **Mock interview** | A resume-driven interview in phases (greeting → self-intro → technical → project deep-dive → reverse Q&A), built as a LangGraph state machine with resumable checkpoints. It probes the claims on your resume and asks for evidence. |
| **Topic drill** | Pick a domain and get 5 / 10 / 15 adaptive questions. Difficulty follows your mastery, and earlier weak points and due review items come first. |
| **Job prep** | Paste a job description. Hard requirements are listed separately, gaps are split into presentation, evidence and real-skill gaps, and targeted questions are generated. |
| **Knowledge cards** | Cards are drawn from the original text of your knowledge base, either by domain or grouped around the anchors on your resume. Reviews follow a forgetting curve. |
| **Growth report** | Mastery radar, trends and weak-point evidence. You can dispute a model judgment; disputed items are excluded from recommendations and reviews. |
| **Coach assistant** | A side-panel assistant: a single agent with tool calling and built-in coaching skills (job matching, resume probing, study plans, …), with bounded rounds and calls. |
| **Knowledge base** | Built-in seed corpus for Python / Java / AI agents, plus your own uploads; hybrid dense + BM25 retrieval. |
| **Algorithm arena / Q&A arena** | AI-assisted problem solving and a mistake collection; open-ended follow-up questions on any topic, with good answers saved back to the knowledge base. |
| **Diagnostics** | Admin panel: model channel health, task queues, index rebuilds, cache hits and error tracing by `request_id`. |

## Screenshots

| Home | Workspace |
| --- | --- |
| ![Home](docs/images/home.png) | ![Workspace](docs/images/workspace.png) |
| **Growth report** | **Knowledge cards** |
| ![Growth report](docs/images/profile.png) | ![Knowledge cards](docs/images/knowledge-training.png) |
| **Mock interview (demo)** | **Job prep (demo)** |
| ![Mock interview](docs/images/demo-interview.png) | ![Job prep](docs/images/demo-job-prep.png) |
| **Coach assistant (demo)** | **Knowledge cards (demo)** |
| ![Coach assistant](docs/images/demo-assistant.png) | ![Knowledge cards demo](docs/images/demo-knowledge.png) |

## Architecture

```mermaid
flowchart LR
    FE["Frontend<br/>React 19 · Vite · Tailwind v4"] --> API["FastAPI"]
    API --> G["Training flows<br/>Mock interview (LangGraph)<br/>Topic drill · Job prep · Review"]
    API --> AS["Coach assistant<br/>single agent + tools"]
    G --> EV["Evaluation & profile update<br/>SM-2 scheduling"]
    G --> RAG["Hybrid retrieval<br/>Dense + BM25 → RRF → rerank"]
    EV --> DB[("SQLite<br/>WAL")]
    EV --> VS[("Qdrant / numpy<br/>memory vectors")]
    RAG --> VS
    RAG --> RD[("Redis<br/>retrieval cache")]
    API --> LLM["OpenAI-compatible<br/>LLM / Embedding / Reranker<br/>multi-channel failover"]
```

- **Backend**: FastAPI + LangGraph + LangChain + LlamaIndex. Only the mock interview is a LangGraph `StateGraph` (persisted with `SqliteSaver`); the other flows are explicit async pipelines.
- **Storage**: SQLite (WAL) for sessions, profiles and task state. Vectors live in Qdrant in Docker deployments and in numpy for bare local runs. Redis caches retrieval results.
- **Models**: any OpenAI-compatible LLM / Embedding / Reranker endpoint. You can configure several channels; they are tried by priority, and failing channels cool down automatically.
- **Prompts**: all prompts live in `backend/prompts/`. Static prefixes stay byte-identical across requests so gateway prefix caching can hit.

See [docs/](docs/README.md) for details (in Chinese).

## Quick start

### Requirements

- Docker and Docker Compose (recommended), or Python 3.11 + Node.js 22
- An OpenAI-compatible LLM API and an Embedding API (embeddings can also run locally)

### 1. Configure

```bash
git clone https://github.com/Lxiny-zy/SparkOffer.git
cd SparkOffer
cp .env.example .env
```

At minimum, fill in the model settings in `.env`:

```env
# LLM (any OpenAI-compatible endpoint)
API_BASE=https://your-llm-api-base/v1
API_KEY=sk-your-api-key
MODEL=your-model-name

# Embedding: api or local
EMBEDDING_BACKEND=api
EMBEDDING_API_BASE=https://your-embedding-api-base/v1
EMBEDDING_API_KEY=sk-your-embedding-key
EMBEDDING_API_MODEL=BAAI/bge-m3
```

Once the app is running, you can also manage model channels on the Settings page.

### 2. Run with Docker

Docker deployments start in production mode and refuse to start with empty or weak security settings. Add these to `.env`:

```env
APP_ENV=production
JWT_SECRET=<random secret, e.g. openssl rand -hex 32>
DEFAULT_EMAIL=admin@example.com
DEFAULT_PASSWORD=<strong password, at least 12 characters>
ALLOW_REGISTRATION=false
CORS_ALLOW_ORIGINS=https://your-domain.example
QDRANT_API_KEY=<another random secret>
```

```bash
docker compose up -d --build
```

By default the frontend only listens on `127.0.0.1:9000` on the host, and the backend is reachable only on the internal network. For public access, put Nginx or Caddy in front with HTTPS. See [DEPLOYMENT.md](DEPLOYMENT.md).

### 3. Local development

Backend (from the repo root):

```bash
pip install -r requirements.txt
# For local embeddings: pip install -r requirements.local-embedding.txt
uvicorn backend.main:app --reload --port 8000
```

Frontend:

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173
```

For local development, set `APP_ENV=development` in `.env` (insecure settings then only produce warnings instead of blocking startup) and choose a `DEFAULT_PASSWORD`. On first start, a default account is created from `DEFAULT_EMAIL` / `DEFAULT_PASSWORD`.

### Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests/

cd frontend
npm run lint
npm run build
npm run test:browser   # Playwright browser contracts; run npx playwright install chromium first
```

## Project layout

```text
SparkOffer/
├── backend/
│   ├── main.py              # FastAPI app and lifespan
│   ├── graphs/              # Training flows: interview, drill, job prep, review, hybrid retrieval
│   ├── prompts/             # All LLM prompts and role cards
│   ├── routers/             # API routers, one per domain
│   ├── storage/             # SQLite repositories
│   ├── assistant*.py        # Coach assistant: tools, policy, runtime, skill loader
│   ├── assistant_skills/    # Built-in coaching skills
│   ├── memory.py            # Long-term profile updates
│   ├── vector_memory.py     # Memory vectors
│   ├── indexer.py           # Knowledge-base indexing
│   ├── seed_knowledge.py    # Shared seed knowledge base (copy-on-write view)
│   └── spaced_repetition.py # SM-2 scheduling
├── frontend/src/            # React frontend (pages / features / components / api)
├── data/knowledge/          # Built-in seed knowledge base
├── tests/                   # Backend tests
├── docs/                    # Architecture and design docs
├── deploy/                  # Example deployment configs
├── docker-compose.yml
└── DEPLOYMENT.md
```

## Contributing

Issues and pull requests are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md) first.

Please report security issues privately as described in [SECURITY.md](SECURITY.md), not in public issues.

## Acknowledgements

This project was originally built on top of [TechSpar](https://github.com/AnnaSuSu/TechSpar) as of its 2026-03-25 revision (released under the MIT License at that time). Thanks to its authors for their open-source work. See [NOTICE](NOTICE) for the copyright and license notice.

## License

[GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only).

You may use, modify and distribute this project, including commercially. If you modify it and offer it to others over a network, you must release your complete source code under the same license. Third-party notices are in [NOTICE](NOTICE).
