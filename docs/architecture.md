# SparkOffer 架构概览

本文以当前代码为准，描述后端模块划分、三条训练链路、RAG 检索管线、长期画像更新与关键常量。与代码冲突时以代码为准。

**索引方式**：本文按「文件 + 符号名」引用代码，不使用行号。用 `grep -n "<符号名>" <文件>` 定位即可。

各子系统的详细设计见 [docs/README.md](README.md) 中列出的设计文档。

---

## 0. 系统闭环

SparkOffer 是一个 AI 面试训练系统。核心不是一次性问答，而是跨会话的闭环：

```
训练 → LLM 逐题评估 → 画像更新（Mem0 风格）→ 向量化入库
  ↑                                                    ↓
  └──── 下轮出题融合三层上下文 ←──── SM-2 复习调度 ←────┘
```

三层上下文指：长期画像、领域掌握度、RAG 知识库。

技术栈：后端 FastAPI + LangGraph + LangChain + LlamaIndex；前端 React 19 + Vite + Tailwind v4。

---

## 1. 后端模块地图（`backend/`）

后端**大体是扁平的**，每个文件负责一项领域能力，而不是一个技术分层。

| 模块 | 职责 |
|---|---|
| `main.py` | FastAPI app + lifespan。启动顺序：DB → embeddings → indexer → 后台任务队列。中间件注册顺序有语义，改动前先读文件内注释。 |
| `config.py` | Pydantic `Settings`。按用户派生路径（`user_data_dir` / `user_profile_dir` / `user_resume_path`），所有用户数据位于 `data/users/{user_id}/`。 |
| `ai_config.py` / `channel_manager.py` / `llm_provider.py` | 运行时可变的 LLM / Embedding / Reranker 渠道池，主备切换、失败冷却。业务代码必须通过 `llm_provider` 的工厂函数（`get_langchain_llm()` / `get_llama_llm()` / `get_embedding()`）获取模型，见 [design/llm-config.md](design/llm-config.md)。 |
| `ai_runtime.py` / `embedding_runtime.py` / `model_limits.py` | 共享的尝试次数、任务 deadline、进程/渠道/用户准入；单源模型容量。 |
| `auth.py` | JWT（HS256）+ bcrypt。默认用户启动时自动创建；注册受 `ALLOW_REGISTRATION` 控制；新注册账号启用共享种子知识库。 |
| `seed_knowledge.py` / `indexer.py` | 共享种子 Copy-on-Write 知识库与 LlamaIndex 索引，见 [design/shared-seed-and-hybrid-retrieval.md](design/shared-seed-and-hybrid-retrieval.md)。 |
| `graphs/` | 训练工作流与检索管线（见第 2、3 节）。 |
| `assistant.py` / `assistant_runtime.py` / `assistant_policy.py` / `assistant_skills_loader.py` | 浮动助手：单 Agent + 工具调用 + 渐进披露教练技能，见 [design/assistant-skills-and-policy.md](design/assistant-skills-and-policy.md)。 |
| `memory.py` / `memory_evidence.py` | 长期画像，Mem0 风格两阶段更新（见第 4 节）。 |
| `vector_memory.py` + `vector_store/` | 长期记忆向量，numpy（SQLite BLOB）或 Qdrant 两种后端。 |
| `embedding_tasks.py` | 后台优先级队列 + 指数重试 + 三态熔断器。非阻塞路径的 embedding 写入都走这里。 |
| `knowledge_training.py` / `resume_card_index.py` / `resume_index_jobs.py` | 知识卡片（散落 / 简历聚合两种模式），见 [design/knowledge-cards.md](design/knowledge-cards.md)。 |
| `spaced_repetition.py` | SM-2 调度与薄弱点毕业判定。 |
| `prompts/` | 所有 LLM 提示词集中于此，见 [design/prompt-architecture.md](design/prompt-architecture.md)。 |
| `routers/` | 每个领域一个 FastAPI router，在 `main.py` 中注册。 |
| `storage/` | SQLite（WAL）仓储层。所有表位于同一个 `data/interviews.db`。 |
| `utils/request_context.py` 等 | 可观测性：`request_id` 贯穿中间件、路由、graph、日志与错误响应。 |
| `routers/diagnostics.py` | owner-only 运维面板后端。 |
| `storage/maintenance.py` | 定时 housekeeping：遥测留存清理、WAL checkpoint、孤儿 LangGraph checkpoint 剪除。训练历史永不自动删除。 |

---

## 2. 三条训练链路

