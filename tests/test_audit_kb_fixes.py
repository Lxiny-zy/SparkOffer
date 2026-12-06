"""Regression test suite for KB/indexing/retrieval/card audit fixes (fix-kb).

Covers D-01, D-02, P-03, D-06, D-07, D-08, D-09, D-11, and D-12 offline with
deterministic mocks and in-memory Qdrant — zero live LLM/Embedding/Reranker calls.
"""
from __future__ import annotations

import asyncio
from io import BytesIO
import json
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient
from llama_index.core import Document
from llama_index.core.embeddings import MockEmbedding
from llama_index.core.schema import NodeRelationship

from backend import (
    embedding_tasks,
    indexer,
    knowledge_evolution,
    knowledge_training as kt,
    resume_card_index as rci,
    resume_index_jobs,
)
from backend.auth import get_current_user
from backend.graphs import rag_retrieval
from backend.rag_ids import stable_chunk_id
from backend.routers import knowledge as knowledge_router
from backend.routers import knowledge_training as kt_router
from backend.storage import database
from backend.storage import knowledge_cards as cards_store
from backend.storage import rebuild_queue
from backend.storage import resume_card_index as index_store
from backend.utils.files import file_mutation_lock_path


def _long_prose(seed: str, repeats: int = 12) -> str:
    return (f"{seed}的原理与机制包括事务隔离、索引复杂度与并发边界控制。" * repeats)


@pytest.fixture
def isolated_db(tmp_path):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "audit-kb.db"
    database._local.conn = None
    database.init_all_tables()
    try:
        yield tmp_path
    finally:
        temp_conn = getattr(database._local, "conn", None)
        if temp_conn is not None:
            temp_conn.close()
        database.DB_PATH = original_path
        database._local.conn = original_conn


@pytest.fixture
def user_env(tmp_path, monkeypatch):
    user_id = "kb-audit-user"
    monkeypatch.setattr(indexer.settings, "base_dir", tmp_path)
    user_root = tmp_path / "data" / "users" / user_id
    (user_root / "knowledge").mkdir(parents=True, exist_ok=True)
    (user_root / "high_freq").mkdir(parents=True, exist_ok=True)
    (user_root / ".index_cache").mkdir(parents=True, exist_ok=True)
    (user_root / "resume").mkdir(parents=True, exist_ok=True)
    return user_id, user_root


# ── D-01: Full-corpus collection & stratified sampling ──────────────────────


def test_d01_collect_topic_sections_covers_all_files_past_600_and_cjk_deposits(user_env):
    user_id, user_root = user_env
    java_dir = user_root / "knowledge" / "java"
    java_dir.mkdir(parents=True, exist_ok=True)
    indexer.save_topics(
        {"java": {"name": "Java", "icon": "Coffee", "dir": "java", "enabled": True}},
        user_id,
    )

    # 25 ASCII files * 28 sections = 700 sections (> old 600 cap) + 2 CJK deposit files
    for f_idx in range(25):
        parts = [
            f"## File{f_idx:02d} Section {s_idx}\n\n{_long_prose(f'Java并发模块{f_idx}_{s_idx}', 6)}"
            for s_idx in range(28)
        ]
        (java_dir / f"doc-{f_idx:02d}.md").write_text("\n\n".join(parts), encoding="utf-8")

    (java_dir / "自动沉淀.md").write_text(
        f"## G1GC 混合回收停顿预测\n\n{_long_prose('G1GC Remembered Set 并发标记与混合回收机制', 8)}",
        encoding="utf-8",
    )
    (java_dir / "用户沉淀_qa.md").write_text(
        f"## ZGC 染色指针读屏障\n\n{_long_prose('ZGC 染色指针与读屏障并发重映射原理', 8)}",
        encoding="utf-8",
    )

    sections = kt.collect_topic_sections(user_id, "java", mode="random")
    files_seen = {s.filename for s in sections}
    assert len(sections) == 25 * 28 + 2
    assert "doc-24.md" in files_seen
    assert "自动沉淀.md" in files_seen
    assert "用户沉淀_qa.md" in files_seen

    all_sections = rci.collect_all_sections(user_id)
    assert len(all_sections) == len(sections)
    point = {"id": "p-zgc", "name": "ZGC 染色指针", "keywords": ["ZGC", "读屏障"]}
    ranked = rci.rank_candidates(
        [{"id": "a1", "title": "JVM", "points": [point]}],
        all_sections,
        {"java": "Java"},
    )
    assert ranked["p-zgc"]
    best_idx = ranked["p-zgc"][0][0]
    assert all_sections[best_idx].filename == "用户沉淀_qa.md"

    # Stratified sampling reaches CJK deposit files across seeds instead of starving them
    sampled_files: set[str] = set()
    for i in range(15):
        batch, _ = kt.sample_topic_sections(user_id, "java", 15, seed=f"strat-{i}")
        sampled_files.update(s.filename for s in batch)
    assert "doc-24.md" in sampled_files
    assert "自动沉淀.md" in sampled_files or "用户沉淀_qa.md" in sampled_files


