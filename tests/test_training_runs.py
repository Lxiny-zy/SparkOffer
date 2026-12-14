import asyncio
import json
import uuid

import pytest

from backend import training_runs
from backend.storage import ai_runs, database, assistant_actions
from backend.storage.sessions import create_session
from backend.routers.training_runs import durable_response, observe
from backend.utils.sse_helpers import streaming_response, sse_event


@pytest.fixture
def db(tmp_path, monkeypatch):
    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "runs.db")
    database._local.conn = None
    database.init_all_tables()
    monkeypatch.setattr(training_runs, "_tasks", {})
    monkeypatch.setattr(training_runs, "_workers", asyncio.Semaphore(2))
    try:
        yield database.get_db()
    finally:
        database._local.conn.close()
        database._local.conn = old_conn


def decode(frame):
    return json.loads(frame[6:])


def test_duplicate_creation_returns_same_run_and_rejects_changed_parameters(db):
    first = ai_runs.create_run("u", "request", "interview", {"topic": "python"})
    second = ai_runs.create_run("u", "request", "interview", {"topic": "python"})
    assert first["run_id"] == second["run_id"]
    assert ai_runs.get_run(first["run_id"], "another-user") is None
    with pytest.raises(ai_runs.RunConflict):
        ai_runs.create_run("u", "request", "interview", {"topic": "java"})


def test_session_link_is_atomic_and_stale_worker_cannot_create(db):
    run = ai_runs.create_run("u", "request", "interview", {})
    token = ai_runs.claim(run["run_id"], "u", 60)
    marker = training_runs._CLAIM.set((run["run_id"], "u", "stale"))
    try:
        with pytest.raises(ai_runs.RunConflict):
            create_session("bad", "topic_drill", "python", user_id="u")
    finally:
        training_runs._CLAIM.reset(marker)

    assert db.execute("SELECT 1 FROM sessions WHERE session_id='bad'").fetchone() is None
    marker = training_runs._CLAIM.set((run["run_id"], "u", token))
    try:
        create_session("good", "topic_drill", "python", questions=[{"id": 1}], user_id="u")
        with pytest.raises(ai_runs.RunConflict):
            create_session("duplicate", "topic_drill", "python", user_id="u")
    finally:
        training_runs._CLAIM.reset(marker)
    assert ai_runs.get_run(run["run_id"], "u")["session_id"] == "good"
    assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1


def test_restart_reconciles_failed_resume_with_ready_durable_session(db):
    run = ai_runs.create_run("u", "resume-ready", "interview", {"mode": "resume"})
    token = ai_runs.claim(run["run_id"], "u", 60)
    marker = training_runs._CLAIM.set((run["run_id"], "u", token))
    try:
        create_session("ready-after-timeout", "resume", user_id="u", meta={"initialization_status": "ready"})
    finally:
        training_runs._CLAIM.reset(marker)
    ai_runs.finish(run["run_id"], "u", token, error="observer failed after commit")
    ai_runs.recover()
    assert ai_runs.get_run(run["run_id"], "u")["status"] == "succeeded"
    assert ai_runs.get_run(run["run_id"], "u")["error"] is None


def test_finish_error_publishes_a_ready_committed_session_without_restart(db):
    action = assistant_actions.create_action("u", "topic_drill", "python")
    run = ai_runs.create_run(
        "u", f"action:{action}", "interview", {"mode": "topic_drill", "topic": "python"}
    )
    token = ai_runs.claim(run["run_id"], "u", 60)
    marker = training_runs._CLAIM.set((run["run_id"], "u", token))
    try:
        create_session(
            "ready-before-observer-error", "topic_drill", "python",
            questions=[{"id": 1, "question": "committed question"}], user_id="u",
        )
    finally:
        training_runs._CLAIM.reset(marker)

    assert ai_runs.finish(
        run["run_id"], "u", token, error="observer failed after session commit"
    )
    saved = ai_runs.get_run(run["run_id"], "u")
    assert saved["status"] == "succeeded"
    assert saved["result"]["session_id"] == "ready-before-observer-error"
    assert saved["error"] is None

    # The worker's existing failure receipt path reconciles against the durable
    # run state and records the success instead of a false failed receipt.
    receipt = assistant_actions.record_result(action, "u", False, None)
    assert receipt["status"] == "succeeded"
    assert tuple(db.execute(
        "SELECT status,session_id FROM assistant_actions WHERE action_id=?", (action,)
    ).fetchone()) == ("succeeded", "ready-before-observer-error")
    assert db.execute(
        "SELECT COUNT(*) FROM assistant_chats WHERE user_id='u'"
    ).fetchone()[0] == 1


