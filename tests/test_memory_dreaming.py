from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from backend import memory, memory_dreaming
from backend.memory_dreaming import (
    consolidate_topic_memory,
    render_topic_dream_memory,
    review_topic_memory,
    schedule_topic_memory_dream,
    start_memory_dream_worker,
    stop_memory_dream_worker,
    validate_dream_items,
)
from backend.storage import database
from backend.storage.sessions import (
    create_session,
    list_topic_memory_sources,
    save_drill_answers,
    save_review,
)


@pytest.fixture
def isolated_db(tmp_path):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "memory-dream.db"
    database._local.conn = None
    try:
        database.init_all_tables()
        yield database.DB_PATH
    finally:
        temp_conn = getattr(database._local, "conn", None)
        if temp_conn is not None:
            temp_conn.close()
        database.DB_PATH = original_path
        database._local.conn = original_conn


@pytest.fixture
def isolated_profile(tmp_path, monkeypatch):
    path = tmp_path / "profile.json"
    monkeypatch.setattr(memory, "_profile_path", lambda _user_id: path)
    return path


def _add_training_session(session_id, *, user_id="u1", topic="python", answer=None):
    question = "asyncio 取消任务后，线程池中的同步调用会怎样？"
    answer = answer or "协程取消后，底层线程也会立即停止执行。"
    create_session(
        session_id,
        "topic_drill",
        topic,
        questions=[{"id": 1, "question": question}],
        user_id=user_id,
    )
    assert save_drill_answers(
        session_id,
        [{"question_id": 1, "answer": answer}],
        user_id=user_id,
    )
    assert save_review(
        session_id,
        "review",
        [{"question_id": 1, "score": 3, "assessment": "取消等待不等于线程停止"}],
        user_id=user_id,
    )


def _valid_draft():
    quote = "协程取消后，底层线程也会立即停止执行。"
    return {
        "items": [{
            "category": "recurring_gap",
            "claim": "两次作答都认为协程取消会立即停止底层线程",
            "evidence": [
                {"session_id": "s1", "question_id": 1, "quote": quote},
                {"session_id": "s2", "question_id": "1", "quote": quote},
            ],
        }],
    }


def test_topic_memory_sources_are_scoped_and_join_by_question_id(isolated_db):
    _add_training_session("s1")
    _add_training_session("s2")
    _add_training_session("s3", user_id="u2")
    _add_training_session("s4", topic="java")

    rows = list_topic_memory_sources("python", user_id="u1")

    assert [row["session_id"] for row in rows] == ["s2", "s1"]
    assert all(row["evidence"][0]["question_id"] == 1 for row in rows)
    assert all("底层线程" in row["evidence"][0]["answer"] for row in rows)


def test_dream_validation_requires_exact_quotes_and_distinct_sessions():
    sources = [
        {"session_id": "s1", "evidence": [{"question_id": 1, "answer": "协程取消后底层线程仍会继续执行。"}]},
        {"session_id": "s2", "evidence": [{"question_id": 1, "answer": "协程取消后底层线程仍会继续执行。"}]},
    ]
    valid = {
        "items": [{
            "category": "recurring_gap",
            "claim": "两次训练都混淆了取消等待与线程终止",
            "evidence": [
                {"session_id": "s1", "question_id": 1, "quote": "协程取消后底层线程仍会继续执行。"},
                {"session_id": "s2", "question_id": 1, "quote": "协程取消后底层线程仍会继续执行。"},
            ],
        }],
    }
    invalid_quote = json.loads(json.dumps(valid, ensure_ascii=False))
    invalid_quote["items"][0]["evidence"][1]["quote"] = "模型编造的回答内容并未出现。"
    one_session = json.loads(json.dumps(valid, ensure_ascii=False))
    one_session["items"][0]["evidence"][1]["session_id"] = "s1"

    assert len(validate_dream_items(valid, sources)) == 1
    assert validate_dream_items(invalid_quote, sources) == []
    assert validate_dream_items(one_session, sources) == []


def test_consolidation_persists_provenance_and_user_dispute_hides_it(
    isolated_db, isolated_profile,
):
    _add_training_session("s1")
    _add_training_session("s2")
    calls = []

    class FakeLLM:
        async def ainvoke(self, _messages):
            calls.append(True)
            return SimpleNamespace(content=json.dumps(_valid_draft(), ensure_ascii=False))

    result = asyncio.run(consolidate_topic_memory("u1", "python", llm=FakeLLM()))

    assert result == {"status": "consolidated", "items": 1, "source_sessions": 2}
    unchanged = asyncio.run(consolidate_topic_memory("u1", "python", llm=FakeLLM()))
    assert unchanged == {"status": "unchanged", "items": 1}
    assert len(calls) == 1
    profile = memory.get_profile("u1")
    dream = profile["topic_memories"]["python"]
    assert dream["schema"] == "evidence-dream-v1"
    assert set(dream["source_sessions"]) == {"s1", "s2"}
    assert dream["items"][0]["evidence"][0]["quote"] == "协程取消后，底层线程也会立即停止执行。"
    rendered = render_topic_dream_memory(profile, "python")
    assert len(rendered) == 1
    assert "s1/Q1" in rendered[0] and "s2/Q1" in rendered[0]

    with memory.profile_transaction("u1") as stored:
        stored["weak_points"] = [{
            "point": "认为协程取消会立即停止底层线程",
            "topic": "python",
            "review_status": "disputed",
        }]
    assert render_topic_dream_memory(memory.get_profile("u1"), "python") == []