`models.py` 的 `InterviewMode` 枚举有 4 个成员，其中 `RECORDING` 已下线：后端不存在创建路径，只保留读取存量数据的兼容代码。当前活跃的是三条：

| 链路 | 入口 | 编排方式 |
|---|---|---|
| 模拟面试 | `graphs/resume_interview.py` | **唯一的 LangGraph `StateGraph`**：五个交互阶段（6 个枚举态，含 `end`）+ `interrupt_before=["wait"]` + SQLite checkpoint（`data/checkpoints.db`，重启可续接） |
| 专项训练 | `graphs/topic_drill.py` → `graphs/drill_pipeline.py` | 普通 async 流水线（`DrillPipeline`，默认 10 题）：画像加载 → 混合检索 → 生成 → 校验与按稳定题号修复 → 难度校准 |
| JD 备面 | `graphs/job_prep.py` | 普通 async 流水线：JD 分析（硬门槛单列 + 三层缺口）→ 出题（`validate_questions(..., minimum=4, maximum=8)`）→ 基于锁定知识快照评估 |

复习（SM-2 到期项）**不是独立场景**：`graphs/review.py` 是复盘生成器，到期复习内容并入专项训练出题。

### 2.1 模拟面试：五阶段状态机

`InterviewPhase`：`greeting → self_intro → technical → project_deep_dive → reverse_qa → end`。推进由 LLM 评估与阶段题数上限共同控制。

- **开场检索**：`_retrieve_all_topic_knowledge` 按简历文本匹配 topic（最多 6 个），并回退到已启用 topic。
- **动态阶段检索**：进入 `_DYNAMIC_KNOWLEDGE_PHASES`（`technical` / `project_deep_dive`）时，`_retrieve_phase_knowledge` 按当前对话上下文做有界检索（`_PHASE_RETRIEVAL_TOPICS`、`_PHASE_RETRIEVAL_TOP_K`、`_PHASE_CONTEXT_MAX_CHARS`、`_PHASE_RETRIEVAL_TIMEOUT`）。结果按阶段缓存在 `state["phase_knowledge_contexts"]`，同轮重新生成时由 `_reuse_regenerated_phase_knowledge` 复用。
- **前缀缓存隔离**：阶段知识通过 `prompts/interviewer.py` 的 `format_resume_turn_context` 放入每轮末尾的易变 `turn_ctx` `SystemMessage`，并由 `sanitize_phase_knowledge` 转义可能伪造边界的标签；`state["system_prompt"]` 跨轮逐字节不变。
- **简历 Claim 核验与止损**：面试官提示词围绕 Ownership / Metric / Technical / Architecture / Result 五类简历主张追问；同一 Claim 证据充分后最多再追 1 个反事实问题，候选人连续 2 轮无新证据即停止追问、记为待核实并切换话题。

### 2.2 浮动助手

- **单 Agent + 19 个工具**（`assistant.py` 的 `TOOLS`；按 `assistant_policy.py` 的 `TOOL_CATEGORIES` 分为 17 `read` + 1 `navigate` + 1 `action`）。**不是 multi-agent**。
- **7 套内置教练技能**位于 `backend/assistant_skills/`，三级渐进披露加载。
- **有界执行**：`assistant_runtime.py` 限制 `MAX_TOOL_ROUNDS`（3 轮 + 1 轮无工具收尾）、`MAX_TOOLS_PER_ROUND`（4）、`TOOL_CONCURRENCY`（2）。
- **持久任务**：训练创建通过 `training_runs.py` 与 `storage/ai_runs.py` 绑定幂等键与租约，保留最多 500 条有界事件与物化快照，前端 `TrainingRunReplay.tsx` 读取快照完成不调用 LLM 的回放。

### 2.3 免登录演示（`/demo/*`）

`frontend/src/pages/DemoShowroom.tsx` 与 `frontend/src/features/demo/` 提供纯前端的 6 个演示展台（job-prep / interview / knowledge / profile / assistant / diagnostics），不调用后端，用于关闭公开注册（`ALLOW_REGISTRATION=false`）时展示功能。

---

## 3. RAG 检索管线

### 3.1 统一入口

`graphs/rag_retrieval.py` 提供两个公开入口，共享同一实现 `_retrieve_fused`：

```python
retrieve_for_drill(topic, ...)       # 单 topic × 多薄弱点
retrieve_for_job_prep(topics, ...)   # 多 topic × query（笛卡尔积扇出）
```

### 3.2 管线阶段

