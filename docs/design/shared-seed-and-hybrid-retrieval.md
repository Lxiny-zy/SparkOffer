# 共享种子知识库与混合检索

本文描述三项相互关联的设计：

1. **共享种子（Shared-Seed）Copy-on-Write 知识库**：内置知识库全局只存一份、只嵌入一次，用户的修改落在各自的覆盖层。
2. **Dense + BM25 混合检索**：生产检索路径在向量召回之外加入稀疏召回，经 RRF 融合。
3. **简历面试的阶段动态检索**：在不破坏冻结系统前缀的前提下，为技术与项目深挖阶段补充知识。

另含索引构建侧的 Embedding 吞吐与限流隔离设计。

---

## 1. 背景

改造前存在三个问题：

| 问题 | 原因 |
|---|---|
| 知识库向量构建慢，新用户注册成本高 | 每个新用户复制一整份内置知识库，再按用户 × topic 重新嵌入；索引批次实际串行执行 |
| 生产检索只有 dense | `rag_retrieval._retrieve_fused` 只融合向量召回，BM25 仅存在于离线实验 |
| 简历面试的知识片段在第 0 轮冻结 | 为了前缀缓存，`init_interview` 一次性构建系统前缀，后续阶段不再补充知识 |

---

## 2. 共享种子 Copy-on-Write 知识库

核心实现：`backend/seed_knowledge.py`、`backend/indexer.py`。

### 2.1 账号模式

- **shared-seed 账号**：新注册时由 `auth.py` 调用 `seed_knowledge.enable_shared_seed_for_user`，只写一个标记文件 `data/users/<uid>/.seed_knowledge.json`（`{"mode":"shared-seed","version":1}`），不复制内置库。
- **legacy 账号**：已有私有副本 `data/users/<uid>/knowledge/` 的存量账号保持原路径。登录和启动**都不会**自动把 legacy 账号转换为共享模式——否则用户删除过的内置文件会重新出现。
- `is_shared_seed_user` 读标记出错时不会悄悄当作 legacy 处理：文件不存在才视为 legacy，其他错误直接抛出，避免写入落到无人读取的目录。

显式迁移、回滚与实体化由 `scripts/migrate_shared_seed.py` 提供：

```bash
python -m scripts.migrate_shared_seed --all --dry-run
python -m scripts.migrate_shared_seed --user <uid> --apply [--no-backup]
python -m scripts.migrate_shared_seed --user <uid> --rollback
python -m scripts.migrate_shared_seed --user <uid> --materialize   # 共享账号转为自包含的私有副本
```

### 2.2 有效视图 = 种子 + 覆盖层 − 墓碑

```
用户实际看到的文件 =
    只读种子       data/knowledge/<dir>
  + 覆盖层         data/users/<uid>/knowledge_overlay/<dir>
  − 墓碑           data/users/<uid>/.seed_knowledge_state/<dir>.json
```

- **修改内置文件**：先复制到覆盖层（copy-on-write），再给种子路径记墓碑。所有写覆盖层的入口统一走 `ensure_user_overlay_file`，且 copy-on-write 发生在版本检查**之后**，保存失败不会把用户钉在旧种子版本上。
- **删除内置文件**：只记墓碑，界面上表现为「隐藏（可恢复）」。`GET /api/knowledge/{topic}/hidden-builtins` 列出被隐藏的内置文件，`POST /api/knowledge/{topic}/core/{filename}/restore` 恢复。
- **墓碑格式**：POSIX 相对路径，按相对路径精确匹配（不按文件名退回匹配，避免 `a/README.md` 的墓碑误屏蔽所有同名文件）。
- **并发**：墓碑的读-改-写按用户、按 topic 加锁，copy-on-write、删除、恢复都走同一把锁，并用原子写。
- **种子只读不加锁**：读内置文件不会在 `data/knowledge` 下生成锁文件，用户之间也不会因为读同一个内置文件而互相阻塞。
- **隐藏路径**：共享路径的索引和语料都排除隐藏文件/目录（它们无法被列出或删除）。
- 文件列表返回每个文件的来源（内置 / 已修改 / 用户自建），前端据此显示角标。

