# SparkOffer

> **Spark your next Offer — an AI-driven adaptive interview training & capability growth loop.**

[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-19-61DAFB.svg)](https://react.dev/)
[![LangGraph](https://img.shields.io/badge/LangGraph-StateGraph-1C3C3C.svg)](https://www.langchain.com/langgraph)
[![Qdrant](https://img.shields.io/badge/Qdrant-on--disk%2Bint8-DC244C.svg)](https://qdrant.tech/)
[![Tests](https://img.shields.io/badge/Tests-1%2C858%2B%20pytest%20%7C%2058%20Playwright-2EA043.svg)](#verified-engineering-evidence)
[![Docker](https://img.shields.io/badge/Docker-2C2G%20Ready-2496ED.svg)](DEPLOYMENT.md)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[中文](README.md)

### Live Experience

- **Live App**: https://offer.lxinyer.com
- **Zero-Auth 6-Room Interactive Showroom**: **https://offer.lxinyer.com/demo**
  > *Note: Public registration is closed on production by default (`ALLOW_REGISTRATION=false`). Visitors and interviewers can jump straight into `/demo` without an account to test-drive all 6 core modules hands-on (JD Gap Breakdown & Replay, LangGraph Claim Grilling, Resume-Aggregated Flashcards, Profile Evidence Dispute, 7-Skill Coach Fence, and 2C2G Zero-Dependency Diagnostics) — zero backend calls, 0 token cost.*

---

## What is SparkOffer

SparkOffer is an **adaptive AI interview training and cross-session capability modeling platform** built for software and AI engineering candidates.

Most AI interview tools are stateless one-offs: random questions, pseudo-precise "78% match" scores without statistical grounding, and every new session starts from zero. SparkOffer turns every practice run into an **auditable, disputable, forgetting-curve-scheduled learning loop**: it generates targeted questions grounded in your resume, target JD, and personal Markdown knowledge base; evaluates answers to run a Mem0-style two-stage profile merge; syncs insights through crash-safe outboxes into vector memory; and schedules SM-2 spaced repetition for your next round.

### Typical AI Interview Tools vs. SparkOffer

| Dimension | Typical AI Interview Tools | SparkOffer |
| --- | --- | --- |
| **Session Continuity** | Stateless one-shot Q&A; forgets prior mistakes | 3-layer context fusion (long-term profile + 0–100 topic mastery + session/RAG) + SM-2 scheduling; weak points require **3 consecutive scores `≥7`** to graduate |
| **JD Alignment & Grilling** | Pseudo-precise "78% match"; shallow or endless repetitive follow-ups | **Isolated hard requirements** (never offset by nice-to-haves) + **3-tier gaps** (`expression / evidence / capability`) + 4-level apply verdict; **5-category Claim grilling with a 2-turn no-new-evidence stop-loss** |
| **Knowledge & Flashcards** | Ungrounded LLM parametric recall or duplicated per-user embeddings | **Shared-Seed Copy-on-Write** corpus + **Dense & tenant-scoped BM25 `v2` RRF Hybrid RAG** + per-lane reranking; **resume-aggregated flashcards** strictly grounded in source notes |
| **Agent & Side-Effect Control** | Bloated monolithic prompt or brittle multi-agent routing | **Single Agent + 19 tools + 7 3-tier progressive-disclosure Coach Skills** + symmetric `ToolPolicy` fence + `ai_runs` idempotent leases & **0-LLM materialized replay** |
| **Memory Trust & Prod Ops** | Hallucinated weak labels self-reinforce; silent async drops; heavy monitoring stack | **Evidence separated from raw LLM scores** (user disputes exclude items from scheduling without mutating scores) + **dual crash-safe Outboxes** + **2C2G (576 MiB backend)** zero-dependency `/diagnostics` |

---

## Architecture

```mermaid
flowchart TB
    subgraph FE["Frontend · React 19 + Vite 8 + Tailwind CSS v4"]
        Landing["Public Landing / & 6-Room Showroom /demo/*<br/>(Zero Backend Calls · 0 Token Cost)"]
        Workspaces["Streaming Training Workspaces<br/>/job-prep · /interview · /training · /knowledge-training · /profile"]
        CoachUI["Floating Coach Panel & Owner /diagnostics"]
    end

    subgraph Engines["Orchestration Engines & Bounded Agent (FastAPI)"]
        LG["Mock Interview · resume_interview.py<br/>ONLY LangGraph StateGraph (5 interactive phases / 6 enum states)<br/>SqliteSaver checkpointer · byte-frozen prefix cache + volatile turn_ctx"]
        Pipelines["Explicit Async Training Pipelines<br/>topic_drill.py (10 adaptive Qs + in-place question_update)<br/>job_prep.py (8 JD-targeted Qs 4..8 + hard gates & 3-tier gaps)"]
        Coach["Floating Coach Assistant · assistant.py<br/>Single Agent + 19 Tools (17 read / 1 navigate / 1 action)<br/>7 3-Tier Coach Skills · 3 rounds×4 calls · ToolPolicy fence"]
    end

    subgraph Loop["Cross-Session Growth Loop & Hybrid RAG"]
        Eval["LLM Per-Question Scoring → Deterministic Mastery & SM-2<br/>Mem0-Style 2-Stage Profile Merge (ADD / UPDATE / NOOP)<br/>WeakPointEvidence Separation"]
        HybridRAG["Shared-Seed CoW Knowledge + Hybrid RAG<br/>Read-only kb_seed + tenant knowledge_overlay + POSIX tombstones<br/>Dense ∥ Tenant BM25 v2 → RRF → 0.85 Dedup → Per-Lane Rerank"]
    end

    subgraph Infra["Durable Reliability & 2C2G Resource Governance (576 / 192 / 80 / 32 MiB)"]
        SQLite["SQLite WAL (interviews.db + checkpoints.db)<br/>ai_runs idempotent leases & 500-event 0-LLM replay<br/>Dual Outboxes: pending_index_rebuilds + pending_memory_sync"]
        Qdrant["Qdrant (on-disk + int8 quantization)<br/>KB collections + multi-tenant memory vectors (≤500/user)"]
        Redis["Redis 7 (allkeys-lru, --save '')<br/>Retrieval snapshot cache (auto-bypassed on degraded runs)"]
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

## Core Highlights

### 1. 3-Layer Context Fusion & Purpose-Fit Orchestration

Instead of pulling from a static bank or forcing every linear job into a state graph:

```text
┌─ Layer 3 · Long-Term Profile ──────────────────────────────┐
│  Cross-domain strengths · Thinking/communication patterns  │
│  · Active weak points (user-disputed items excluded)       │
├─ Layer 2 · Topic Mastery & Spaced Repetition ──────────────┤
│  0–100 mastery · SM-2 due items · Question-ID evidence     │
├─ Layer 1 · Live Session Context ───────────────────────────┤
│  Resume chunks · Distilled JD tail signals · Hybrid RAG    │
│  · Last-20-question deduplication                          │
└────────────────────────────────────────────────────────────┘
         ├─→ Topic Drill Async Pipeline (DrillPipeline): 10 adaptive Qs + in-place question_update
         ├─→ JD Prep Async Pipeline (job_prep): isolated hard gates + 3-tier gaps + 8 targeted Qs (4..8)
         └─→ Mock Interview State Machine (ONLY LangGraph StateGraph): 5 phases + 5-Claim 2-turn stop-loss
```

- **Adaptive difficulty bands**: Mastery `0–30` focuses on conceptual contrast; `30–60` shifts to applied scenarios; `60–100` escalates to system design and trade-off analysis.
- **Byte-frozen prefix caching**: `resume_interview.py` freezes `state["system_prompt"]` byte-for-byte across turns to maximize upstream prefix-cache hits while injecting sanitized per-phase dynamic retrieval into a volatile `turn_ctx` message.

### 2. Train → Evaluate → Deterministic Scheduling → Crash-Safe Memory Loop

```text
Answer → LLM per-question evaluation + weakness extraction
       → deterministic weighted mastery update (confidence = difficulty/5 × score/10)
       → deterministic SM-2 scheduling (ease_factor ≥ 1.3; 3× consecutive ≥7 to graduate)
       → Mem0-style 2-stage profile merge (Extract → ADD / UPDATE / NOOP; LLM IMPROVE gated)
       → pending_memory_sync Outbox vector indexing (require_complete=True integrity check)
```

- **Honest LLM vs. deterministic boundary**: Per-question scores are **LLM-evaluated**, then fed into **deterministic weighted mastery updates & SM-2 scheduling**. Profile updates use a two-stage LLM merge (`ADD / UPDATE / NOOP`) with deterministic vector-similarity (`0.75`) fallback, while weak-point graduation is strictly gated on 3 consecutive SM-2 scores `≥7`.

### 3. Single Agent + 19 Tools + 7 Progressive-Disclosure Coach Skills

- **3-tier progressive disclosure**: Instead of stuffing 7 long coaching SOPs into every prompt, the side-panel coach exposes a compact catalog on turn start → loads the selected `SKILL.md` via `read_coach_guide` in Round 1 → runs concurrent read tools in Round 2 → optionally loads `references/*.md` rubrics in Round 3. Bounded by `MAX_TOOL_ROUNDS=3`, `MAX_TOOLS_PER_ROUND=4`, `TOOL_CONCURRENCY=2`, and `TURN_RESOURCE_CHAR_BUDGET=24000`, audited via `TurnContextLedger` in `assistant_turns`.
- **Symmetric `ToolPolicy` fence**: Classifies all 19 tools into `17 read + 1 navigate + 1 action` (unknown tools fail-closed as `action`), blocking simultaneous navigation and session creation in the same turn (`WAITING_FOR_USER` / `DUPLICATE_NAVIGATION` / `READ_ONLY_TURN`).

### 4. Six Core Training Modes

| Mode | How It Works |
| --- | --- |
| **Weakness Sniper** | Pick a domain for **10** dynamically generated adaptive questions via `DrillPipeline`, with bounded format/semantic repair and in-place `question_update` previews |
| **Mock Interview Arena** | Driven by the **only LangGraph `StateGraph`** (`greeting → self_intro → technical → project_deep_dive → reverse_qa → end`), checkpointed in SQLite with 5-Claim 2-turn stop-loss |
| **JD Boot Camp** | Elevates `hard_requirements` above nice-to-haves, separates `expression / evidence / capability` gaps, and generates **8** role-targeted questions (`4..8`) against a locked retrieval snapshot |
| **Knowledge Gym** | Supports **scattered** single-topic sampling and **resume-aggregated** cross-topic lexical binding; strictly grounded in source notes, isolating uncovered topics into editable `resume_gaps` |
| **Algorithm Arena** | Problem favorites, mistake replay, and step-by-step AI solution coaching |
| **Q&A Arena** | Free-form technical deep-dives where strong explanations can be deposited directly back into your knowledge base |

---

## Verified Engineering Evidence

Every metric and architectural claim below is reproducible from checked-in code, frozen evaluation artifacts, and automated contract tests:

- **Bounded Coach Agent (`19 Tools + 7 Skills`)**: `17 read + 1 navigate + 1 action`, `3` tool rounds × `4` calls/round (`2` concurrent), `24,000`-char turn resource budget, backed by **28** zero-LLM skill-routing regression cases (`tests/assistant_skill_routing_cases.yaml`).
- **Domain-Specific Interview Modeling**: Isolated `hard_requirements` + 3-tier JD gap classification + 4-level apply verdict; 5-category Claim grilling (`Ownership`, `Metric`, `Technical`, `Architecture`, `Result`) with a 2-turn no-new-evidence stop-loss; deterministic lexical-recall resume flashcard aggregation without ungrounded LLM fabrication.
- **Shared-Seed CoW + Hybrid RAG Baseline**: Read-only global seed collections (`kb_seed_<ns>_<hash32>`) + per-tenant `knowledge_overlay/` + POSIX array tombstones in `.seed_knowledge_state/` (with `A → B → A` ABA retirement protection); Dense + tenant-scoped BM25 `v2` RRF fusion + per-lane reranking + `_jd_signal_excerpt` tail distillation. Checked-in frozen report [baseline.json](backend/eval/reports/baseline.json) (`n=55`, `easy 10 / hard 45`, `text-embedding-v4`, `qdrant`, `topic_context`, `top_k=8`): **`Hit@8 = 98.2%` (`54/55`)**, **Wilson 95% lower bound `90.4%`**, `MRR = 0.8465`, retrieval-hop latency `p50 = 369 ms / p95 = 931 ms` (keyword-proxy relevance caveat, regression-guarded by `tests/test_rag_baseline_guard.py`).
- **Durable `ai_runs` Leases, 0-LLM Replay & Dual Outboxes**: Idempotent keys, single-use lease tokens preventing stale overwrites, 500-event materialized snapshots for single-read-tx **0-LLM replay**, sync-SDK timeout slot retention until worker thread exit, and crash-safe `pending_index_rebuilds` + `pending_memory_sync` (`require_complete=True`).
- **2C2G (`576 MiB`) Zero-Monitoring-Stack Operations**: Runs on a shared 2C2G host under hard container caps (`backend 576 MiB / qdrant 192 MiB / redis 80 MiB / frontend 32 MiB`) with Qdrant `on-disk + int8` quantization and Redis `--save ""`; owner-only `/diagnostics` reads `/proc/self/statm` directly, pairs with a 300-entry redacted error ring, distinguishes `NULL` (unreported) vs. `0` (cache miss) in the passive token ledger, probes `reasoning_effort` with a negative control, and enforces layered IPv6 SSRF validation.
- **Automated Test Suite**: **1,858+ backend `pytest` tests (`0 failed`)** + **58 Playwright browser contract tests** against the production preview build.

---

## Quick Start

### 1. Configure environment

```bash
cp .env.example .env
```

**Required model configuration**: LLM + Embedding (`api` or `local`).

```env
# LLM (any OpenAI-compatible endpoint)
API_BASE=https://your-llm-api-base/v1
API_KEY=sk-your-api-key
MODEL=your-model-name

# Embedding
EMBEDDING_BACKEND=api          # api | local
EMBEDDING_API_BASE=https://your-embedding-api-base/v1
EMBEDDING_API_KEY=sk-your-embedding-key
EMBEDDING_API_MODEL=BAAI/bge-m3
```

**Required Docker / production security configuration**: production mode rejects blank values, weak default credentials, and unsafe browser origins. Replace every placeholder below:

```env
APP_ENV=production
FRONTEND_BIND_ADDRESS=127.0.0.1
JWT_SECRET=<independently-generated-random-secret>
DEFAULT_EMAIL=admin@sparkoffer.local
DEFAULT_PASSWORD=<unique-strong-password-at-least-12-characters>
ALLOW_REGISTRATION=false
CORS_ALLOW_ORIGINS=https://app.example.com
QDRANT_API_KEY=<another-independently-generated-random-secret>
```

Run `openssl rand -hex 32` separately for `JWT_SECRET` and `QDRANT_API_KEY`. See [DEPLOYMENT.md](DEPLOYMENT.md) for TLS certificates, host reverse-proxy headers, trusted proxy CIDRs, and the production checklist.

### 2. Docker (recommended)

```bash
docker compose up -d --build
```

Compose binds the frontend plaintext HTTP listener only to host loopback `127.0.0.1:9000` (while `backend` stays internal via `expose: 8000`) as an upstream for host Nginx/Caddy TLS termination. Access your deployment over `https://your-domain` after configuring TLS — do not expose port 9000 directly. See [DEPLOYMENT.md](DEPLOYMENT.md) for full details.

### 3. Local development & tests

Backend (from repo root):
```bash
pip install -r requirements.txt
# Optional local embedding: pip install -r requirements.local-embedding.txt
uvicorn backend.main:app --reload --port 8000

# Run backend test suite
python -m pytest tests/
```

Frontend (from `frontend/`):
```bash
cd frontend
npm install
npm run dev           # http://localhost:5173
npm run build         # tsc --noEmit && vite build
npm run test:browser  # Playwright browser contract suite
```

---

## Tech Stack

| Layer | Technology |
| --- | --- |
| **Backend & Orchestration** | FastAPI · LangGraph (`resume_interview` `StateGraph` + `SqliteSaver`) · LangChain · LlamaIndex |
| **Frontend & UI** | React 19 · TypeScript · React Router v7 · Vite 8 · Tailwind CSS v4 · Radix UI · Recharts · KaTeX / Mermaid |
| **Relational Store & Durability** | SQLite (WAL mode — unified `interviews.db` for sessions, `ai_runs` leases/replay, dual Outboxes, passive token ledger) |
| **Vector & Hybrid Search** | Qdrant (Docker default, `on-disk + int8` quantization, Shared-Seed CoW) / numpy (bare local dev default) + tenant BM25 `v2` RRF |
| **Caching** | Redis 7 (`allkeys-lru`, `--save ""` forkless cache, skipped automatically on degraded retrieval) |
| **Auth, Security & Ops** | JWT (HS256) · bcrypt · layered IPv6 SSRF defense · zero-dependency `/diagnostics` (`/proc/self/statm` + `X-Request-Id`) |
| **Model Connectivity** | Multi-channel OpenAI-compatible LLM / Embedding / Reranker pool (priority failover, background 429 cooldown isolation, negative-control reasoning probe) |

---

## Project Structure

```text
SparkOffer/
├── backend/
│   ├── main.py                    # FastAPI app, lifespan & ordered middleware stack
│   ├── auth.py                    # JWT + bcrypt (new registrations opt into shared-seed)
│   ├── assistant.py               # Single-agent side-panel coach + 19 tool schemas
│   ├── assistant_policy.py        # ToolPolicy categories & symmetric navigate ↔ action fence
│   ├── assistant_runtime.py       # Bounded 3-round × 4-call (2-concurrency) tool loop
│   ├── assistant_skills_loader.py # 3-tier progressive-disclosure skill loader & TurnContextLedger
│   ├── assistant_skills/          # 7 built-in coach skills (SKILL.md + references/*.md)
│   ├── training_runs.py           # Idempotent run registration, lease tokens & 2 in-process workers
│   ├── ai_runtime.py              # Shared deadlines & process/channel/user admission control
│   ├── memory.py                  # Mem0-style 2-stage long-term profile merge
│   ├── memory_evidence.py         # Stable weak-point IDs, question bindings & dispute separation
│   ├── vector_memory.py           # Vector memory recall, 14-day half-life decay & completeness checks
│   ├── seed_knowledge.py          # Shared-Seed Copy-on-Write overlay view & tombstones
│   ├── indexer.py                 # Incremental LlamaIndex builds, AIMD backoff & seed retirement
│   ├── knowledge_training.py      # Scattered & resume-anchor aggregated flashcard engine
│   ├── spaced_repetition.py       # SM-2 scheduler & 3× consecutive ≥7 graduation gate
│   ├── reasoning_probe.py         # Negative-control reasoning_effort gateway capability probe
│   ├── graphs/                    # Interview & training workflows
│   │   ├── resume_interview.py    # ONLY LangGraph StateGraph (5 interactive phases / 6 enum states)
│   │   ├── job_prep.py            # JD prep async pipeline (hard gates + 3-tier gaps + 8 Qs)
│   │   ├── topic_drill.py         # Topic drill entry driving DrillPipeline (10 adaptive Qs)
│   │   ├── drill_pipeline.py      # Retrieval, generation, repair & difficulty calibration pipeline
│   │   ├── hybrid_retrieval.py    # Shared-seed + tenant-overlay BM25 v2 sparse retrieval
│   │   ├── rag_retrieval.py       # Dense + Sparse RRF fusion, semantic dedup & per-lane rerank
│   │   └── review.py              # Post-session evaluation & review generator
│   ├── eval/reports/baseline.json # Checked-in frozen recall baseline (Hit@8 98.2%, Wilson 90.4%)
│   ├── prompts/                   # Centralized RoleCards & sha256-locked prompt templates
│   ├── routers/                   # Domain API routers (including owner-only diagnostics.py)
│   ├── storage/                   # SQLite WAL repositories (ai_runs, assistant_turns, dual Outboxes)
│   └── utils/                     # request_id context, redacted error ring, SSE heartbeats & SSRF guard
├── frontend/src/
│   ├── pages/
│   │   ├── Landing.tsx            # Public product landing page
│   │   ├── DemoShowroom.tsx       # Zero-auth 6-room routed showroom (/demo/*, 0 token cost)
│   │   └── ...                    # JobPrep / Interview / Training / KnowledgeTraining / Profile / Diagnostics
│   ├── features/demo/             # 6 interactive showroom rooms & cross-room deep-link state
│   ├── components/                # UI primitives, TrainingRunReplay, WeakPointEvidence, charts
│   └── api/                       # Streaming fetch client with JWT & X-Request-Id propagation
├── data/                          # Runtime data (user directories gitignored)
│   ├── knowledge/                 # Read-only global shared seed corpus
│   └── users/{user_id}/           # Per-tenant isolation root
│       ├── knowledge_overlay/     # Tenant edits/additions masking seed docs by relative path
│       ├── .seed_knowledge_state/ # POSIX relative-path tombstones for hidden built-in docs
│       ├── resume/                # Uploaded resume & parsed chunks
│       └── profile/               # Long-term profile JSON & local vector blobs
├── tests/                         # 1,858+ pytest contract tests & zero-LLM skill routing suite
├── DEPLOYMENT.md                  # Docker & 2C2G production deployment guide
├── docker-compose.yml
└── LICENSE                        # MIT License
```

---

## Further Documentation

- [DEPLOYMENT.md](DEPLOYMENT.md) — Docker Compose, loopback reverse-proxy TLS termination, healthchecks, and backup guide
- [项目技术文档/19_当前架构基准.md](项目技术文档/19_当前架构基准.md) — Code-verified architecture baseline and constant reference (in Chinese)
- [项目技术文档/34_项目展示与面试讲解_20261216/面试5分钟演示与简历表达_20261216.md](项目技术文档/34_项目展示与面试讲解_20261216/面试5分钟演示与简历表达_20261216.md) — 5-minute live demo script and deep-dive engineering guide (in Chinese)

---

## Who is it for

- Software and AI engineering candidates targeting **AI Agent, RAG, Backend (Python/Java), or Full-Stack** roles
- Engineers who have practiced isolated problems but want a **cross-session feedback and spaced-repetition loop**
- Candidates preparing for deep-dive grilling on their own resume claims and specific target JDs

---

## License

[MIT](LICENSE)