# ── D-02: Zero-prose heading stub removal & section lineage preservation ───


def test_d02_build_nodes_drops_heading_stubs_and_keeps_heading_only_doc_safe():
    md = (
        "# Redis 核心指南\n\n"
        "## RDB 持久化\n\n"
        "### 优缺点\n\n"
        "快照恢复速度极快，适合冷备与灾难恢复。\n\n"
        "## AOF 持久化\n\n"
        "### 优缺点\n\n"
        "追加日志数据安全性更高，最多丢失一秒写入。\n"
    )
    doc = Document(text=md, metadata={"file_name": "db-03_Redis.md"})
    nodes = indexer._build_nodes([doc])

    assert len(nodes) == 2
    assert "快照恢复速度极快" in nodes[0].text
    assert "追加日志数据安全性更高" in nodes[1].text
    assert nodes[0].metadata["header_path"] == "/Redis 核心指南/RDB 持久化/"
    assert nodes[1].metadata["header_path"] == "/Redis 核心指南/AOF 持久化/"
    assert NodeRelationship.PREVIOUS not in nodes[0].relationships
    assert nodes[0].relationships[NodeRelationship.NEXT].node_id == nodes[1].node_id
    assert nodes[1].relationships[NodeRelationship.PREVIOUS].node_id == nodes[0].node_id
    assert NodeRelationship.NEXT not in nodes[1].relationships

    # A degenerate document containing ONLY a heading does not vanish to 0 nodes
    only_heading = Document(text="# Standalone Heading\n", metadata={"file_name": "minimal.md"})
    minimal_nodes = indexer._build_nodes([only_heading])
    assert len(minimal_nodes) == 1