```
扇出 dense（topic × query，并发，信号量限流） ∥ BM25（租户 × topic 有效语料）
  → RRF 融合（k=60）
  → 语义去重（余弦 ≥ 0.85）
  → Rerank 重排（可选，未配置则 status="off"）
  → 检索质量指标（embedding-only，零 LLM 成本）
```

- **稀疏检索**（`graphs/hybrid_retrieval.py` + `eval/lexical.py`）：分词器版本 `LEXICAL_TOKENIZER_VERSION = "v2"`，保留 JVM 参数、`::` / `.` 分隔路径、`snake_case`、`@` 注解、`c++` 等标识符。`TopicLexicalIndex` / `SharedOverlayLexicalIndex` 在共享种子之上叠加租户覆盖层。
- **调优**：`ai_config.py` 的 `RETRIEVAL_PRESETS`（`fast` / `balanced` / `thorough`）与 `models.py` 的 `RetrievalTuning` 暴露 `sparse_top_k`（`0..20`，0 = 关闭）。JD 备面用 `job_prep._jd_signal_excerpt` 蒸馏高信号需求片段，同时作为 `rerank_query` 与稀疏查询。
- **缓存身份与降级旁路**：`retrieval_identity.py` 把语料、检索配置与分词器版本纳入缓存键；dense 未就绪或 `sparse_status == "degraded"` 时，`drill_pipeline.py` 与 `job_prep.py` 不写 Redis 检索缓存，避免临时降级结果被缓存。
- **`RetrievalStats` 字段**：`dense_chunks`、`sparse_chunks`、`sparse_only_chunks`、`sparse_status`（`applied` / `off` / `degraded` / `empty`）、`sparse_failures`、`sparse_failure_details`、`dense_index_not_ready`。

共享种子知识库、Embedding 吞吐与读感知锁等索引侧设计见 [design/shared-seed-and-hybrid-retrieval.md](design/shared-seed-and-hybrid-retrieval.md)。

### 3.3 并发正确性约束（改动时务必保持）

1. **`asyncio.gather` 按提交顺序返回**，chunk 与其 metadata 靠这个对齐。换成 `as_completed` 会错位。
2. **`return_exceptions=True` + 逐槽位判断**：单个 topic 索引缺失只让那一槽降级为 `[]` 并记入 `failure_details`（带 topic 标签），其余结果照常融合。
3. **queries 与 topics 在扇出前去重**。RRF 按路加和，同一 ranking 进入两次会让该 chunk 分数翻倍。

### 3.4 语义去重的顺序依赖

`_semantic_dedup` 是**贪心**的：先到的 chunk 被保留，后来的只要与已保留项余弦 ≥ 阈值就丢弃。因此保留哪一条取决于输入顺序。当前顺序由 RRF 分数决定（确定性），结果可复现。若把去重挪进并发段、或让输入顺序随完成顺序变化，同样的检索会在不同请求返回不同 chunk。

### 3.5 两个阈值不要混淆

| 阈值 | 位置 | 用途 |
|---|---|---|
| 0.85 | `graphs/rag_retrieval.py` `SIMILARITY_THRESHOLD` | RAG 检索结果的块级去重 |
| 0.75 | `vector_memory.py` `SIMILARITY_THRESHOLD` | 长期记忆的薄弱点语义去重 |

### 3.6 JD 备面链路要点

- **会话不带 topic**：JD 天然跨多个知识领域，`sessions.topic` 为 NULL；匹配到的 topic 集合在创建会话时冻结进 `meta.topics`。参考答案/提示接口的 `topic` 参数可选，为空时从会话元数据解析检索范围。
- **JD → topic 匹配是 token 级的**：`job_prep.py` 的 `_match_topics_in_text` 对 ASCII 做整词匹配、对 CJK 做子串匹配，避免 `"java"` 命中 `"javascript"`。检索侧（`_match_jd_topics`）无命中时回退到前几个 topic（只读，安全）；写回侧（`routers/interview.py` 的 `_match_jd_to_topics`）无命中即为空，绝不回退，避免往无关领域写内容。
- **知识缓存键按共享前缀取摘要**：评估步骤只拿到截断的 `jd_excerpt`，因此缓存键按前 `_JD_QUERY_CHARS`（1500）字取摘要，让预览、出题、评估三步共享一次检索。
- **简历上下文用 retriever**：`indexer.py` 的 `retrieve_resume_chunks` 取原始 chunk；检索为空时 `resume_used` 如实返回 `False`，不会让模型凭空编造经历。
- **硬门槛与三层缺口**：`artifacts.py` 的 `ResumeAlignment` 单列 `hard_requirements`（`met` / `unmet` / `unconfirmed`），并把岗位差距拆为 `expression_gaps`（做过但简历没写清）、`evidence_gaps`（缺基线/规模/边界证据）、`capability_gaps`（真实经历缺口）。提示词明确禁止编造百分比匹配分。

