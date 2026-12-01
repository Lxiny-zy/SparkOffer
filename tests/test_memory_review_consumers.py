"""Check what actual consumers see, not just the profile review flag."""

import asyncio
import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import assistant, memory, memory_dreaming, qa_arena, vector_memory
from backend.auth import get_current_user
from backend.routers.profile import router
from backend.spaced_repetition import get_due_reviews
from backend.storage import database, sessions
from backend.vector_store.numpy_store import NumpyVectorStore


class Reply:
    def __init__(self, result):
        self.result, self.messages = result, []

    async def ainvoke(self, messages):
        self.messages.append(messages)
        return SimpleNamespace(content=json.dumps(self.result))


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(memory.settings, "base_dir", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "sessions.db")
    monkeypatch.setattr(database, "_local", threading.local())
    database.init_all_tables()

    def batch(texts):
        return [np.asarray([0.5, 0.5], dtype=np.float32) for _ in texts]

    async def embed(_text): return batch([_text])[0]
    async def embed_batch(texts): return batch(texts)

    store = NumpyVectorStore()
    monkeypatch.setattr(vector_memory, "get_vector_store", lambda: store)
    monkeypatch.setattr(vector_memory, "get_embedding", lambda: SimpleNamespace(get_text_embedding_batch=batch, text_cache_identity="fake-space"))
    monkeypatch.setattr(vector_memory, "_embed", embed)
    monkeypatch.setattr(vector_memory, "_embed_batch", embed_batch)
    async def embed_with_space(_text): return batch([_text])[0], "fake-space"
    async def embed_batch_with_space(texts): return [(v, "fake-space") for v in batch(texts)]
    monkeypatch.setattr(vector_memory, "_embed_with_space", embed_with_space)
    monkeypatch.setattr(vector_memory, "_embed_batch_with_space", embed_batch_with_space)
    yield
    database.get_db().close()


def test_profile_extractor_and_detail_tools_do_not_reassert_review_history(sandbox, monkeypatch):
    with memory.profile_transaction("one") as profile:
        profile["stats"]["total_sessions"] = 3
        profile["weak_points"] = [
            {"point": "current issue", "topic": "python", "evidence": [{"point": "old wording"}]},
            {"point": "rejected label", "review_status": "disputed", "improved": True},
            {"point": "legitimate progress", "improved": True},
        ]
        profile["topic_memories"] = {"python": {"reviews": {"old-id": {"note": "private audit note"}}}}
    extraction = Reply({})
    async def skip_merge(**kwargs): return True
    monkeypatch.setattr(memory, "get_langchain_llm", lambda: extraction)
    monkeypatch.setattr(memory, "llm_update_profile", skip_merge)
    asyncio.run(memory.update_profile_after_interview("resume", None, [], "one"))
    prompt = extraction.messages[0][-1].content
    assert "current issue" in prompt
    assert all(text not in prompt for text in ("old wording", "rejected label", "private audit note", "legitimate progress"))
    for tool in ("get_weak_points_detail", "get_full_profile"):
        data = asyncio.run(assistant._execute_tool(tool, {"include_improved": True}, "one"))["data"]
        assert "rejected label" not in data and "legitimate progress" in data
    # Filtering a model/tool view is not deletion of evidence visible to the user.
    assert memory.get_profile("one")["weak_points"][1]["point"] == "rejected label"


def test_user_corrections_survive_merge_renaming_reindexing_and_reconsolidation(sandbox, monkeypatch):
    uid, topic = "alice", "python"
    old, current = "Misidentifies lock ownership", "Confuses shared and exclusive lock ownership"
    keep = "Independent scheduler observation"
    quote = "I acquire the same kind of lock for reading and writing."
    original_claim = "Repeated answers confuse shared and exclusive locks."
    rephrased = "The candidate does not yet distinguish lock modes."
    def draft(claim):
        return Reply({"items": [{"claim": claim, "category": "recurring_gap", "evidence": [
            {"session_id": sid, "question_id": 1, "quote": quote} for sid in ("first", "second")]}]})
    def session(sid):
        sessions.create_session(sid, "topic_drill", topic, questions=[{"id": 1, "question": "When is a write lock needed?"}], user_id=uid)
        assert sessions.save_drill_answers(sid, [{"question_id": 1, "answer": quote}], user_id=uid)
        assert sessions.save_review(sid, "review", [{"question_id": 1, "score": 4}], user_id=uid)
    for owner in (uid, "bob"):
        with memory.profile_transaction(owner) as profile:
            profile["weak_points"] = [{"point": old, "topic": topic}, {"point": keep, "topic": topic}]
        vector_memory.rebuild_index_from_profile(owner)

    original_id = memory.get_profile(uid)["weak_points"][0]["id"]
    model = Reply({"weak_point_ops": [{"action": "UPDATE", "index": 0, "new_point": current}],
                   "strong_point_ops": [], "improvements": []})
    monkeypatch.setattr(memory, "get_langchain_llm", lambda: model)
    asyncio.run(memory.llm_update_profile("topic_drill", topic, [{"point": current, "topic": topic}], [], {}, {},
                                          uid, operation_id="session-sync:rename:profile"))
    renamed = memory.get_profile(uid)["weak_points"][0]
    assert (renamed["id"], renamed["point"]) == (original_id, current)
    session("first")
    session("second")
    assert asyncio.run(memory_dreaming.consolidate_topic_memory(uid, topic, llm=draft(original_claim)))["items"] == 1
    dream_id = memory.get_profile(uid)["topic_memories"][topic]["items"][0]["id"]
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: uid
    client = TestClient(app)
    point_url = f"/api/profile/weak-points/{original_id}/review"
    assert client.post(point_url, json={"disputed": True, "expected_point": current}).status_code == 200
    assert client.post(f"/api/profile/topic-memories/{topic}/{dream_id}/review", json={
        "status": "disputed", "expected_claim": original_claim}).status_code == 200
    session("third")  # a different source window; model rephrases the disputed claim
    asyncio.run(memory_dreaming.consolidate_topic_memory(uid, topic, llm=draft(rephrased)))

    def verify_consumers():
        result = asyncio.run(assistant._execute_tool("search_knowledge_memory", {"query": "locking"}, uid))["data"]
        context = asyncio.run(qa_arena._build_memory_context("locking", uid))
        for text in (result, context):
            assert keep in text  # not a blanket empty search/fallback
            assert old not in text and current not in text
        drill_context = memory.get_topic_context_for_drill(topic, uid)
        assert drill_context["weak_points"] == [keep]
        assert rephrased not in str(drill_context) and original_claim not in str(drill_context)
        assert original_id not in {row["id"] for row in get_due_reviews(uid, topic)}
        assert old in asyncio.run(qa_arena._build_memory_context("locking", "bob"))

    verify_consumers()  # real SQLite still contains the pre-rename vector
    vector_memory.rebuild_index_from_profile(uid)
    verify_consumers()
    assert client.post(point_url, json={"disputed": False, "expected_point": current}).status_code == 200
    vector_memory.rebuild_index_from_profile(uid)
    assert current in asyncio.run(qa_arena._build_memory_context("locking", uid))
    assert memory_dreaming.render_topic_dream_memory(memory.get_profile(uid), topic) == []  # independent review