def test_d02_retrieval_adds_lineage_prefix_and_rrf_separates_identical_bodies(
    user_env, monkeypatch,
):
    user_id, user_root = user_env
    redis_dir = user_root / "knowledge" / "redis"
    redis_dir.mkdir(parents=True, exist_ok=True)
    indexer.save_topics(
        {"redis": {"name": "Redis", "icon": "Database", "dir": "redis", "enabled": True}},
        user_id,
    )

    shared_body = "### 优缺点\n\n性能与数据可靠性之间存在权衡，需结合业务恢复目标配置。"
    (redis_dir / "db-03_Redis.md").write_text(
        f"# Redis\n\n## RDB 持久化\n\n{shared_body}\n\n## AOF 持久化\n\n{shared_body}\n",
        encoding="utf-8",
    )

    model = MockEmbedding(embed_dim=8)
    monkeypatch.setattr(indexer.LlamaSettings, "_embed_model", model)
    monkeypatch.setattr(indexer, "get_embedding", lambda: model)
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: model)
    monkeypatch.setattr(indexer, "_init_llama_settings", lambda: None)
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "mock-dim8")
    monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: False)

    try:
        indexer.build_topic_index("redis", user_id, force_rebuild=True)
        plain = indexer.retrieve_topic_context("redis", "持久化优缺点", user_id, top_k=5)
        scored = indexer.retrieve_topic_context_with_scores("redis", "持久化优缺点", user_id, top_k=5)

        assert len(plain) == 2
        assert any("[db-03_Redis.md > Redis > RDB 持久化]" in c for c in plain)
        assert any("[db-03_Redis.md > Redis > AOF 持久化]" in c for c in plain)

        assert len(scored) == 2
        headers = {c.header_path for c in scored}
        assert headers == {"Redis > RDB 持久化", "Redis > AOF 持久化"}
        for c in scored:
            assert c.node_id == stable_chunk_id(shared_body, "db-03_Redis.md", c.header_path)

        # Even if headless ChunkWithMeta objects with identical raw bodies enter _retrieve_fused,
        # RRF, reranker inputs, and final_chunk_details preserve both distinct sections!
        headless_a = indexer.ChunkWithMeta(
            content=shared_body,
            score=0.91,
            source_file="db-03_Redis.md",
            header_path="Redis > RDB 持久化",
            node_id=stable_chunk_id(shared_body, "db-03_Redis.md", "Redis > RDB 持久化"),
        )
        headless_b = indexer.ChunkWithMeta(
            content=shared_body,
            score=0.89,
            source_file="db-03_Redis.md",
            header_path="Redis > AOF 持久化",
            node_id=stable_chunk_id(shared_body, "db-03_Redis.md", "Redis > AOF 持久化"),
        )

        async def fake_retrieve(*_args, **_kwargs):
            return [headless_a, headless_b]

        rerank_seen: list[list[str]] = []

        async def fake_rerank(query, chunks, **_kwargs):
            rerank_seen.append(list(chunks))
            return list(chunks), "applied"

        async def fake_embed_many(texts, **_kwargs):
            vecs = [np.array([1.0, float(i)], dtype=np.float32) for i in range(len(texts))]
            return vecs, len(texts), 0

        monkeypatch.setattr(rag_retrieval, "safe_retrieve_topic_context_with_scores", fake_retrieve)
        monkeypatch.setattr("backend.reranker.rerank", fake_rerank)
        monkeypatch.setattr(rag_retrieval, "_embed_many", fake_embed_many)
        monkeypatch.setattr("backend.rag_metrics.compute_retrieval_metrics", lambda **_kw: asyncio.sleep(0))

        fused_texts, stats = asyncio.run(
            rag_retrieval.retrieve_for_drill(
                "redis", user_id, ["RDB 与 AOF 优缺点"], "Redis 持久化",
                dedup_threshold=0.9999,
            )
        )
        assert len(fused_texts) == 2
        assert any("RDB 持久化" in t for t in fused_texts)
        assert any("AOF 持久化" in t for t in fused_texts)
        assert rerank_seen and any("RDB 持久化" in t for t in rerank_seen[0])
        detail_headers = {d["header_path"] for d in (stats.final_chunk_details or [])}
        assert detail_headers == {"Redis > RDB 持久化", "Redis > AOF 持久化"}
    finally:
        indexer.clear_index_cache()


# ── P-03 + D-06 + D-09: Resume index build kind, dead-topic pruning, due filter & queue cleanup ──


