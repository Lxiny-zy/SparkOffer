"""Offline regression suite for w1-indexer-embed fixes.

Covers R1-07, R1-15, R1-18, KB-03 structural masking, MIG-08, MIG-09,
REL-05, EV-11, and EV-12 without live LLM or Embedding API calls.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest
from llama_index.core.embeddings import MockEmbedding

import scripts.warmup_index as warmup_script
from backend import (
    channel_manager as cm,
)
from backend import (
    embedding_tasks,
    indexer,
    seed_knowledge,
)
from backend import (
    llm_provider as provider,
)
from backend.config import settings
from backend.storage import database, index_build_logs

USER_A = "11" * 16
USER_B = "22" * 16


def _write(path, text: str) -> None:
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

    model = MockEmbedding(embed_dim=8)
    embedded: list[str] = []

    def embed(self, texts, *args, **kwargs):
        embedded.extend(texts)
        return [[0.5] * self.embed_dim for _ in texts]

    monkeypatch.setattr(type(model), "get_text_embedding_batch", embed)
    monkeypatch.setattr(indexer.LlamaSettings, "_embed_model", model)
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


def _init_shared_user(uid: str, topics: list[str]) -> None:
    assert seed_knowledge.enable_shared_seed_for_user(uid)
    indexer.save_topics(
        {key: {"name": key, "icon": "", "dir": key, "enabled": True} for key in topics},
        uid,
    )


# ── R1-18 & KB-03 structural masking ─────────────────────────────────────────


@pytest.mark.parametrize("isolated_env", ["qdrant", "local"], indirect=True)
def test_structural_masking_hides_seed_without_tombstone_file(isolated_env):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nseed old gc text")
    _write(isolated_env.seed / "python" / "async.md", "# Async\nseed asyncio text")
    _init_shared_user(USER_A, ["python"])

    # Direct overlay write WITHOUT calling ensure_user_overlay_file / tombstone write
    overlay_gc = seed_knowledge.user_overlay_topic_dir(USER_A, "python") / "gc.md"
    _write(overlay_gc, "# GC\ntenant replacement gc text")
    assert seed_knowledge.user_seed_tombstones(USER_A, "python") == set()

    facade = indexer.build_topic_index("python", USER_A, force_rebuild=True)
    hits = [n.get_content() for n in facade.as_retriever(similarity_top_k=10).retrieve("gc")]
    assert any("tenant replacement gc text" in h for h in hits)
    assert not any("seed old gc text" in h for h in hits)
    assert any("seed asyncio text" in h for h in hits)

    corpus = "\n".join(c.content for c in indexer.load_topic_corpus("python", USER_A))
    assert "tenant replacement gc text" in corpus
    assert "seed old gc text" not in corpus
    assert "seed asyncio text" in corpus
    assert indexer.topic_chunk_count("python", USER_A) == 2


@pytest.mark.parametrize("isolated_env", ["qdrant", "local"], indirect=True)
def test_zero_overlay_shared_user_ready_and_retrieves_once_seed_is_built(isolated_env):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\ngenerational collector")
    _init_shared_user(USER_A, ["python"])

    assert not indexer.topic_index_exists("python", USER_A)

    indexer.build_shared_seed_topic_index("python")
    assert indexer.topic_index_exists("python", USER_A)
    assert indexer.topic_chunk_count("python", USER_A) >= 1

    isolated_env.embedded.clear()
    chunks = indexer.retrieve_topic_context_with_scores(
        "python", "gc", USER_A, top_k=5, build_if_missing=False,
    )
    assert isolated_env.embedded == []
    assert any("generational collector" in c.content for c in chunks)


def test_missing_shared_seed_auto_enqueues_on_first_check_and_warmup(isolated_env, monkeypatch):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nseed body")
    _write(
        isolated_env.root / "data" / "topics.json",
        json.dumps({"python": {"name": "Python", "dir": "python", "enabled": True}}),
    )
    _init_shared_user(USER_A, ["python"])

    enqueued: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        embedding_tasks,
        "schedule_shared_seed_build",
        lambda dir_name, force=False: enqueued.append((dir_name, force)) or True,
    )

    assert not indexer.topic_index_exists("python", USER_A)
    assert enqueued == [("python", False)]

    enqueued.clear()
    asyncio.run(indexer.warmup_user_indices(USER_A))
    assert ("python", False) in enqueued


def test_schedule_shared_seed_build_dedup_and_execution(isolated_env, monkeypatch):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nseed body")

    async def scenario():
        queue = embedding_tasks.EmbeddingTaskQueue(max_workers=1, max_queue_size=10)
        monkeypatch.setattr(embedding_tasks, "_task_queue", queue)
        await queue.start()
        try:
            assert embedding_tasks.schedule_shared_seed_build("python") is True
            # Deduplicated while pending/running
            assert embedding_tasks.schedule_shared_seed_build("python") is False
            for _ in range(100):
                st = queue.get_status("shared_seed:python")
                if st and st.state == "completed":
                    break
                await asyncio.sleep(0.02)
            st = queue.get_status("shared_seed:python")
            assert st is not None and st.state == "completed"
            assert indexer.shared_seed_index_exists("python")
        finally:
            await queue.stop()

    asyncio.run(scenario())


# ── R1-07 & EV-12: 429 handling, Retry-After, AIMD, batch staging ────────────


def test_background_429_does_not_cooldown_channel_and_keeps_query_live(monkeypatch):
    manager = cm.ChannelManager()
    monkeypatch.setattr(cm, "_manager", manager)
    for key in ("_embedding_instance", "_embedding_index_instance"):
        monkeypatch.setattr(provider, key, None)

    calls: list[tuple[str, list[str]]] = []
    index_attempts = 0

    def respond(req):
        nonlocal index_attempts
        body = json.loads(req.content)
        inputs = body["input"]
        calls.append((req.url.host, inputs))
        if inputs == ["bg-1", "bg-2"]:
            index_attempts += 1
            if index_attempts <= 2:
                return httpx.Response(
                    429,
                    headers={"Retry-After": "0.01"},
                    json={"error": {"message": "rate limit"}},
                )
        rows = [{"object": "embedding", "index": i, "embedding": [0.2, 0.8]} for i, _ in enumerate(inputs)]
        return httpx.Response(200, json={"model": "m", "object": "list", "data": rows})

    transport = httpx.MockTransport(respond)
    with httpx.Client(transport=transport) as sync_client:
        async_client = httpx.AsyncClient(transport=transport)
        monkeypatch.setattr(provider, "_build_http_clients", lambda *a, **kw: (sync_client, async_client))
        try:
            manager.load_channels("embedding", [{
                "id": "primary",
                "name": "primary-ch",
                "backend": "api",
                "api_model": "m",
                "api_base": "https://primary.invalid/v1",
                "keys": ["k1"],
                "vector_space": "v1",
                "expected_dimensions": 2,
            }])
            idx_model = provider.get_embedding_for_index()
            qry_model = provider.get_embedding()

            out = idx_model.get_text_embedding_batch(["bg-1", "bg-2"])
            assert out == [[0.2, 0.8], [0.2, 0.8]]
            assert index_attempts == 3

            health = cm.get_health("embedding")[0]
            assert health["healthy"] is True
            assert health["error_count"] == 0
            assert health["cooldown_until"] is None

            # Interactive query remains live on the exact same channel.
            assert qry_model.get_query_embedding("hello") == [0.2, 0.8]
        finally:
            asyncio.run(async_client.aclose())


def test_retry_after_parser_and_aimd_stepdown(isolated_env, monkeypatch):
    from llama_index.core.schema import TextNode

    from backend.embedding_router import extract_retry_after

    class Fake429(Exception):
        def __init__(self, headers):
            self.status_code = 429
            self.response = type("Resp", (), {"status_code": 429, "headers": headers})()

    assert extract_retry_after(Fake429({"Retry-After": "2.5"})) == 2.5
    assert extract_retry_after(Fake429({"Retry-After": "999"})) == 30.0
    future_dt = datetime.now(timezone.utc) + timedelta(seconds=5)
    parsed_dt = extract_retry_after(Fake429({"Retry-After": format_datetime(future_dt)}))
    assert parsed_dt is not None and 0.0 <= parsed_dt <= 6.0

    monkeypatch.setattr(indexer, "_EMBED_BATCH_SIZE", 1)
    monkeypatch.setattr(indexer, "_EMBED_NUM_WORKERS", 2)
    monkeypatch.setattr(settings, "embedding_concurrency", 4)
    monkeypatch.setattr(settings, "embedding_background_concurrency", 2)
    monkeypatch.setattr(settings, "embedding_channel_concurrency", 4)
    monkeypatch.setattr(settings, "embedding_user_concurrency", 4)

    barrier = threading.Barrier(2, timeout=2.0)
    lock = threading.Lock()
    active = 0
    peaks_after_429: list[int] = []
    hit_429 = False

    class AimdEmbedder:
        api_base = "https://aimd.invalid/v1"

        def get_text_embedding_batch(self, texts):
            nonlocal active, hit_429
            with lock:
                active += 1
                cur = active
            try:
                if not hit_429:
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        pass
                    with lock:
                        if not hit_429:
                            hit_429 = True
                            raise Fake429({"Retry-After": "0.02"})
                else:
                    time.sleep(0.01)
                    with lock:
                        peaks_after_429.append(cur)
                return [[float(t)] for t in texts]
            finally:
                with lock:
                    active -= 1

    nodes = [TextNode(text=str(i)) for i in range(4)]
    indexer._embed_nodes_with_progress(nodes, AimdEmbedder(), stage_dir=isolated_env.root / "stage")
    assert [n.embedding for n in nodes] == [[0.0], [1.0], [2.0], [3.0]]
    # Right after the 429, AIMD stepped down active concurrency to 1.
    assert peaks_after_429 and peaks_after_429[0] == 1


def test_batch_staging_reuses_completed_batches_across_retry(isolated_env, monkeypatch):
    from llama_index.core.schema import TextNode

    monkeypatch.setattr(indexer, "_EMBED_BATCH_SIZE", 2)
    monkeypatch.setattr(indexer, "_EMBED_NUM_WORKERS", 1)

    requested: list[list[str]] = []
    fail_second = True

    class PartialFailureModel:
        api_base = "https://stage.invalid/v1"
        text_cache_identity = "stage-fp-1"

        def get_text_embedding_batch(self, texts):
            requested.append(list(texts))
            if fail_second and texts == ["c", "d"]:
                raise RuntimeError("transient outage on batch 2")
            return [[float(ord(t[0]))] for t in texts]

    nodes = [TextNode(text=ch) for ch in ("a", "b", "c", "d")]
    stage_dir = isolated_env.root / "data" / "cache_one"

    with pytest.raises(RuntimeError, match="transient outage"):
        indexer._embed_nodes_with_progress(nodes, PartialFailureModel(), stage_dir=stage_dir)
    assert all(n.embedding is None for n in nodes)
    assert requested == [["a", "b"], ["c", "d"]]

    requested.clear()
    fail_second = False
    indexer._embed_nodes_with_progress(nodes, PartialFailureModel(), stage_dir=stage_dir)
    # Only the previously failed batch was re-requested.
    assert requested == [["c", "d"]]
    assert [n.embedding for n in nodes] == [[97.0], [98.0], [99.0], [100.0]]


# ── R1-15: Narrowed exceptions + logging in topic_index_exists ───────────────


def test_topic_index_exists_logs_warning_on_qdrant_error(isolated_env, monkeypatch, caplog):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nseed")
    _init_shared_user(USER_A, ["python"])

    class BrokenQdrant:
        def collection_exists(self, _name):
            raise OSError("qdrant connection refused")

    monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: True)
    monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: BrokenQdrant())

    with caplog.at_level(logging.WARNING, logger="uvicorn"):
        assert indexer.topic_index_exists("python", USER_A) is False
    assert any("topic_index_exists" in rec.message and "python" in rec.message for rec in caplog.records)


# ── MIG-08 / REL-05: build_shared_seed_topic_index & warmup_index ────────────


@pytest.mark.parametrize("isolated_env", ["qdrant", "local"], indirect=True)
def test_build_shared_seed_topic_index_and_force_repair(isolated_env):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\ngarbage collection")
    _write(isolated_env.seed / "python" / "gil.md", "# GIL\nglobal interpreter lock")

    indexer.build_shared_seed_topic_index("python")
    assert indexer.shared_seed_index_exists("python")

    seed_identity = indexer._shared_seed_identity("python")
    if isolated_env.client is not None:
        col = indexer._shared_seed_collection("python", seed_identity)
        before_count = isolated_env.client.count(col).count
        assert before_count >= 2
        # Simulate damaged Qdrant collection (delete all points while leaving fingerprint).
        from qdrant_client import models as qm
        isolated_env.client.delete(
            col,
            points_selector=qm.FilterSelector(filter=qm.Filter(must=[])),
            wait=True,
        )
        assert isolated_env.client.count(col).count == 0
        indexer.build_shared_seed_topic_index("python", force=True)
        assert isolated_env.client.count(col).count == before_count
    else:
        seed_cache = indexer._shared_seed_cache_dir("python", seed_identity)
        (seed_cache / "docstore.json").write_text("{}", encoding="utf-8")
        repaired = indexer.build_shared_seed_topic_index("python", force=True)
        assert len(repaired.docstore.docs) >= 2


@pytest.mark.parametrize("isolated_env", ["qdrant", "local"], indirect=True)
def test_warmup_index_shared_seed_and_shared_user(isolated_env):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nwarmup seed text")
    _write(
        isolated_env.root / "data" / "topics.json",
        json.dumps({"python": {"name": "Python", "dir": "python", "enabled": True}}),
    )

    # 1. --shared-seed works with zero users in DB.
    success, skipped, failed = warmup_script.warmup_shared_seed()
    assert success == 1 and skipped == 0 and failed == []
    assert indexer.shared_seed_index_exists("python")

    # 2. Rerun is a no-op (zero embedding calls).
    isolated_env.embedded.clear()
    success2, skipped2, failed2 = warmup_script.warmup_shared_seed()
    assert success2 == 1 and skipped2 == 0 and failed2 == []
    assert isolated_env.embedded == []

    # 3. --force repairs/re-embeds.
    success3, _, _ = warmup_script.warmup_shared_seed(target_topic="python", force=True)
    assert success3 == 1 and isolated_env.embedded

    # 4. Shared user warmup reads via topic_read_files rather than skipping empty private dir.
    _init_shared_user(USER_A, ["python"])
    isolated_env.embedded.clear()
    warmup_script.warmup(user_id=USER_A, target_topic="python", force=False)
    assert indexer.topic_index_exists("python", USER_A)


# ── MIG-09: SharedSeedIndex single RAM copy in local mode ────────────────────


def test_local_mode_shares_single_shared_seed_index_across_tenants(isolated_env, monkeypatch):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\nshared local seed")
    _init_shared_user(USER_A, ["python"])
    _init_shared_user(USER_B, ["python"])

    # Pre-build persisted local seed once.
    indexer.build_shared_seed_topic_index("python")
    indexer.clear_index_cache()

    load_calls = 0
    orig_load = indexer.load_index_from_storage

    def spy_load(storage_context, **kwargs):
        nonlocal load_calls
        persist_dir = getattr(storage_context.docstore, "_persist_dir", None)
        load_calls += 1
        del persist_dir
        return orig_load(storage_context, **kwargs)

    monkeypatch.setattr(indexer, "load_index_from_storage", spy_load)

    facade_a = indexer.build_topic_index("python", USER_A, build_if_missing=True)
    facade_b = indexer.build_topic_index("python", USER_B, build_if_missing=True)

    assert isinstance(facade_a.seed_index, indexer.SharedSeedIndex)
    assert facade_a.seed_index is facade_b.seed_index
    assert load_calls == 1
    with pytest.raises(RuntimeError, match="read-only"):
        facade_a.seed_index.insert_nodes([])


# ── EV-11: index_build_logs persistence, cap, and structured logs ────────────


def test_index_build_logs_records_completed_failed_and_caps_at_500(isolated_env, monkeypatch, caplog):
    _write(isolated_env.seed / "python" / "gc.md", "# GC\ntelemetry seed content")

    with caplog.at_level(logging.INFO, logger="uvicorn"):
        indexer.build_shared_seed_topic_index("python")

    assert any(
        "Index embedding started:" in r.message and "workers=" in r.message
        for r in caplog.records
    )
    assert any(
        "Index embedding complete:" in r.message and "elapsed_ms=" in r.message
        for r in caplog.records
    )

    rows = index_build_logs.list_recent_index_builds(limit=10)
    assert len(rows) >= 1
    latest = rows[0]
    assert latest["scope"] == "seed"
    assert latest["topic"] == "python"
    assert latest["status"] == "completed"
    assert latest["chunks"] >= 1
    assert latest["batches"] >= 1
    assert latest["batch_size"] >= 1
    assert latest["workers"] >= 1
    assert latest["elapsed_ms"] >= 0.0
    assert "T" in latest["created_at"]

    # Record a failed build and verify status='failed'.
    def boom(*_args, **_kwargs):
        raise RuntimeError("embed failure sk-secret12345678")

    monkeypatch.setattr(type(isolated_env.model), "get_text_embedding_batch", boom)
    with pytest.raises(RuntimeError):
        indexer.build_shared_seed_topic_index("python", force=True)

    rows_after = index_build_logs.list_recent_index_builds(limit=5)
    assert rows_after[0]["status"] == "failed"
    assert "sk-secret12345678" not in rows_after[0]["error"]

    # Verify 500-row retention cap.
    for i in range(510):
        assert index_build_logs.record_index_build(
            scope="seed", topic=f"t-{i}", chunks=1, batches=1, batch_size=10, workers=1, elapsed_ms=1.0,
        )
    conn = database.get_db()
    count = conn.execute("SELECT COUNT(*) FROM index_build_logs").fetchone()[0]
    assert count == 500
    newest = index_build_logs.list_recent_index_builds(limit=1)[0]
    assert newest["topic"] == "t-509"


def test_effective_index_embed_workers_and_real_routed_parallel(monkeypatch):
    from backend.embedding_router import RoutedEmbedding
    from backend.embedding_space import EmbeddingSpace

    monkeypatch.setattr(indexer, "_EMBED_NUM_WORKERS", 2)
    monkeypatch.setattr(settings, "embedding_concurrency", 3)
    monkeypatch.setattr(settings, "embedding_channel_concurrency", 3)
    monkeypatch.setattr(settings, "embedding_user_concurrency", 3)
    monkeypatch.setattr(settings, "embedding_background_concurrency", 2)

    space = EmbeddingSpace.for_channel({
        "backend": "api",
        "api_model": "m",
        "api_base": "https://e.invalid/v1",
        "vector_space": "v1",
        "expected_dimensions": 8,
    })
    assert space is not None
    routed = RoutedEmbedding(space, for_index=True, batch_size=10, workers=2)
    assert indexer._index_embed_is_api(routed) is True
    assert indexer.effective_index_embed_workers(routed, batch_count=10) == 2

    monkeypatch.setattr(settings, "embedding_background_concurrency", 1)
    assert indexer.effective_index_embed_workers(routed, batch_count=10) == 1


def test_warmup_index_main_initializes_ai_config(monkeypatch):
    import sys

    from backend import ai_config

    events: list[str] = []
    monkeypatch.setattr(ai_config, "init_config", lambda: events.append("init_config"))
    monkeypatch.setattr(
        warmup_script,
        "warmup_shared_seed",
        lambda target_topic=None, force=False: events.append(f"warmup:{target_topic}:{force}") or (0, 0, []),
    )
    monkeypatch.setattr(sys, "argv", ["warmup_index", "--shared-seed", "--topic", "agent", "--force"])

    warmup_script.main()
    assert events == ["init_config", "warmup:agent:True"]