---

## 4. 画像更新（Mem0 风格两阶段）

真相源是 `data/users/{uid}/profile/profile.json`。向量库只是语义召回索引，**不是真相源**。

### 4.1 两阶段

入口 `memory.py` 的 `update_profile_after_interview` → `llm_update_profile`：

- **Extract**：LLM 从 transcript + 评分中提取本次新发现。
- **Update**：把带索引的存量画像与新发现一起交给 LLM，对每条薄弱点决策 `ADD` / `UPDATE` / `NOOP`。

| 操作 | 效果 |
|---|---|
| ADD | 追加，`mastery=20`、`times_seen=1` |
| UPDATE | 改写描述、`times_seen+1`、刷新 `last_seen` |
| NOOP | 语义重复，不动 |
| IMPROVE（被忽略） | LLM 提议的 `improvements` 在 `_apply_memory_ops` 中刻意忽略；毕业严格交由 SM-2 判定 |

**降级**：LLM 返回的 JSON 解析失败时，`_resolve_new_weak_points` 用向量余弦 0.75 做确定性合并。

### 4.2 并发与幂等

- **索引重映射**：LLM 调用可能耗时几十秒，期间实时更新可能往 `weak_points` 追加，LLM 返回的下标会失效。`_apply_memory_ops` 内的 `_resolve` 用快照中的 point 文本回查真实位置，不信任下标。
- **读写分离**：慢的 LLM 调用在锁外；应用变更时在 `profile_transaction` 内重新加载画像，纯同步无 await，不会用旧快照覆盖并发写入。
- **幂等**：`operation_id` + `_applied_operations` 表，重试不重复计数。

### 4.3 崩溃安全的记忆同步与证据分离

- **双 Outbox**：`storage/memory_sync_outbox.py`（`pending_memory_sync`）与 `storage/rebuild_queue.py`（`pending_index_rebuilds`）是崩溃安全的意图日志，启动时由 `requeue_pending()` 恢复。持久同步路径调用 `vector_memory.index_session_memory(..., require_complete=True)`，校验向量数量、数值有效性与维度一致性，缺损即抛 `IncompleteMemoryIndexError` 并保留 Outbox 行重试。
- **学习证据与模型评分分离**：`memory_evidence.py` 为薄弱点绑定稳定 ID、来源会话与精确题号；前端 `WeakPointEvidence.tsx` 支持用户质疑与恢复。被质疑条目从推荐、SM-2 复习和提示词记忆中排除，但原始观察与模型评分保留不变。

---

## 5. 掌握度与 SM-2

项目里有两个掌握度指标。**更新公式与 SM-2 排期是确定性算术，但它们的单题评分输入由 LLM 评估产出**，因此不应把整条掌握度链路描述为「零 LLM」。

**领域掌握度 `topic_mastery`**（`memory.py` `_update_mastery`）：

```python
merged = old_score * (1 - session_weight) + new_score * session_weight   # new_score 来自 LLM 评估
```

**薄弱点掌握度 `wp["mastery"]`**（`spaced_repetition.py` `update_weak_point_sr`）：

```python
contribution = (difficulty / 5) * (score / 10) * 100     # score 来自 LLM 逐题评分
wp["mastery"] = round(0.7 * prev_mastery + 0.3 * contribution)
```

**毕业判定是连续，不是累计**：

```python
new_sr["consecutive_high"] = (prev_high + 1) if score >= 7 else 0   # 未达标即归零
if wp["sr"]["consecutive_high"] >= 3:
    wp["improved"] = True
```

之所以用独立的 `consecutive_high` 而不复用 `repetitions`：后者计的是 SM-2 **通过**次数（≥6 分），复用会让一长串 6 分在第一次高分时误毕业。毕业后，`drill_pipeline` 出题与 `get_due_reviews` 都跳过该点，同时往 `strong_points` 写一条去重的「已掌握: X」。

---

## 6. 评测体系：两套，不可比

