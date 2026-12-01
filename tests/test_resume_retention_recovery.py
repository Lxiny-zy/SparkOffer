"""Retention acceptance against real SQLite sessions, SqliteSaver forks and API paths."""
import asyncio
import json
import threading

import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage

from backend.config import settings
from backend.graphs import checkpointer, resume_interview
from backend.graphs.resume_reconciliation import visible
from backend.models import RetryInterviewReplyRequest
from backend.routers import interview, profile
from backend.storage import database, maintenance, sessions


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    monkeypatch.setattr(settings, "db_path", tmp_path / "main.db")
    monkeypatch.setattr(settings, "checkpoint_db_path", tmp_path / "graph.db")
    monkeypatch.setattr(database, "DB_PATH", settings.db_path)
    monkeypatch.setattr(database, "_local", threading.local())
    database.init_all_tables()
    monkeypatch.setattr(checkpointer, "_saver", None)
    monkeypatch.setattr(interview, "graphs", {})
    monkeypatch.setattr(resume_interview, "retrieve_resume_chunks", lambda *a, **kw: ["A test resume"])
    monkeypatch.setattr(resume_interview, "_retrieve_all_topic_knowledge", lambda *a, **kw: "")
    monkeypatch.setattr(resume_interview, "get_profile_summary", lambda *a, **kw: "")

    class LocalModel:
        def __init__(self):
            self.asks, self.reviews, self.profile_updates = [], [], []
            self.fail_ask = False

        def invoke(self, messages):
            self.asks.append([m.content for m in messages])
            if self.fail_ask:
                raise RuntimeError("simulated model outage")
            suffix = '\n<!--EVAL:{"score":7,"observation":"evidence from the preceding answer"}-->' if len(messages) > 2 else ""
            return AIMessage(content=f"interview question {len(self.asks)}?{suffix}")

        async def review(self, *, messages, scores, **kwargs):
            self.reviews.append((visible(messages), scores))
            yield interview.sse_event({"type": "review_result", "data": f"saved report {len(self.reviews)}"})

        async def update(self, *, scores, **kwargs):
            self.profile_updates.append(scores)
            return {"avg_score": 7}

    llm = LocalModel()
    monkeypatch.setattr(resume_interview, "get_langchain_llm", lambda: llm)
    monkeypatch.setattr(interview, "stream_generate_review", llm.review)
    monkeypatch.setattr(interview, "update_profile_after_interview", llm.update)
    monkeypatch.setattr(interview, "_match_resume_to_topics", lambda *a: [])
    try:
        yield llm
    finally:
        if checkpointer._saver is not None:
            checkpointer._saver.conn.close()
        database.get_db().close()


def start(sid, owner):
    graph = resume_interview.compile_resume_interview(owner)
    config = {"configurable": {"thread_id": sid}}
    interview._initialize_resume_interview(graph, {}, config, sid, "resume", None, owner)
    return interview.graphs[sid]


def reopen(sid, owner):
    # A stale in-process graph object must not make a broken on-disk state pass.
    checkpointer._saver.conn.close()
    checkpointer._saver = None
    interview.graphs.clear()
    return interview._get_resume_graph(sid, owner)


def count(sid):
    return checkpointer.get_checkpointer().conn.execute(
        "SELECT COUNT(*) FROM checkpoints WHERE thread_id=? AND checkpoint_ns=''", (sid,)
    ).fetchone()[0]


def age(sid):
    conn = database.get_db()
    conn.execute("UPDATE sessions SET updated_at = '2000-01-01 00:00:00' WHERE session_id=?", (sid,))
    conn.execute("UPDATE live_sessions SET updated_at = '2000-01-01 00:00:00' WHERE session_id=?", (sid,))
    conn.commit()


def compact():
    report = maintenance.run_scheduled_maintenance()
    assert not report.errors, report.errors


def turn(entry, sid, owner, text):
    return asyncio.run(interview._run_resume_turn(entry, sid, text, owner))


def end(sid, owner):
    async def drive():
        response = await interview.end_interview(sid, user_id=owner)
        return [json.loads(frame[6:]) async for frame in response.body_iterator]
    frames = asyncio.run(drive())
    assert any(f.get("type") == "complete" for f in frames), frames


