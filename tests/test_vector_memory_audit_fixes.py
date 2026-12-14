"""Regression tests for vector memory, Qdrant/Numpy store, and re-embed audit fixes.

Covers:
- C-1: _embed_batch_chunk dimension caching bug & _remember_vector_dimension hardening
- M-5: offloading get_vector_store() to worker threads & graceful cache fallback
- H-7: embed-before-delete rebuild, self-heal re-embed trigger, mixed-dim filtering,
       Qdrant wait=True delete, RLock serialization, and self-heal backup/abort safety
- L-4: SearchHit.metadata parity across NumpyVectorStore and QdrantVectorStore
- M-6: retryable RuntimeError in memory_reembed on transient embedding failures
"""
from __future__ import annotations

import asyncio
import json
import threading
import uuid
from types import SimpleNamespace

import numpy as np
import pytest
from qdrant_client import QdrantClient

import backend.embedding_tasks as embedding_tasks
import backend.indexer as indexer
import backend.memory as memory
import backend.memory_reembed as memory_reembed
import backend.vector_memory as vm
from backend.storage.database import get_db
from backend.vector_store import qdrant_store as qdrant_store_mod
from backend.vector_store.base import (
    EMBEDDING_SPACE_KEY,
    RESERVED_METADATA_KEYS,
    MemoryRecord,
)
from backend.vector_store.numpy_store import NumpyVectorStore
from backend.vector_store.qdrant_store import QdrantVectorStore


def _make_qdrant_store(monkeypatch, collection_name: str = "audit_mem", client=None):
    client = client or QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store_mod, "QdrantClient", lambda **_kw: client)
    return QdrantVectorStore(url="http://unused", api_key=None, collection_name=collection_name), client


# ── C-1: _remember_vector_dimension & _embed_batch_chunk ──


def test_remember_vector_dimension_rejects_non_vectors_and_small_dims(monkeypatch):
    recorded: list[int] = []
    monkeypatch.setattr(indexer, "remember_embedding_dimension", lambda d: recorded.append(d))

    # Must be rejected
    vm._remember_vector_dimension((np.ones(1024, dtype=np.float32), "space-a"))
    vm._remember_vector_dimension(np.ones(2, dtype=np.float32))
    vm._remember_vector_dimension(np.ones(7, dtype=np.float32))
    vm._remember_vector_dimension(np.ones((2, 16), dtype=np.float32))
    vm._remember_vector_dimension(np.array([True] * 16, dtype=np.bool_))
    vm._remember_vector_dimension([0.1, 0.2, 0.3])
    vm._remember_vector_dimension([True] * 16)
    vm._remember_vector_dimension(["a"] * 16)
    vm._remember_vector_dimension("0" * 32)
    vm._remember_vector_dimension(b"0" * 32)
    vm._remember_vector_dimension({"a": 1})
    vm._remember_vector_dimension(None)
    vm._remember_vector_dimension(1024)
    assert recorded == []

    # Must be accepted (dim >= 8, 1D numeric ndarray or numeric list)
    vm._remember_vector_dimension(np.ones(1024, dtype=np.float32))
    vm._remember_vector_dimension([0.1] * 1536)
    vm._remember_vector_dimension(np.ones(8, dtype=np.int32))
    assert recorded == [1024, 1536, 8]


@pytest.mark.asyncio
async def test_embed_batch_chunk_remembers_vector_dim_not_tuple_len(monkeypatch):
    monkeypatch.setattr(indexer, "_embed_dim_cache", None)
    embedding_tasks.get_circuit_breaker().reset()

    dim = 64
    monkeypatch.setattr(
        vm,
        "_embed_batch_sync_with_space",
        lambda texts: ([[0.25] * dim for _ in texts], "space-64d"),
    )

    result = await vm._embed_batch_with_space(["alpha", "beta"])
    assert len(result) == 2
    assert result[0][0].shape == (dim,)
    assert result[0][1] == "space-64d"
    # Previously poisoned indexer._embed_dim_cache with len((vec, space)) == 2!
    assert indexer.cached_embedding_dimension() == dim


# ── M-5: offload get_vector_store() off event loop & graceful cache fallback ──


