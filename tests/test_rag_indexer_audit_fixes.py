"""Regression tests for verified RAG, Indexer, Shared-Seed & Embedding Queue audit fixes.

Covers H-1..H-6, M-1..M-4, M-7..M-9, L-1, L-2, and L-4.
"""
from __future__ import annotations

import asyncio
import gc
import json
import logging
import math
import os
import threading
import time
import weakref
from pathlib import Path

import httpx
import pytest
from llama_index.core.embeddings import MockEmbedding
from llama_index.core.schema import TextNode

from backend import (
    ai_config,
    channel_manager,
    embedding_tasks,
    indexer,
    rag_eval,
    rag_eval_retrievers,
    reranker,
    seed_knowledge,
)
from backend.config import settings
from backend.eval.lexical import BM25
from backend.graphs import hybrid_retrieval, rag_retrieval
from backend.storage import database, rebuild_queue
from scripts import migrate_shared_seed as mig

USER = "aa" * 16
OTHER = "bb" * 16


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def isolated_env(tmp_path, monkeypatch, request):
    backend = getattr(request, "param", "local")
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    db_file = tmp_path / "data" / "interviews.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "db_path", db_file)
    monkeypatch.setattr(database, "DB_PATH", db_file)
    if hasattr(database._local, "conn") and database._local.conn is not None:
        database._local.conn.close()
        database._local.conn = None
    database.init_all_tables()
    rebuild_queue.ensure_tables()

    model = MockEmbedding(embed_dim=8)
    embedded: list[str] = []

    def embed(self, texts, *args, **kwargs):
        embedded.extend(texts)
        return [[0.5] * self.embed_dim for _ in texts]

    monkeypatch.setattr(type(model), "get_text_embedding_batch", embed)
    monkeypatch.setattr(indexer.LlamaSettings, "_embed_model", model)
    monkeypatch.setattr(indexer, "get_embedding", lambda: model)
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: model)
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "fixed-model")
    monkeypatch.setattr(indexer, "_current_embed_dim", lambda: 8)
    monkeypatch.setattr(indexer, "_init_llama_settings", lambda: None)
    monkeypatch.setattr(indexer, "_SHARED_SEED_RETIRED", {}, raising=False)
    monkeypatch.setattr(seed_knowledge, "_IDENTITY_CACHE", {}, raising=False)

    client = None
    if backend == "qdrant":
        from qdrant_client import QdrantClient

        client = QdrantClient(":memory:")
        monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: True)
        monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: client)
    else:
        monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: False)

    indexer.clear_index_cache()
    with indexer._CORPUS_CACHE_LOCK:
        indexer._CORPUS_CACHE.clear()
        indexer._CORPUS_CACHE_BYTES = 0

    yield type("Env", (), {
        "root": tmp_path,
        "client": client,
        "embedded": embedded,
        "seed": tmp_path / "data" / "knowledge",
        "model": model,
    })

    indexer.clear_index_cache()
    if hasattr(database._local, "conn") and database._local.conn is not None:
        database._local.conn.close()
        database._local.conn = None
    if client is not None:
        client.close()


def _shared_user(uid: str, topics: list[str]) -> None:
    assert seed_knowledge.enable_shared_seed_for_user(uid)
    indexer.save_topics(
        {key: {"name": key, "icon": "", "dir": key, "enabled": True} for key in topics},
        uid,
    )


# ── H-1: Cross-thread EmbeddingTaskQueue.submit + no-loop safety ─────────────