def test_p03_d06_d09_resume_index_kind_dead_topic_pruning_and_due_filtering(
    isolated_db, user_env, monkeypatch,
):
    user_id, user_root = user_env
    py_dir = user_root / "knowledge" / "python"
    java_dir = user_root / "knowledge" / "java"
    gaps_dir = user_root / "knowledge" / rci.SUPPLEMENT_TOPIC_KEY
    for d in (py_dir, java_dir, gaps_dir):
        d.mkdir(parents=True, exist_ok=True)
    (user_root / "resume" / "cv.pdf").write_bytes(b"%PDF-1.4 test")

    (py_dir / "README.md").write_text(f"## GIL\n\n{_long_prose('CPython GIL 全局解释器锁')}", encoding="utf-8")
    (java_dir / "README.md").write_text(f"## JVM\n\n{_long_prose('JVM 类加载双亲委派')}", encoding="utf-8")
    (gaps_dir / "p-gap0000001.md").write_text(f"## Kafka\n\n{_long_prose('Kafka 幂等消费语义')}", encoding="utf-8")

    indexer.save_topics(
        {
            "python": {"name": "Python", "dir": "python", "enabled": True},
            "java": {"name": "Java", "dir": "java", "enabled": True},
            rci.SUPPLEMENT_TOPIC_KEY: {"name": rci.SUPPLEMENT_TOPIC_NAME, "dir": rci.SUPPLEMENT_TOPIC_KEY, "enabled": True},
        },
        user_id,
    )

    py_sec = kt.collect_topic_sections(user_id, "python")[0]
    java_sec = kt.collect_topic_sections(user_id, "java")[0]
    gap_sec = kt.collect_topic_sections(user_id, rci.SUPPLEMENT_TOPIC_KEY)[0]

    stored_index = {
        "version": 1,
        "resume": {"filename": "cv.pdf", "sha256": "s1", "chars": 100},
        "candidate_summary": "后端开发",
        "target_roles": ["后端工程师"],
        "anchors": [{
            "id": "a-1",
            "title": "核心服务",
            "kind": "project",
            "evidence": "Python + Java + Kafka",
            "points": [
                {
                    "id": "p-py00000001",
                    "name": "GIL",
                    "priority": "high",
                    "binding_method": "verified",
                    "bindings": [{"topic": "python", "filename": py_sec.filename, "header_path": py_sec.header_path, "section_id": py_sec.section_id}],
                },
                {
                    "id": "p-jv00000002",
                    "name": "JVM",
                    "priority": "medium",
                    "binding_method": "verified",
                    "bindings": [{"topic": "java", "filename": java_sec.filename, "header_path": java_sec.header_path, "section_id": java_sec.section_id}],
                },
                {
                    "id": "p-gap0000001",
                    "name": "Kafka",
                    "priority": "high",
                    "binding_method": "ai_supplement",
                    "bindings": [{"topic": rci.SUPPLEMENT_TOPIC_KEY, "filename": gap_sec.filename, "header_path": gap_sec.header_path, "section_id": gap_sec.section_id}],
                },
            ],
        }],
        "binding_method": "mixed",
        "warnings": [],
        "stats": {"anchors": 1, "points": 3, "bound_points": 3, "gap_points": 0, "bound_sections": 3, "topics": {}},
    }
    index_store.mark_build_started(user_id)
    index_store.save_index(
        user_id, index=stored_index, resume_sha256="s1", resume_filename="cv.pdf", kb_signature="kb1",
    )

    app = FastAPI()
    app.include_router(kt_router.router)
    app.dependency_overrides[get_current_user] = lambda: user_id
    client = TestClient(app)

    idle_state = client.get("/api/knowledge-training/resume-index").json()
    assert idle_state["build"]["kind"] is None
    assert idle_state["index"]["stats"]["bound_points"] == 3

    monkeypatch.setattr(resume_index_jobs, "current_job", lambda _uid: SimpleNamespace(kind="supplement"))
    running_state = client.get("/api/knowledge-training/resume-index").json()
    assert running_state["build"]["status"] == "building"
    assert running_state["build"]["kind"] == "supplement"
    monkeypatch.setattr(resume_index_jobs, "current_job", lambda _uid: None)

    # Disable java and delete resume_gaps from topics.json -> bindings and stats update immediately
    indexer.save_topics(
        {
            "python": {"name": "Python", "dir": "python", "enabled": True},
            "java": {"name": "Java", "dir": "java", "enabled": False},
        },
        user_id,
    )
    pruned_state = client.get("/api/knowledge-training/resume-index").json()
    assert pruned_state["index"]["stats"]["bound_points"] == 1
    assert pruned_state["index"]["stats"]["gap_points"] == 2
    assert list(pruned_state["index"]["stats"]["topics"].keys()) == ["python"]

    # Insert due cards for enabled python, disabled java, and deleted resume_gaps
    for topic_key, cid in (("python", "kt-py"), ("java", "kt-java"), (rci.SUPPLEMENT_TOPIC_KEY, "kt-gap")):
        cards_store.upsert_cards(user_id, topic_key, "understand", [{
            "id": cid, "topic": topic_key, "title": cid, "knowledge": "- k",
            "example": "e", "question": "q", "answer": "a", "tags": [],
            "source_refs": [{"filename": "README.md", "header_path": "H"}],
        }])
    conn = database.get_db()
    conn.execute("UPDATE knowledge_cards SET next_review = '2000-01-01' WHERE user_id = ?", (user_id,))
    conn.commit()

    due_res = client.get("/api/knowledge-training/due").json()
    assert [c["id"] for c in due_res["cards"]] == ["kt-py"]