所有知识库的读写方（知识库路由、自动知识沉淀、简历缺口补写、散落卡片抽样、自建/删除 topic、离线评测）都按这个有效视图读取，并把写入落到覆盖层。相关读取 API：`topic_read_files`、`topic_write_dir`、`list_user_topic_files_with_origin`、`list_hidden_builtin_files`。

### 2.3 共享索引

- **按 topic 计算种子身份**：`seed_topic_identity(dir)` 只覆盖该 topic 目录，改一个 topic 的种子文件只会让这个 topic 重新嵌入。身份计算采用 git 的 racily-clean 规则：最近 2 秒内修改过的文件不信任 stat 缓存，避免同一 mtime 粒度内的等长改写被漏判。
- **Qdrant 命名**：每个内置 topic 的全局 collection 命名为 `kb_seed_<ns>_<hash32>`，其中 `<ns>` 由种子**目录名**（安全化 + 短哈希）派生，`<hash32>` 由种子身份与 embedding 向量空间指纹共同派生（`indexer._shared_seed_collection`）。用户自己的改动落在 `kb_<uid>_<topic>`。本地 persist 模式下，共享种子元数据落在 `data/.index_cache/_shared_seed/<ns>/<identity>`，不含任何用户数据。
- **合并检索**：shared-seed 用户检索时合并种子索引与覆盖层索引，并按 `tombstones ∪ 覆盖层相对路径` 结构化屏蔽被覆盖/隐藏的种子 chunk。种子 chunk 带 metadata `source_relpath`（不参与嵌入、不出现在给 LLM 的文本中）用于精确屏蔽。
- **空的一侧不报错**：覆盖层或种子任一侧没有 collection（例如新用户还没有自己的文件），视为「这一侧没有索引」，直接跳过查询。
- **就绪判定**：覆盖层为空不算「未就绪」；没有种子的自建 topic 视为种子侧就绪。共享索引尚未建好时出题，时间线会提示「向量索引准备中，本次仅用关键词检索」。
- **自动退役**：新的共享 collection 发布成功后，只删除**同一 topic** 的旧身份 collection / 缓存目录。退役用固定长度十六进制尾部做精确形状匹配，租户 `kb_{user}_*` 不可能被匹配；删除前先让进程内引用它的缓存失效。Qdrant 内存因此不随种子发布次数增长。
- **本地模式共享句柄**：numpy / persist 模式下，所有 shared-seed 用户共用进程内同一份种子索引句柄。

### 2.4 运维

```bash
# 预构建或修复全局共享种子索引（无需指定用户）
python -m scripts.warmup_index --shared-seed
python -m scripts.warmup_index --shared-seed --topic <topic> --force
```

owner 也可以在诊断页触发（`POST /api/diagnostics/rebuild-shared-seed`）。

`data/knowledge/` 是所有 shared-seed 账号共用的只读语料：修改它（包括随版本更新拉取）会为所有 shared-seed 账号触发对应 topic 的重建。发布前可以用 `git diff --stat <旧版本>..<新版本> -- data/knowledge` 确认是否有种子变更，有变更时提前预构建。

---

## 3. Embedding 吞吐与限流隔离

- **有界并行批次**：`indexer.py` 按 provider 批大小切分，用有界线程池并行提交，并发数取 `EMBED_NUM_WORKERS`（默认 2）。有效 worker 数受全局准入约束：`min(EMBED_NUM_WORKERS, EMBEDDING_BACKGROUND_CONCURRENCY, EMBEDDING_CHANNEL_CONCURRENCY, EMBEDDING_USER_CONCURRENCY, EMBEDDING_CONCURRENCY - 1)`，始终给交互检索保留至少 1 个准入槽位。每个线程携带 request context；全部批次成功后才写回向量，不会部分发布。本地嵌入模型保持串行。
- **批大小**：`EMBED_BATCH_SIZE` 默认 10（常见 DashScope 兼容上限），只有在确认 provider 接受更大单批后再调高。
- **后台 429 不触发全局冷却**：`channel_manager.report_error(..., background=True, status_code=429)` 不让整个渠道进入 60 秒交互冷却，重建期间其他用户的查询 embedding 不受影响。
- **按批退避 + AIMD**：`indexer._embed_nodes_with_progress` 遇到 429 时遵循 `Retry-After`（`embedding_router.extract_retry_after`，缺省按指数退避），并按 AIMD 降低活跃 worker 数。
- **断点续传**：已成功批次追加写入 `data/.index_cache/_embed_stage/<hash>.jsonl`，构建崩溃或重试时不重复付费。
- **构建遥测**：每次构建的耗时、批次、批大小、worker 数与 429 次数写入 `index_build_logs`（保留最近 500 行），通过诊断接口的 `embedding_runtime` 暴露。
- **请求路径不阻塞在构建锁上**：请求路径（`build_if_missing=False`）不会等待后台的种子构建写锁。读感知锁 `_acquire_index_lock` 允许并发的非构建读请求共享等待（上限 15 秒），写锁持有期间读请求拿到 busy / not-ready；加锁前调用 `_ensure_embed_dim_warm()` 预热向量维度，避免冷启动首探耗时导致并发子查询误报 `IndexBusy`。