def test_h1_cross_thread_submit_marshals_via_call_soon_threadsafe():
    async def scenario():
        queue = embedding_tasks.EmbeddingTaskQueue(max_workers=2, max_queue_size=20)
        await queue.start()
        assert queue._loop is asyncio.get_running_loop()

        marshaled = 0
        orig_call_soon = queue._loop.call_soon_threadsafe

        def spy_call_soon(cb, *args, **kwargs):
            nonlocal marshaled
            marshaled += 1
            return orig_call_soon(cb, *args, **kwargs)

        queue._loop.call_soon_threadsafe = spy_call_soon  # type: ignore[method-assign]
        executed: list[int] = []
        exec_lock = threading.Lock()

        def work(idx: int) -> None:
            with exec_lock:
                executed.append(idx)

        def submit_from_thread(idx: int) -> None:
            ok = queue.submit(f"xthread:{idx}", work, idx, max_retries=0)
            assert ok is True

        threads = [threading.Thread(target=submit_from_thread, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
            assert not t.is_alive()

        deadline = time.monotonic() + 5.0
        while len(executed) < 8 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)

        assert sorted(executed) == list(range(8))
        assert marshaled >= 8
        stats = queue.get_stats()
        assert stats["completed"] == 8
        await queue.stop()
        assert queue._loop is None

    asyncio.run(scenario())


def test_h1_submit_before_start_without_event_loop_returns_false_gracefully():
    queue = embedding_tasks.EmbeddingTaskQueue(max_workers=1, max_queue_size=10)
    called: list[int] = []
    submitted = queue.submit("no-loop:1", lambda: called.append(1), max_retries=0)
    assert submitted is False
    assert called == []
    assert queue.get_status("no-loop:1") is None
    assert queue.get_stats()["dropped"] == 1


# ── H-2: Combined-corpus BM25 scoring in SharedOverlayLexicalIndex ───────────


def test_h2_shared_overlay_bm25_matches_single_corpus_scores_and_does_not_suppress_overlay():
    seed_texts = [
        f"Seed doc {i}: distributed consensus raft paxos replication protocol topic{i}"
        for i in range(100)
    ]
    # Mark doc 0 as masked/tombstoned and doc 1 as overridden by overlay.
    seed_texts[0] = "Masked seed doc with UniqueOverlayTermXYZ and extra filler words"
    seed_texts[1] = "Overridden seed doc about RaftLeaderLeaseMechanism tuning"
    overlay_texts = [
        "Tenant personal note about UniqueOverlayTermXYZ and RaftLeaderLeaseMechanism",
    ]

    seed_bm25 = BM25(seed_texts)
    overlay_bm25 = BM25(overlay_texts)
    seed_entry = hybrid_retrieval._SeedLexicalEntry(
        bm25=seed_bm25,
        chunks=tuple(seed_texts),
        chunk_keys=tuple(f"seed-{i}" for i in range(len(seed_texts))),
        relpaths=tuple(f"s{i}.md" for i in range(len(seed_texts))),
        text_chars=sum(len(t) for t in seed_texts),
        utf8_bytes=sum(len(t.encode("utf-8")) for t in seed_texts),
    )
    overlay_entry = hybrid_retrieval._OverlayLexicalEntry(
        bm25=overlay_bm25,
        chunks=tuple(overlay_texts),
        chunk_keys=("overlay-0",),
        relpaths=frozenset({"s1.md"}),
        text_chars=sum(len(t) for t in overlay_texts),
        utf8_bytes=sum(len(t.encode("utf-8")) for t in overlay_texts),
    )
    excluded = frozenset({0, 1})
    shared_index = hybrid_retrieval.SharedOverlayLexicalIndex(
        seed=seed_entry,
        overlay=overlay_entry,
        excluded_seed_indices=excluded,
        text_chars=seed_entry.text_chars + overlay_entry.text_chars,
    )

    # Build the mathematically equivalent single-corpus legacy BM25 index.
    visible_seed = [t for i, t in enumerate(seed_texts) if i not in excluded]
    legacy_bm25 = BM25(visible_seed + overlay_texts)
    legacy_keys = [f"seed-{i}" for i in range(len(seed_texts)) if i not in excluded] + ["overlay-0"]

    for query in (
        "UniqueOverlayTermXYZ",
        "RaftLeaderLeaseMechanism distributed consensus",
        "protocol topic50 UniqueOverlayTermXYZ",
    ):
        shared_hits = shared_index.search(query, top_k=10, min_score=0.0)
        legacy_hits = [
            (legacy_keys[idx], score)
            for idx, score in legacy_bm25.search(query, top_k=10, min_score=0.0)
        ]
        assert [(key, pytest.approx(score, abs=1e-9)) for _, key, score in shared_hits] == legacy_hits

    # Specifically confirm overlay note gets full combined-corpus IDF (~4.6, NOT ~0.5 from N=1).
    overlay_hits = shared_index.search("UniqueOverlayTermXYZ", top_k=5, min_score=0.2)
    assert len(overlay_hits) == 1
    assert overlay_hits[0][1] == "overlay-0"
    assert overlay_hits[0][2] > 3.0


# ── H-3: IndexNotReady local state + immediate insert recovery ───────────────


def test_h3_index_not_ready_does_not_trip_breaker_and_recovers_insert_immediately(monkeypatch):
    breaker = embedding_tasks.EmbeddingCircuitBreaker(
        failure_threshold=1, recovery_timeout=60.0, half_open_max_calls=1,
    )
    monkeypatch.setattr(embedding_tasks, "get_queue_circuit_breaker", lambda: breaker)

    recovered: list[tuple[str, str]] = []
    monkeypatch.setattr(
        embedding_tasks,
        "_recover_lost_insert",
        lambda topic, user_id, **_kw: recovered.append((topic, user_id)),
    )

    insert_calls = 0

    def missing_overlay_insert():
        nonlocal insert_calls
        insert_calls += 1
        raise indexer.IndexNotReady("qdrant collection missing: kb_u_python")

    async def scenario():
        queue = embedding_tasks.EmbeddingTaskQueue(max_workers=1, max_queue_size=10)
        await queue.start()
        try:
            task_id = "insert:u1:python:auto_evolution:abc"
            assert queue.submit(
                task_id,
                missing_overlay_insert,
                max_retries=3,
                user_id="u1",
                topic="python",
            )
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                st = queue.get_status(task_id)
                if st and st.state in {"completed", "failed"}:
                    break
                await asyncio.sleep(0.01)

            st = queue.get_status(task_id)
            assert st is not None and st.state == "completed"
            assert insert_calls == 1
            assert recovered == [("python", "u1")]
            assert breaker.state == embedding_tasks.CircuitState.CLOSED
            assert breaker._failure_count == 0
            assert queue.get_stats()["retried"] == 0

            # Also verify non-insert IndexNotReady does not trip the circuit breaker.
            def other_not_ready():
                raise indexer.IndexNotReady("seed missing")

            assert queue.submit("rebuild:u1:python", other_not_ready, max_retries=0)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                st2 = queue.get_status("rebuild:u1:python")
                if st2 and st2.state in {"completed", "failed"}:
                    break
                await asyncio.sleep(0.01)
            assert breaker.state == embedding_tasks.CircuitState.CLOSED
            assert breaker._failure_count == 0
        finally:
            await queue.stop()

    asyncio.run(scenario())


# ── H-4: Writer tracking prevents reader convoy & allows re-entrant writer ───


def test_h4_writer_holder_prevents_reader_convoy_and_allows_reentrant_writer():
    lock = threading.RLock()
    lock_id = id(lock)

    # 1. Re-entrant writer call (blocking=True -> blocking=False on same thread)
    with indexer._acquire_index_lock(lock, blocking=True, busy_msg="busy"):
        assert indexer._writer_lock_holders.get(lock_id) == 1
        with indexer._acquire_index_lock(lock, blocking=False, busy_msg="busy"):
            assert indexer._reader_lock_holders.get(lock_id, 0) == 0
        assert indexer._writer_lock_holders.get(lock_id) == 1
    assert lock_id not in indexer._writer_lock_holders
    assert lock_id not in indexer._writer_lock_owner_thread

    # 2. Writer holds lock while a reader waiter is already counted -> new reader raises IndexBusy immediately
    writer_held = threading.Event()
    release_writer = threading.Event()

    def writer():
        with indexer._acquire_index_lock(lock, blocking=True, busy_msg="busy"):
            writer_held.set()
            release_writer.wait(10)

    t = threading.Thread(target=writer)
    t.start()
    assert writer_held.wait(5)
    try:
        # Simulate an earlier reader already parked in _reader_lock_waiters before the writer acquired.
        with indexer._reader_lock_guard:
            indexer._reader_lock_waiters[lock_id] = 1
        try:
            t0 = time.perf_counter()
            with pytest.raises(indexer.IndexBusy):
                with indexer._acquire_index_lock(lock, blocking=False, busy_msg="rebuilding"):
                    pass
            elapsed = time.perf_counter() - t0
            assert elapsed < 0.5, f"expected immediate IndexBusy, waited {elapsed:.2f}s"
        finally:
            with indexer._reader_lock_guard:
                indexer._reader_lock_waiters.pop(lock_id, None)
    finally:
        release_writer.set()
        t.join(5)


# ── H-5: Shared-seed empty custom topic & docstore.json check ────────────────


@pytest.mark.parametrize("isolated_env", ["qdrant", "local"], indirect=True)
def test_h5_shared_seed_empty_custom_topic_raises_index_not_ready_not_snapshot_changed(isolated_env):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nseed body")
    _shared_user(USER, ["python", "my_empty_custom"])
    assert not indexer.topic_index_exists("my_empty_custom", USER)

    with pytest.raises(indexer.IndexNotReady) as exc_info:
        indexer.build_topic_index("my_empty_custom", USER, build_if_missing=False)
    assert not isinstance(exc_info.value, indexer.IndexSnapshotChanged)

    # After explicit build, empty baseline is published and loads cleanly.
    indexer.build_topic_index("my_empty_custom", USER, force_rebuild=True)
    assert indexer.topic_index_exists("my_empty_custom", USER)
    indexer.clear_index_cache()
    idx = indexer.build_topic_index("my_empty_custom", USER, build_if_missing=False)
    assert idx is not None


def test_h5_local_shared_empty_overlay_with_context_revision_stays_clean_empty(isolated_env):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nseed gc content")
    _shared_user(USER, ["python"])
    indexer.build_shared_seed_topic_index("python")

    # Simulate invalidate_topic_index leaving only _context_revision in overlay cache dir.
    indexer.invalidate_topic_index("python", USER)
    overlay_cache = settings.user_index_cache_path(USER) / "python"
    assert overlay_cache.is_dir()
    assert (overlay_cache / "_context_revision").is_file()
    assert not (overlay_cache / "docstore.json").exists()

    assert indexer.topic_index_exists("python", USER)
    chunks = indexer.retrieve_topic_context_with_scores(
        "python", "gc", USER, top_k=5, build_if_missing=False,
    )
    assert any("seed gc content" in c.content for c in chunks)


# ── H-6: Deferred retirement while active readers are in retrieve() ──────────


@pytest.mark.parametrize("isolated_env", ["qdrant", "local"], indirect=True)
def test_h6_superseded_shared_seed_retirement_waits_for_active_reader(isolated_env):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nseed version one")
    _shared_user(USER, ["python"])
    indexer.build_topic_index("python", USER, force_rebuild=True)

    id_v1 = indexer._shared_seed_identity("python")
    col_v1 = indexer._shared_seed_collection("python", id_v1)
    cache_v1 = indexer._shared_seed_cache_dir("python", id_v1)
    assert cache_v1.is_dir()
    if isolated_env.client is not None:
        assert isolated_env.client.collection_exists(col_v1)

    reader_entered = threading.Event()
    allow_reader_exit = threading.Event()
    reader_results: list = []

    facade_v1 = indexer.build_topic_index("python", USER, build_if_missing=False)
    orig_as_retriever = facade_v1.seed_index.as_retriever

    def pausing_as_retriever(*args, **kwargs):
        base = orig_as_retriever(*args, **kwargs)

        class _PausingRetriever:
            def retrieve(self, q):
                reader_entered.set()
                assert allow_reader_exit.wait(10)
                return base.retrieve(q)

        return _PausingRetriever()

    facade_v1.seed_index.as_retriever = pausing_as_retriever  # type: ignore[method-assign]

    def run_reader():
        reader_results.extend(
            facade_v1.as_retriever(similarity_top_k=5).retrieve("gc")
        )

    reader_thread = threading.Thread(target=run_reader)
    reader_thread.start()
    assert reader_entered.wait(5)

    # Update seed corpus to v2 and build v2 while v1 reader is still active.
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nseed version two")
    indexer.build_shared_seed_topic_index("python")

    # v1 resources must NOT be deleted while reader is still in flight.
    assert cache_v1.is_dir()
    if isolated_env.client is not None:
        assert isolated_env.client.collection_exists(col_v1)

    # Let the reader finish — retirement must trigger immediately on exit.
    allow_reader_exit.set()
    reader_thread.join(timeout=10)
    assert not reader_thread.is_alive()
    assert any("seed version one" in n.get_content() for n in reader_results)

    assert not cache_v1.exists()
    if isolated_env.client is not None:
        assert not isolated_env.client.collection_exists(col_v1)


# ── M-1: Partial rerank failure returns "degraded" ───────────────────────────


def test_m1_partial_rerank_failure_returns_degraded_with_fused_chunks(monkeypatch):
    async def flaky(query, chunks, top_n=10, **_kwargs):
        if "fail" in query:
            raise RuntimeError("rerank 503")
        return list(reversed(chunks)), "applied"

    monkeypatch.setattr("backend.reranker.rerank", flaky)
    ranked, status = asyncio.run(
        rag_retrieval._rerank_if_available(["ok-query", "fail-query"], ["a", "b", "c"], concurrency=2)
    )
    assert status == "degraded"
    assert ranked == ["c", "b", "a"]


# ── M-2: _embed_stage validation, identity truncation & lifecycle cleanup ────


def test_m2_embed_stage_validation_and_identity_truncation(isolated_env):
    stage_dir = isolated_env.root / "data" / "stage_check"
    stage_file = indexer._embed_stage_file(stage_dir)
    stage_file.parent.mkdir(parents=True, exist_ok=True)

    # 1. Mixed valid & invalid vectors (bool, str, NaN, Inf, empty)
    rows = [
        {"id": "fp-1", "h": "good1", "v": [1.0, 2.0, 3.0]},
        {"id": "fp-1", "h": "bad_bool", "v": [True, 2.0, 3.0]},
        {"id": "fp-1", "h": "bad_str", "v": ["1.0", 2.0, 3.0]},
        {"id": "fp-1", "h": "bad_empty", "v": []},
        {"id": "fp-1", "h": "good2", "v": [4, 5, 6]},
        {"id": "fp-old", "h": "stale", "v": [9.0, 9.0, 9.0]},
    ]
    raw_lines = [json.dumps(r) for r in rows]
    # Also include raw NaN/Inf JSON tokens (Python json.loads accepts them unless checked via math.isfinite)
    raw_lines.append('{"id":"fp-1","h":"bad_nan","v":[NaN,1.0,2.0]}')
    raw_lines.append('{"id":"fp-1","h":"bad_inf","v":[Infinity,1.0,2.0]}')
    stage_file.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

    loaded = indexer._load_embed_stage(stage_dir, "fp-1")
    assert loaded == {"good1": [1.0, 2.0, 3.0], "good2": [4.0, 5.0, 6.0]}
    # Foreign identity row was compacted away
    assert "fp-old" not in stage_file.read_text(encoding="utf-8")

    # 2. Identity change truncates/removes old stage file
    assert indexer._load_embed_stage(stage_dir, "fp-2") == {}
    assert not stage_file.exists()

    # 3. _append_embed_stage overwrites when existing file has different identity
    indexer._append_embed_stage(stage_dir, "fp-a", [("h1", [1.0, 2.0])])
    indexer._append_embed_stage(stage_dir, "fp-b", [("h2", [3.0, 4.0])])
    content = stage_file.read_text(encoding="utf-8")
    assert "fp-a" not in content and "fp-b" in content

    # 4. Inconsistent dimensions across rows for same identity discards stage
    stage_file.write_text(
        json.dumps({"id": "fp-dim", "h": "d2", "v": [1.0, 2.0]}) + "\n"
        + json.dumps({"id": "fp-dim", "h": "d3", "v": [1.0, 2.0, 3.0]}) + "\n",
        encoding="utf-8",
    )
    assert indexer._load_embed_stage(stage_dir, "fp-dim") == {}
    assert not stage_file.exists()


def test_m2_embed_stage_cleared_on_invalidate_retire_and_forced_rebuild(isolated_env):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nstage cleanup test v1")
    _shared_user(USER, ["python"])

    # 1. _invalidate_index clears stage file
    user_cache = settings.user_index_cache_path(USER) / "python"
    indexer._append_embed_stage(user_cache, "fp", [("h1", [0.1] * 8)])
    assert indexer._embed_stage_file(user_cache).is_file()
    indexer.invalidate_topic_index("python", USER)
    assert not indexer._embed_stage_file(user_cache).exists()

    # 2. _retire_superseded_shared_seed clears stage file of retired seed cache
    indexer.build_shared_seed_topic_index("python")
    v1_cache = indexer._shared_seed_cache_dir("python", indexer._shared_seed_identity("python"))
    indexer._append_embed_stage(v1_cache, "fp", [("h2", [0.2] * 8)])
    assert indexer._embed_stage_file(v1_cache).is_file()

    _write(isolated_env.seed / "python" / "gc.md", "# GC\nstage cleanup test v2")
    indexer.build_shared_seed_topic_index("python")
    assert not indexer._embed_stage_file(v1_cache).exists()

    # 3. Forced rebuild clears pre-existing stage file before embedding
    v2_cache = indexer._shared_seed_cache_dir("python", indexer._shared_seed_identity("python"))
    indexer._append_embed_stage(v2_cache, "fixed-model", [("dummy", [0.9] * 8)])
    assert indexer._embed_stage_file(v2_cache).is_file()
    isolated_env.embedded.clear()
    indexer.build_shared_seed_topic_index("python", force=True)
    assert isolated_env.embedded  # re-embedded fresh
    assert not indexer._embed_stage_file(v2_cache).exists()


# ── M-3: invalidate_topic_index advances _context_revision ───────────────────


def test_m3_invalidate_topic_index_advances_context_revision(isolated_env):
    indexer.invalidate_topic_index("python", USER)
    rev1 = indexer.topic_context_revision("python", USER)
    rev_file = settings.user_index_cache_path(USER) / "python" / "_context_revision"
    assert rev_file.is_file()

    indexer.invalidate_topic_index("python", USER)
    rev2 = indexer.topic_context_revision("python", USER)
    assert rev2 != rev1
    assert rev_file.is_file()


# ── M-4: Clean-empty resume skips Qdrant query (no 404) ──────────────────────


@pytest.mark.parametrize("isolated_env", ["qdrant"], indirect=True)
def test_m4_clean_empty_resume_returns_empty_without_qdrant_404(isolated_env, caplog):
    resume_dir = settings.user_resume_path(USER)
    resume_dir.mkdir(parents=True, exist_ok=True)

    with caplog.at_level(logging.WARNING, logger="uvicorn"):
        chunks = indexer.retrieve_resume_chunks("experience", USER, top_k=3)
        answer = indexer.query_resume("experience", USER, top_k=3)

    assert chunks == []
    assert answer == ""
    assert not any("query_resume degraded" in rec.message for rec in caplog.records)
    col = indexer._kb_collection_name(USER, indexer._RESUME_INDEX_ID)
    assert not isolated_env.client.collection_exists(col)


# ── M-7: Bounded local seed cache, stale hybrid seed eviction, WeakValueDict ─


def test_m7_shared_seed_local_cache_lru_and_ttl(monkeypatch):
    indexer.clear_index_cache()
    monkeypatch.setattr(indexer, "_SHARED_SEED_LOCAL_CACHE_MAX_SIZE", 2)
    monkeypatch.setattr(indexer, "_SHARED_SEED_LOCAL_CACHE_TTL", 10.0)

    clock = [100.0]
    monkeypatch.setattr(indexer.time, "monotonic", lambda: clock[0])

    s1 = indexer.SharedSeedIndex(object(), seed_dir="d1", identity="i1")
    s2 = indexer.SharedSeedIndex(object(), seed_dir="d2", identity="i2")
    s3 = indexer.SharedSeedIndex(object(), seed_dir="d3", identity="i3")

    indexer._shared_seed_local_cache_set(("d1", "i1"), s1)
    indexer._shared_seed_local_cache_set(("d2", "i2"), s2)
    # Touch d1 so d2 becomes LRU
    assert indexer._shared_seed_local_cache_get(("d1", "i1")) is s1
    indexer._shared_seed_local_cache_set(("d3", "i3"), s3)

    assert indexer._shared_seed_local_cache_get(("d2", "i2")) is None
    assert indexer._shared_seed_local_cache_get(("d1", "i1")) is s1
    assert indexer._shared_seed_local_cache_get(("d3", "i3")) is s3

    # Advance past TTL
    clock[0] += 20.0
    assert indexer._shared_seed_local_cache_get(("d1", "i1")) is None
    assert indexer._shared_seed_local_cache_get(("d3", "i3")) is None
    indexer.clear_index_cache()


def test_m7_hybrid_seed_cache_evicts_superseded_snapshot_for_same_dir():
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)
    entry_v1 = hybrid_retrieval._SeedLexicalEntry(
        bm25=BM25(["v1 text"]),
        chunks=("v1 text",),
        chunk_keys=("k1",),
        relpaths=("a.md",),
        text_chars=7,
        utf8_bytes=7,
    )
    entry_v2 = hybrid_retrieval._SeedLexicalEntry(
        bm25=BM25(["v2 text"]),
        chunks=("v2 text",),
        chunk_keys=("k2",),
        relpaths=("a.md",),
        text_chars=7,
        utf8_bytes=7,
    )
    now = time.monotonic()
    hybrid_retrieval._store_seed_entry("python", "seed-v1", entry_v1, now)
    hybrid_retrieval._store_seed_entry("java", "java-v1", entry_v1, now)
    assert ("python", "seed-v1") in hybrid_retrieval._seed_cache

    hybrid_retrieval._store_seed_entry("python", "seed-v2", entry_v2, now + 1)
    assert ("python", "seed-v1") not in hybrid_retrieval._seed_cache
    assert ("python", "seed-v2") in hybrid_retrieval._seed_cache
    assert ("java", "java-v1") in hybrid_retrieval._seed_cache
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)


