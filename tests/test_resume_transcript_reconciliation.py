"""Real SQLite transcript and LangGraph checkpoints; only model calls are fakes."""
import asyncio
import json
import threading

import pytest
from langchain_core.messages import AIMessage

from backend.graphs import checkpointer, resume_interview
from backend.graphs.resume_reconciliation import ResumeTranscriptConflict, visible
from backend.models import ChatRequest, RetryInterviewReplyRequest
from backend.routers import interview
from backend.storage import database, sessions


@pytest.fixture
def conversation(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "sessions.db")
    monkeypatch.setattr(database, "_local", threading.local())
    database.init_all_tables()
    monkeypatch.setattr(checkpointer, "_saver", None)
    monkeypatch.setattr(checkpointer.settings, "checkpoint_db_path", tmp_path / "graph.db")
    monkeypatch.setattr(resume_interview, "retrieve_resume_chunks", lambda *a, **kw: ["Python project"])
    monkeypatch.setattr(resume_interview, "_retrieve_all_topic_knowledge", lambda *a: "")
    monkeypatch.setattr(resume_interview, "get_profile_summary", lambda *a: "")
    model = type("Model", (), {})()
    model.calls, model.fail = [], False

    def invoke(messages):
        model.calls.append(messages)
        if model.fail:
            raise RuntimeError("provider unavailable")
        return AIMessage(content=f"question {len(model.calls)}")

    model.invoke = invoke
    monkeypatch.setattr(resume_interview, "get_langchain_llm", lambda: model)
    sid, owner = "isolated-resume-check", "fixture"
    graph = resume_interview.compile_resume_interview(owner)
    config = {"configurable": {"thread_id": sid}}
    interview._initialize_resume_interview(graph, {}, config, sid, "resume", None, owner)
    try:
        yield sid, owner, interview.graphs[sid], model
    finally:
        interview.graphs.pop(sid, None)
        checkpointer._saver.conn.close()
        database.get_db().close()


def test_lost_transcript_commit_then_next_turn_forks_from_the_published_opening(conversation, monkeypatch):
    sid, owner, entry, model = conversation
    with monkeypatch.context() as ctx:
        ctx.setattr(interview, "commit_resume_turn", lambda *a, **kw: False)
        with pytest.raises(RuntimeError, match="claim was lost"):
            asyncio.run(interview._run_resume_turn(entry, sid, "never published", owner))
    assert len(sessions.get_session(sid, user_id=owner)["transcript"]) == 1
    assert len(entry["graph"].get_state(entry["config"]).values["messages"]) == 3
    result, reply = asyncio.run(interview._run_resume_turn(entry, sid, "visible answer", owner))
    expected = [("assistant", "question 1"), ("user", "visible answer"), ("assistant", reply)]
    assert visible(sessions.get_session(sid, user_id=owner)["transcript"]) == expected == visible(result["messages"])
    assert "never published" not in [m.content for m in model.calls[-1]]
    assert result["phase_question_count"] == 1  # restoring text alone would keep the hidden turn's counter
    regenerated, new_reply = asyncio.run(interview._run_resume_regeneration(entry, sid, "visible answer", owner))
    assert new_reply != reply and regenerated["phase_question_count"] == result["phase_question_count"]
    assert visible(regenerated["messages"]) == visible(sessions.get_session(sid, user_id=owner)["transcript"])


def test_failed_answer_can_be_withdrawn_then_edited_without_leaking_the_old_turn(conversation):
    sid, owner, entry, model = conversation
    model.fail = True
    with pytest.raises(RuntimeError, match="provider unavailable"):
        asyncio.run(interview._run_resume_turn(entry, sid, "abandoned", owner))
    assert sessions.get_session(sid, user_id=owner)["transcript"][-1]["content"] == "abandoned"
    withdrawn = asyncio.run(interview.withdraw_resume_turn(sid, RetryInterviewReplyRequest(message="abandoned"), owner))
    assert withdrawn["withdrawn"] is True
    model.fail = False
    result, _reply = asyncio.run(interview._run_resume_turn(entry, sid, "edited", owner))
    assert visible(result["messages"]) == visible(sessions.get_session(sid, user_id=owner)["transcript"])
    assert "abandoned" not in [m.content for m in model.calls[-1]]