def test_d06_embedding_tasks_clean_clear_deleted_topic_without_resurrection(
    isolated_db, user_env,
):
    user_id, user_root = user_env
    indexer.save_topics(
        {"python": {"name": "Python", "dir": "python", "enabled": True}},
        user_id,
    )
    intent = rebuild_queue.mark_pending(user_id, "deleted_topic", reason="stale")
    assert intent is not None and len(rebuild_queue.list_pending()) == 1

    embedding_tasks._do_index_rebuild(
        "deleted_topic", user_id, intent_generation=intent.generation,
    )
    assert rebuild_queue.list_pending() == []
    assert not (user_root / ".index_cache" / "deleted_topic").exists()

    embedding_tasks._do_incremental_insert("deleted_topic", user_id, "orphan text")
    embedding_tasks._recover_lost_insert("deleted_topic", user_id)
    assert rebuild_queue.list_pending() == []
    assert not (user_root / ".index_cache" / "deleted_topic").exists()


# ── D-07: Floating source reconciliation, 0-doc baseline, and evict dirty mark ──


@pytest.mark.parametrize("backend_mode", ["local", "qdrant"])
def test_d07_floating_sources_purged_when_manifest_unchanged_and_zero_doc_topic_stable(
    user_env, monkeypatch, backend_mode,
):
    user_id, user_root = user_env
    py_dir = user_root / "knowledge" / "python"
    empty_dir = user_root / "knowledge" / "empty_topic"
    py_dir.mkdir(parents=True, exist_ok=True)
    empty_dir.mkdir(parents=True, exist_ok=True)
    (py_dir / "guide.md").write_text("# Python\n\n## 协程\n\n事件循环驱动异步任务。\n", encoding="utf-8")

    indexer.save_topics(
        {
            "python": {"name": "Python", "dir": "python", "enabled": True},
            "empty_topic": {"name": "Empty", "dir": "empty_topic", "enabled": True},
        },
        user_id,
    )

    embed_calls: list[str] = []
    model = MockEmbedding(embed_dim=8)

    def tracked_batch(self, texts, *args, **kwargs):
        embed_calls.extend(texts)
        return [[0.25] * 8 for _ in texts]

    monkeypatch.setattr(type(model), "get_text_embedding_batch", tracked_batch)
    monkeypatch.setattr(indexer.LlamaSettings, "_embed_model", model)
    monkeypatch.setattr(indexer, "get_embedding", lambda: model)
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: model)
    monkeypatch.setattr(indexer, "_init_llama_settings", lambda: None)
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "fp-d07")
    monkeypatch.setattr(indexer, "_current_embed_dim", lambda: 8)

    client = None
    if backend_mode == "qdrant":
        from qdrant_client import QdrantClient
        client = QdrantClient(":memory:")
        monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: True)
        monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: client)
    else:
        monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: False)

    try:
        indexer.build_topic_index("python", user_id, force_rebuild=True)
        assert indexer.topic_chunk_count("python", user_id) == 1

        # Insert floating auto_evolution + qa_ingest nodes, then reconcile WITHOUT changing guide.md
        indexer.incremental_insert_to_index(
            "python", user_id, "## 临时沉淀\n\n这是一段随后被撤销的自动沉淀。", source="auto_evolution",
        )
        indexer.incremental_insert_to_index(
            "python", user_id, "## 问答临时卡片\n\n这是一段随后被删除的问答卡片。", source="qa_ingest",
        )
        cache_dir = user_root / ".index_cache" / "python"
        assert indexer._floating_sources_path(cache_dir).exists()
        assert indexer.topic_chunk_count("python", user_id) == 3

        embed_calls.clear()
        indexer.evict_topic_cache("python", user_id)
        # Before background rebuild finishes, _source_dirty blocks stale cache repopulation
        assert indexer._dirty_path(cache_dir).exists()
        monkeypatch.setattr(indexer, "_schedule_topic_rebuild", lambda *_a: None)
        assert asyncio.run(
            indexer.safe_retrieve_topic_context("python", "临时沉淀", user_id, build_if_missing=False)
        ) == []
        assert indexer._cache_get((user_id, "python")) is None

        # Incremental rebuild with old_hashes == new_hashes still purges floating sources!
        indexer.build_topic_index("python", user_id, force_rebuild=True)
        assert not indexer._floating_sources_path(cache_dir).exists()
        assert indexer.topic_chunk_count("python", user_id) == 1
        assert embed_calls == []  # guide.md was NOT re-embedded!

        # 0-document topic builds an empty baseline and never triggers passive rebuild loops
        indexer.build_topic_index("empty_topic", user_id, force_rebuild=True)
        assert indexer.topic_index_exists("empty_topic", user_id) is True
        assert indexer.topic_chunk_count("empty_topic", user_id) == 0

        rebuild_triggers = []
        monkeypatch.setattr(
            indexer, "_schedule_topic_rebuild", lambda *args: rebuild_triggers.append(args),
        )
        assert asyncio.run(
            indexer.safe_retrieve_topic_context_with_scores(
                "empty_topic", "any question", user_id, build_if_missing=False,
            )
        ) == []
        assert rebuild_triggers == []
    finally:
        indexer.clear_index_cache()
        if client is not None:
            client.close()


