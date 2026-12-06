"""Offline regression tests for R1-08, R1-12..14, R1-18..19, EV-03, EV-05..10, FE4-12, KB-02."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import ai_config, indexer, rag_eval_retrievers, seed_knowledge
from backend.auth import _init_user_knowledge, require_owner
from backend.config import settings
from backend.eval import hybrid_experiment, lexical, rag_manifest, rag_recall
from backend.graphs import drill_pipeline, hybrid_retrieval, job_prep, rag_retrieval
from backend.indexer import ChunkWithMeta
from backend.models import RetrievalTuning
from backend.routers import diagnostics, settings_router
from backend.storage import database, rag_metrics_store
from backend.storage.sessions import create_session
from backend.utils.error_store import ErrorCaptureHandler, init_error_store


class _MemCache:
    def __init__(self):
        self.data: dict = {}

    def get_json(self, key):
        return self.data.get(key)

    def set_json(self, key, val, ttl=None):
        self.data[key] = val


def _no_dedup():
    async def fn(chunks, **_kwargs):
        return chunks, 0, 0, [None] * len(chunks)
    return fn


def _no_rerank():
    async def fn(_queries, chunks, **_kwargs):
        return chunks, "off"
    return fn


# ── R1-08: sparse_top_k preset, clamp, RetrievalTuning ──────────────────────

def test_sparse_top_k_presets_clamp_and_tuning_model(tmp_path, monkeypatch):
    expected_defaults = {"fast": 3, "balanced": 5, "thorough": 8}
    for preset, expected_k in expected_defaults.items():
        assert ai_config.RETRIEVAL_PRESETS[preset]["sparse_top_k"] == expected_k
    assert ai_config._RETRIEVAL_CLAMP["sparse_top_k"] == (0, 20)
    assert "sparse_top_k" in ai_config._RETRIEVAL_INT_KEYS

    parsed = RetrievalTuning(preset="custom", sparse_top_k=7)
    assert parsed.model_dump()["sparse_top_k"] == 7

    monkeypatch.setattr(ai_config, "AI_CONFIG_PATH", tmp_path / "ai_config.json")
    monkeypatch.setattr(ai_config, "_cache", {})
    monkeypatch.setattr(ai_config, "_reload_channel_manager", lambda: None)

    app = FastAPI()
    app.include_router(settings_router.router)
    app.dependency_overrides[require_owner] = lambda: "owner-1"
    client = TestClient(app)

    put_resp = client.put("/api/settings/tuning", json={"retrieval": {"sparse_top_k": 6}})
    assert put_resp.status_code == 200
    get_resp = client.get("/api/settings/tuning")
    assert get_resp.status_code == 200
    assert get_resp.json()["values"]["retrieval"]["sparse_top_k"] == 6

    ai_config.save_tuning({"retrieval": {"sparse_top_k": 99}})
    assert ai_config.get_retrieval_setting("sparse_top_k") == 20
    ai_config.save_tuning({"retrieval": {"sparse_top_k": -5}})
    assert ai_config.get_retrieval_setting("sparse_top_k") == 0


# ── R1-12 & R1-19: sparse_task cancellation and timeout degradation ─────────

def test_outer_cancellation_cancels_sparse_task_cleanly(monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache()
    started = threading.Event()
    release = threading.Event()

    def slow_load(_topic, _user):
        started.set()
        release.wait(timeout=2.0)
        return None, [], None

    async def slow_dense(*_args, **_kwargs):
        await asyncio.sleep(5.0)
        return []

    monkeypatch.setattr(hybrid_retrieval, "load_topic_lexical_index", slow_load)
    monkeypatch.setattr(rag_retrieval, "safe_retrieve_topic_context_with_scores", slow_dense)

    async def scenario():
        baseline_tasks = set(asyncio.all_tasks())
        task = asyncio.create_task(
            rag_retrieval.retrieve_for_drill(
                "java", "u1", ["gc"], "gc", sparse_top_k=5, timeout=5.0,
            )
        )
        while not started.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        remaining = set(asyncio.all_tasks()) - baseline_tasks
        assert not remaining

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_slow_sparse_load_degrades_within_timeout_and_preserves_dense(monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache()
    release = threading.Event()

    def slow_load(_topic, _user):
        release.wait(timeout=2.0)
        return None, [], None

    dense = ChunkWithMeta("Dense result", 0.9, "gc.md", "GC", "dense-1")

    async def dense_ok(*_args, **_kwargs):
        return [dense]

    monkeypatch.setattr(hybrid_retrieval, "load_topic_lexical_index", slow_load)
    monkeypatch.setattr(rag_retrieval, "safe_retrieve_topic_context_with_scores", dense_ok)
    monkeypatch.setattr(rag_retrieval, "_semantic_dedup", _no_dedup())
    monkeypatch.setattr(rag_retrieval, "_rerank_if_available", _no_rerank())

    try:
        chunks, stats = asyncio.run(
            rag_retrieval.retrieve_for_drill(
                "java", "u1", ["gc"], "gc", sparse_top_k=5, timeout=0.1,
            )
        )
    finally:
        release.set()

    assert chunks == ["Dense result"]
    assert stats.sparse_status == "degraded"
    assert stats.sparse_failures == ["timeout"]


# ── R1-13: no Redis cache on degraded dense/sparse ──────────────────────────

def test_drill_and_jd_skip_redis_cache_when_degraded(tmp_path, monkeypatch):
    mem_cache = _MemCache()
    monkeypatch.setattr(drill_pipeline, "get_cache", lambda: mem_cache)
    monkeypatch.setattr(job_prep, "get_cache", lambda: mem_cache)
    monkeypatch.setattr(job_prep, "load_topics", lambda _u: {"java": {"name": "Java", "dir": "java"}})
    monkeypatch.setattr(drill_pipeline, "topic_index_exists", lambda *_a: True)

    degraded_sparse_stats = rag_retrieval.RetrievalStats(
        queries=1, raw_chunks=1, fused_chunks=1, final_chunks=1,
        embed_cache_hits=0, embed_cache_misses=0,
        dense_chunks=1, sparse_chunks=0, sparse_only_chunks=0,
        sparse_status="degraded", sparse_failures=["index_busy"],
    )

    async def fake_drill(**_kwargs):
        return ["chunk-1"], degraded_sparse_stats

    monkeypatch.setattr(drill_pipeline, "retrieve_for_drill", fake_drill)

    pipeline = drill_pipeline.DrillPipeline("java", "u1")
    pipeline.ctx = {"topic_name": "Java", "all_weak": ["gc"]}

    async def run_drill_stage():
        return [ev async for ev in pipeline._stage_retrieve()]

    asyncio.run(run_drill_stage())
    assert mem_cache.data == {}

    degraded_dense_stats = rag_retrieval.RetrievalStats(
        queries=1, raw_chunks=1, fused_chunks=1, final_chunks=1,
        embed_cache_hits=0, embed_cache_misses=0,
        failed_queries=1, failure_codes=["index_not_ready"],
        dense_index_not_ready=True,
        dense_chunks=0, sparse_chunks=1, sparse_only_chunks=1,
        sparse_status="applied", sparse_failures=[],
    )

    async def fake_jd(*_args, **_kwargs):
        return ["chunk-1"], degraded_dense_stats

    monkeypatch.setattr(job_prep, "retrieve_for_job_prep", fake_jd)
    res = asyncio.run(job_prep._get_knowledge_for_jd("Java GC -XX:+UseG1GC", "u1"))
    assert res == "chunk-1"
    assert mem_cache.data == {}


# ── R1-14: JD path passes distilled sparse_queries ──────────────────────────

def test_jd_path_passes_distilled_sparse_queries(monkeypatch):
    captured: dict = {}

    async def fake_retrieve(topics, user_id, queries, fallback_query, **kwargs):
        captured["queries"] = queries
        captured["rerank_query"] = kwargs.get("rerank_query")
        captured["sparse_queries"] = kwargs.get("sparse_queries")
        return ["chunk"], rag_retrieval.RetrievalStats(
            queries=1, raw_chunks=1, fused_chunks=1, final_chunks=1,
            embed_cache_hits=0, embed_cache_misses=0,
        )

    monkeypatch.setattr(job_prep, "load_topics", lambda _u: {"java": {"name": "Java", "dir": "java"}})
    monkeypatch.setattr(job_prep, "get_cache", lambda: _MemCache())
    monkeypatch.setattr(job_prep, "retrieve_for_job_prep", fake_retrieve)

    boilerplate = "我们是一家领先的互联网公司，成立于2010年，福利待遇优厚，弹性工作。\n" * 40
    requirements = "任职要求：熟悉 Java 并发编程、JVM -XX:+UseG1GC 调优及 Spring Boot。"
    jd_text = boilerplate + requirements

    asyncio.run(job_prep._get_knowledge_for_jd(jd_text, "u1"))

    assert captured["sparse_queries"] is not None
    assert len(captured["sparse_queries"]) == 1
    assert "-XX:+UseG1GC" in captured["sparse_queries"][0]
    assert "福利待遇" not in captured["sparse_queries"][0]


# ── R1-18: timeline notice when dense IndexNotReady even if BM25 returned ───

def test_r1_18_timeline_shows_dense_index_preparing_when_bm25_returns_chunks(monkeypatch):
    mem_cache = _MemCache()
    monkeypatch.setattr(drill_pipeline, "get_cache", lambda: mem_cache)
    monkeypatch.setattr(drill_pipeline, "topic_index_exists", lambda *_a: False)

    bm25_only_stats = rag_retrieval.RetrievalStats(
        queries=1, raw_chunks=1, fused_chunks=1, final_chunks=1,
        embed_cache_hits=0, embed_cache_misses=0,
        failed_queries=1, failure_codes=["index_not_ready"],
        dense_index_not_ready=True,
        dense_chunks=0, sparse_chunks=1, sparse_only_chunks=1,
        sparse_status="applied", sparse_failures=[],
        rag_metrics={
            "relevance": 0.5, "coverage": 1.0, "diversity": 0.4,
            "chunk_details": [{"score": 0.5, "source": "gc.md", "dense_score": None, "sparse_score": 2.5}],
        },
    )

    async def fake_drill(**_kwargs):
        return ["BM25 chunk"], bm25_only_stats

    monkeypatch.setattr(drill_pipeline, "retrieve_for_drill", fake_drill)

    pipeline = drill_pipeline.DrillPipeline("java", "u1")
    pipeline.ctx = {"topic_name": "Java", "all_weak": ["gc"]}
    asyncio.run(pipeline._stage_retrieve().__anext__())
    # Drain generator
    async def drain():
        async for _ in pipeline._stage_retrieve():
            pass
    asyncio.run(drain())

    detail = pipeline._stage_detail("retrieve")
    assert "向量索引准备中，本次仅用关键词检索" in detail
    payload = pipeline._rag_metrics_payload()
    assert payload["dense_index_not_ready"] is True
    assert payload["sparse_status"] == "applied"
    assert payload["sparse_only_chunks"] == 1


# ── EV-09 & EV-10: shared-seed BM25, masking, corpus_limit cache, floor ────

def test_ev09_shared_seed_bm25_sharing_masking_and_counters(tmp_path, monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)
    monkeypatch.setattr(settings, "base_dir", tmp_path)

    seed = tmp_path / "data" / "knowledge" / "java"
    seed.mkdir(parents=True)
    (seed / "gc.md").write_text("# GC\n\nJVM SeedOnlyGcTokenXYZ garbage collection tuning guide.", encoding="utf-8")
    (seed / "jit.md").write_text("# JIT\n\nJVM -XX:+DoEscapeAnalysis scalar replacement.", encoding="utf-8")
    (seed / "drop.md").write_text("# Drop\n\nDeprecated FlagOldSymbolXYZ description.", encoding="utf-8")
    (tmp_path / "data" / "topics.json").write_text(
        json.dumps({"java": {"name": "Java", "dir": "java"}}), encoding="utf-8",
    )

    _init_user_knowledge("u1")
    _init_user_knowledge("u2")
    # u1 tombstones drop.md and overrides gc.md in overlay
    assert seed_knowledge.delete_user_topic_file("u1", "java", "drop.md")
    ov = seed_knowledge.ensure_user_overlay_file("u1", "java", "gc.md")
    ov.write_text("# GC\n\nTenant u1 custom CustomOverlayTokenABC content.", encoding="utf-8")

    build_calls = 0
    orig_load_dir = hybrid_retrieval._load_dir_chunks

    def counting_load(source_dir):
        nonlocal build_calls
        if source_dir == seed:
            build_calls += 1
        return orig_load_dir(source_dir)

    monkeypatch.setattr(hybrid_retrieval, "_load_dir_chunks", counting_load)

    idx1, _corp1, err1 = hybrid_retrieval.load_topic_lexical_index("java", "u1")
    idx2, _corp2, err2 = hybrid_retrieval.load_topic_lexical_index("java", "u2")
    idx2_again, _, _ = hybrid_retrieval.load_topic_lexical_index("java", "u2")

    assert err1 is None and err2 is None
    assert build_calls == 1, "Seed corpus should be parsed and built once across shared tenants"
    assert idx1 is not None and idx2 is not None and idx2_again is not None

    # u1 sees overlay token, does NOT see tombstoned FlagOldSymbolXYZ or SeedOnlyGcTokenXYZ from overridden seed
    assert idx1.search("CustomOverlayTokenABC", 5)
    assert idx1.search("FlagOldSymbolXYZ", 5) == []
    assert idx1.search("SeedOnlyGcTokenXYZ", 5) == []
    # u2 still sees FlagOldSymbolXYZ and SeedOnlyGcTokenXYZ, and never sees u1's overlay
    assert idx2.search("FlagOldSymbolXYZ", 5)
    assert idx2.search("SeedOnlyGcTokenXYZ", 5)
    assert idx2.search("CustomOverlayTokenABC", 5) == []

    stats = hybrid_retrieval.get_lexical_cache_stats()
    assert stats["seed_entries"] == 1
    assert stats["total_chars"] > 0
    assert stats["estimated_bytes"] > stats["total_chars"]
    assert stats["hits"] >= 1
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)


def test_ev09_corpus_limit_cached_and_index_busy_not_in_error_ring(monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)
    store = init_error_store(50)
    rag_logger = logging.getLogger("uvicorn")
    handler = ErrorCaptureHandler()
    orig_handlers = list(rag_logger.handlers)
    orig_propagate = rag_logger.propagate
    orig_level = rag_logger.level
    rag_logger.handlers = [handler]
    rag_logger.propagate = False
    rag_logger.setLevel(logging.INFO)

    try:
        rag_retrieval._log_sparse_skip("u1", "java", "index_busy")
        assert store.list() == [], "index_busy must not pollute ErrorCaptureHandler ring"

        # corpus_limit WARNING rate-limited
        rag_retrieval._sparse_warn_last.clear()
        rag_retrieval._log_sparse_skip("u1", "java", "corpus_limit")
        rag_retrieval._log_sparse_skip("u1", "java", "corpus_limit")
        assert len(store.list()) == 1
    finally:
        rag_logger.handlers = orig_handlers
        rag_logger.propagate = orig_propagate
        rag_logger.setLevel(orig_level)
        rag_retrieval._sparse_warn_last.clear()

    # corpus_limit status cached per (user_id, topic, revision) without reparsing
    monkeypatch.setattr(hybrid_retrieval, "MAX_BM25_TEXT_CHARS", 5)
    parse_count = 0

    def load_huge(_topic, _user):
        nonlocal parse_count
        parse_count += 1
        return [ChunkWithMeta("1234567890", 0.0, "big.md", "", "big-1")]

    monkeypatch.setattr(hybrid_retrieval, "_load_topic_corpus", load_huge)
    monkeypatch.setattr(hybrid_retrieval, "_topic_corpus_revision", lambda *_: "rev-big")

    idx1, _, reason1 = hybrid_retrieval.load_topic_lexical_index("python", "u1")
    idx2, _, reason2 = hybrid_retrieval.load_topic_lexical_index("python", "u1")
    assert idx1 is None and idx2 is None
    assert reason1 == "corpus_limit" and reason2 == "corpus_limit"
    assert parse_count == 1
    assert hybrid_retrieval.get_lexical_cache_stats()["corpus_limit_skips"] == 2
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)


def test_ev10_positive_bm25_score_floor_drops_common_single_term():
    # A token present in all 10 documents has negative/near-zero IDF (~0.046 < SPARSE_MIN_SCORE=0.2)
    corpus = [f"commonword item{i}" for i in range(10)]
    bm25 = lexical.BM25(corpus)
    assert bm25.search("commonword", top_k=5, min_score=hybrid_retrieval.SPARSE_MIN_SCORE) == []
    # Exact rare identifier clears the floor
    assert len(bm25.search("item3", top_k=5, min_score=hybrid_retrieval.SPARSE_MIN_SCORE)) == 1


# ── EV-05 / EV-07: persistence, cache rehydration, eval retrievers ──────────

def test_ev05_ev07_rag_metrics_persistence_cache_and_eval_retrievers(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "interviews.db")
    database.init_all_tables()
    create_session("s-drill", "topic_drill", "java", user_id="u1")

    mem_cache = _MemCache()
    monkeypatch.setattr(drill_pipeline, "get_cache", lambda: mem_cache)
    monkeypatch.setattr(drill_pipeline, "topic_index_exists", lambda *_a: True)

    stats = rag_retrieval.RetrievalStats(
        queries=2, raw_chunks=4, fused_chunks=2, final_chunks=1,
        embed_cache_hits=1, embed_cache_misses=1, reranker_status="applied",
        dense_chunks=2, sparse_chunks=2, sparse_only_chunks=1,
        sparse_status="applied", sparse_failures=[],
        rag_metrics={
            "relevance": 0.62, "coverage": 1.0, "diversity": 0.8,
            "chunk_details": [{"score": 0.62, "source": "gc.md", "dense_score": None, "sparse_score": 3.4}],
        },
    )

    async def fake_drill(**_kwargs):
        return ["chunk-1"], stats

    monkeypatch.setattr(drill_pipeline, "retrieve_for_drill", fake_drill)

    p1 = drill_pipeline.DrillPipeline("java", "u1")
    p1.session_id = "s-drill"
    p1.ctx = {"topic_name": "Java", "all_weak": ["gc"]}
    asyncio.run(p1._stage_retrieve().__anext__())
    async def drain(p):
        async for _ in p._stage_retrieve():
            pass
    asyncio.run(drain(p1))

    # Persist metrics from p1
    m = p1.ctx["retrieval_stats"].rag_metrics
    st = p1.ctx["retrieval_stats"]
    rag_metrics_store.save_rag_metrics(
        "s-drill", "u1", "java", "question_gen",
        relevance=m["relevance"], coverage=m["coverage"], diversity=m["diversity"],
        chunk_count=st.final_chunks,
        detail={
            "chunk_details": m["chunk_details"],
            "from_cache": False,
            "dense_chunks": st.dense_chunks,
            "sparse_chunks": st.sparse_chunks,
            "sparse_only_chunks": st.sparse_only_chunks,
            "sparse_status": st.sparse_status,
            "sparse_failures": st.sparse_failures,
        },
    )
    rows = rag_metrics_store.get_rag_metrics_history("u1", topic="java")
    detail = rows[0]["detail"]
    assert detail["sparse_status"] == "applied"
    assert detail["dense_chunks"] == 2
    assert detail["sparse_chunks"] == 2
    assert detail["sparse_only_chunks"] == 1
    assert detail["chunk_details"][0]["sparse_score"] == 3.4

    # Second drill hits cache and rehydrates sparse fields
    p2 = drill_pipeline.DrillPipeline("java", "u1")
    p2.ctx = {"topic_name": "Java", "all_weak": ["gc"]}
    asyncio.run(drain(p2))
    assert p2.ctx["knowledge_cache_hit"] is True
    r2 = p2.ctx["retrieval_stats"]
    assert r2.sparse_status == "applied"
    assert r2.sparse_only_chunks == 1
    assert r2.rag_metrics["from_cache"] is True

    # rag_eval_retrievers maps sparse_status="degraded" to outcome.status="degraded"
    async def fake_drill_eval(**_kwargs):
        return ["dense-only"], rag_retrieval.RetrievalStats(
            queries=1, raw_chunks=1, fused_chunks=1, final_chunks=1,
            embed_cache_hits=0, embed_cache_misses=0,
            dense_chunks=1, sparse_chunks=0, sparse_only_chunks=0,
            sparse_status="degraded", sparse_failures=["timeout"],
            final_chunk_details=[{
                "rank": 1, "node_id": "n1", "source_file": "gc.md",
                "header_path": "", "dense_score": 0.9, "sparse_score": None, "rrf_score": 0.016,
            }],
        )

    monkeypatch.setattr(rag_retrieval, "retrieve_for_drill", fake_drill_eval)
    outcome = asyncio.run(rag_eval_retrievers.retrieve_for_evaluation(
        topic="java", user_id="u1", queries=["gc"], fallback_query="gc",
        mode="production_replay", k=5,
    ))
    assert outcome.status == "degraded"
    assert outcome.error_code == "sparse_degraded"
    assert outcome.trace["sparse_status"] == "degraded"
    assert outcome.trace["lexical_tokenizer_version"] == lexical.LEXICAL_TOKENIZER_VERSION


# ── EV-08: lexical version, hybrid_experiment v2, manifest comparability ────

def test_ev08_tokenizer_golden_hybrid_experiment_and_manifest(tmp_path, monkeypatch):
    assert lexical.LEXICAL_TOKENIZER_VERSION == "v2"
    assert lexical.tokens("-XX:MaxTenuringThreshold") == [
        "-xx:maxtenuringthreshold", "xx", "maxtenuringthreshold",
    ]
    assert lexical.tokens("-XX:+UseG1GC") == ["-xx", "xx", "useg1gc"]
    assert "std::vector" in lexical.tokens("std::vector")
    assert "c++" in lexical.tokens("C++")
    assert "@transactional" in lexical.tokens("@Transactional")
    assert "redis.conf" in lexical.tokens("redis.conf")

    fixture = tmp_path / "fixture.json"
    out = tmp_path / "report.json"
    fixture.write_text(json.dumps({
        "chunks": [{"id": "c1", "text": "Use -XX:+UseG1GC"}],
        "queries": [{"id": "q1", "query": "-XX:+UseG1GC", "relevant_ids": ["c1"]}],
    }), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["hybrid_experiment", str(fixture), "--output", str(out)])
    hybrid_experiment.main()
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["experiment"] == "frozen-hybrid-v2"
    assert report["tokenizer_version"] == "v2"
    assert report["git_sha"]

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "data" / "topics.json").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "topics.json").write_text(json.dumps({"java": {"name": "Java", "dir": "java"}}))
    common_kw = {
        "eval_kind": "frozen_retrieval", "topic": "java", "user_id": "u1",
        "dataset_id": "d", "dataset_version": "1", "dataset_hash": "h", "seed": 42,
        "case_ids": ["q1"], "corpus_hash": "ch", "corpus_file_count": 1, "k": 8,
    }
    m_dense = rag_manifest.build_run_manifest(
        retrieval_mode="atomic_dense",
        retrieval_config_snapshot={
            "per_query_top_k": 5, "sparse_top_k": 0, "final_top_n": 10,
            "embed_concurrency": 2, "dedup_threshold": 0.85,
            "end_to_end_timeout": 100, "per_query_timeout": 45, "reranker_read_timeout": 30,
        },
        **common_kw,
    )
    m_hybrid_0 = rag_manifest.build_run_manifest(
        retrieval_mode="production_replay",
        retrieval_config_snapshot={
            "per_query_top_k": 5, "sparse_top_k": 0, "final_top_n": 10,
            "embed_concurrency": 2, "dedup_threshold": 0.85,
            "end_to_end_timeout": 100, "per_query_timeout": 45, "reranker_read_timeout": 30,
        },
        **common_kw,
    )
    m_hybrid_5 = rag_manifest.build_run_manifest(
        retrieval_mode="production_replay",
        retrieval_config_snapshot={
            "per_query_top_k": 5, "sparse_top_k": 5, "final_top_n": 10,
            "embed_concurrency": 2, "dedup_threshold": 0.85,
            "end_to_end_timeout": 100, "per_query_timeout": 45, "reranker_read_timeout": 30,
        },
        **common_kw,
    )
    assert len({
        m_dense["comparison_signature"],
        m_hybrid_0["comparison_signature"],
        m_hybrid_5["comparison_signature"],
    }) == 3


# ── EV-03: rag_identifier_queries.json & rag_recall CLI provenance ──────────

def test_ev03_identifier_eval_set_verified_against_seed_and_rag_recall_provenance():
    eval_path = Path(__file__).resolve().parents[1] / "data" / "eval" / "rag_identifier_queries.json"
    spec = json.loads(eval_path.read_text(encoding="utf-8"))
    queries = spec["queries"]
    assert len(queries) >= 20
    kb_root = Path(__file__).resolve().parents[1] / "data" / "knowledge"
    for item in queries:
        topic_dir = kb_root / item["topic"]
        src = topic_dir / item["source_file"]
        assert src.is_file(), f"Missing source_file {src} for {item['id']}"
        content = src.read_text(encoding="utf-8")
        assert any(sym in content for sym in item["must_include_any"]), item["id"]

    ns = argparse.Namespace(
        top_k=8, via="drill", topic="", sparse_top_k=5,
        queries="data/eval/rag_identifier_queries.json",
    )
    summary = rag_recall.build_summary(
        [{"id": "id-java-01", "topic": "java", "difficulty": "hard", "type": "exact_flag",
          "hit_rate": 1.0, "mrr": 1.0, "kw_cov": 1.0, "precision": 0.5,
          "n_chunks": 2, "n_hits": 1, "ms": 20}],
        ns, "u1",
    )
    prov = summary["provenance"]
    assert prov["eval_set_path"] == "data/eval/rag_identifier_queries.json"
    assert prov["retrieval_path"] == "drill"
    assert prov["sparse_top_k"] == 5
    assert prov["tokenizer_version"] == "v2"


# ── FE4-12 / Contract B: diagnostics summary & rebuild-shared-seed ──────────

def test_diagnostics_contract_b_and_rebuild_shared_seed(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "data" / "knowledge" / "java").mkdir(parents=True)
    (tmp_path / "data" / "topics.json").write_text(
        json.dumps({"java": {"name": "Java", "dir": "java"}}), encoding="utf-8",
    )
    _init_user_knowledge("shared-diag")

    app = FastAPI()
    app.include_router(diagnostics.router)
    app.dependency_overrides[require_owner] = lambda: "owner-1"
    client = TestClient(app)

    summary_resp = client.get("/api/diagnostics/summary")
    assert summary_resp.status_code == 200
    body = summary_resp.json()
    assert set(body["shared_seed"]) == {
        "shared_users", "legacy_users", "collections", "corpus_cache_bytes",
    }
    assert body["shared_seed"]["shared_users"] == 1
    assert set(body["lexical_cache"]) == {
        "entries", "seed_entries", "total_chars", "estimated_bytes",
        "hits", "misses", "busy_skips", "corpus_limit_skips",
    }
    assert set(body["embedding_runtime"]) == {
        "concurrency", "background_concurrency", "channel_concurrency", "user_concurrency",
        "embed_num_workers", "embed_batch_size", "effective_index_workers",
        "active", "background_active", "waiters", "recent_builds",
    }

    rebuilt: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        indexer,
        "build_shared_seed_topic_index",
        lambda d, force=False: rebuilt.append((d, force)),
        raising=False,
    )
    post_resp = client.post("/api/diagnostics/rebuild-shared-seed", json={"topic": "java"})
    assert post_resp.status_code == 200
    assert post_resp.json() == {"status": "scheduled", "topics": ["java"]}
    assert rebuilt == [("java", True)]

    bad_resp = client.post("/api/diagnostics/rebuild-shared-seed", json={"topic": "nonexistent"})
    assert bad_resp.status_code == 400


# ── RAG-15: real-pipeline chunk key identity invariant ──────────────────────

def test_rag15_dense_and_sparse_chunk_keys_match_on_real_nodes(tmp_path, monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    seed_dir = tmp_path / "data" / "knowledge" / "python"
    seed_dir.mkdir(parents=True)
    (seed_dir / "async.md").write_text(
        "# Async\n\n## TaskGroup\n\nUse asyncio.TaskGroup for structured concurrency in Python 3.11.\n",
        encoding="utf-8",
    )
    (tmp_path / "data" / "topics.json").write_text(
        json.dumps({"python": {"name": "Python", "dir": "python"}}), encoding="utf-8",
    )
    _init_user_knowledge("u-key")

    # Build sparse via hybrid_retrieval
    lexical_idx, sparse_corpus, err = hybrid_retrieval.load_topic_lexical_index("python", "u-key")
    assert err is None and lexical_idx is not None
    # Build corpus via indexer.load_topic_corpus (same _build_nodes + stable_chunk_id path)
    indexer_corpus = indexer.load_topic_corpus("python", "u-key")

    sparse_keys = {rag_retrieval._chunk_fusion_key(c) for c in sparse_corpus}
    indexer_keys = {rag_retrieval._chunk_fusion_key(c) for c in indexer_corpus}
    assert sparse_keys == indexer_keys
    assert len(sparse_keys) >= 1
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)
