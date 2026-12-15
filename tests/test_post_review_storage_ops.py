"""Regression tests for Wave 5 storage, ops, shutdown, and request-guard fixes."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from backend import main
from backend.ai_runtime import TurnBudgetExceeded
from backend.graphs import checkpointer
from backend.routers import rag_eval
from backend.routers import workspace as workspace_router
from backend.storage import (
    database,
    integrity,
    learning_activity,
    maintenance,
    memory_sync_outbox,
    qa_sessions,
    sessions,
)
from backend.storage import workspace as workspace_store
from scripts import migrate_sqlite_to_postgres as pg_migrate

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    with database._connections_lock:
        original_conns = set(database._connections)
        database._connections.clear()
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "wave5.db")
    database._local.conn = None
    database.init_all_tables()
    try:
        yield database.get_db()
    finally:
        database.close_all_connections()
        database.DB_PATH = original_path
        database._local.conn = original_conn
        with database._connections_lock:
            database._connections.clear()
            database._connections.update(original_conns)


# ── M-12 & M-13: connection tracking, close_all_connections, re-entrant write_tx, init order ──


def test_connection_tracking_and_close_all_connections(isolated_db):
    main_conn = isolated_db
    worker_conns: list[sqlite3.Connection] = []

    def worker():
        c = database.get_db()
        c.execute("INSERT INTO audit_logs(event, detail) VALUES ('stale-in-thread', '')")
        assert c.in_transaction is True
        worker_conns.append(c)

    t = threading.Thread(target=worker)
    t.start()
    t.join()

    assert len(worker_conns) == 1
    worker_conn = worker_conns[0]
    with database._connections_lock:
        assert main_conn in database._connections
        assert worker_conn in database._connections

    # Discarding a broken connection replaces it in _connections.
    broken = database.get_db()
    broken.close()
    rebuilt = database.get_db()
    assert rebuilt is not broken
    with database._connections_lock:
        assert broken not in database._connections
        assert rebuilt in database._connections

    database.close_all_connections()
    assert getattr(database._local, "conn", None) is None
    with database._connections_lock:
        assert database._connections == set()
    for closed in (rebuilt, worker_conn):
        with pytest.raises(sqlite3.ProgrammingError):
            closed.execute("SELECT 1")


def test_write_tx_savepoint_reentrancy_and_rollback_isolation(isolated_db):
    conn = isolated_db

    # Inner failure rolls back only the inner savepoint; outer writes survive and commit.
    with database.write_tx(conn, immediate=True):
        conn.execute("INSERT INTO audit_logs(event, detail) VALUES ('outer-ok', '')")
        with pytest.raises(RuntimeError, match="inner-boom"), database.write_tx(conn):
            conn.execute("INSERT INTO audit_logs(event, detail) VALUES ('inner-fail', '')")
            raise RuntimeError("inner-boom")

    events = [r[0] for r in conn.execute("SELECT event FROM audit_logs ORDER BY id").fetchall()]
    assert events == ["outer-ok"]
    assert conn.in_transaction is False

    # Inner success does NOT commit early: outer failure rolls back both outer and inner.
    with pytest.raises(RuntimeError, match="outer-boom"), database.write_tx(conn):
        with database.write_tx(conn):
            conn.execute("INSERT INTO audit_logs(event, detail) VALUES ('inner-before-outer-fail', '')")
        conn.execute("INSERT INTO audit_logs(event, detail) VALUES ('outer-before-fail', '')")
        raise RuntimeError("outer-boom")

    events = [r[0] for r in conn.execute("SELECT event FROM audit_logs ORDER BY id").fetchall()]
    assert events == ["outer-ok"]
    assert conn.in_transaction is False


def test_write_tx_reentrancy_with_commit_failure_wrapper(isolated_db):
    conn = isolated_db

    class _CommitFailureConnection:
        def __init__(self, inner):
            self._conn = inner

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def commit(self):
            raise sqlite3.OperationalError("synthetic commit failure")

    wrapped = _CommitFailureConnection(conn)
    with pytest.raises(sqlite3.OperationalError, match="synthetic commit failure"), database.write_tx(wrapped):
        conn.execute("INSERT INTO audit_logs(event, detail) VALUES ('outer-wrap', '')")
        with database.write_tx(conn):
            conn.execute("INSERT INTO audit_logs(event, detail) VALUES ('inner-plain', '')")

    assert conn.in_transaction is False
    assert conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0] == 0


def test_init_all_tables_runs_orphan_check_after_module_tables(tmp_path, monkeypatch, caplog):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "init_order.db")
    database._local.conn = None
    try:
        database.init_all_tables()
        conn = database.get_db()
        conn.execute(
            "INSERT INTO pending_memory_sync "
            "(user_id, session_id, operation_id, topic, payload_json, payload_hash, status, attempts, last_error, created_at, updated_at) "
            "VALUES ('ghost-user', 's1', 'op1', 'python', '{}', 'h1', 'pending', 0, '', 1.0, 1.0)"
        )
        conn.commit()
        database.close_all_connections()

        with caplog.at_level(logging.WARNING, logger="uvicorn"):
            database.init_all_tables()
        assert "pending_memory_sync->users=1" in caplog.text
    finally:
        database.close_all_connections()
        database.DB_PATH = original_path
        database._local.conn = original_conn


# ── H-15: pending_memory_sync lifecycle & wildcard-safe deletion ──


def test_pending_memory_sync_integrity_and_deletes(isolated_db):
    conn = isolated_db
    conn.execute("INSERT INTO users(id, email, password) VALUES ('u1', 'u1@example.com', 'pw')")
    conn.commit()

    # Orphan user in pending_memory_sync is detected and quarantined.
    memory_sync_outbox.mark_pending("missing-user", "s-orphan", {"summary": "x"})
    findings = integrity.find_orphans(conn)
    assert any(
        f["kind"] == "missing_user" and f["child"] == "pending_memory_sync" and f["count"] == 1
        for f in findings
    )
    rep = integrity.quarantine_orphans(conn, apply=True)
    assert rep["by_table"].get("pending_memory_sync") == 1

    # qa_sessions.delete_session_checked deletes matching pending_memory_sync row.
    qa_sid = qa_sessions.create_session("u1", "qa")["id"]
    memory_sync_outbox.mark_pending("u1", qa_sid, {"summary": "qa"})
    memory_sync_outbox.mark_pending("u1", "other-qa", {"summary": "keep"})
    assert qa_sessions.delete_session_checked(qa_sid, "u1") == "deleted"
    remaining = {r["session_id"] for r in memory_sync_outbox.list_pending()}
    assert remaining == {"other-qa"}

    # sessions.delete_session deletes direct + session-sync:<sid>: rows without LIKE wildcard over-match.
    target_sid = "s_1"
    other_sid = "sX1"
    sessions.create_session(target_sid, "topic_drill", "python", user_id="u1")
    sessions.create_session(other_sid, "topic_drill", "python", user_id="u1")
    memory_sync_outbox.mark_pending("u1", target_sid, {"summary": "direct"})
    memory_sync_outbox.mark_pending("u1", f"session-sync:{target_sid}:profile", {"summary": "prof"}, operation_id=f"session-sync:{target_sid}:profile")
    memory_sync_outbox.mark_pending("u1", "op-key", {"summary": "op"}, operation_id=f"session-sync:{target_sid}:sr:1")
    memory_sync_outbox.mark_pending("u1", f"session-sync:{other_sid}:profile", {"summary": "keep"}, operation_id=f"session-sync:{other_sid}:profile")

    assert sessions.delete_session(target_sid, user_id="u1") is True
    remaining = {r["session_id"] for r in memory_sync_outbox.list_pending()}
    assert remaining == {"other-qa", f"session-sync:{other_sid}:profile"}

    # discard_unready_resume also removes pending_memory_sync + learning rows.
    pending_sid = "res-pending-1"
    sessions.create_session(pending_sid, "resume", user_id="u1", meta={"initialization_status": "pending"})
    learning_activity.record_activity(pending_sid, "u1", "training", int(time.time() // 15), 5000)
    learning_activity.save_reflection(pending_sid, "u1", "note", True)
    memory_sync_outbox.mark_pending("u1", f"session-sync:{pending_sid}:profile", {"summary": "pending"})
    assert sessions.delete_session(pending_sid, user_id="u1", initialization_failure=True) is True
    assert conn.execute("SELECT COUNT(*) FROM learning_activity WHERE session_id = ?", (pending_sid,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM learning_reflections WHERE session_id = ?", (pending_sid,)).fetchone()[0] == 0
    assert f"session-sync:{pending_sid}:profile" not in {r["session_id"] for r in memory_sync_outbox.list_pending()}


def test_clear_data_includes_pending_memory_sync():
    clear_bytes = (REPO_ROOT / "clear_data.sh").read_bytes()
    assert b"\r\n" not in clear_bytes
    assert not clear_bytes.startswith(b"\xef\xbb\xbf")
    assert "pending_memory_sync" in clear_bytes.decode("utf-8")


# ── H-16: Postgres cascade parity, workspace skipped-plan deletion, migration metadata ──


def test_postgres_schema_cascade_and_migration_metadata(tmp_path):
    schema = (REPO_ROOT / "deploy" / "postgres" / "001_initial_schema.sql").read_text(encoding="utf-8")
    assert "ON DELETE CASCADE" not in schema
    assert "REFERENCES training_plans(id, user_id) ON DELETE RESTRICT" in schema
    assert "session_id text NOT NULL REFERENCES sessions(session_id) ON DELETE RESTRICT" in schema
    assert "session_id   text PRIMARY KEY REFERENCES sessions(session_id) ON DELETE RESTRICT" in schema

    assert "context_loads" in pg_migrate.TARGET_NOT_NULL["assistant_turns"]
    assert pg_migrate.JSON_DEFAULTS[("assistant_turns", "context_loads")] == {}
    assert "status" in pg_migrate.TARGET_REQUIRED_COLUMNS["qa_ingest_requests"]

    source = tmp_path / "mig.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT, password TEXT);
        CREATE TABLE qa_sessions (id TEXT PRIMARY KEY, user_id TEXT NOT NULL);
        CREATE TABLE assistant_turns (turn_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, status TEXT, created_at TEXT, context_loads TEXT);
        CREATE TABLE qa_ingest_requests (
            user_id TEXT NOT NULL, session_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
            content_hash TEXT NOT NULL, idempotency_marker TEXT NOT NULL, claim_token TEXT NOT NULL,
            status TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        INSERT INTO users VALUES ('u1', 'u1@example.com', 'pw');
        INSERT INTO qa_sessions VALUES ('q1', 'u1');
        INSERT INTO assistant_turns VALUES ('t1', 'u1', 'running', '2026-01-01T00:00:00Z', NULL);
        INSERT INTO qa_ingest_requests VALUES ('u1', 'q1', 'k1', 'ch', 'im', 'ct', NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    report = pg_migrate.run(source, None, dry_run=True)
    assert report["quarantine_by_table"].get("assistant_turns") == 1
    assert report["quarantine_by_table"].get("qa_ingest_requests") == 1


def test_workspace_replaces_all_skipped_plan_and_deletes_tasks_atomically(isolated_db, monkeypatch):
    conn = isolated_db
    day = date(2026, 12, 15)
    plan = workspace_store.create_plan(
        "u1",
        day.isoformat(),
        "general",
        30,
        [{"kind": "topic_drill", "topic": "python", "title": "Python", "reason": "r", "estimated_minutes": 15, "question_count": 5}],
    )
    task_id = plan["tasks"][0]["id"]
    workspace_store.skip_task("u1", task_id, True)

    monkeypatch.setattr(workspace_router, "load_topics", lambda _uid: {"python": {"name": "Python", "enabled": True}})
    monkeypatch.setattr(workspace_router, "filter_enabled_topics", lambda topics: topics)
    monkeypatch.setattr(workspace_router, "get_profile", lambda _uid: {})
    monkeypatch.setattr(
        workspace_router,
        "recommend_tasks",
        lambda *_a, **_kw: [{"kind": "topic_drill", "topic": "python", "title": "New Python", "reason": "r2", "estimated_minutes": 15, "question_count": 5}],
    )

    new_plan = workspace_router.plan(workspace_router.PlanInput(day=day, minutes=30), user_id="u1")
    assert new_plan["id"] != plan["id"]
    assert conn.execute("SELECT COUNT(*) FROM training_plans WHERE id = ?", (plan["id"],)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM training_tasks WHERE plan_id = ?", (plan["id"],)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM training_tasks WHERE plan_id = ?", (new_plan["id"],)).fetchone()[0] == 1


# ── M-13 & M-14: rag_eval lease recovery, maintenance retention/prune/sizes ──


def test_rag_eval_lease_recovery_uses_julianday_and_write_tx(isolated_db):
    conn = isolated_db
    future_sqlite = "2099-01-01 23:59:59"
    past_sqlite = "2000-01-01 00:00:00"
    now_iso = datetime.now(timezone.utc).isoformat()
    conn.executemany(
        "INSERT INTO rag_eval_start_requests "
        "(user_id, idempotency_key, request_hash, job_id, response_json, claim_token, lease_expires_at, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, '{}', ?, ?, ?, ?)",
        [
            ("u1", "future", "h1", "j1", "tok-future", future_sqlite, now_iso, now_iso),
            ("u1", "past", "h2", "j2", "tok-past", past_sqlite, now_iso, now_iso),
        ],
    )
    conn.commit()

    recovered = rag_eval.recover_rag_eval_leases()
    assert recovered == 1
    assert conn.in_transaction is False
    tok_future = conn.execute(
        "SELECT claim_token FROM rag_eval_start_requests WHERE idempotency_key = 'future'"
    ).fetchone()[0]
    tok_past = conn.execute(
        "SELECT claim_token FROM rag_eval_start_requests WHERE idempotency_key = 'past'"
    ).fetchone()[0]
    assert tok_future != "tok-future"
    assert tok_past == "tok-past"


def test_maintenance_retention_excludes_pending_resume_runs_and_cleans_outbox(isolated_db):
    conn = isolated_db
    old_iso = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    sessions.create_session("pending-res-1", "resume", user_id="u1", meta={"initialization_status": "pending"})
    conn.execute(
        "INSERT INTO ai_runs (run_id, user_id, request_key, kind, payload, payload_hash, status, session_id, created_at, updated_at) "
        "VALUES ('run-pending-res', 'u1', 'rk-keep', 'interview', '{}', 'ph', 'failed', 'pending-res-1', ?, ?)",
        (old_iso, old_iso),
    )
    conn.execute(
        "INSERT INTO ai_runs (run_id, user_id, request_key, kind, payload, payload_hash, status, session_id, created_at, updated_at) "
        "VALUES ('run-old-failed', 'u1', 'rk-drop', 'interview', '{}', 'ph', 'failed', 'other-sess', ?, ?)",
        (old_iso, old_iso),
    )
    old_ts = time.time() - 31 * 86400
    recent_ts = time.time() - 5 * 86400
    conn.executemany(
        "INSERT INTO pending_memory_sync "
        "(user_id, session_id, operation_id, topic, payload_json, payload_hash, status, attempts, last_error, created_at, updated_at) "
        "VALUES (?, ?, '', 'python', '{}', 'h', ?, 5, 'err', ?, ?)",
        [
            ("u1", "ms-old-failed", "failed", old_ts, old_ts),
            ("u1", "ms-recent-failed", "failed", recent_ts, recent_ts),
            ("u1", "ms-old-pending", "pending", old_ts, old_ts),
        ],
    )
    conn.commit()

    deleted = maintenance.run_retention()
    assert deleted.get("ai_runs") == 1
    assert deleted.get("pending_memory_sync") == 1
    run_ids = {r[0] for r in conn.execute("SELECT run_id FROM ai_runs").fetchall()}
    assert run_ids == {"run-pending-res"}
    ms_ids = {r[0] for r in conn.execute("SELECT session_id FROM pending_memory_sync").fetchall()}
    assert ms_ids == {"ms-recent-failed", "ms-old-pending"}

    sizes = maintenance.database_sizes()
    for table in ("pending_memory_sync", "pending_index_rebuilds", "index_build_logs"):
        assert table in sizes["rows"]


# ── H-14, M-08, M-12, L-08: main.py & .dockerignore ──


def test_turn_budget_exception_handler_returns_status_and_detail():
    exc = TurnBudgetExceeded("MODEL_CALL_BUDGET_EXCEEDED", "call limit reached", status_code=409)
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/assistant/chat",
        "headers": [],
        "query_string": b"",
    }
    request = Request(scope)
    response = asyncio.run(main.turn_budget_exception_handler(request, exc))
    assert response.status_code == 409
    assert b"call limit reached" in response.body

    # Also verify end-to-end routing via FastAPI app exception handler lookup.
    @main.app.get("/_test/turn-budget-check", include_in_schema=False)
    def _raise_turn_budget():
        raise TurnBudgetExceeded("TURN_CANCELLED", "cancelled")

    try:
        client = TestClient(main.app, raise_server_exceptions=False)
        resp = client.get("/_test/turn-budget-check")
        assert resp.status_code == 409
        assert resp.json()["detail"] == "cancelled"
        assert "request_id" in resp.json()
    finally:
        main.app.router.routes = [
            r for r in main.app.router.routes if getattr(r, "path", None) != "/_test/turn-budget-check"
        ]


def test_is_large_body_request_hardens_headers():
    limit = main._effective_body_limit("max_request_body_bytes")
    assert main._is_large_body_request({"headers": []}) is True
    assert main._is_large_body_request({"headers": [(b"transfer-encoding", b"gzip"), (b"transfer-encoding", b"chunked")]}) is True
    assert main._is_large_body_request({"headers": [(b"content-length", b"10"), (b"content-length", b"20")]}) is True
    assert main._is_large_body_request({"headers": [(b"content-length", b"-1")]}) is True
    assert main._is_large_body_request({"headers": [(b"content-length", b"1_0")]}) is True
    assert main._is_large_body_request({"headers": [(b"content-length", str(limit + 1).encode("ascii"))]}) is True
    assert main._is_large_body_request({"headers": [(b"content-length", b"128")]}) is False
    assert main._is_large_body_request({"headers": [(b"content-length", b"128"), (b"content-length", b"128")]}) is False


def test_shutdown_databases_uses_saver_lock_and_closes_all_connections(isolated_db, monkeypatch):
    events: list[str] = []

    class _TrackedLock:
        def __enter__(self):
            events.append("lock_enter")

        def __exit__(self, *_args):
            events.append("lock_exit")

    class _FakeConn:
        def execute(self, sql):
            events.append(f"cp:{sql}")

        def close(self):
            events.append("cp_close")

    monkeypatch.setattr(checkpointer, "_saver", SimpleNamespace(lock=_TrackedLock(), conn=_FakeConn()))
    main._shutdown_databases()
    assert events == ["lock_enter", "cp:PRAGMA wal_checkpoint(PASSIVE)", "cp_close", "lock_exit"]
    with database._connections_lock:
        assert database._connections == set()


def test_dockerignore_excludes_pycache_pyc_and_reports_except_baseline():
    lines = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for entry in ("**/__pycache__", "**/*.pyc", "backend/eval/reports/*", "!backend/eval/reports/baseline.json"):
        assert entry in lines
