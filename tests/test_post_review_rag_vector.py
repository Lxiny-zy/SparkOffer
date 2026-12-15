"""Regression tests for Wave 2 RAG & vector store remediation fixes (H-05, H-08, H-09, H-10, M-05, M-06, M-07, M-13, L-02)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from llama_index.core.embeddings import MockEmbedding
from qdrant_client import QdrantClient

import backend.embedding_tasks as et
import backend.vector_memory as vm
import backend.vector_store.qdrant_store as qdrant_store_mod
from backend import indexer, seed_knowledge
from backend.config import settings
from backend.eval.lexical import BM25
from backend.graphs import hybrid_retrieval
from backend.storage import database, memory_sync_outbox
from backend.vector_store.base import EMBEDDING_SPACE_KEY, MemoryRecord
from backend.vector_store.numpy_store import NumpyVectorStore
from backend.vector_store.qdrant_store import QdrantVectorStore


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def isolated_db(tmp_path):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "wave2_test.db"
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
def kb_env(tmp_path, monkeypatch, request):
    backend = getattr(request, "param", "qdrant")
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    model = MockEmbedding(embed_dim=8)
    embedded: list[str] = []

    def embed(self, texts, *args, **kwargs):
        embedded.extend(texts)
        return [[0.5] * self.embed_dim for _ in texts]

    monkeypatch.setattr(type(model), "get_text_embedding_batch", embed)
    monkeypatch.setattr(indexer.LlamaSettings, "_embed_model", model)
    monkeypatch.setattr(indexer, "get_embedding", lambda: model)
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: model)
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "wave2-fp")
    monkeypatch.setattr(indexer, "_current_embed_dim", lambda: 8)
    monkeypatch.setattr(indexer, "_init_llama_settings", lambda: None)
    monkeypatch.setattr(indexer, "_SHARED_SEED_RETIRED", {}, raising=False)
    monkeypatch.setattr(indexer, "_PENDING_RETIRE_COLLECTIONS", set(), raising=False)
    monkeypatch.setattr(indexer, "_PENDING_RETIRE_DIRS", {}, raising=False)

    client = None
    if backend == "qdrant":
        client = QdrantClient(":memory:")
        monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: True)
        monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: client)
    else:
        monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: False)

    indexer.clear_index_cache()
    with indexer._CORPUS_CACHE_LOCK:
        indexer._CORPUS_CACHE.clear()
        indexer._CORPUS_CACHE_BYTES = 0

    yield type(
        "Env",
        (),
        {
            "root": tmp_path,
            "client": client,
            "embedded": embedded,
            "seed": tmp_path / "data" / "knowledge",
            "model": model,
        },
    )
    indexer.clear_index_cache()
    if client is not None:
        client.close()


# ── H-05: _do_session_memory_index requires complete embeddings ───────────────


def test_h05_do_session_memory_index_passes_require_complete_and_preserves_outbox_on_zero_vec(
    isolated_db, monkeypatch,
):
    outbox_hash = memory_sync_outbox.mark_pending(
        "u-h05",
        "s-h05",
        {"topic": "redis", "summary": "persistence", "weak_points": []},
        topic="redis",
    )

    async def zero_batch(texts):
        return [(np.zeros(8, dtype=np.float32), "space-a") for _ in texts]

    monkeypatch.setattr(vm, "_embed_batch_with_space", zero_batch)
    monkeypatch.setattr(vm, "_weak_vector_chunks", lambda *_a: [])

    with pytest.raises(vm.IncompleteMemoryIndexError):
        asyncio.run(
            et._do_session_memory_index(
                "s-h05",
                "redis",
                "persistence",
                [],
                "u-h05",
                None,
                "",
                outbox_hash=outbox_hash,
            )
        )

    pending = memory_sync_outbox.list_pending()
    assert len(pending) == 1
    assert pending[0]["session_id"] == "s-h05"
    assert pending[0]["payload_hash"] == outbox_hash


# ── M-05: EmbeddingTaskQueue epoch fencing, lock capacity, followup promotion ─


def test_m05_queue_epoch_capacity_and_abort_followup_promotion(monkeypatch):
    recovered: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(
        et,
        "_recover_lost_insert",
        lambda topic, user_id, enqueue=True: recovered.append((topic, user_id, enqueue)),
    )

    async def scenario():
        q = et.EmbeddingTaskQueue(max_workers=1, max_queue_size=1)
        assert q._epoch == 0

        await q.start()
        epoch1 = q._epoch
        assert epoch1 == 1
        assert q._queue.maxsize == 0

        gate = asyncio.Event()
        ran: list[str] = []

        async def slow(label: str):
            ran.append(label)
            await gate.wait()

        # Fill single capacity slot via cross-thread submit while capacity is checked under _state_lock.
        ok1: list[bool] = []
        ok2: list[bool] = []

        def t_submit(val: str, out: list[bool]):
            out.append(q.submit(f"job:{val}", slow, val, max_retries=0))

        t1 = threading.Thread(target=t_submit, args=("1", ok1))
        t2 = threading.Thread(target=t_submit, args=("2", ok2))
        t1.start()
        t1.join(5)
        # Immediately submit a second distinct task before event loop drains pending slot:
        # _pending_ids capacity check rejects it synchronously.
        t2.start()
        t2.join(5)
        assert ok1 == [True]
        assert ok2 == [False]

        gate.set()
        await q.stop()
        assert q._epoch > epoch1

        # Restart into epoch 3 and verify stale _enqueue_on_loop from epoch1 is ignored
        # and does not touch a new task with the same id in epoch 3.
        await q.start()
        epoch3 = q._epoch
        assert epoch3 > epoch1

        new_gate = asyncio.Event()
        new_ran: list[str] = []

        async def new_task():
            new_ran.append("epoch3")
            new_gate.set()

        assert q.submit("job:1", new_task, max_retries=0) is True
        stale_task = et.EmbeddingTask(priority=1, task_id="job:1", func=new_task)
        q._enqueue_on_loop(stale_task, epoch1)
        await asyncio.wait_for(new_gate.wait(), timeout=2.0)
        await asyncio.sleep(0.05)
        assert new_ran == ["epoch3"]

        # Verify aborted _enqueue_on_loop (task_id missing from _pending_ids in current epoch)
        # promotes a coalesced followup so it is never stranded.
        promoted_ran = asyncio.Event()

        async def followup_fn():
            promoted_ran.set()

        followup_task = et.EmbeddingTask(priority=1, task_id="insert:u1:py:src:1", func=followup_fn, user_id="u1", topic="py")
        aborted_task = et.EmbeddingTask(priority=1, task_id="insert:u1:py:src:1", func=followup_fn, user_id="u1", topic="py")
        with q._state_lock:
            q._followup_tasks[aborted_task.task_id] = followup_task
            q._statuses[aborted_task.task_id] = et.TaskStatus(
                task_id=aborted_task.task_id, user_id="u1", topic="py", label="", state="pending", submitted_at=time.time(),
            )
        q._enqueue_on_loop(aborted_task, epoch3)
        await asyncio.wait_for(promoted_ran.wait(), timeout=2.0)
        assert ("py", "u1", False) in recovered

        await q.stop()

    asyncio.run(scenario())


def test_m05_auto_start_and_enqueue_abort_promotes_followup():
    async def scenario():
        q = et.EmbeddingTaskQueue(max_workers=1, max_queue_size=4)
        await q.start()
        promoted = asyncio.Event()

        async def followup_fn():
            promoted.set()

        task = et.EmbeddingTask(priority=1, task_id="aborted:1", func=followup_fn)
        followup = et.EmbeddingTask(priority=1, task_id="aborted:1", func=followup_fn)
        with q._state_lock:
            q._followup_tasks["aborted:1"] = followup
            q._statuses["aborted:1"] = et.TaskStatus(
                task_id="aborted:1", user_id="u1", topic="t", label="", state="pending", submitted_at=time.time(),
            )
        # Trigger _auto_start_and_enqueue when task_id is NOT in _pending_ids -> aborts & promotes followup.
        await q._auto_start_and_enqueue(task)
        await asyncio.wait_for(promoted.wait(), timeout=2.0)
        await q.stop()

    asyncio.run(scenario())


# ── H-08: Shared-seed ABA retirement race & reader guard TOCTOU ──────────────


@pytest.mark.parametrize("kb_env", ["qdrant", "local"], indirect=True)
def test_h08_aba_revert_does_not_delete_restored_v1_on_reader_exit(kb_env):
    uid = "aa" * 16
    _write(kb_env.seed / "python" / "gc.md", "# GC\nversion one body")
    assert seed_knowledge.enable_shared_seed_for_user(uid)
    indexer.save_topics({"python": {"name": "python", "icon": "", "dir": "python", "enabled": True}}, uid)

    indexer.build_topic_index("python", uid, force_rebuild=True)
    id_v1 = indexer._shared_seed_identity("python")
    col_v1 = indexer._shared_seed_collection("python", id_v1)
    cache_v1 = indexer._shared_seed_cache_dir("python", id_v1)

    facade_v1 = indexer.build_topic_index("python", uid, build_if_missing=False)
    reader_entered = threading.Event()
    allow_reader_exit = threading.Event()
    orig_as_retriever = facade_v1.seed_index.as_retriever

    def pausing_as_retriever(*args, **kwargs):
        base = orig_as_retriever(*args, **kwargs)

        class _Pausing:
            def retrieve(self, q):
                reader_entered.set()
                assert allow_reader_exit.wait(10)
                return base.retrieve(q)

        return _Pausing()

    facade_v1.seed_index.as_retriever = pausing_as_retriever  # type: ignore[method-assign]
    t = threading.Thread(target=lambda: facade_v1.as_retriever(similarity_top_k=3).retrieve("gc"))
    t.start()
    assert reader_entered.wait(5)

    # Build v2 (defers v1 retirement), then revert corpus back to v1 while v1 reader is still active!
    _write(kb_env.seed / "python" / "gc.md", "# GC\nversion two body")
    indexer.build_shared_seed_topic_index("python")
    assert col_v1 in indexer._PENDING_RETIRE_COLLECTIONS or kb_env.client is None

    _write(kb_env.seed / "python" / "gc.md", "# GC\nversion one body")
    indexer.build_shared_seed_topic_index("python")
    assert col_v1 not in indexer._PENDING_RETIRE_COLLECTIONS
    assert f"dir:{cache_v1.resolve(strict=False)}" not in indexer._PENDING_RETIRE_DIRS

    # Original v1 reader exits: restored v1 must NOT be retired/deleted!
    allow_reader_exit.set()
    t.join(5)
    assert not t.is_alive()
    assert cache_v1.is_dir()
    if kb_env.client is not None:
        assert kb_env.client.collection_exists(col_v1)


@pytest.mark.parametrize("kb_env", ["qdrant", "local"], indirect=True)
def test_h08_toctou_retired_snapshot_detected_before_prepare_query_and_reloaded(kb_env, monkeypatch):
    uid = "aa" * 16
    _write(kb_env.seed / "python" / "gc.md", "# GC\nseed v1 alpha")
    assert seed_knowledge.enable_shared_seed_for_user(uid)
    indexer.save_topics({"python": {"name": "python", "icon": "", "dir": "python", "enabled": True}}, uid)

    indexer.build_topic_index("python", uid, force_rebuild=True)

    # First build_topic_index returns v1; before retrieve enters _shared_seed_read_guard,
    # v2 is built and v1 is retired.
    orig_build = indexer.build_topic_index
    switched = False

    def racing_build(topic, user_id, **kwargs):
        nonlocal switched
        idx = orig_build(topic, user_id, **kwargs)
        if not switched:
            switched = True
            _write(kb_env.seed / "python" / "gc.md", "# GC\nseed v2 beta")
            indexer.build_shared_seed_topic_index("python")
        return idx

    monkeypatch.setattr(indexer, "build_topic_index", racing_build)

    chunks = indexer.retrieve_topic_context("python", "seed", uid, top_k=5, build_if_missing=False)
    assert any("seed v2 beta" in c for c in chunks)

    # Direct _SharedSeedOverlayRetriever.retrieve must enter guard BEFORE _prepare_query_arg.
    prepared_calls = 0
    facade_old = orig_build("python", uid, build_if_missing=False)
    col_old = facade_old.seed_collection
    dir_old = facade_old.seed_cache_dir
    with indexer._SHARED_SEED_READERS_COND:
        indexer._mark_retired_snapshot_locked(col_old)
        if dir_old is not None:
            indexer._mark_retired_snapshot_locked(f"dir:{dir_old.resolve(strict=False)}")
    retriever = facade_old.as_retriever(similarity_top_k=3)
    orig_prepare = retriever._prepare_query_arg

    def spy_prepare(q):
        nonlocal prepared_calls
        prepared_calls += 1
        return orig_prepare(q)

    retriever._prepare_query_arg = spy_prepare  # type: ignore[method-assign]
    with pytest.raises(indexer._SharedSeedSnapshotRetired):
        retriever.retrieve("seed")
    assert prepared_calls == 0


# ── H-10: Qdrant 0-node sources with non-empty file manifests ─────────────────


@pytest.mark.parametrize("kb_env", ["qdrant"], indirect=True)
def test_h10_qdrant_zero_node_resume_and_topic_do_not_crash_or_loop(kb_env, monkeypatch):
    uid = "u-h10"
    resume_dir = settings.user_resume_path(uid)
    resume_dir.mkdir(parents=True, exist_ok=True)
    # Create a file whose extension is read but yields 0 nodes (scan-only PDF simulation).
    (resume_dir / "scan_only.pdf").write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(indexer, "_load_bounded_pdf_docs", lambda *_a, **_kw: [])

    assert indexer.retrieve_resume_chunks("experience", uid, top_k=3) == []
    resume_cache = settings.user_index_cache_path(uid) / indexer._RESUME_INDEX_ID
    assert (resume_cache / indexer._EMPTY_NODES_MARKER).is_file()
    assert indexer._load_manifest(resume_cache) != {}

    # Subsequent calls after cache clear still return [] cleanly without re-parsing/404.
    indexer.clear_index_cache()
    calls = 0

    def counting_pdf(*_a, **_kw):
        nonlocal calls
        calls += 1
        return []

    monkeypatch.setattr(indexer, "_load_bounded_pdf_docs", counting_pdf)
    assert indexer.retrieve_resume_chunks("experience", uid, top_k=3) == []
    assert calls == 0

    # Zero-node topic (whitespace-only .md file) in Qdrant mode:
    topic_dir = settings.user_knowledge_path(uid) / "blank_topic"
    _write(topic_dir / "empty.md", "   \n\n  ")
    indexer.save_topics({"blank_topic": {"name": "Blank", "dir": "blank_topic", "enabled": True}}, uid)

    indexer.build_topic_index("blank_topic", uid, force_rebuild=True)
    topic_cache = settings.user_index_cache_path(uid) / "blank_topic"
    assert (topic_cache / indexer._EMPTY_NODES_MARKER).is_file()
    assert indexer.topic_index_exists("blank_topic", uid) is True
    indexer.clear_index_cache()
    assert indexer.retrieve_topic_context("blank_topic", "anything", uid, build_if_missing=False) == []

    # Incremental update adding real content unlinks _empty_nodes; deleting it back restores _empty_nodes.
    _write(topic_dir / "real.md", "# Real\nsome actual prose content")
    indexer.build_topic_index("blank_topic", uid, force_rebuild=True)
    assert not (topic_cache / indexer._EMPTY_NODES_MARKER).exists()
    assert indexer.retrieve_topic_context("blank_topic", "prose", uid, build_if_missing=False)

    (topic_dir / "real.md").unlink()
    indexer.build_topic_index("blank_topic", uid, force_rebuild=True)
    assert (topic_cache / indexer._EMPTY_NODES_MARKER).is_file()
    assert indexer.topic_index_exists("blank_topic", uid) is True

    # _record_floating_source and _invalidate_index unlink _empty_nodes.
    indexer._record_floating_source(topic_cache, "auto_evolution", "自动沉淀.md")
    assert not (topic_cache / indexer._EMPTY_NODES_MARKER).exists()
    indexer._mark_empty_nodes(topic_cache)
    assert (topic_cache / indexer._EMPTY_NODES_MARKER).is_file()
    indexer.invalidate_topic_index("blank_topic", uid)
    assert not (topic_cache / indexer._EMPTY_NODES_MARKER).exists()


# ── M-06: Writer-waiter tracking in _acquire_index_lock ───────────────────────


def test_m06_waiting_writer_fails_waiting_and_new_readers_fast():
    lock = threading.RLock()
    reader1_held = threading.Event()
    release_reader1 = threading.Event()
    reader2_waiting = threading.Event()
    reader2_result: list[str] = []
    writer_entered = threading.Event()

    def reader1():
        with indexer._acquire_index_lock(lock, blocking=False, busy_msg="busy"):
            reader1_held.set()
            assert release_reader1.wait(5)

    def reader2():
        assert reader1_held.wait(5)
        reader2_waiting.set()
        t0 = time.perf_counter()
        try:
            with indexer._acquire_index_lock(lock, blocking=False, busy_msg="busy"):
                reader2_result.append("acquired")
        except indexer.IndexBusy:
            reader2_result.append(f"busy:{time.perf_counter() - t0:.3f}")

    def writer():
        assert reader2_waiting.wait(5)
        time.sleep(0.05)
        with indexer._acquire_index_lock(lock, blocking=True, busy_msg="busy"):
            writer_entered.set()

    t_r1 = threading.Thread(target=reader1)
    t_r2 = threading.Thread(target=reader2)
    t_w = threading.Thread(target=writer)
    t_r1.start()
    t_r2.start()
    t_w.start()

    # Reader 2 must fail fast as soon as Writer registers in _writer_lock_waiters,
    # well before Reader 1 releases or the 15s timeout elapses.
    t_r2.join(timeout=2.0)
    assert not t_r2.is_alive()
    assert reader2_result and reader2_result[0].startswith("busy:")
    elapsed = float(reader2_result[0].split(":")[1])
    assert elapsed < 1.0

    # A new reader arriving while writer is waiting also fails immediately.
    with (
        pytest.raises(indexer.IndexBusy),
        indexer._acquire_index_lock(lock, blocking=False, busy_msg="busy"),
    ):
        pass

    release_reader1.set()
    t_r1.join(5)
    t_w.join(5)
    assert writer_entered.is_set()


# ── H-09 & M-07: QdrantVectorStore backup replay & RWLock ────────────────────


def test_h09_self_heal_merges_existing_backup_preserves_incoming_and_replays_after_restart(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    qclient = QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store_mod, "QdrantClient", lambda **_kw: qclient)

    store = QdrantVectorStore(url="http://unused", api_key=None, collection_name="h09_mem")
    assert isinstance(store._lock, type(threading.RLock()))

    # Seed two 2-dim points for user-a and user-b.
    rec_a = MemoryRecord(
        content="keep me even if incoming", chunk_type="insight", topic="go", session_id="s1",
        embedding=np.array([1.0, 0.0], dtype=np.float32), created_at="2026-12-01T00:00:00+00:00",
        metadata={}, embedding_space="old-2d",
    )
    rec_b = MemoryRecord(
        content="user b stranded", chunk_type="insight", topic="db", session_id="s2",
        embedding=np.array([0.0, 1.0], dtype=np.float32), created_at="2026-12-01T00:00:00+00:00",
        metadata={}, embedding_space="old-2d",
    )
    store.add("user-a", [rec_a])
    store.add("user-b", [rec_b])

    # Simulate an old crashed backup already on disk for a third record.
    extra_pid = qdrant_store_mod.make_point_id("user-c", "s0", "insight", "prior backup point")
    backup_path = store._self_heal_backup_path()
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path.write_text(
        json.dumps({
            "collection": "h09_mem",
            "old_dim": 2,
            "new_dim": 4,
            "points": [{
                "id": extra_pid,
                "payload": {
                    "user_id": "user-c",
                    "chunk_type": "insight",
                    "topic": "redis",
                    "session_id": "s0",
                    "content": "prior backup point",
                    "created_at": "2026-11-30T00:00:00+00:00",
                    EMBEDDING_SPACE_KEY: "stale-space",
                },
            }],
        }),
        encoding="utf-8",
    )
    store._has_pending_backup = True

    # Fail during self-heal upsert with incoming record matching rec_a's ID:
    # _reembed_needed must be set BEFORE upsert fails, and backup must contain ALL 3 points
    # (rec_a not excluded, extra_pid merged from prior backup).
    real_upsert = qclient.upsert
    monkeypatch.setattr(qclient, "upsert", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("upsert failed")))

    with pytest.raises(OSError, match="upsert failed"):
        store.add("user-a", [MemoryRecord(
            content="keep me even if incoming", chunk_type="insight", topic="go", session_id="s1",
            embedding=np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32), created_at="2026-12-02T00:00:00+00:00",
            metadata={}, embedding_space="new-4d",
        )])

    assert store.consume_reembed_needed() is True
    assert backup_path.is_file()
    saved = json.loads(backup_path.read_text(encoding="utf-8"))
    saved_contents = {p["payload"]["content"] for p in saved["points"]}
    assert saved_contents == {"keep me even if incoming", "user b stranded", "prior backup point"}
    assert all(EMBEDDING_SPACE_KEY not in p["payload"] for p in saved["points"])

    # Simulate process restart with restored Qdrant client: a new store replays the backup
    # cleanly on first stale query (or add), marks _reembed_needed, and removes backup file.
    monkeypatch.setattr(qclient, "upsert", real_upsert)
    restarted = QdrantVectorStore(url="http://unused", api_key=None, collection_name="h09_mem")
    assert restarted._has_pending_backup is True
    stale_users = restarted.users_with_stale_records("new-4d")
    assert set(stale_users) == {"user-a", "user-b", "user-c"}
    assert restarted.consume_reembed_needed() is True
    assert not backup_path.exists()
    assert restarted._has_pending_backup is False


def test_m07_qdrant_rwlock_concurrent_shared_and_exclusive_exclusion(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    qclient = QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store_mod, "QdrantClient", lambda **_kw: qclient)
    store = QdrantVectorStore(url="http://unused", api_key=None, collection_name="m07_rw")

    entered = threading.Barrier(2, timeout=3.0)
    errors: list[BaseException] = []

    def reader():
        try:
            with store._rwlock.shared():
                entered.wait()
        except (threading.BrokenBarrierError, RuntimeError) as exc:
            errors.append(exc)

    t1 = threading.Thread(target=reader)
    t2 = threading.Thread(target=reader)
    t1.start()
    t2.start()
    t1.join(5)
    t2.join(5)
    assert errors == []

    # Exclusive blocks shared until released, and supports re-entrant exclusive/shared on same thread.
    with store._rwlock.exclusive():
        with store._rwlock.shared(), store._rwlock.exclusive():
            pass
        reader_done = threading.Event()
        reader_started = threading.Event()

        def delayed_reader():
            reader_started.set()
            with store._rwlock.shared():
                reader_done.set()

        t_r = threading.Thread(target=delayed_reader)
        t_r.start()
        assert reader_started.wait(2)
        time.sleep(0.05)
        assert not reader_done.is_set()
    assert reader_done.wait(2)
    t_r.join(5)


# ── M-13 (numpy) & L-02 (hybrid_retrieval) ───────────────────────────────────


def test_m13_numpy_delete_and_cleanup_use_write_tx_and_reset_stale_tx(isolated_db):
    store = NumpyVectorStore()
    store.add("u-m13", [
        MemoryRecord(
            content="first", chunk_type="insight", topic="py", session_id="s1",
            embedding=np.array([1.0, 0.0], dtype=np.float32), created_at="2026-12-01T00:00:00+00:00",
        ),
        MemoryRecord(
            content="second", chunk_type="weak_point", topic="py", session_id="s1",
            embedding=np.array([0.0, 1.0], dtype=np.float32), created_at="2026-12-02T00:00:00+00:00",
        ),
    ])

    # Leave a dangling transaction on the thread-local connection; write_tx resets & commits cleanly.
    conn = database.get_db()
    conn.execute("BEGIN")
    assert conn.in_transaction
    store.delete_by_type("u-m13", "insight")
    assert not conn.in_transaction
    assert store.count("u-m13") == 1

    store.add("u-m13", [
        MemoryRecord(
            content="third", chunk_type="weak_point", topic="py", session_id="s2",
            embedding=np.array([0.5, 0.5], dtype=np.float32), created_at="2026-12-03T00:00:00+00:00",
        ),
    ])
    conn.execute("BEGIN")
    store.cleanup_oldest("u-m13", 1)
    assert not conn.in_transaction
    assert store.count("u-m13") == 1


def test_l02_zero_chunk_overlay_masks_seed_and_excluded_filtered_before_bm25_caps(
    tmp_path, monkeypatch,
):
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)
    monkeypatch.setattr(settings, "base_dir", tmp_path)

    seed = tmp_path / "data" / "knowledge" / "python"
    _write(seed / "masked.md", "# Masked\n\nSecretSeedTokenAlpha should stay hidden.")
    _write(seed / "visible.md", "# Visible\n\nPublicSeedTokenBeta stays searchable.")
    _write(tmp_path / "data" / "topics.json", json.dumps({"python": {"name": "Python", "dir": "python"}}))

    uid = "u-l02"
    assert seed_knowledge.enable_shared_seed_for_user(uid)
    indexer.save_topics({"python": {"name": "Python", "dir": "python", "enabled": True}}, uid)

    # Create a 0-chunk (whitespace-only) overlay file matching masked.md!
    ov_file = seed_knowledge.ensure_user_overlay_file(uid, "python", "masked.md")
    ov_file.write_text("   \n\n  ", encoding="utf-8")

    idx, _corpus, reason = hybrid_retrieval.load_topic_lexical_index("python", uid)
    assert reason is None
    assert idx is not None
    assert "masked.md" in idx.overlay.relpaths
    assert idx.search("SecretSeedTokenAlpha", top_k=5, min_score=0.0) == []
    hits = idx.search("PublicSeedTokenBeta", top_k=5, min_score=0.0)
    assert len(hits) == 1

    # Excluded filtering happens BEFORE enforcing MAX_BM25_CHUNKS / MAX_BM25_TEXT_CHARS.
    monkeypatch.setattr(hybrid_retrieval, "MAX_BM25_CHUNKS", 2)
    monkeypatch.setattr(hybrid_retrieval, "MAX_BM25_TEXT_CHARS", 50)
    seed_texts = ["a" * 30, "b" * 30, "keep"]
    seed_entry = hybrid_retrieval._SeedLexicalEntry(
        bm25=BM25(seed_texts),
        chunks=tuple(
            indexer.ChunkWithMeta(content=t, score=0.0, source_file=f"f{i}.md", header_path="", node_id=f"k{i}")
            for i, t in enumerate(seed_texts)
        ),
        chunk_keys=("k0", "k1", "k2"),
        relpaths=("f0.md", "f1.md", "f2.md"),
        text_chars=sum(len(t) for t in seed_texts),
        utf8_bytes=64,
    )
    view, _view_corpus, cap_reason = hybrid_retrieval._build_shared_view(
        seed_entry,
        hybrid_retrieval._EMPTY_OVERLAY,
        {"f0.md", "f1.md"},
        uid,
        "python",
        "rev-1",
    )
    assert cap_reason is None
    assert view is not None
    assert view.text_chars == 4
    assert view.excluded_seed_indices == frozenset({0, 1})
    hybrid_retrieval.clear_topic_lexical_cache(reset_stats=True)