def test_browser_disconnect_does_not_cancel_worker_and_events_replay(db, monkeypatch):
    async def run():
        release = asyncio.Event()
        entered = asyncio.Event()
        async def dispatch(kind, payload, user_id):
            async def generate():
                entered.set()
                yield sse_event({"type": "pipeline_stage", "stage": "generate", "status": "start"})
                await release.wait()
                create_session("generated", "topic_drill", "python", questions=[{"id": 1, "question": "q"}], user_id=user_id)
                yield sse_event({"type": "complete", "data": {"session_id": "generated"}})
            return streaming_response(generate())
        monkeypatch.setattr(training_runs, "dispatch", dispatch)
        response = await durable_response("u", "interview", {}, "same")
        iterator = response.body_iterator
        run_id = decode(await anext(iterator))["run_id"]
        await entered.wait()
        await iterator.aclose()
        assert run_id in training_runs._tasks
        task = training_runs._tasks[run_id]
        release.set()
        await task
        events = [decode(frame) async for frame in observe(run_id, "u")]
        assert any(event["type"] == "pipeline_stage" and event["event_seq"] == 1 for event in events)
        assert events[-2]["data"]["session_id"] == "generated"
        assert events[-1]["type"] == "done"
        return run_id
    run_id = asyncio.run(run())
    assert ai_runs.get_run(run_id, "u")["status"] == "succeeded"


def test_restart_recovers_committed_result_and_marks_uncommitted_interrupted(db):
    ready = ai_runs.create_run("u", "a", "interview", {})
    missing = ai_runs.create_run("u", "b", "interview", {})
    token = ai_runs.claim(ready["run_id"], "u", 60)
    ai_runs.claim(missing["run_id"], "u", 60)
    marker = training_runs._CLAIM.set((ready["run_id"], "u", token))
    try:
        create_session("committed", "topic_drill", "python", questions=[{"id": 1}], user_id="u")
    finally:
        training_runs._CLAIM.reset(marker)
    assert ai_runs.recover() == []
    assert ai_runs.get_run(ready["run_id"], "u")["result"]["session_id"] == "committed"
    assert ai_runs.get_run(missing["run_id"], "u")["status"] == "interrupted"
    assert ai_runs.retry(missing["run_id"], "u")["status"] == "queued"
    with pytest.raises(ai_runs.RunConflict):
        ai_runs.retry(ready["run_id"], "u")


def test_restart_discards_only_unready_initialization_and_allows_explicit_retry(db):
    run = ai_runs.create_run("u", "resume", "interview", {"mode": "resume"})
    token = ai_runs.claim(run["run_id"], "u", 60)
    marker = training_runs._CLAIM.set((run["run_id"], "u", token))
    try:
        create_session("pending", "resume", user_id="u", meta={"initialization_status": "pending"})
    finally:
        training_runs._CLAIM.reset(marker)
    ai_runs.recover()
    assert ai_runs.get_run(run["run_id"], "u")["session_id"] is None
    assert db.execute("SELECT 1 FROM sessions WHERE session_id='pending'").fetchone() is None
    assert ai_runs.retry(run["run_id"], "u")["status"] == "queued"


def test_failed_initialization_cleanup_preserves_run_retry_identity(db):
    from backend.storage.sessions import delete_session
    run = ai_runs.create_run("u", "resume", "interview", {"mode": "resume"})
    token = ai_runs.claim(run["run_id"], "u", 60)
    marker = training_runs._CLAIM.set((run["run_id"], "u", token))
    try:
        create_session("pending", "resume", user_id="u", meta={"initialization_status": "pending"})
    finally:
        training_runs._CLAIM.reset(marker)
    assert delete_session("pending", user_id="u", initialization_failure=True)
    assert ai_runs.finish(run["run_id"], "u", token, error="failed")
    assert ai_runs.get_run(run["run_id"], "u")["status"] == "failed"
    assert ai_runs.retry(run["run_id"], "u")["status"] == "queued"


def test_timed_out_initializer_cannot_publish_or_be_replayed_while_running(db):
    from backend.storage.sessions import mark_resume_session_initialized
    run = ai_runs.create_run("u", "resume", "interview", {"mode": "resume"})
    token = ai_runs.claim(run["run_id"], "u", 60)
    marker = training_runs._CLAIM.set((run["run_id"], "u", token))
    try:
        create_session("pending", "resume", user_id="u", meta={"initialization_status": "pending"})
        ai_runs.finish(run["run_id"], "u", token, error="timeout")
        assert not mark_resume_session_initialized("pending", user_id="u")
        with pytest.raises(ai_runs.RunConflict):
            ai_runs.retry(run["run_id"], "u")
    finally:
        training_runs._CLAIM.reset(marker)