def test_m7_topics_locks_uses_weak_value_dictionary():
    assert isinstance(indexer._topics_locks, weakref.WeakValueDictionary)
    uid = "ephemeral-weak-user-id"
    lock = indexer._get_topics_lock(uid)
    assert uid in indexer._topics_locks
    del lock
    gc.collect()
    assert uid not in indexer._topics_locks


# ── M-8: materialize_shared_user crash-safe swap before marker unlink ────────


def test_m8_materialize_restores_backup_and_preserves_marker_on_swap_error(
    isolated_env, monkeypatch,
):
    _write(isolated_env.seed / "java" / "a.md", "# A\nseed a\n")
    _shared_user(USER, ["java"])
    ov = seed_knowledge.ensure_user_overlay_file(USER, "java", "b.md")
    ov.write_text("# B\noverlay b\n", encoding="utf-8")

    user_knowledge = settings.user_knowledge_path(USER)
    sentinel = user_knowledge / ".sentinel"
    sentinel.write_text("original", encoding="utf-8")

    real_replace = os.replace

    def fail_on_staging_swap(src, dst):
        if Path(dst) == user_knowledge and "materializing_" in Path(src).name:
            raise OSError("simulated swap failure")
        return real_replace(src, dst)

    monkeypatch.setattr(mig.os, "replace", fail_on_staging_swap)
    with pytest.raises(OSError, match="simulated swap failure"):
        mig.materialize_shared_user(USER)

    assert seed_knowledge.is_shared_seed_user(USER)
    assert sentinel.read_text(encoding="utf-8") == "original"
    assert not list(settings.user_data_dir(USER).glob("knowledge.materializing_*"))
    assert not list(settings.user_data_dir(USER).glob("knowledge.pre_materialize_*"))