@pytest.mark.asyncio
async def test_index_session_memory_calls_get_vector_store_off_event_loop(monkeypatch):
    loop_thread_id = threading.get_ident()
    observed_threads: list[int] = []

    class DummyStore:
        def add(self, user_id, records):
            pass

        def cleanup_oldest(self, user_id, max_count):
            pass

    def fake_get_store():
        observed_threads.append(threading.get_ident())
        return DummyStore()

    async def fake_embed_batch(texts):
        return [(np.ones(8, dtype=np.float32), "sp-1") for _ in texts]

    monkeypatch.setattr(vm, "get_vector_store", fake_get_store)
    monkeypatch.setattr(vm, "_embed_batch_with_space", fake_embed_batch)

    await vm.index_session_memory(
        session_id="s-m5",
        topic="python",
        summary="summary text",
        weak_points=[],
        user_id="u-m5",
    )
    assert observed_threads and all(tid != loop_thread_id for tid in observed_threads)


@pytest.mark.asyncio
async def test_find_similar_weak_point_offloads_store_and_falls_back_on_outage(monkeypatch):
    loop_thread_id = threading.get_ident()
    observed_threads: list[int] = []

    def failing_get_store():
        observed_threads.append(threading.get_ident())
        raise ConnectionError("Qdrant connection refused")

    async def fake_embed(text):
        vec = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] if "lock" in text else [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        return np.array(vec, dtype=np.float32), "sp-1"

    async def fake_embed_batch(texts):
        return [await fake_embed(t) for t in texts]

    monkeypatch.setattr(vm, "get_vector_store", failing_get_store)
    monkeypatch.setattr(vm, "_embed_with_space", fake_embed)
    monkeypatch.setattr(vm, "_embed_batch_with_space", fake_embed_batch)

    idx = await vm.find_similar_weak_point(
        "mutex lock contention",
        [{"point": "b-tree indexing"}, {"point": "spin lock overhead"}],
        user_id="u-m5-outage",
    )
    # Ran get_vector_store off event loop and survived the outage via batch fallback
    assert observed_threads and all(tid != loop_thread_id for tid in observed_threads)
    assert idx == 1


# ── H-7: rebuild embed-before-delete, self-heal trigger, mixed-dim filter, Qdrant guards ──


def test_rebuild_index_from_profile_embeds_and_validates_before_delete(monkeypatch):
    store = NumpyVectorStore()
    uid = f"u-rebuild-{uuid.uuid4().hex[:8]}"
    # Seed an existing weak_point vector that MUST survive a failed rebuild
    store.add(uid, [MemoryRecord(
        content="existing point", chunk_type="weak_point", topic="go", session_id=None,
        embedding=np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
        created_at="2026-12-01T00:00:00+00:00",
        metadata={"weak_point_id": "wp-old"}, embedding_space="sp-1",
    )])

    # 12 active weak points -> 2 chunks of 10 + 2
    profile = {
        "weak_points": [
            {"id": f"wp-{i}", "point": f"weak point #{i}", "topic": "go"}
            for i in range(12)
        ],
    }
    monkeypatch.setattr(memory, "_load_profile", lambda _u: profile)
    monkeypatch.setattr(vm, "get_vector_store", lambda: store)

    # Case 1: second chunk raises -> delete_by_type must NOT have wiped existing point
    chunk_calls: list[int] = []

    def fail_second_chunk(texts):
        chunk_calls.append(len(texts))
        if len(chunk_calls) == 2:
            raise RuntimeError("embedding gateway 503")
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts], "sp-1"

    monkeypatch.setattr(vm, "_embed_batch_sync_with_space", fail_second_chunk)
    with pytest.raises(RuntimeError, match="embedding gateway 503"):
        vm.rebuild_index_from_profile(uid)
    assert chunk_calls == [10, 2]
    assert store.count(uid) == 1
    assert "existing point" in store.iter_embeddings(uid, "weak_point", embedding_space="sp-1")

    # Case 2: zero vector in batch -> raises IncompleteMemoryIndexError before delete
    monkeypatch.setattr(
        vm,
        "_embed_batch_sync_with_space",
        lambda texts: ([[0.0, 0.0, 0.0, 0.0] for _ in texts], "sp-1"),
    )
    with pytest.raises(vm.IncompleteMemoryIndexError):
        vm.rebuild_index_from_profile(uid)
    assert store.count(uid) == 1

    # Case 3: mixed dimensions across chunks -> raises IncompleteMemoryIndexError before delete
    call_idx = {"n": 0}

    def mixed_dim_chunks(texts):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return [[1.0, 0.0, 0.0, 0.0] for _ in texts], "sp-1"
        return [[1.0, 0.0] for _ in texts], "sp-1"

    monkeypatch.setattr(vm, "_embed_batch_sync_with_space", mixed_dim_chunks)
    with pytest.raises(vm.IncompleteMemoryIndexError, match="mixed embedding dimensions"):
        vm.rebuild_index_from_profile(uid)
    assert store.count(uid) == 1