# ── D-08, D-09, D-11, D-12: Cards, lexical recall, large file preview/raw, sharding & quota ──


def test_d09_high_freq_boosts_core_sections_and_english_cards_and_fences_pass(user_env):
    user_id, user_root = user_env
    redis_dir = user_root / "knowledge" / "redis"
    redis_dir.mkdir(parents=True, exist_ok=True)
    indexer.save_topics(
        {"redis": {"name": "Redis", "dir": "redis", "enabled": True}},
        user_id,
    )

    for idx in range(8):
        (redis_dir / f"other-{idx}.md").write_text(
            f"## 哨兵选举步骤 {idx}\n\n{_long_prose(f'Raft 领头选举与故障转移流程{idx}', 8)}",
            encoding="utf-8",
        )
    (redis_dir / "zset.md").write_text(
        f"## ZSet 跳表索引结构\n\n{_long_prose('ZSet 使用 skiplist 跳表实现多层随机索引查询', 8)}",
        encoding="utf-8",
    )
    (user_root / "high_freq" / "redis.md").write_text(
        "## Q: Redis ZSet 为什么使用 skiplist 跳表而不是红黑树？\n得分: 3\n评估: 未答出范围查询局部性\n---\n",
        encoding="utf-8",
    )

    sampled, _ = kt.sample_topic_sections(user_id, "redis", 2, mode="high_freq", seed="hf-1")
    assert sampled[0].filename == "zset.md"
    assert all(s.filename != "redis.md" for s in sampled)

    # CommonMark fence parser: inline ```foo```, 4-backtick outer fence, and ~~~ fence
    tricky_md = (
        "## Section One\n\n"
        f"Inline ```` ```not_a_fence``` ```` and ` ```single_line``` ` keep headings live. {_long_prose('并发锁协议', 5)}\n\n"
        "````markdown\n"
        "```python\n"
        "# Fake heading inside nested fence\n"
        "```\n"
        "## Not A Real Section Inside Four-Backtick Fence\n"
        "````\n\n"
        "~~~bash\n"
        "## Also Inside Tilde Fence\n"
        "~~~\n\n"
        "## Section Two\n\n"
        f"{_long_prose('MVCC 快照隔离与间隙锁机制', 6)}\n"
    )
    parsed_sections = kt.split_knowledge_sections("fences.md", tricky_md)
    assert [s.header_path for s in parsed_sections] == ["Section One", "Section Two"]

    # English technical card passes quality & depth checks
    eng_section = kt.KnowledgeSection(
        filename="go_runtime.md",
        header_path="Goroutine Scheduler > Work Stealing",
        content=(
            "The Go runtime GMP scheduler multiplexes goroutines onto OS threads. "
            "When a local run queue is empty, the processor steals half of the runnable "
            "goroutines from another P's queue to balance throughput and tail latency."
        ),
        topic="golang",
    )
    eng_raw = json.dumps([{
        "title": "Go GMP Work-Stealing Scheduler",
        "knowledge": [
            "Each logical processor P maintains a lock-free local run queue of runnable goroutines.",
            "When a P exhausts its local queue, it steals half of another P's run queue before polling the global queue.",
        ],
        "example": "runtime.GOMAXPROCS(8) bounds active P instances executing user goroutines.",
        "question": "Why does Go's GMP scheduler prefer work stealing over a single global mutex queue?",
        "answer": (
            "A single global run queue causes severe lock contention across multicore threads under high concurrency. "
            "By keeping per-P local queues and stealing half a victim queue only on starvation, GMP preserves cache locality. "
            "A common pitfall is blocking syscalls detaching M from P, spawning extra OS threads if unthrottled."
        ),
        "tags": ["goroutine", "scheduler"],
        "source_index": 1,
    }])
    eng_cards = kt.normalize_training_cards(eng_raw, topic="golang", sections=[eng_section])
    assert len(eng_cards) == 1