---

## 4. Dense + BM25 混合检索

核心实现：`backend/graphs/hybrid_retrieval.py`、`backend/graphs/rag_retrieval.py`、`backend/eval/lexical.py`。

### 4.1 流程

```
扇出 dense（topic × query） ∥ BM25（用户实际可见语料）
  → RRF 融合（RRF_K = 60）
  → 语义去重（SIMILARITY_THRESHOLD = 0.85）
  → 可选 Rerank
```

- 稀疏一路失败只让该 topic 退回纯 dense。
- 每个 chunk 带 `sparse_score`；`RetrievalStats` 拆分 `dense_chunks` / `sparse_chunks` / `sparse_only_chunks`，并记录 `sparse_status`（`applied` / `off` / `degraded` / `empty`）与 `sparse_failures` / `sparse_failure_details`。这些字段打通了时间线、`rag_metrics` 落库、缓存命中复原与诊断页检索健康面板。

### 4.2 分词

`eval/lexical.py`，`LEXICAL_TOKENIZER_VERSION = "v2"`：保留 `-XX:Flag` 这类 JVM 参数、`std::vector`、`.` / `:` / `-` 分隔路径、`snake_case`、`@Transactional` 注解、`C++` 后缀、错误码等标识符，并生成标识符子词与中文 bigram。分词器版本进入检索缓存身份与离线报告签名，前后实验可区分。

### 4.3 BM25 索引与缓存

- **租户语料**：在用户实际可见的有效视图上建 BM25，按（用户, topic）+ 语料修订号缓存（`BM25_CACHE_MAX_TOPICS = 4`、`BM25_CACHE_MAX_TEXT_CHARS = 2,000,000`、`BM25_CACHE_TTL_SECONDS = 900`）。
- **共享种子 BM25**：种子部分按内容寻址、跨用户共享只读条目（`_SeedLexicalEntry`，`SEED_BM25_CACHE_MAX_TOPICS = 8`、`SEED_BM25_CACHE_MAX_TEXT_CHARS = 3,000,000`），每个租户另建覆盖层条目（`_OverlayLexicalEntry`）。`SharedOverlayLexicalIndex` 搜索时通过 `excluded_seed_indices`（墓碑 ∪ 覆盖层相对路径）屏蔽被覆盖/隐藏的种子 chunk。
- **语料上限**：`MAX_BM25_CHUNKS = 20,000`、`MAX_BM25_TEXT_CHARS = 2,000,000`，超限降级为 `corpus_limit`，超限结果本身也被缓存，避免反复解析。
- **单冷构建槽**：先查缓存，未命中才抢冷构建信号量，拿到后再查一次缓存；并发冷构建冲突时降级为 `index_busy`。缓存命中不需要冷构建槽。
- **超时**：BM25 分支纳入检索超时（同步代码用 `asyncio.to_thread` + 超时），冷加载超过预算降级为 dense 并记录 `sparse_status=degraded`；端到端超时取消时一并取消稀疏任务。
- **候选池规模**：`SPARSE_MIN_SCORE = 0.2` 过滤低分稀疏候选，`sparse_top_k` 限制每路数量。

### 4.4 调参与缓存