def test_rebuild_index_from_profile_schedules_reembed_after_qdrant_dim_self_heal(monkeypatch):
    store, _client = _make_qdrant_store(monkeypatch, collection_name="rebuild_heal")
    # Seed 2-dim historical memory for another user so self-heal parks a stale payload
    store.add("other-user", [MemoryRecord(
        content="historical insight", chunk_type="insight", topic="db", session_id="s0",
        embedding=np.array([1.0, 0.0], dtype=np.float32),
        created_at="2026-12-01T00:00:00+00:00", metadata={}, embedding_space="old-2d",
    )])

    profile = {"weak_points": [{"id": "wp-1", "point": "channel deadlock", "topic": "go"}]}
    monkeypatch.setattr(memory, "_load_profile", lambda _u: profile)
    monkeypatch.setattr(vm, "get_vector_store", lambda: store)
    monkeypatch.setattr(
        vm,
        "_embed_batch_sync_with_space",
        lambda texts: ([[0.5, 0.5, 0.5, 0.5] for _ in texts], "new-4d"),
    )
    scheduled: list[str] = []
    monkeypatch.setattr(
        memory_reembed,
        "schedule_memory_reembed",
        lambda reason, **_kw: scheduled.append(reason) or True,
    )

    vm.rebuild_index_from_profile("owner-user")

    assert store._collection_dim() == 4
    assert scheduled == ["qdrant_dim_self_heal"]
    assert store.users_with_stale_records("new-4d") == ["other-user"]


@pytest.mark.asyncio
async def test_index_session_memory_filters_mixed_dim_and_space_when_not_require_complete(monkeypatch):
    store, _client = _make_qdrant_store(monkeypatch, collection_name="mixed_dim_bg")
    monkeypatch.setattr(vm, "get_vector_store", lambda: store)

    # Simulate a mid-batch model switch: first chunk 2-dim space A, second chunk 4-dim space B
    async def mixed_embeddings(texts):
        assert len(texts) == 2
        return [
            (np.array([1.0, 0.0], dtype=np.float32), "space-A"),
            (np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32), "space-B"),
        ]

    monkeypatch.setattr(vm, "_embed_batch_with_space", mixed_embeddings)

    # Must NOT crash QdrantVectorStore.add with mixed dimensions
    await vm.index_session_memory(
        session_id="s-mix",
        topic="python",
        summary="old-space summary",
        weak_points=[],
        insight_text="new-space insight",
        user_id="u-mix",
        require_complete=False,
    )

    assert store._collection_dim() == 4
    hits = store.search("u-mix", np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32), embedding_space="space-B")
    assert [h.content for h in hits] == ["new-space insight"]


def test_qdrant_delete_by_type_passes_wait_true_and_uses_rlock(monkeypatch):
    store, client = _make_qdrant_store(monkeypatch, collection_name="delete_wait")
    assert isinstance(store._lock, type(threading.RLock()))

    store.add("u1", [MemoryRecord(
        content="wp text", chunk_type="weak_point", topic="go", session_id=None,
        embedding=np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
        created_at="2026-12-01T00:00:00+00:00", metadata={"weak_point_id": "wp1"},
        embedding_space="sp-1",
    )])

    delete_kwargs: list[dict] = []
    real_delete = client.delete

    def spy_delete(*args, **kwargs):
        delete_kwargs.append(dict(kwargs))
        return real_delete(*args, **kwargs)

    monkeypatch.setattr(client, "delete", spy_delete)
    store.delete_by_type("u1", "weak_point")

    assert delete_kwargs and delete_kwargs[0].get("wait") is True
    assert store.count("u1") == 0