def test_d09_resume_lexical_recall_handles_ascii_cjk_boundaries_bigrams_and_deep_body():
    assert rci.CATALOG_EXCERPT_CHARS == 500

    p_mysql = {"id": "p1", "name": "MySQL事务", "keywords": ["B+树"]}
    sec_spaced = kt.KnowledgeSection(
        "innodb.md", "InnoDB B+ 树与事务隔离", "聚簇索引叶子节点存放完整行记录。", topic="mysql",
    )
    assert rci.score_section(p_mysql, sec_spaced, "MySQL") >= rci.LEXICAL_FALLBACK_MIN_SCORE

    p_bigram = {"id": "p2", "name": "多版本并发控制快照", "keywords": []}
    sec_header_bg = kt.KnowledgeSection(
        "mvcc.md", "InnoDB 多版本并发与 ReadView 快照读", "通过 undo 版本链实现非阻塞读。", topic="mysql",
    )
    assert rci.score_section(p_bigram, sec_header_bg, "MySQL") >= rci.LEXICAL_CANDIDATE_MIN_SCORE

    # Body match past 3,000 characters is no longer truncated away
    deep_padding = "无关背景段落描述。" * 450  # > 4,000 chars
    sec_deep = kt.KnowledgeSection(
        "raft.md", "分布式一致性", deep_padding + " PreVote 预投票机制防止网络分区节点任期膨胀。 PreVote 再次验证。",
        topic="dist",
    )
    p_deep = {"id": "p3", "name": "Raft PreVote", "keywords": ["PreVote"]}
    assert rci.score_section(p_deep, sec_deep, "Distributed") >= rci.LEXICAL_CANDIDATE_MIN_SCORE