def test_compacted_completed_thread_keeps_owned_review_and_can_reevaluate_without_reapplying_profile(model):
    owner, sid = "alice", "alice-completed-retention"
    entry = start(sid, owner)
    for n in range(4):
        turn(entry, sid, owner, f"answer for the review {n}")
    end(sid, owner)
    before = sessions.get_session(sid, user_id=owner)
    assert before["review"] and before["meta"].get("synced_at") and before["scores"]
    assert model.profile_updates == [before["scores"]]
    # Another owner's fresh, unfinished interview is stored in these same DBs.
    other = start("bob-fresh", "bob")
    turn(other, "bob-fresh", "bob", "not Alice's answer")
    other_count, original_count = count("bob-fresh"), count(sid)
    age(sid)
    compact()
    assert 0 < count(sid) < original_count
    assert count("bob-fresh") == other_count
    reopen(sid, owner)
    saved = profile.get_review(sid, user_id=owner)
    for field in ("review", "transcript", "scores", "overall"):
        assert saved[field] == before[field]
    with pytest.raises(HTTPException) as forbidden:
        profile.get_review(sid, user_id="bob")
    assert forbidden.value.status_code == 404
    end(sid, owner)
    assert len(model.profile_updates) == 1 and len(model.reviews) == 2
    assert model.reviews[0] == model.reviews[1] == (visible(before["transcript"]), before["scores"])
    assert sessions.get_session(sid, user_id=owner)["review"] == "saved report 2"
    assert sessions.get_session("bob-fresh", user_id="bob")["transcript"][-2]["content"] == "not Alice's answer"


def test_idle_fork_compaction_preserves_pre_ask_and_recovers_a_later_unpublished_turn(model, monkeypatch):
    owner, sid = "alice", "alice-idle-retention"
    entry = start(sid, owner)
    graph, config = entry["graph"], entry["config"]
    opener = graph.get_state(config)
    for n in range(76):
        graph.update_state(opener.config, {"messages": [HumanMessage(content=f"earlier unused branch {n}")]}, as_node="ask")
    graph.update_state(opener.config, {}, as_node="ask")
    for n in range(3):
        turn(entry, sid, owner, f"published answer {n}")
    published = sessions.get_session(sid, user_id=owner)["transcript"]
    anchor = graph.get_state(config)
    # Put the true pre-ask behind many *newer* sibling forks, not many actual
    # ancestors. Trimming by ID order instead of parent ancestry breaks regen.
    for n in range(40):
        graph.update_state(anchor.config, {"messages": [HumanMessage(content=f"unused branch {n}")]}, as_node="ask")
    graph.update_state(anchor.config, {}, as_node="ask")
    assert visible(graph.get_state(config).values["messages"]) == visible(published)
    original_count = count(sid)
    age(sid)
    compact()
    assert 0 < count(sid) < original_count
    entry = reopen(sid, owner)
    regenerated, reply = asyncio.run(interview._run_resume_regeneration(entry, sid, "published answer 2", owner))
    assert reply != published[-1]["content"] and regenerated["phase_question_count"] == anchor.values["phase_question_count"]
    assert visible(regenerated["messages"]) == visible(sessions.get_session(sid, user_id=owner)["transcript"])
    with monkeypatch.context() as ctx:
        ctx.setattr(interview, "commit_resume_turn", lambda *a, **kw: False)
        with pytest.raises(RuntimeError, match="claim was lost"):
            turn(entry, sid, owner, "answer never published")
    result, _ = turn(entry, sid, owner, "the next visible answer")
    assert "answer never published" not in model.asks[-1]
    assert visible(result["messages"]) == visible(sessions.get_session(sid, user_id=owner)["transcript"])
    # Failed-turn withdraw also needs a genuine ready-to-wait parent, not a
    # stripped transcript containing only text and losing phase/eval history.
    model.fail_ask = True
    with pytest.raises(RuntimeError, match="simulated model outage"):
        turn(entry, sid, owner, "withdraw this pending turn")
    out = asyncio.run(interview.withdraw_resume_turn(sid, RetryInterviewReplyRequest(message="withdraw this pending turn"), owner))
    assert out["withdrawn"]
    model.fail_ask = False
    result, _ = turn(entry, sid, owner, "edited after withdraw")
    assert "withdraw this pending turn" not in model.asks[-1]
    assert visible(result["messages"]) == visible(sessions.get_session(sid, user_id=owner)["transcript"])


def test_maintenance_skips_old_divergent_head_before_recovery(model, monkeypatch):
    sid, owner = "lost-transcript-before-maintenance", "alice"
    entry = start(sid, owner)
    for n in range(4):
        turn(entry, sid, owner, f"confirmed before disconnect {n}")
    before = sessions.get_session(sid, user_id=owner)["transcript"]
    with monkeypatch.context() as ctx:
        ctx.setattr(interview, "commit_resume_turn", lambda *a, **kw: False)
        with pytest.raises(RuntimeError, match="claim was lost"):
            turn(entry, sid, owner, "unconfirmed at maintenance time")
    assert visible(entry["graph"].get_state(entry["config"]).values["messages"]) != visible(before)
    before_count = count(sid)
    age(sid)
    compact()
    assert count(sid) == before_count  # a stale date does not establish a safe boundary
    entry = reopen(sid, owner)
    result, reply = turn(entry, sid, owner, "continued from confirmed transcript")
    assert visible(result["messages"]) == visible(before) + [("user", "continued from confirmed transcript"), ("assistant", reply)]
    assert "unconfirmed at maintenance time" not in model.asks[-1]