def test_qdrant_self_heal_aborts_on_scroll_failure_and_keeps_backup_on_recreate_failure(
    monkeypatch, tmp_path,
):
    from backend.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    store, client = _make_qdrant_store(monkeypatch, collection_name="heal_safety")
    store.add("u-a", [MemoryRecord(
        content="precious memory", chunk_type="insight", topic="db", session_id="s1",
        embedding=np.array([1.0, 0.0], dtype=np.float32),
        created_at="2026-12-01T00:00:00+00:00", metadata={"note": "keep"},
        embedding_space="old-2d",
    )])

    # 1) Scroll failure must abort BEFORE delete_collection
    delete_called = []
    real_delete_col = client.delete_collection
    monkeypatch.setattr(
        client,
        "delete_collection",
        lambda *a, **kw: (delete_called.append(True), real_delete_col(*a, **kw))[1],
    )
    monkeypatch.setattr(
        store,
        "_scroll_all",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("scroll timeout")),
    )
    with pytest.raises(RuntimeError, match="scroll timeout"):
        store.add("u-b", [MemoryRecord(
            content="new 4d", chunk_type="insight", topic="db", session_id="s2",
            embedding=np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32),
            created_at="2026-12-02T00:00:00+00:00", metadata={}, embedding_space="new-4d",
        )])
    assert delete_called == []
    assert store._collection_dim() == 2
    assert store.count("u-a") == 1

    # 2) Upsert failure after delete_collection leaves recovery backup file on disk
    monkeypatch.undo()
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    real_upsert = client.upsert

    def fail_placeholder_upsert(collection_name, points, **kwargs):
        raise OSError("qdrant crashed mid-restore")

    monkeypatch.setattr(client, "upsert", fail_placeholder_upsert)
    with pytest.raises(OSError, match="qdrant crashed mid-restore"):
        store.add("u-b", [MemoryRecord(
            content="new 4d", chunk_type="insight", topic="db", session_id="s2",
            embedding=np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32),
            created_at="2026-12-02T00:00:00+00:00", metadata={}, embedding_space="new-4d",
        )])
    backup_path = store._self_heal_backup_path()
    assert backup_path.exists()
    backup_data = json.loads(backup_path.read_text(encoding="utf-8"))
    assert len(backup_data["points"]) == 1
    assert backup_data["points"][0]["payload"]["content"] == "precious memory"
    assert backup_data["points"][0]["payload"]["user_id"] == "u-a"

    # Restore real upsert and confirm a clean self-heal removes the temporary backup
    monkeypatch.setattr(client, "upsert", real_upsert)
    store.add("u-c", [MemoryRecord(
        content="seed 4d", chunk_type="insight", topic="db", session_id="s3",
        embedding=np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32),
        created_at="2026-12-03T00:00:00+00:00", metadata={}, embedding_space="new-4d",
    )])
    store.add("u-c", [MemoryRecord(
        content="trigger 8d", chunk_type="insight", topic="db", session_id="s4",
        embedding=np.ones(8, dtype=np.float32),
        created_at="2026-12-04T00:00:00+00:00", metadata={}, embedding_space="new-8d",
    )])
    assert not store._self_heal_backup_path().exists()


# ── L-4: SearchHit.metadata parity across NumpyVectorStore and QdrantVectorStore ──


@pytest.mark.parametrize("backend", ["numpy", "qdrant"])
def test_search_hit_metadata_parity_and_reserved_key_stripping(backend, monkeypatch):
    uid = f"u-meta-{uuid.uuid4().hex[:8]}"
    if backend == "numpy":
        store = NumpyVectorStore()
    else:
        store, _ = _make_qdrant_store(monkeypatch, collection_name=f"meta_{uid}")

    store.add(uid, [MemoryRecord(
        content="mvcc gap lock",
        chunk_type="weak_point",
        topic="mysql",
        session_id="s1",
        embedding=np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
        created_at="2026-12-01T00:00:00+00:00",
        metadata={
            "weak_point_id": "wp-42",
            "times_seen": 3,
            "custom_tag": "high-priority",
            # Spoofed reserved keys must NEVER leak into SearchHit.metadata
            "embedding_space": "spoofed",
            "user_id": "spoofed",
            "topic": "spoofed",
            "content": "spoofed",
        },
        embedding_space="sp-real",
    )])

    [hit] = store.search(uid, np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32), embedding_space="sp-real")
    assert not (RESERVED_METADATA_KEYS & hit.metadata.keys())
    assert hit.metadata == {
        "weak_point_id": "wp-42",
        "times_seen": 3,
        "custom_tag": "high-priority",
    }


def test_numpy_search_preserves_corrupt_metadata_unresolved_fallback():
    uid = f"u-corrupt-{uuid.uuid4().hex[:8]}"
    conn = get_db()
    conn.execute(
        "INSERT INTO memory_vectors (chunk_type, content, topic, session_id, metadata, "
        "embedding, user_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "weak_point", "corrupt row", "mysql", None, "{bad json",
            np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32).tobytes(),
            uid, "2026-12-01T00:00:00+00:00",
        ),
    )
    conn.commit()
    store = NumpyVectorStore()

    [hit] = store.search(uid, np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32))
    assert hit.metadata == {"weak_point_binding": "unresolved"}


# ── M-6: memory_reembed retryable failure on transient embedding error ──


