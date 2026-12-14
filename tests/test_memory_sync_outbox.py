"""Tests for crash-safe profile -> vector memory sync outbox and diagnostics wiring."""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.embedding_tasks as et
import backend.memory as memory
import backend.storage.database as database
import backend.vector_memory as vector_memory
from backend.auth import require_owner
from backend.routers import diagnostics
from backend.storage import assistant_turns, memory_sync_outbox


@pytest.fixture
def isolated_db(tmp_path):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "memory_outbox.db"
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


def _isolated_queue(monkeypatch, *, max_queue_size: int = 10) -> et.EmbeddingTaskQueue:
    q = et.EmbeddingTaskQueue(max_workers=1, max_queue_size=max_queue_size)
    q._queue = asyncio.PriorityQueue(maxsize=max_queue_size)
    q._started = True
    monkeypatch.setattr(et, "_task_queue", q)
    return q


# ── Outbox storage invariants ──


def test_mark_clear_and_aba_hash_fencing(isolated_db):
    h1 = memory_sync_outbox.mark_pending(
        "u1",
        "s1",
        {"topic": "redis", "summary": "first summary", "weak_points": []},
        operation_id="op-1",
        topic="redis",
    )
    assert h1

    rows = memory_sync_outbox.list_pending()
    assert len(rows) == 1
    assert rows[0]["user_id"] == "u1"
    assert rows[0]["session_id"] == "s1"
    assert rows[0]["status"] == "pending"
    assert rows[0]["attempts"] == 0
    assert "payload_json" not in rows[0]
    assert rows[0]["updated_at_iso"].endswith("+00:00")

    # A newer update for the same (user_id, session_id) produces a new hash.
    h2 = memory_sync_outbox.mark_pending(
        "u1",
        "s1",
        {"topic": "redis", "summary": "second summary", "weak_points": []},
        operation_id="op-2",
        topic="redis",
    )
    assert h2 and h2 != h1

    # Stale worker with h1 cannot clear or charge failure against h2.
    assert memory_sync_outbox.clear_pending("u1", "s1", expected_hash=h1) is False
    memory_sync_outbox.record_failure("u1", "s1", "stale error", expected_hash=h1)
    row = memory_sync_outbox.list_pending()[0]
    assert row["payload_hash"] == h2
    assert row["attempts"] == 0
    assert row["last_error"] == ""

    # Matching h2 clears the row.
    assert memory_sync_outbox.clear_pending("u1", "s1", expected_hash=h2) is True
    assert memory_sync_outbox.list_pending() == []


def test_failure_counting_parks_failed_and_fresh_payload_resets(isolated_db):
    h1 = memory_sync_outbox.mark_pending("u1", "s1", {"summary": "v1"}, topic="python")
    for idx in range(memory_sync_outbox.MAX_ATTEMPTS - 1):
        memory_sync_outbox.record_failure(
            "u1",
            "s1",
            f"err-{idx} Bearer sk-secret1234567890",
            expected_hash=h1,
        )
        row = memory_sync_outbox.list_pending()[0]
        assert row["status"] == "pending"
        assert row["attempts"] == idx + 1
        assert "sk-secret" not in row["last_error"]

    # Final failure parks row as failed.
    memory_sync_outbox.record_failure("u1", "s1", "final failure", expected_hash=h1)
    row = memory_sync_outbox.list_pending(include_failed=True)[0]
    assert row["status"] == "failed"
    assert row["attempts"] == memory_sync_outbox.MAX_ATTEMPTS
    assert memory_sync_outbox.list_pending(include_failed=False) == []
    assert memory_sync_outbox.summary() == {
        "pending": 0,
        "failed": 1,
        "total": 1,
        "max_attempts": memory_sync_outbox.MAX_ATTEMPTS,
    }

    # Fresh payload write resets status, attempts, and last_error.
    h2 = memory_sync_outbox.mark_pending("u1", "s1", {"summary": "v2"}, topic="python")
    assert h2 != h1
    row = memory_sync_outbox.list_pending()[0]
    assert row["status"] == "pending"
    assert row["attempts"] == 0
    assert row["last_error"] == ""
    assert memory_sync_outbox.summary()["pending"] == 1