| | 在线（`rag_metrics.py`） | 离线冻结集（`backend/eval/rag_recall.py`） |
|---|---|---|
| 指标 | relevance / coverage / diversity | Hit@K / Wilson 95% 下界 / MRR / kw_coverage / precision |
| 金标 | 无 | 冻结评测集 `data/eval/rag_queries.json`（55 条，关键词代理判定） |
| 成本 | embedding-only，零 LLM | 只评检索，无生成 |
| 量纲 | 出题路径 relevance 天然约 0.45–0.65 | 见下方入库基线 |

两者放一起比会得出错误结论，所以前端每个指标按自己的分档区间上色（`frontend/src/lib/metrics.ts` 的 `METRIC_SPEC`），不用统一阈值。另有第三套 `rag_eval.py`（RAGAS，LLM 合成金标），与上面两套都不同。

**入库基线 `backend/eval/reports/baseline.json`**（该目录其余产物 gitignore，只有 `baseline.json` 入库，由 `tests/test_rag_baseline_guard.py` 在指标跌破记录值或评测集哈希漂移时失败）：

- Provenance：`top_k=8`、`n_queries=55`、`retrieval_path="topic_context"`、`vector_backend="qdrant"`、`embedding_target="text-embedding-v4"`，以及评测集 SHA-256 与 git SHA。
- Headline：`hit_rate_at_8 = 0.9818`（54/55）、`hit_rate_wilson95_lower = 0.9039`、`mrr = 0.8465`、`kw_coverage = 0.8791`、`precision = 0.5409`；检索单跳延迟 `p50 = 369 ms` / `p95 = 931 ms`。
- Caveats：相关性用关键词代理判定，适合衡量检索改动前后的相对变化；命中率在该 K 下接近饱和，应引用 Wilson 下界而非点估计；延迟只覆盖 query embedding + 向量检索，不含融合/重排/生成。

---

## 7. 部署视角差异（分析索引与检索前先确认环境）

`docker-compose.yml` 给 backend 注入 `VECTOR_BACKEND=${VECTOR_BACKEND:-qdrant}` 与 `QDRANT_URL=http://qdrant:6333`：

- **Docker 部署默认走 Qdrant**：shared-seed 账号读取全局 `kb_seed_<ns>_<hash32>` + 租户覆盖层 `kb_<uid>_<topic>`；存量 legacy 账号沿用 `kb_{user}_{topic}`；记忆库单 collection 多租户。配置为 Qdrant 后连不上不会降级到 numpy。
- **裸 `uvicorn` 本地开发**默认 numpy / 本地 persist（共享种子元数据落 `data/.index_cache/_shared_seed/`）。
- **资源封顶**：compose 为四个服务设了 CPU 与内存上限（默认 backend 576M / qdrant 192M / redis 80M / frontend 32M，可用环境变量覆盖）；Qdrant 新建 collection 使用 on-disk + int8 量化画像（`vector_store/qdrant_tuning.py`）；Redis 使用 `allkeys-lru` 与 `--save ""`。不引入 Prometheus / psutil / structlog，指标由 `routers/diagnostics.py` 聚合。

两条向量路径的构建、增量、失败语义并不相同。部署细节见 [../DEPLOYMENT.md](../DEPLOYMENT.md)。

---

## 8. 关键常量