@pytest.mark.asyncio
async def test_memory_reembed_raises_retryable_error_and_queue_retries_to_completion(monkeypatch):
    store = NumpyVectorStore()
    uid = f"u-reembed-{uuid.uuid4().hex[:8]}"
    store.add(uid, [MemoryRecord(
        content="raft leader election",
        chunk_type="insight",
        topic="distributed",
        session_id="s1",
        embedding=np.array([0.3, 0.3], dtype=np.float32),
        created_at="2026-01-01T00:00:00+00:00",
        metadata={},
        embedding_space=None,
    )])

    class ScopedStore:
        def users_with_stale_records(self, space):
            return [u for u in store.users_with_stale_records(space) if u == uid]

        def __getattr__(self, name):
            return getattr(store, name)

    scoped = ScopedStore()
    attempts = {"count": 0}

    async def flaky_embed_batch(texts):
        attempts["count"] += 1
        if attempts["count"] == 1:
            # First attempt fails transiently (zero vectors, space=None)
            return [(np.zeros(2, dtype=np.float32), None) for _ in texts]
        return [(np.array([1.0, 0.0], dtype=np.float32), "space-new") for _ in texts]

    monkeypatch.setattr(memory_reembed, "get_vector_store", lambda: scoped)
    monkeypatch.setattr(memory_reembed, "current_embedding_space", lambda: "space-new")
    monkeypatch.setattr(memory_reembed, "_embed_batch_with_space", flaky_embed_batch)
    monkeypatch.setattr(memory_reembed, "_running", False)
    monkeypatch.setattr(memory_reembed, "_rerun_requested", False)
    embedding_tasks.get_queue_circuit_breaker().reset()

    # Speed up queue retry backoff so the test finishes immediately
    real_sleep = asyncio.sleep
    monkeypatch.setattr(embedding_tasks.asyncio, "sleep", lambda _delay: real_sleep(0))

    queue = embedding_tasks.EmbeddingTaskQueue(max_workers=1)
    monkeypatch.setattr(embedding_tasks, "get_task_queue", lambda: queue)
    await queue.start()
    try:
        assert memory_reembed.schedule_memory_reembed("transient-test") is True
        for _ in range(200):
            status = queue.get_status(memory_reembed.TASK_ID)
            if status and status.state in {"completed", "failed"}:
                break
            await real_sleep(0.01)
    finally:
        await queue.stop()

    assert attempts["count"] == 2
    assert status.state == "completed"
    assert queue.get_stats()["retried"] >= 1
    assert scoped.users_with_stale_records("space-new") == []


@pytest.mark.asyncio
async def test_memory_reembed_marks_failed_when_transient_errors_exhaust_retries(monkeypatch):
    store = NumpyVectorStore()
    uid = f"u-reembed-fail-{uuid.uuid4().hex[:8]}"
    store.add(uid, [MemoryRecord(
        content="always fails",
        chunk_type="insight",
        topic="distributed",
        session_id="s1",
        embedding=np.array([0.3, 0.3], dtype=np.float32),
        created_at="2026-01-01T00:00:00+00:00",
        metadata={},
        embedding_space=None,
    )])

    class ScopedStore:
        def users_with_stale_records(self, space):
            return [u for u in store.users_with_stale_records(space) if u == uid]

        def __getattr__(self, name):
            return getattr(store, name)

    scoped = ScopedStore()

    async def always_zero(texts):
        return [(np.zeros(2, dtype=np.float32), None) for _ in texts]

    monkeypatch.setattr(memory_reembed, "get_vector_store", lambda: scoped)
    monkeypatch.setattr(memory_reembed, "current_embedding_space", lambda: "space-new")
    monkeypatch.setattr(memory_reembed, "_embed_batch_with_space", always_zero)
    monkeypatch.setattr(memory_reembed, "_running", False)
    monkeypatch.setattr(memory_reembed, "_rerun_requested", False)
    embedding_tasks.get_queue_circuit_breaker().reset()

    real_sleep = asyncio.sleep
    monkeypatch.setattr(embedding_tasks.asyncio, "sleep", lambda _delay: real_sleep(0))

    queue = embedding_tasks.EmbeddingTaskQueue(max_workers=1)
    monkeypatch.setattr(embedding_tasks, "get_task_queue", lambda: queue)
    await queue.start()
    try:
        assert memory_reembed.schedule_memory_reembed("exhaust-test") is True
        for _ in range(200):
            status = queue.get_status(memory_reembed.TASK_ID)
            if status and status.state in {"completed", "failed"}:
                break
            await real_sleep(0.01)
    finally:
        await queue.stop()

    # Must NOT falsely report completed while stale rows remain unembedded
    assert status.state == "failed"
    assert scoped.users_with_stale_records("space-new") == [uid]