def test_action_duplicate_requests_create_one_session_and_receipt_checks_binding(db, monkeypatch):
    action = assistant_actions.create_action("u", "topic_drill", "python")
    count = []
    async def dispatch(kind, payload, user_id):
        count.append(1)
        session_id = uuid.uuid4().hex
        create_session(session_id, "topic_drill", "python", questions=[{"id": 1}], user_id=user_id)
        return {"session_id": session_id}
    monkeypatch.setattr(training_runs, "dispatch", dispatch)
    async def run():
        first = await durable_response("u", "interview", {"mode": "topic_drill", "topic": "python"}, action_id=action)
        second = await durable_response("u", "interview", {"mode": "topic_drill", "topic": "python"}, action_id=action)
        first_frames, second_frames = await asyncio.gather(
            collect(first.body_iterator), collect(second.body_iterator))
        return first_frames[-2]["data"]["session_id"], second_frames[-2]["data"]["session_id"]
    first, second = asyncio.run(run())
    assert first == second and len(count) == 1
    create_session("unrelated", "topic_drill", "python", questions=[{"id": 1}], user_id="u")
    with pytest.raises(ValueError):
        assistant_actions.record_result(action, "u", True, "unrelated")
    assert assistant_actions.record_result(action, "u", True, first)["status"] == "succeeded"


def test_disconnect_receipt_does_not_terminalize_a_running_action(db):
    action = assistant_actions.create_action("u", "topic_drill", "python")
    run = ai_runs.create_run("u", f"action:{action}", "interview", {})
    ai_runs.claim(run["run_id"], "u", 60)
    result = assistant_actions.record_result(action, "u", False, None)
    assert result["status"] == "pending"
    assert db.execute("SELECT status FROM assistant_actions WHERE action_id=?", (action,)).fetchone()[0] == "pending"


async def collect(iterator):
    return [decode(frame) async for frame in iterator]