| 常量 | 值 | 位置 |
|---|---|---|
| RRF 平滑常数 | 60 | `graphs/rag_retrieval.py` `RRF_K` |
| RAG 块去重阈值 | 0.85 | `graphs/rag_retrieval.py` `SIMILARITY_THRESHOLD` |
| 记忆语义去重阈值 | 0.75 | `vector_memory.py` `SIMILARITY_THRESHOLD` |
| 时间衰减半衰期 | 14 天 | `vector_memory.py` `TIME_DECAY_HALF_LIFE` |
| 衰减权重上限 | 0.3 | `vector_memory.py` `TIME_DECAY_WEIGHT` |
| 每用户向量上限 | 500 | `vector_store/base.py` `MAX_VECTORS_PER_USER` |
| 索引缓存 TTL / 上限 | 3600s / 50（compose 默认 8） | `config.py` `index_cache_ttl_seconds` / `index_cache_max_size`（`indexer.py` `_INDEX_CACHE_TTL` / `_INDEX_CACHE_MAX_SIZE`） |
| 语料缓存上限 | 4 条目 / 12 MiB | `indexer.py` `_CORPUS_CACHE_MAX_ENTRIES` / `_CORPUS_CACHE_MAX_BYTES` |
| 检索超时 | 60s | `indexer.py` `_RETRIEVAL_TIMEOUT` |
| 读者锁等待上限 | 15s | `indexer.py` `_acquire_index_lock` |
| 检索扇出 Embedding 并发 | 2 | `graphs/rag_retrieval.py` `_EMBED_CONCURRENCY` |
| 全局 Embedding 准入 | 3 / 3 / 3 / 2 | `config.py` `embedding_concurrency` / `embedding_channel_concurrency` / `embedding_user_concurrency` / `embedding_background_concurrency` |
| 索引 Embedding worker / 批大小 | 2 / 10 | `llm_provider.py` `_EMBED_NUM_WORKERS` / `_EMBED_BATCH_SIZE`（环境变量 `EMBED_NUM_WORKERS` / `EMBED_BATCH_SIZE`） |
| BM25 语料上限 | 20,000 chunks / 2,000,000 chars | `graphs/hybrid_retrieval.py` `MAX_BM25_CHUNKS` / `MAX_BM25_TEXT_CHARS` |
| BM25 租户缓存上限 | 4 topics / 2,000,000 chars | `graphs/hybrid_retrieval.py` `BM25_CACHE_MAX_TOPICS` / `BM25_CACHE_MAX_TEXT_CHARS` |
| BM25 共享种子缓存上限 | 8 topics / 3,000,000 chars | `graphs/hybrid_retrieval.py` `SEED_BM25_CACHE_MAX_TOPICS` / `SEED_BM25_CACHE_MAX_TEXT_CHARS` |
| BM25 缓存 TTL | 900s | `graphs/hybrid_retrieval.py` `BM25_CACHE_TTL_SECONDS` |
| 稀疏检索最低分 / 分词版本 | 0.2 / `"v2"` | `graphs/hybrid_retrieval.py` `SPARSE_MIN_SCORE`；`eval/lexical.py` `LEXICAL_TOKENIZER_VERSION` |
| 面试动态阶段检索 | 4 topics / top_k=1 / 5000 chars / 12s | `graphs/resume_interview.py` `_PHASE_RETRIEVAL_TOPICS` / `_PHASE_RETRIEVAL_TOP_K` / `_PHASE_CONTEXT_MAX_CHARS` / `_PHASE_RETRIEVAL_TIMEOUT` |
| 助手工具与技能 | 19 tools / 7 skills | `assistant.py` `TOOLS`；`assistant_policy.py` `TOOL_CATEGORIES`；`backend/assistant_skills/` |
| 助手有界执行 | 3 轮 × 4 调用 / 2 并发 / 24,000 chars | `assistant_runtime.py` `MAX_TOOL_ROUNDS` / `MAX_TOOLS_PER_ROUND` / `TOOL_CONCURRENCY`；`assistant_skills_loader.py` `TURN_RESOURCE_CHAR_BUDGET` |
| 持久回放事件 / 错误环形缓冲 | 500 / 300 | `storage/ai_runs.py` `EVENT_LIMIT`；`utils/error_store.py` |
| 熔断恢复窗口 | 60s | `embedding_tasks.py` `recovery_timeout` |
| SM-2 ease factor 下限 | 1.3 | `spaced_repetition.py` `sm2_update` |

**区分两个并发配置**：`rag_retrieval._EMBED_CONCURRENCY` 只控制单次检索扇出与去重阶段在 asyncio 层的并发度；`config.py` 的 `embedding_concurrency`（及 channel / user / background 子配额）是进程级总准入上限，并与 `_EMBED_NUM_WORKERS` 共同决定索引后台的有效 worker 数：

```
min(_EMBED_NUM_WORKERS, embedding_background_concurrency, embedding_channel_concurrency,
    embedding_user_concurrency, embedding_concurrency - 1)
```

检索扇出与去重共用同一个 embedding key，并发过高会触发供应商单 key 限流，所以扇出信号量保持为 2：扇出变大只会排队（延迟增加），不会突破并发上限。

这些上限编码了内存与成本的权衡，改动前请评估影响。

---

## 9. 测试

```bash
# 后端（仓库根目录）
python -m pytest tests/ -q

# 前端：生产预览构建上的浏览器契约测试（frontend/ 目录）
npm run test:browser
```

与本文相关的守卫测试：`tests/assistant_skill_routing_cases.yaml`（28 条零 LLM 技能路由用例）、`tests/test_rag_baseline_guard.py`（冻结检索基线）、`tests/test_prompt_blocks_and_prefix_cache.py` 与 `tests/test_role_cards.py`（提示词不变量）。