def test_d08_d11_d12_windowed_preview_raw_download_sharding_quota_and_index_busy(
    isolated_db, user_env, monkeypatch,
):
    user_id, user_root = user_env
    py_dir = user_root / "knowledge" / "python"
    py_dir.mkdir(parents=True, exist_ok=True)
    indexer.save_topics(
        {"python": {"name": "Python", "dir": "python", "enabled": True}},
        user_id,
    )
    monkeypatch.setattr(knowledge_router, "evict_topic_cache", lambda *_a: None)
    monkeypatch.setattr(knowledge_router, "schedule_index_rebuild", lambda *_a: "task")

    # 1.2 MiB file (> 960 KiB inline limit, < 32 MiB upload limit)
    huge_text = ("# Large Section\n\nPython asyncio event loop internals.\n\n") * 24_000
    huge_path = py_dir / "huge_guide.md"
    huge_path.write_text(huge_text, encoding="utf-8")
    assert huge_path.stat().st_size > knowledge_router.MAX_SINGLE_CORE_READ_BYTES

    app = FastAPI()
    app.include_router(knowledge_router.router)
    app.dependency_overrides[get_current_user] = lambda: user_id
    client = TestClient(app)

    # Unwindowed inline read still guards with 413, while windowed preview + /raw succeed!
    assert client.get("/api/knowledge/python/core/huge_guide.md").status_code == 413
    win_res = client.get("/api/knowledge/python/core/huge_guide.md?offset=0&limit=5000")
    assert win_res.status_code == 200
    win_json = win_res.json()
    assert win_json["truncated"] is True
    assert len(win_json["content"]) == 5000
    assert win_json["max_inline_edit_bytes"] == knowledge_router.MAX_INLINE_EDIT_BYTES

    raw_res = client.get("/api/knowledge/python/core/huge_guide.md/raw")
    assert raw_res.status_code == 200
    assert raw_res.content == huge_path.read_bytes()

    # JSON wire-expansion guard: 800 KiB of newlines expands > 1 MiB in JSON wire payload
    with pytest.raises(HTTPException) as wire_exc:
        knowledge_router._check_doc_size("\n" * (800 * 1024))
    assert wire_exc.value.status_code == 413

    # Upload supports .md, .txt, .py; delete cleans up .{filename}.lock sidecar
    uploads = [
        UploadFile(filename="snippet.py", file=BytesIO(b"def f():\n    return 42\n")),
        UploadFile(filename="notes.txt", file=BytesIO(b"plain text notes\n")),
        UploadFile(filename="archive.zip", file=BytesIO(b"PK\x03\x04")),
    ]
    up_res = asyncio.run(knowledge_router.upload_core_knowledge("python", uploads, user_id=user_id))
    assert set(up_res["saved"]) == {"snippet.py", "notes.txt"}
    assert up_res["skipped"] == ["archive.zip"]

    lock_sidecar = file_mutation_lock_path(py_dir / "notes.txt")
    assert lock_sidecar.exists()
    del_res = client.delete("/api/knowledge/python/core/notes.txt")
    assert del_res.status_code == 200
    assert not lock_sidecar.exists()

    # Auto-deposit shard rotation before 700 KiB + UTC stamp + quota enforcement
    (py_dir / "自动沉淀.md").write_text("x" * (695 * 1024), encoding="utf-8")
    monkeypatch.setattr(
        knowledge_evolution,
        "get_langchain_llm",
        lambda: SimpleNamespace(
            ainvoke=lambda _m: asyncio.sleep(
                0, result=SimpleNamespace(content="## 新分片知识\n\n" + ("协程调度与事件循环细节。" * 600))
            )
        ),
    )
    monkeypatch.setattr("backend.embedding_tasks.schedule_incremental_insert", lambda *_a, **_kw: True)
    ok = asyncio.run(
        knowledge_evolution.extract_and_writeback(
            "python",
            [{"question": "解释 asyncio 事件循环"}],
            [{"answer": "单线程多路复用"}],
            [{"score": 8, "assessment": "清晰"}],
            user_id,
            operation_id="op-shard-1",
        )
    )
    assert ok is True
    shard2 = py_dir / "自动沉淀_2.md"
    assert shard2.exists()
    assert "UTC -->" in shard2.read_text(encoding="utf-8")

    # Quota exceeded blocks write_gap_note cleanly with ResumeIndexError
    monkeypatch.setattr(indexer.settings, "knowledge_upload_quota_bytes", 10)
    with pytest.raises(rci.ResumeIndexError):
        rci.write_gap_note(
            py_dir,
            {"title": "项目"},
            {"id": "p-quota00001", "name": "超额知识点"},
            _long_prose("超额内容", 20),
            user_id=user_id,
        )

    # D-12: gather_topic_contexts catches IndexBusy without scheduling duplicate rebuilds
    busy_rebuilds = []
    monkeypatch.setattr(
        indexer,
        "retrieve_topic_context",
        lambda *_a, **_kw: (_ for _ in ()).throw(indexer.IndexBusy("writer active")),
    )
    monkeypatch.setattr(indexer, "_schedule_topic_rebuild", lambda *a: busy_rebuilds.append(a))
    assert indexer.gather_topic_contexts([("python", "q")], user_id) == [[]]
    assert busy_rebuilds == []
