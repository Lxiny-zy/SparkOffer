"""Regression tests for the 2026-12-01 review (internal 2026-12-01 release review).

Each test drives the real storage/streaming code with synthetic data; only the
model / embedding producer is replaced.
"""
import asyncio
import json
import threading
import uuid

import numpy as np
import pytest

from backend.storage import database


def _owner() -> str:
    user = uuid.uuid4().hex
    conn = database.get_db()
    conn.execute(
        "INSERT INTO users(id, email, password) VALUES (?, ?, ?)",
        (user, user + "@example.invalid", "synthetic"),
    )
    conn.commit()
    return user


def _events(frames):
    return [json.loads(f[6:]) for f in frames if f.startswith("data: ")]


class _Model:
    """Stream the given tokens, then optionally fail mid-stream."""

    def __init__(self, tokens, fail=False):
        self.tokens, self.fail = tokens, fail

    async def astream(self, *args, **kwargs):
        for token in self.tokens:
            yield token
        if self.fail:
            raise RuntimeError("synthetic mid-stream drop")


def _qa_session(monkeypatch, model, *, with_reply=True):
    from backend import qa_arena
    from backend.storage import qa_sessions as store

    user = _owner()
    sid = store.create_session(user)["id"]
    store.save_message(sid, user, "user", "sample question")
    if with_reply:
        store.save_message(sid, user, "assistant", "original usable answer")

    async def no_memory(*args):
        return ""

    monkeypatch.setattr(qa_arena, "_build_memory_context", no_memory)
    monkeypatch.setattr(qa_arena, "get_langchain_llm", lambda: model)
    monkeypatch.setattr(qa_arena, "_chunk_text", lambda chunk: chunk)
    monkeypatch.setattr(qa_arena, "_chunk_reasoning", lambda chunk: "")

    async def run():
        return [f async for f in qa_arena.stream_qa_regenerate(sid, user)]

    return sid, user, store, run


@pytest.mark.parametrize("model", [_Model([]), _Model(["partial new"], fail=True)])
def test_failed_regeneration_keeps_the_previous_answer(monkeypatch, model):
    sid, user, store, run = _qa_session(monkeypatch, model)

    events = _events(asyncio.run(run()))

    assert events[-1]["type"] == "error" and "原回答已保留" in events[-1]["message"]
    assert [(m["role"], m["content"]) for m in store.load_messages(sid, user)] == [
        ("user", "sample question"), ("assistant", "original usable answer"),
    ]


def test_successful_regeneration_replaces_the_previous_answer(monkeypatch):
    sid, user, store, run = _qa_session(monkeypatch, _Model(["new ", "answer"]))

    events = _events(asyncio.run(run()))

    assert events[-1]["type"] == "done"
    assert [(m["role"], m["content"]) for m in store.load_messages(sid, user)] == [
        ("user", "sample question"), ("assistant", "new answer"),
    ]


def test_regeneration_without_previous_answer_still_saves_partial(monkeypatch):
    sid, user, store, run = _qa_session(monkeypatch, _Model(["partial"], fail=True), with_reply=False)

    asyncio.run(run())

    assert [m["content"] for m in store.load_messages(sid, user)] == ["sample question", "partial"]


def test_regeneration_after_clear_does_not_resurrect_messages(monkeypatch):
    from backend import qa_arena

    sid, user, store, _ = _qa_session(monkeypatch, None)

    class ClearingModel:
        async def astream(self, *args, **kwargs):
            store.clear_messages(sid, user)
            yield "late answer"

    monkeypatch.setattr(qa_arena, "get_langchain_llm", lambda: ClearingModel())

    async def run():
        return [f async for f in qa_arena.stream_qa_regenerate(sid, user)]

    assert _events(asyncio.run(run()))[-1]["type"] == "error"
    assert store.load_messages(sid, user) == []


def test_repeated_card_mark_before_due_is_not_a_second_review():
    from backend.storage.knowledge_cards import record_review, upsert_cards

    user = _owner()
    card = "synthetic-card"
    upsert_cards(user, "topic", "understand", [{"id": card, "title": "card"}])

    first = record_review(user_id=user, card_id=card, familiarity="known")
    again = record_review(user_id=user, card_id=card, familiarity="known")
    changed = record_review(user_id=user, card_id=card, familiarity="unknown")

    assert first["review_count"] == again["review_count"] == 1
    assert again["next_review"] == first["next_review"]
    assert changed["review_count"] == 2 and changed["familiarity"] == "unknown"


def test_zero_query_vector_returns_no_memories(monkeypatch):
    from backend import qa_arena, vector_memory as vm
    from backend.vector_store.numpy_store import NumpyVectorStore

    user = _owner()
    store = NumpyVectorStore()
    monkeypatch.setattr(vm, "get_vector_store", lambda: store)
    space = {"locks": [1.0, 0.0], "trees": [0.0, 1.0]}
    offline = [False]

    async def embed(text):
        if offline[0]:
            return np.zeros(2, dtype=np.float32), None
        return np.array(space[text], dtype=np.float32), "space-a"

    async def batch(texts):
        return [await embed(t) for t in texts]

    monkeypatch.setattr(vm, "_embed_with_space", embed)
    monkeypatch.setattr(vm, "_embed_batch_with_space", batch)

    async def run():
        for text in space:
            await vm.index_session_memory(None, "demo", text, [], user, require_complete=True)
        assert (await vm.search_memory("locks", user, top_k=1))[0]["content"] == "locks"
        offline[0] = True
        return await vm.search_memory("locks", user), await qa_arena._build_memory_context("locks", user)

    hits, context = asyncio.run(run())
    assert hits == [] and context == ""


def test_graph_cache_is_keyed_by_the_producer_that_encoded_it(monkeypatch):
    from backend import graph, indexer, llm_provider

    user = _owner()
    conn = database.get_db()
    rows = [{"question": "synthetic question"}]
    calls = []

    class Encoder:
        def __init__(self, name):
            self.text_cache_identity = name

        def get_text_embedding_batch(self, texts):
            calls.append(self.text_cache_identity)
            return [[1.0, 0.0] if self.text_cache_identity == "A" else [0.0, 1.0] for _ in texts]

    active = ["A"]
    # The global config already reads B while the bound producer is still A.
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "B")
    monkeypatch.setattr(llm_provider, "get_embedding", lambda: Encoder(active[0]))
    first = graph._get_or_compute_embeddings(conn, rows, "topic", user).tolist()
    active[0] = "B"
    second = graph._get_or_compute_embeddings(conn, rows, "topic", user).tolist()
    active[0] = "A"
    third = graph._get_or_compute_embeddings(conn, rows, "topic", user).tolist()

    assert first == third == [[1.0, 0.0]] and second == [[0.0, 1.0]]
    assert calls == ["A", "B"]


def test_cancelled_index_registration_does_not_leave_a_dead_job(monkeypatch):
    from backend import resume_index_jobs as jobs

    user = _owner()
    entered, allow, written = threading.Event(), threading.Event(), threading.Event()
    real = jobs.store.mark_build_started

    def slow(uid):
        entered.set()
        assert allow.wait(3)
        real(uid)
        written.set()

    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(jobs.store, "mark_build_started", slow)

    async def run():
        task = asyncio.create_task(jobs.start_build(user))
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            allow.set()
        assert await asyncio.to_thread(written.wait, 2)
        assert jobs.current_job(user) is None
        row = jobs.reconcile_status(user, jobs.store.get_index_row(user))
        assert row["build_status"] != jobs.store.BUILD_RUNNING

    asyncio.run(run())