def test_requeue_pending_recovers_pending_skips_failed_and_handles_corrupt_json(isolated_db, monkeypatch):
    h_ok = memory_sync_outbox.mark_pending(
        "u1",
        "s-ok",
        {
            "topic": "mysql",
            "summary": "learned mvcc",
            "weak_points": [{"point": "gap lock", "topic": "mysql"}],
            "strong_points": [{"point": "b+tree", "topic": "mysql"}],
            "insight_text": "extra insight",
        },
        operation_id="op-ok",
        topic="mysql",
    )
    h_fail = memory_sync_outbox.mark_pending("u1", "s-failed", {"summary": "broken"}, topic="mysql")
    for _ in range(memory_sync_outbox.MAX_ATTEMPTS):
        memory_sync_outbox.record_failure("u1", "s-failed", "boom", expected_hash=h_fail)

    # Insert one corrupt JSON row directly to ensure recovery isolates it.
    with database.write_tx(database.get_db()) as conn:
        conn.execute(
            """
            INSERT INTO pending_memory_sync (
                user_id, session_id, operation_id, topic,
                payload_json, payload_hash, status, attempts,
                last_error, created_at, updated_at
            ) VALUES ('u1', 's-corrupt', '', 'mysql', '{bad json', 'h-bad', 'pending', 0, '', 1.0, 1.0)
            """
        )

    calls: list[dict] = []

    def fake_schedule(**kwargs):
        calls.append(kwargs)
        return True

    monkeypatch.setattr(et, "schedule_memory_indexing", fake_schedule)
    result = memory_sync_outbox.requeue_pending()

    assert result == {"found": 2, "requeued": 1, "skipped": 1}
    assert len(calls) == 1
    assert calls[0]["user_id"] == "u1"
    assert calls[0]["session_id"] == "s-ok"
    assert calls[0]["topic"] == "mysql"
    assert calls[0]["summary"] == "learned mvcc"
    assert calls[0]["operation_id"] == "op-ok"
    assert calls[0]["outbox_hash"] == h_ok

    corrupt_row = next(r for r in memory_sync_outbox.list_pending() if r["session_id"] == "s-corrupt")
    assert corrupt_row["attempts"] == 1
    assert "Corrupt outbox payload" in corrupt_row["last_error"]


# ── Queue integration (drop/crash recovery + completion clearing) ──


def test_schedule_memory_indexing_marks_before_submit_and_clears_on_success(isolated_db, monkeypatch):
    q = _isolated_queue(monkeypatch, max_queue_size=4)
    indexed: list[dict] = []

    async def fake_index_session_memory(**kwargs):
        indexed.append(kwargs)

    monkeypatch.setattr(vector_memory, "index_session_memory", fake_index_session_memory)

    submitted = et.schedule_memory_indexing(
        session_id="sess-42",
        topic="redis",
        summary="reviewed persistence",
        weak_points=[{"point": "aof rewrite", "topic": "redis"}],
        user_id="u-42",
    )
    assert submitted is True
    assert memory_sync_outbox.summary()["pending"] == 1

    # Simulate worker running the queued task.
    task = q._queue.get_nowait()
    assert task.kwargs["outbox_hash"]
    asyncio.run(task.func(*task.args, **task.kwargs))

    assert len(indexed) == 1
    assert indexed[0]["session_id"] == "sess-42"
    assert memory_sync_outbox.list_pending() == []


def test_schedule_memory_indexing_queue_full_drop_preserves_outbox_and_recovers(isolated_db, monkeypatch):
    q = _isolated_queue(monkeypatch, max_queue_size=1)
    # Fill the single queue slot so the memory task is dropped.
    assert q.submit("blocker:1", lambda: None) is True

    submitted = et.schedule_memory_indexing(
        session_id="sess-drop",
        topic="kafka",
        summary="partition rebalance",
        weak_points=[],
        user_id="u-drop",
    )
    assert submitted is False

    rows = memory_sync_outbox.list_pending()
    assert len(rows) == 1
    assert rows[0]["session_id"] == "sess-drop"
    assert rows[0]["status"] == "pending"
    assert rows[0]["attempts"] == 1
    assert rows[0]["last_error"]

    # After restart (fresh empty queue), requeue_pending recovers the dropped row.
    q2 = _isolated_queue(monkeypatch, max_queue_size=4)
    result = memory_sync_outbox.requeue_pending()
    assert result == {"found": 1, "requeued": 1, "skipped": 0}
    recovered_task = q2._queue.get_nowait()
    assert recovered_task.kwargs["outbox_hash"] == rows[0]["payload_hash"]