@pytest.mark.parametrize(
    ("status", "expected_in_context"),
    [("accepted", True), ("disputed", False)],
)
def test_review_survives_reconsolidation_and_disputes_stay_out_of_context(
    isolated_db, isolated_profile, status, expected_in_context,
):
    _add_training_session("s1")
    _add_training_session("s2")

    class FakeLLM:
        async def ainvoke(self, _messages):
            return SimpleNamespace(content=json.dumps(_valid_draft(), ensure_ascii=False))

    asyncio.run(consolidate_topic_memory("u1", "python", llm=FakeLLM()))
    original = memory.get_profile("u1")["topic_memories"]["python"]["items"][0]
    reviewed = review_topic_memory(
        "u1", "python", original["id"], status=status,
        note="已对照作答证据", expected_claim=original["claim"],
    )
    assert reviewed["review_status"] == status

    _add_training_session("s3")
    result = asyncio.run(consolidate_topic_memory("u1", "python", llm=FakeLLM()))

    assert result["status"] == "consolidated"
    profile = memory.get_profile("u1")
    refreshed = profile["topic_memories"]["python"]["items"][0]
    assert refreshed["id"] == original["id"]
    assert refreshed["review_status"] == status
    assert refreshed["user_note"] == "已对照作答证据"
    assert len(refreshed["user_reviews"]) == 1
    assert bool(render_topic_dream_memory(profile, "python")) is expected_in_context


def test_topic_memory_review_api_is_user_scoped_and_rejects_stale_claim(
    tmp_path, monkeypatch,
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.auth import get_current_user
    from backend.routers.profile import router

    monkeypatch.setattr(memory, "_profile_path", lambda user_id: tmp_path / f"{user_id}.json")
    claim = "Repeated answers confuse cancellation with stopping the worker thread."
    with memory.profile_transaction("u1") as profile:
        profile["topic_memories"] = {
            "python": {
                "items": [{
                    "id": "memory-1",
                    "claim": claim,
                    "category": "recurring_gap",
                    "evidence": [],
                }],
            },
        }

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: "u1"
    url = "/api/profile/topic-memories/python/memory-1/review"
    payload = {"status": "accepted", "note": "checked", "expected_claim": claim}
    with TestClient(app) as client:
        stale = {**payload, "expected_claim": "A stale claim"}
        assert client.post(url, json=stale).status_code == 409
        accepted = client.post(url, json=payload)
        assert accepted.status_code == 200
        assert accepted.json()["review_status"] == "accepted"

        app.dependency_overrides[get_current_user] = lambda: "u2"
        assert client.post(url, json=payload).status_code == 404


def test_consolidation_rejects_stale_sources_after_model_call(
    isolated_db, isolated_profile,
):
    _add_training_session("s1")
    _add_training_session("s2")

    class MutatingLLM:
        async def ainvoke(self, _messages):
            _add_training_session("s3")
            return SimpleNamespace(content=json.dumps(_valid_draft(), ensure_ascii=False))

    result = asyncio.run(consolidate_topic_memory("u1", "python", llm=MutatingLLM()))

    assert result == {"status": "stale_sources", "items": 0}
    assert "topic_memories" not in memory.get_profile("u1")


def test_background_worker_coalesces_topic_updates(monkeypatch):
    async def scenario():
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        second_done = asyncio.Event()
        calls = []

        async def fake_consolidate(_user_id, _topic):
            calls.append(True)
            if len(calls) == 1:
                first_started.set()
                await release_first.wait()
            else:
                second_done.set()
            return {"status": "consolidated", "items": 0}

        monkeypatch.setattr(memory_dreaming, "_consolidate_if_due", fake_consolidate)
        await start_memory_dream_worker()
        try:
            assert schedule_topic_memory_dream("u1", "python") is True
            assert schedule_topic_memory_dream("u1", "python") is False
            await first_started.wait()
            assert schedule_topic_memory_dream("u1", "python") is True
            release_first.set()
            await asyncio.wait_for(second_done.wait(), timeout=1)
            assert len(calls) == 2
        finally:
            await stop_memory_dream_worker()

    asyncio.run(scenario())