- `sparse_top_k` 是检索调参项，放在 `ai_config.py` 的 `RETRIEVAL_PRESETS` 中（`fast = 3`、`balanced = 5`、`thorough = 8`），取值范围 `0..20`，`0` 表示关闭。运行时可以调整或关闭稀疏召回，无需重新发布。
- drill / JD 的知识缓存键（`retrieval_identity.py`）包含 hybrid 配置与分词器版本，配置变化时缓存自然失效。
- `index_busy` / `corpus_limit` 这类临时降级，以及 dense 未就绪的结果**不写缓存**，避免一次降级被缓存 1 小时。
- JD 路径的稀疏查询使用 `job_prep._jd_signal_excerpt` 蒸馏后的需求片段，而不是 JD 开头（开头通常是公司介绍，会把词法候选带偏）。

### 4.5 评测

混合检索的召回效果由冻结评测集（`data/eval/rag_queries.json`）在 drill 路径上对比 dense 与 dense + BM25 验证；入库基线见 `backend/eval/reports/baseline.json` 与 [../architecture.md](../architecture.md) 第 6 节。

---

## 5. 简历面试的阶段动态检索

核心实现：`backend/graphs/resume_interview.py`、`backend/prompts/interviewer.py`。

### 5.1 取舍

模拟面试在 `init_interview` 时把 `<resume> + <knowledge> + 画像` 拼入系统提示词并冻结在 `state["system_prompt"]`，让系统前缀跨轮逐字节一致以命中网关前缀缓存（见 [prompt-architecture.md](prompt-architecture.md)）。代价是开场后不再补充知识。阶段动态检索在不改动冻结前缀的前提下解决这个问题。

### 5.2 行为

- **开场**：`_retrieve_all_topic_knowledge` 按简历文本匹配最多 6 个 topic。阶段检索的上限不影响开场。
- **触发**：进入 `_DYNAMIC_KNOWLEDGE_PHASES`（`technical` / `project_deep_dive`）的第一问时检索一次，结果按阶段存入 `state["phase_knowledge_contexts"]`。
- **查询构造**（`_build_phase_retrieval_query`）：`technical` 阶段使用候选人最近 2 条实质性回答；`project_deep_dive` 阶段使用简历中的项目段落 + 最近回答，让深挖追问有项目依据。
- **有界**：最多 `_PHASE_RETRIEVAL_TOPICS = 4` 个 topic，每个 `_PHASE_RETRIEVAL_TOP_K = 1`，总长不超过 `_PHASE_CONTEXT_MAX_CHARS = 5000`，按整块 chunk 取满即停，不截断半句。查询 embedding 只算一次，多个 topic 复用。检索有独立超时 `_PHASE_RETRIEVAL_TIMEOUT = 12.0` 秒，不与 60 秒全局检索超时共用。
- **失败处理**：检索失败不致命，允许下一轮重试一次，之后才把该阶段封存为空结果。
- **重新生成**：同一轮重新生成回复时，`_reuse_regenerated_phase_knowledge` 复用已有检索结果。
- **进度可见**：检索期间推送进度事件，前端显示「正在查阅你的知识库…」，但不泄露来源文件名。

### 5.3 注入位置与防护

- 阶段知识通过 `format_resume_turn_context` 放进每轮末尾的易变 `turn_ctx` `SystemMessage`，**不**作为末尾的 user 消息，也不使用消息的 `name` 字段——这样兼容不支持连续 user 消息或 `name` 字段的 OpenAI 兼容网关。
- `sanitize_phase_knowledge` 转义检索文本中的 `</knowledge>`、`</interview_phase_update>` 与评估标记，知识库文本不能伪造指令边界。
- 提示词文本位于 `backend/prompts/`，并在 `tests/test_role_cards.py` 中锁定哈希。
- `state["system_prompt"]` 保持不变，前缀缓存不受影响。

---

## 6. 测试

- `tests/test_shared_seed_consumers_read.py`、`tests/test_shared_seed_consumers_write.py`：各读写方按有效视图读取、写入覆盖层。
- `tests/test_shared_seed_index_review_fixes.py`：共享索引的空覆盖层、请求路径不阻塞、按 topic 身份与退役、就绪判定等回归（含 Qdrant 与 local 参数化）。
- `tests/test_qdrant_service_integration.py`：需要 `QDRANT_INTEGRATION_URL` 指向一个临时 Qdrant 实例。
- `tests/test_rag_baseline_guard.py`：冻结检索基线守卫。