def test_schedule_memory_indexing_terminal_failure_records_outbox_failure(isolated_db, monkeypatch):
    async def scenario():
        q = et.EmbeddingTaskQueue(max_workers=1, max_queue_size=4)
        monkeypatch.setattr(et, "_task_queue", q)
        et.get_queue_circuit_breaker().reset()

        async def broken_index(**_kwargs):
            raise RuntimeError("qdrant unavailable")

        monkeypatch.setattr(vector_memory, "index_session_memory", broken_index)

        await q.start()
        try:
            outbox_hash = memory_sync_outbox.mark_pending(
                "u-fail", "sess-fail", {"summary": "will fail"}, topic="os"
            )
            q.submit(
                "memory:u-fail:sess-fail",
                et._do_memory_index,
                "sess-fail",
                "os",
                "will fail",
                [],
                "u-fail",
                None,
                "",
                max_retries=0,
                user_id="u-fail",
                topic="os",
                outbox_hash=outbox_hash,
            )
            await asyncio.wait_for(q._queue.join(), timeout=5.0)
        finally:
            await q.stop()

    asyncio.run(scenario())
    rows = memory_sync_outbox.list_pending()
    assert len(rows) == 1
    assert rows[0]["attempts"] == 1
    assert "qdrant unavailable" in rows[0]["last_error"]


def test_schedule_memory_indexing_skips_outbox_when_session_id_empty(isolated_db, monkeypatch):
    q = _isolated_queue(monkeypatch, max_queue_size=4)
    submitted = et.schedule_memory_indexing(
        session_id=None,
        topic="python",
        summary="ad-hoc note",
        weak_points=[],
        user_id="u-empty",
    )
    assert submitted is True
    assert memory_sync_outbox.list_pending() == []
    task = q._queue.get_nowait()
    assert task.kwargs["outbox_hash"] is None


def test_memory_ensure_profile_artifacts_outbox_lifecycle(isolated_db, monkeypatch, tmp_path):
    monkeypatch.setattr(memory, "_save_insight", lambda *a, **kw: True)

    async def fail_once(**_kwargs):
        raise RuntimeError("transient vector error")

    monkeypatch.setattr(vector_memory, "index_session_memory", fail_once)
    with pytest.raises(RuntimeError, match="transient vector error"):
        asyncio.run(
            memory._ensure_profile_artifacts(
                mode="topic_drill",
                topic="redis",
                session_summary="summary text",
                weak_points=[],
                strong_points=[],
                user_id="u-art",
                operation_id="session-sync:s1:profile",
            )
        )

    rows = memory_sync_outbox.list_pending()
    assert len(rows) == 1
    assert rows[0]["session_id"] == "session-sync:s1:profile"
    assert rows[0]["attempts"] == 1

    async def succeed(**_kwargs):
        return None

    monkeypatch.setattr(vector_memory, "index_session_memory", succeed)
    asyncio.run(
        memory._ensure_profile_artifacts(
            mode="topic_drill",
            topic="redis",
            session_summary="summary text",
            weak_points=[],
            strong_points=[],
            user_id="u-art",
            operation_id="session-sync:s1:profile",
        )
    )
    assert memory_sync_outbox.list_pending() == []


# ── Diagnostics /summary wiring ──


def test_diagnostics_summary_exposes_memory_sync_outbox_and_context_loads(isolated_db, monkeypatch):
    memory_sync_outbox.mark_pending(
        "u-diag",
        "s-diag",
        {"topic": "go", "summary": "goroutines", "weak_points": []},
        topic="go",
    )

    app = FastAPI()
    app.include_router(diagnostics.router)
    app.dependency_overrides[require_owner] = lambda: "owner-1"

    # Case 1: assistant_turns lacks summarize_context_loads -> available=False
    monkeypatch.delattr(assistant_turns, "summarize_context_loads", raising=False)
    client = TestClient(app)
    resp = client.get("/api/diagnostics/summary")
    assert resp.status_code == 200
    body = resp.json()

    outbox_section = body["memory_sync_outbox"]
    assert outbox_section["pending"] == 1
    assert outbox_section["failed"] == 0
    assert outbox_section["total"] == 1
    assert outbox_section["max_attempts"] == memory_sync_outbox.MAX_ATTEMPTS
    assert len(outbox_section["recent"]) == 1
    assert outbox_section["recent"][0]["session_id"] == "s-diag"
    assert "payload_json" not in outbox_section["recent"][0]

    assert body["assistant_context_loads"] == {"available": False}

    # Case 2: assistant_turns exposes summarize_context_loads -> surfaced cleanly
    monkeypatch.setattr(
        assistant_turns,
        "summarize_context_loads",
        lambda: {"total_loads": 3, "total_chars": 4200},
        raising=False,
    )
    resp2 = client.get("/api/diagnostics/summary")
    assert resp2.status_code == 200
    assert resp2.json()["assistant_context_loads"] == {
        "available": True,
        "total_loads": 3,
        "total_chars": 4200,
    }