# ── M-9: rag_eval_retrievers final_top_n >= k & _normalize_header parity ─────


def test_m9_production_replay_passes_final_top_n_at_least_k(monkeypatch):
    captured: dict = {}

    async def fake_drill(**kwargs):
        captured.update(kwargs)
        return [], rag_retrieval.RetrievalStats(
            queries=1, raw_chunks=0, fused_chunks=0, final_chunks=0,
            embed_cache_hits=0, embed_cache_misses=0,
        )

    monkeypatch.setattr(rag_retrieval, "retrieve_for_drill", fake_drill)
    cfg = {
        "per_query_top_k": 5,
        "sparse_top_k": 5,
        "final_top_n": 5,
        "embed_concurrency": 2,
        "dedup_threshold": 0.9,
        "end_to_end_timeout": 30.0,
        "per_query_timeout": 10.0,
        "reranker_read_timeout": 10.0,
    }
    outcome = asyncio.run(
        rag_eval_retrievers.retrieve_for_evaluation(
            topic="python",
            user_id="u1",
            queries=["q1"],
            fallback_query="q1",
            mode="production_replay",
            k=11,
            retrieval_config=cfg,
        )
    )
    assert outcome.status == "empty"
    assert captured["final_top_n"] == 11


def test_m9_normalize_header_matches_extract_node_lineage():
    cases = [
        {"header_path": "/ A / / B /"},
        {"header_path": "  Section 1 / Sub 2  "},
        {"header_path": "///"},
        {"header_path": ""},
        {},
    ]
    for meta in cases:
        node = type("_N", (), {"metadata": meta})()
        _, expected = indexer._extract_node_lineage(node)
        assert rag_eval._normalize_header(meta) == expected


