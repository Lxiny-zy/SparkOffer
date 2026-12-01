"""Long-term memory across an embedding-model switch (bug N3, application layer).

Two same-dimension encoders with swapped axes stand in for "the owner switched
to another embedding model of the same width". Storage is real: numpy on the
conftest temp SQLite DB, qdrant on an in-process ``QdrantClient(":memory:")``.
"""
import asyncio
import inspect
import uuid

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

import backend.embedding_tasks as embedding_tasks
import backend.memory_reembed as memory_reembed
import backend.vector_memory as vm
from backend.utils import request_context
from backend.vector_store import qdrant_store as qdrant_store_module
from backend.vector_store.base import MemoryRecord
from backend.vector_store.numpy_store import NumpyVectorStore
from backend.vector_store.qdrant_store import QdrantVectorStore

AXES = {"A": {"locks": [1.0, 0.0], "trees": [0.0, 1.0]},
        "B": {"locks": [0.0, 1.0], "trees": [1.0, 0.0]}}


class Encoder:
    def __init__(self, name, calls, after_batch=None):
        self.text_cache_identity = name
        self.calls, self.after_batch = calls, after_batch

    def _vec(self, text):
        return AXES[self.text_cache_identity].get(text, [0.6, 0.8])

    def get_text_embedding(self, text):
        self.calls.append((self.text_cache_identity, request_context.get_request_id()))
        return self._vec(text)

    def get_text_embedding_batch(self, texts):
        self.calls.append((self.text_cache_identity, request_context.get_request_id()))
        vectors = [self._vec(t) for t in texts]
        if self.after_batch:
            self.after_batch()
        return vectors


class ScopedStore:
    """Real store; only the cross-user scan is limited to this test's users,
    because the numpy DB is shared by the whole test session."""

    def __init__(self, inner, users):
        self.inner, self.users = inner, users

    def users_with_stale_records(self, space):
        return [u for u in self.inner.users_with_stale_records(space) if u in self.users]

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.fixture(params=["numpy", "qdrant"])
def backend_store(request, monkeypatch):
    if request.param == "numpy":
        return NumpyVectorStore()
    client = QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store_module, "QdrantClient", lambda **_kw: client)
    return QdrantVectorStore(url="http://unused", api_key=None, collection_name="mem_reembed")


@pytest.fixture
def env(monkeypatch, backend_store):
    users = [f"u-{uuid.uuid4().hex[:12]}" for _ in range(2)]
    store = ScopedStore(backend_store, set(users))
    active, calls = ["A"], []
    state = {"after_batch": None}

    monkeypatch.setattr(vm, "get_embedding", lambda: Encoder(active[0], calls, state["after_batch"]))
    monkeypatch.setattr(vm, "get_vector_store", lambda: store)
    monkeypatch.setattr(memory_reembed, "get_vector_store", lambda: store)
    monkeypatch.setattr(vm, "_zero_vec", lambda: np.zeros(2, dtype=np.float32))
    monkeypatch.setattr(memory_reembed, "_running", False)
    monkeypatch.setattr(memory_reembed, "_rerun_requested", False)
    embedding_tasks.get_circuit_breaker().reset()
    return {"users": users, "store": store, "active": active, "calls": calls, "state": state}


async def _write(user, texts):
    for text in texts:
        await vm.index_session_memory(f"s-{text}", "demo", text, [], user, require_complete=True)


def _rows(store, user, space="__none__"):
    """All rows of the user (none is in the sentinel space)."""
    return {r.content: r for r in store.stale_records(user, space)}