def test_unmatched_transcript_blocks_turn_and_review_without_model_or_profile_mutation(conversation, monkeypatch):
    sid, owner, entry, model = conversation
    sessions.append_message(sid, "assistant", "durable but absent from all checkpoints", user_id=owner)
    original = sessions.get_session(sid, user_id=owner)["transcript"]
    with pytest.raises(ResumeTranscriptConflict):
        asyncio.run(interview._run_resume_turn(entry, sid, "new answer", owner))
    sessions.save_review(sid, "old report", [{"score": 7}], user_id=owner)
    monkeypatch.setattr(interview, "stream_generate_review", lambda **kw: pytest.fail("hidden state sent to model"))
    monkeypatch.setattr(interview, "update_profile_after_interview", lambda **kw: pytest.fail("profile mutation"))

    async def review():
        response = await interview.end_interview(sid, user_id=owner)
        return [json.loads(frame[6:]) async for frame in response.body_iterator]

    events = asyncio.run(review())
    assert any(e.get("code") == "resume_transcript_conflict" for e in events) and events[-1]["terminal"] == "error"
    stored = sessions.get_session(sid, user_id=owner)
    assert stored["review"] == "old report" and stored["scores"] == [{"score": 7}] and stored["transcript"] == original
    assert len(model.calls) == 1


def test_asgi_disconnect_then_failed_commit_never_feeds_hidden_reply_to_review(conversation, monkeypatch):
    sid, owner, entry, _model = conversation
    reached_commit, release_commit = threading.Event(), threading.Event()

    def fail_commit(*args, **kwargs):
        reached_commit.set()  # real SqliteSaver now contains the completed model turn
        assert release_commit.wait(5)
        return False

    async def disconnect():
        response = await interview.chat(ChatRequest(session_id=sid, message="offscreen"), owner)
        transport_closed = asyncio.Event()

        async def receive():
            assert await asyncio.to_thread(reached_commit.wait, 4)
            transport_closed.set()
            return {"type": "http.disconnect"}

        async def send(_message):
            pass

        serving = asyncio.create_task(response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send))
        try:
            await asyncio.wait_for(transport_closed.wait(), 5)
        finally:
            release_commit.set()
        await asyncio.wait_for(serving, 5)

    with monkeypatch.context() as ctx:
        ctx.setattr(interview, "commit_resume_turn", fail_commit)
        asyncio.run(disconnect())
    transcript = sessions.get_session(sid, user_id=owner)["transcript"]
    assert len(transcript) == 1 and len(entry["graph"].get_state(entry["config"]).values["messages"]) == 3
    sessions.save_review(sid, "saved report", user_id=owner)
    reviewed = []

    async def capture_input(**kwargs):
        reviewed.extend(visible(kwargs["messages"]))
        assert not kwargs["scores"] and not kwargs["eval_history"]
        yield interview.sse_event({"type": "review_result", "data": "partial", "partial": True})

    async def review():
        response = await interview.end_interview(sid, user_id=owner)
        return [json.loads(frame[6:]) async for frame in response.body_iterator]

    monkeypatch.setattr(interview, "stream_generate_review", capture_input)
    assert asyncio.run(review())[-1]["terminal"] == "error"  # intentionally partial replacement
    assert reviewed == visible(transcript)
    assert sessions.get_session(sid, user_id=owner)["review"] == "saved report"


def test_interrupted_pending_retry_restores_ask_without_appending_another_user(conversation, monkeypatch):
    sid, owner, entry, model = conversation
    model.fail = True
    with pytest.raises(RuntimeError, match="provider unavailable"):
        asyncio.run(interview._run_resume_turn(entry, sid, "pending", owner))
    model.fail = False
    with monkeypatch.context() as ctx:
        ctx.setattr(interview, "commit_resume_turn", lambda *a, **kw: False)
        with pytest.raises(RuntimeError, match="claim was lost"):
            asyncio.run(interview._run_resume_retry(entry, sid, "pending", owner))
    result, reply = asyncio.run(interview._run_resume_retry(entry, sid, "pending", owner))
    assert visible(result["messages"]) == visible(sessions.get_session(sid, user_id=owner)["transcript"]) == [
        ("assistant", "question 1"), ("user", "pending"), ("assistant", reply),
    ]