# ── L-1: Single query embedding in _SharedSeedOverlayRetriever ───────────────


@pytest.mark.parametrize("isolated_env", ["qdrant", "local"], indirect=True)
def test_l1_shared_seed_retriever_embeds_query_once_across_seed_k_and_overlay(
    isolated_env, monkeypatch,
):
    query_embed_calls: list[str] = []

    class CountingEmbedding(MockEmbedding):
        def _get_query_embedding(self, query: str):
            query_embed_calls.append(query)
            return [0.5] * self.embed_dim

        def get_text_embedding_batch(self, texts, **_kwargs):
            return [[0.5] * self.embed_dim for _ in texts]

    counting = CountingEmbedding(embed_dim=8)
    monkeypatch.setattr(indexer.LlamaSettings, "_embed_model", counting)
    monkeypatch.setattr(indexer, "get_embedding", lambda: counting)
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: counting)

    for i in range(6):
        _write(isolated_env.seed / "python" / f"doc_{i}.md", f"# Doc {i}\nseed body {i}")
    _shared_user(USER, ["python"])
    # Mask 4 of 6 seed docs so seed_k loop has to expand
    for i in range(4):
        seed_knowledge.delete_user_topic_file(USER, "python", f"doc_{i}.md")
    _write(
        seed_knowledge.user_overlay_topic_dir(USER, "python") / "own.md",
        "# Own\ntenant overlay note",
    )

    indexer.build_topic_index("python", USER, force_rebuild=True)
    query_embed_calls.clear()

    chunks = indexer.retrieve_topic_context_with_scores(
        "python", "seed body", USER, top_k=3, build_if_missing=False,
    )
    assert chunks
    assert len(query_embed_calls) == 1


# ── L-2: Shared topic_chunk_count returns 0 on transient store errors ────────


def test_l2_shared_topic_chunk_count_returns_zero_on_transient_store_error(
    isolated_env, monkeypatch, caplog,
):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nseed gc")
    _shared_user(USER, ["python"])
    indexer.build_topic_index("python", USER, force_rebuild=True)

    monkeypatch.setattr(indexer, "topic_index_exists", lambda *_a: True)

    def boom(*_a, **_kw):
        raise OSError("transient storage failure")

    monkeypatch.setattr(indexer, "_stored_chunk_count", boom)

    with caplog.at_level(logging.WARNING, logger="uvicorn"):
        assert indexer.topic_chunk_count("python", USER) == 0
    assert any("topic_chunk_count (shared) failed" in r.message for r in caplog.records)