@pytest.mark.asyncio
async def test_same_dimension_switch_is_not_ranked_across_spaces(env):
    user, store = env["users"][0], env["store"]
    await _write(user, ["locks", "trees"])
    assert (await vm.search_memory("locks", user, top_k=1))[0]["content"] == "locks"
    before = _rows(store, user)
    assert {r.embedding_space for r in before.values()} == {"A"}

    env["active"][0] = "B"
    # Without the space filter B's "locks" query equals A's stored "trees".
    assert await vm.search_memory("locks", user) == []

    result = await memory_reembed.reembed_stale_memories(reason="test")

    assert result["target"] == "B" and result["reembedded"] == 2 and result["failed"] == 0
    hits = await vm.search_memory("locks", user)
    assert hits[0]["content"] == "locks"
    after = _rows(store, user)
    assert store.count(user) == 2
    assert {r.embedding_space for r in after.values()} == {"B"}
    assert {k: r.created_at for k, r in after.items()} == {k: r.created_at for k, r in before.items()}
    assert {k: r.session_id for k, r in after.items()} == {k: r.session_id for k, r in before.items()}
    # Second run has nothing to do.
    again = await memory_reembed.reembed_stale_memories(reason="test")
    assert again["users"] == 0 and again["reembedded"] == 0


@pytest.mark.asyncio
async def test_weak_point_cache_from_another_space_is_a_miss(env):
    user, store = env["users"][0], env["store"]
    store.add(user, [MemoryRecord("trees", "weak_point", "demo", None,
                                  np.array([0.0, 1.0], dtype=np.float32), "2026-12-01T00:00:00",
                                  embedding_space="A")])
    env["active"][0] = "B"
    # B("locks") == A("trees"): a cross-space cache hit would report a duplicate.
    assert await vm.find_similar_weak_point("locks", [{"point": "trees"}], user) is None
    assert await vm.find_similar_weak_point("trees", [{"point": "trees"}], user) == 0


@pytest.mark.asyncio
async def test_legacy_rows_without_space_are_reembedded(env):
    user, store = env["users"][0], env["store"]
    store.add(user, [
        MemoryRecord("locks", "insight", "demo", "s1", np.array([0.3, 0.3], dtype=np.float32),
                     "2026-01-01T00:00:00", metadata={"k": "v"}),
        MemoryRecord("trees", "weak_point", "demo", None, np.array([0.3, 0.3], dtype=np.float32),
                     "2026-01-02T00:00:00", metadata={"topic": "demo"}),
    ])
    assert await vm.search_memory("locks", user) == []

    result = await memory_reembed.reembed_stale_memories(reason="test")

    assert result["reembedded"] == 2
    rows = _rows(store, user)
    assert rows["locks"].metadata == {"k": "v"} and rows["locks"].created_at == "2026-01-01T00:00:00"
    assert rows["trees"].topic == "demo" and rows["trees"].embedding_space == "A"
    assert (await vm.search_memory("locks", user))[0]["content"] == "locks"


@pytest.mark.asyncio
async def test_space_change_mid_run_stops_without_mislabelled_rows(env):
    first, second = sorted(env["users"])
    store = env["store"]
    for user in (first, second):
        store.add(user, [MemoryRecord("locks", "insight", None, "s1",
                                      np.array([0.3, 0.3], dtype=np.float32), "2026-01-01T00:00:00")])

    def switch():
        env["active"][0] = "B"

    env["state"]["after_batch"] = switch
    result = await memory_reembed.reembed_stale_memories(reason="test")

    # First user was encoded by A before the switch: stamped A. Second user's
    # batch came back from B, so nothing of it may be written under A.
    assert result["target"] == "A" and result["stopped"] == "space_changed"
    assert result["reembedded"] == 1 and result["skipped"] == 1
    assert _rows(store, first)["locks"].embedding_space == "A"
    assert _rows(store, second)["locks"].embedding_space is None
    assert store.iter_embeddings(second, "insight", embedding_space="A") == {}
    assert store.iter_embeddings(second, "insight", embedding_space="B") == {}