def test_http_stream_starts_real_durable_run_and_status_is_owned(db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.auth import get_current_user
    from backend.routers import interview, training_runs as routes
    from backend.graphs import drill_pipeline
    monkeypatch.setattr(interview, "load_topics", lambda user: {"python": {"name": "Python"}})
    class Pipeline:
        def __init__(self, topic, user_id, **kwargs):
            self.topic, self.user_id = topic, user_id
            self.questions = [{"id": 1, "question": "test artifact", "difficulty": 3}]
        async def run(self):
            create_session("http-session", "topic_drill", self.topic, questions=self.questions, user_id=self.user_id)
            yield sse_event({"type": "question", "data": self.questions[0]})
            yield sse_event({"type": "complete", "data": {"session_id": "http-session", "mode": "topic_drill", "topic": self.topic}})
            yield sse_event({"type": "done"})
    monkeypatch.setattr(drill_pipeline, "DrillPipeline", Pipeline)
    app = FastAPI()
    app.include_router(interview.router)
    app.include_router(routes.router)
    app.dependency_overrides[get_current_user] = lambda: "u"
    with TestClient(app) as client:
        response = client.post("/api/interview/start-stream", json={"mode": "topic_drill", "topic": "python", "request_key": "stable-key", "question_count": 5})
        assert response.status_code == 200
        frames = [decode(frame) for frame in response.text.split("\n\n") if frame.startswith("data: ")]
        run_id = frames[0]["run_id"]
        assert frames[-2]["data"]["questions"][0]["question"] == "test artifact"
        assert client.get(f"/api/training-runs/{run_id}").json()["status"] == "succeeded"
        replay = client.get(f"/api/training-runs/{run_id}/replay").json()
        assert replay["snapshot"]["questions"][0]["question"] == "test artifact"
        assert len(replay["run"]["result"]["artifact_digest"]) == 64
        repeated = client.post("/api/interview/start-stream", json={"mode": "topic_drill", "topic": "python", "request_key": "stable-key", "question_count": 5})
        assert "http-session" in repeated.text
        app.dependency_overrides[get_current_user] = lambda: "other"
        assert client.get(f"/api/training-runs/{run_id}").status_code == 404
        assert client.get(f"/api/training-runs/{run_id}/replay").status_code == 404
    assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1


def test_client_request_key_cannot_claim_an_assistant_action_namespace(db, monkeypatch):
    action = assistant_actions.create_action("u", "topic_drill", "python")
    monkeypatch.setattr(training_runs, "dispatch", lambda *a: None)
    monkeypatch.setattr("backend.routers.training_runs.launch", lambda *a: None)
    async def run():
        response = await durable_response("u", "interview", {"mode": "topic_drill", "topic": "python"}, f"action:{action}")
        iterator = response.body_iterator
        run_id = decode(await anext(iterator))["run_id"]
        await iterator.aclose()
        return run_id
    run_id = asyncio.run(run())
    stored = ai_runs.get_run(run_id, "u", private=True)
    assert stored["request_key"].startswith("client:interview:")


def committed_run(questions=None):
    run_id = ai_runs.create_run("u", uuid.uuid4().hex, "interview", {})["run_id"]
    token = ai_runs.claim(run_id, "u", 60)
    session_id = uuid.uuid4().hex
    marker = training_runs._CLAIM.set((run_id, "u", token))
    try:
        create_session(session_id, "topic_drill", "python", user_id="u",
                       questions=questions or [{"id": 1, "question": "saved repair", "difficulty": 3}],
                       meta={"question_quality": {"status": "passed"}})
    finally:
        training_runs._CLAIM.reset(marker)
    return run_id, token, session_id


def test_replay_uses_frozen_committed_questions_and_stable_digest(db):
    run_id, token, session_id = committed_run()
    ai_runs.append_event(run_id, "u", token, {"type": "question", "data": {"id": "1", "question": "old preview"}})
    assert ai_runs.finish(run_id, "u", token, result={"session_id": session_id, "questions": [{"id": 99}]})
    before = ai_runs.read_replay(run_id, "u")
    assert before["snapshot"]["questions"][0]["question"] == "saved repair"
    digest = before["run"]["result"]["artifact_digest"]
    assert len(digest) == 64
    db.execute("UPDATE sessions SET questions='[]',meta='{}' WHERE session_id=?", (session_id,))
    db.commit()
    after = ai_runs.read_replay(run_id, "u")
    assert before == after
    assert ai_runs.read_replay(run_id, "another-user") is None
    assert not {"payload", "claim_token", "request_key", "snapshot"} & after["run"].keys()
    same, same_token, same_session = committed_run()
    ai_runs.finish(same, "u", same_token, result={"session_id": same_session})
    assert ai_runs.get_run(same, "u")["result"]["artifact_digest"] == digest


def test_retry_keeps_cursor_monotonic_and_resets_previous_preview(db):
    run_id = ai_runs.create_run("u", "retry", "interview", {})["run_id"]
    token = ai_runs.claim(run_id, "u", 60)
    ai_runs.append_event(run_id, "u", token, {"type": "question", "data": {"id": 1, "question": "old"}})
    cursor = ai_runs.read_replay(run_id, "u")["cursor"]
    ai_runs.finish(run_id, "u", token, error="retryable")
    ai_runs.retry(run_id, "u")
    reset = ai_runs.read_replay(run_id, "u", cursor)
    assert reset["reset"] and reset["cursor"] > cursor
    assert reset["attempt"] == 2 and reset["snapshot"] == {} and reset["events"] == []
    fresh = ai_runs.claim(run_id, "u", 60)
    with pytest.raises(ai_runs.RunConflict):
        ai_runs.append_event(run_id, "u", token, {"type": "question", "data": {"id": 1}})
    ai_runs.append_event(run_id, "u", fresh, {"type": "question", "data": {"id": 1, "question": "new"}})
    ai_runs.finish(run_id, "u", fresh, error="test end")
    frames = asyncio.run(collect(observe(run_id, "u", cursor)))
    snapshot = next(frame for frame in frames if frame["type"] == "snapshot")
    assert snapshot["data"]["questions"][0]["question"] == "new"
    assert snapshot["event_seq"] > reset["cursor"]
    assert "old" not in json.dumps(frames)


def test_compacted_event_log_recovers_slow_observer_without_losing_repairs(db, monkeypatch):
    monkeypatch.setattr(ai_runs, "EVENT_LIMIT", 3)
    run_id = ai_runs.create_run("u", "slow", "interview", {})["run_id"]
    token = ai_runs.claim(run_id, "u", 60)
    ai_runs.append_event(run_id, "u", token, {"type": "pipeline_stage", "stage": "generate", "status": "start", "ts": 1})
    ai_runs.append_event(run_id, "u", token, {"type": "question", "data": {"id": 1, "question": "old"}})
    for i in range(8):
        ai_runs.append_event(run_id, "u", token, {"type": "progress", "message": str(i)})
    ai_runs.append_event(run_id, "u", token, {"type": "question_update", "data": {"id": "1", "question": "repaired"}})
    replay = ai_runs.read_replay(run_id, "u", 2)
    assert replay["reset"] and len(replay["events"]) == 3
    assert replay["snapshot"]["questions"] == [{"id": "1", "question": "repaired"}]
    assert replay["snapshot"]["stages"]["generate"]["status"] == "start"
    assert len(ai_runs.events(run_id, "u", replay["cursor"] - 1)) == 1
    assert not ai_runs.read_replay(run_id, "u", replay["cursor"])["reset"]
    for kind in ("token", "reasoning", "content", "complete", "done", "unknown"):
        ai_runs.append_event(run_id, "u", token, {"type": kind, "data": "private thinking"})
    assert ai_runs.read_replay(run_id, "u", 2) == replay
    assert ai_runs.read_replay(run_id, "u", 99999)["reset"]


def test_terminal_and_events_share_one_database_snapshot(db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    run_id, token, session_id = committed_run()
    original = ai_runs._public_run
    def publish():
        ai_runs.append_event(run_id, "u", token, {"type": "question_update", "data": {"id": 1, "question": "committed while reading"}})
        ai_runs.finish(run_id, "u", token, result={"session_id": session_id})
    def interleave(conn, row):
        public = original(conn, row)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(publish).result(timeout=5)
        return public
    monkeypatch.setattr(ai_runs, "_public_run", interleave)
    replay = ai_runs.read_replay(run_id, "u")
    assert replay["run"]["status"] == "running" and replay["events"] == [] and replay["cursor"] == 0
    monkeypatch.setattr(ai_runs, "_public_run", original)
    replay = ai_runs.read_replay(run_id, "u")
    assert replay["run"]["status"] == "succeeded" and replay["cursor"] == 1
    assert len(replay["events"]) == 1


def test_finish_cannot_publish_another_session_or_after_lease_expiration(db):
    run_id, token, session_id = committed_run()
    create_session("unrelated", "topic_drill", user_id="u")
    with pytest.raises(ai_runs.RunConflict):
        ai_runs.finish(run_id, "u", token, result={"session_id": "unrelated"})
    db.execute("UPDATE ai_runs SET claim_until=0 WHERE run_id=?", (run_id,))
    db.commit()
    assert not ai_runs.finish(run_id, "u", token, result={"session_id": session_id})
    assert ai_runs.get_run(run_id, "u")["status"] == "running"
    ai_runs.recover()
    assert len(ai_runs.get_run(run_id, "u")["result"]["artifact_digest"]) == 64


def test_delete_clears_replay_and_rejects_late_worker(db):
    from backend.storage.sessions import delete_session
    run_id, token, session_id = committed_run()
    ai_runs.append_event(run_id, "u", token, {"type": "question", "data": {"id": 1, "question": "private question"}})
    assert delete_session(session_id, user_id="u")
    replay = ai_runs.read_replay(run_id, "u")
    assert replay["run"]["status"] == "deleted" and replay["run"]["result"] is None
    assert replay["snapshot"] == {} and replay["events"] == []
    assert db.execute("SELECT snapshot FROM ai_runs WHERE run_id=?", (run_id,)).fetchone()[0] == "{}"
    assert not ai_runs.finish(run_id, "u", token, result={"session_id": session_id})
    with pytest.raises(ai_runs.RunConflict):
        ai_runs.append_event(run_id, "u", token, {"type": "question", "data": {"id": 1}})


def test_upgrade_existing_event_log_backfills_snapshot_idempotently(db):
    # Recreate only the run table with the previous schema in this isolated DB.
    db.execute("DROP TABLE ai_runs")
    db.execute("CREATE TABLE ai_runs (run_id TEXT PRIMARY KEY,user_id TEXT,created_at TEXT)")
    db.execute("INSERT INTO ai_runs VALUES('old','u','2026-11-08')")
    db.execute("INSERT INTO ai_run_events(run_id,seq,data) VALUES(?,?,?)", ("old", 4, json.dumps({"type": "question", "data": {"id": 1, "question": "existing"}})))
    db.commit()
    ai_runs.ensure_tables()
    ai_runs.ensure_tables()
    row = db.execute("SELECT * FROM ai_runs WHERE run_id='old'").fetchone()
    assert row["event_seq"] == 4 and row["attempt"] == 1
    assert json.loads(row["snapshot"])["questions"][0]["question"] == "existing"