@pytest.mark.asyncio
async def test_breaker_open_zero_vectors_are_not_written(env, monkeypatch):
    user, store = env["users"][0], env["store"]
    store.add(user, [MemoryRecord("locks", "insight", None, "s1",
                                  np.array([0.3, 0.3], dtype=np.float32), "2026-01-01T00:00:00")])

    class OpenBreaker:
        def acquire(self):
            return None

    monkeypatch.setattr(embedding_tasks, "get_circuit_breaker", lambda: OpenBreaker())
    result = await memory_reembed.reembed_stale_memories(reason="test")

    assert result["reembedded"] == 0 and result["failed"] == 1
    row = _rows(store, user)["locks"]
    assert row.embedding_space is None
    kept = store.iter_embeddings(user, "insight")["locks"]
    assert np.allclose(kept / np.linalg.norm(kept), [0.70710678, 0.70710678])  # qdrant normalizes


@pytest.mark.asyncio
async def test_concurrent_trigger_coalesces_into_one_more_pass(env, monkeypatch):
    passes = []
    gate = asyncio.Event()

    async def fake_pass(reason):
        passes.append(reason)
        if len(passes) == 1:
            await gate.wait()
        return {"reason": reason}

    monkeypatch.setattr(memory_reembed, "_reembed_pass", fake_pass)
    running = asyncio.create_task(memory_reembed.reembed_stale_memories(reason="first"))
    await asyncio.sleep(0)
    assert await memory_reembed.reembed_stale_memories(reason="second") == {"coalesced": True}
    gate.set()
    assert await running == {"reason": "rerun"}
    assert passes == ["first", "rerun"]


@pytest.mark.asyncio
async def test_scheduled_job_runs_on_the_queue_with_request_id(env, monkeypatch):
    user, store = env["users"][0], env["store"]
    store.add(user, [MemoryRecord("locks", "insight", None, "s1",
                                  np.array([0.3, 0.3], dtype=np.float32), "2026-01-01T00:00:00")])
    queue = embedding_tasks.EmbeddingTaskQueue(max_workers=1)
    monkeypatch.setattr(embedding_tasks, "get_task_queue", lambda: queue)
    await queue.start()
    try:
        assert memory_reembed.schedule_memory_reembed("test", request_id="rid-n3") is True
        assert request_context.get_request_id() == ""  # bound only for the submit
        for _ in range(200):
            status = queue.get_status(memory_reembed.TASK_ID)
            if status.state in {"completed", "failed"}:
                break
            await asyncio.sleep(0.02)
    finally:
        await queue.stop()

    assert status.state == "completed"
    assert _rows(store, user)["locks"].embedding_space == "A"
    assert ("A", "rid-n3") in env["calls"]


def test_embedding_channel_save_schedules_reembed(monkeypatch):
    import backend.ai_config as ai_config
    import backend.llm_provider as llm_provider
    from backend.auth import require_owner
    from backend.routers import settings_router
    from backend.utils.request_middleware import RequestContextMiddleware

    scheduled = []
    monkeypatch.setattr(settings_router, "_validate_channel_section", lambda _s, _c: [])
    monkeypatch.setattr(settings_router, "log_event", lambda *_a, **_k: None)
    monkeypatch.setattr(ai_config, "save_channels", lambda _config: None)
    monkeypatch.setattr(llm_provider, "invalidate_singletons", lambda: None)
    monkeypatch.setattr(memory_reembed, "schedule_memory_reembed",
                        lambda reason, *, request_id=None: scheduled.append((reason, request_id)))

    app = FastAPI()
    app.include_router(settings_router.router)
    app.add_middleware(RequestContextMiddleware)
    app.dependency_overrides[require_owner] = lambda: "owner"
    client = TestClient(app)

    assert client.put("/api/settings/ai/channels/llm", json=[]).status_code == 200
    assert scheduled == []
    response = client.put("/api/settings/ai/channels/embedding", json=[],
                          headers={request_context.HEADER_NAME: "save-1"})
    assert response.status_code == 200
    assert scheduled == [("embedding_channels_saved", "save-1")]


def test_startup_schedules_reembed_after_queue_start():
    from backend import main

    source = inspect.getsource(main.lifespan)
    assert source.index("get_task_queue().start()") < source.index('schedule_memory_reembed("startup")')
