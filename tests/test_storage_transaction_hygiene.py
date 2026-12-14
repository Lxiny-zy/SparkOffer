from __future__ import annotations

import sqlite3

import pytest

from backend.storage import (
    audit,
    database,
    index_build_logs,
    llm_attempts,
    llm_usage_store,
    rag_eval_store,
    rag_metrics_store,
)
from backend.storage.sessions import create_session


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    original_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "transactions.db")
    database._local.conn = None
    database.init_all_tables()
    try:
        yield database.get_db()
    finally:
        conn = getattr(database._local, "conn", None)
        if conn is not None:
            conn.close()
        database._local.conn = original_conn


class _CommitFailureConnection:
    """Let a write succeed, then simulate SQLite failing at commit time."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def commit(self):
        raise sqlite3.OperationalError("synthetic commit failure")


def _assert_failed_transaction_was_rolled_back(conn, *, followup_sql=None):
    assert conn.in_transaction is False
    # A later unrelated write/commit must not publish the telemetry row that
    # its caller observed as failed.
    conn.execute(
        followup_sql
        or "INSERT INTO audit_logs(event, detail) VALUES ('transaction-test', '')"
    )
    conn.commit()


def test_index_build_log_retention_error_rolls_back_insert(isolated_db):
    conn = isolated_db
    assert index_build_logs.record_index_build(scope="topic", topic="before")
    conn.executemany(
        "INSERT INTO index_build_logs(scope,topic,created_at) VALUES('topic',?,?)",
        [(f"history-{index}", "2026-01-01T00:00:00+00:00") for index in range(499)],
    )
    conn.commit()
    conn.execute(
        "CREATE TRIGGER fail_index_build_log_retention BEFORE DELETE ON index_build_logs "
        "BEGIN SELECT RAISE(ABORT, 'synthetic retention failure'); END"
    )
    conn.commit()

    assert not index_build_logs.record_index_build(scope="topic", topic="after")
    assert conn.execute("SELECT COUNT(*) FROM index_build_logs").fetchone()[0] == 500
    assert conn.execute(
        "SELECT COUNT(*) FROM index_build_logs WHERE topic='after'"
    ).fetchone()[0] == 0
    _assert_failed_transaction_was_rolled_back(conn)
    assert conn.execute("SELECT COUNT(*) FROM index_build_logs").fetchone()[0] == 500


def test_llm_usage_commit_failure_rolls_back_telemetry(isolated_db, monkeypatch):
    conn = isolated_db
    monkeypatch.setattr(llm_usage_store, "get_db", lambda: _CommitFailureConnection(conn))

    assert not llm_usage_store.record_usage(request_id="req", call_kind="invoke", input_tokens=12)

    assert conn.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 0
    _assert_failed_transaction_was_rolled_back(
        conn,
        followup_sql="INSERT INTO users(id,email,password) VALUES ('followup','followup@example.com','')",
    )
    assert conn.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 0


def test_llm_attempt_telemetry_commit_failures_do_not_leak_writes(isolated_db, monkeypatch):
    conn = isolated_db
    fields = {"attempt_id": "attempt-1", "call_id": "call-1", "run_id": "run-1"}
    monkeypatch.setattr(llm_attempts, "get_db", lambda: _CommitFailureConnection(conn))

    llm_attempts.start_attempt(**fields)
    assert conn.execute("SELECT COUNT(*) FROM llm_attempts").fetchone()[0] == 0
    assert conn.in_transaction is False

    monkeypatch.setattr(llm_attempts, "get_db", lambda: conn)
    llm_attempts.start_attempt(**fields)
    monkeypatch.setattr(llm_attempts, "get_db", lambda: _CommitFailureConnection(conn))
    llm_attempts.finish_attempt(
        "attempt-1", status="succeeded", error_type=None, queue_ms=1,
        first_output_ms=2, latency_ms=3, usage={},
    )

    row = conn.execute(
        "SELECT status, latency_ms FROM llm_attempts WHERE attempt_id='attempt-1'"
    ).fetchone()
    assert tuple(row) == ("running", None)
    _assert_failed_transaction_was_rolled_back(conn)
    assert tuple(conn.execute(
        "SELECT status, latency_ms FROM llm_attempts WHERE attempt_id='attempt-1'"
    ).fetchone()) == ("running", None)


def test_audit_write_failure_rolls_back_before_propagating(isolated_db):
    conn = isolated_db
    conn.execute(
        "CREATE TRIGGER fail_audit_insert BEFORE INSERT ON audit_logs "
        "BEGIN SELECT RAISE(ABORT, 'synthetic audit failure'); END"
    )
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="synthetic audit failure"):
        audit.log_event("synthetic")

    _assert_failed_transaction_was_rolled_back(
        conn,
        followup_sql="INSERT INTO users(id,email,password) VALUES ('audit-followup','audit-followup@example.com','')",
    )
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_logs WHERE event='synthetic'"
    ).fetchone()[0] == 0


def test_rag_metric_write_failure_rolls_back_before_propagating(isolated_db):
    conn = isolated_db
    create_session("rag-transaction", "topic_drill", "python", user_id="u1")
    conn.execute(
        "CREATE TRIGGER fail_rag_metric_insert BEFORE INSERT ON rag_metrics "
        "BEGIN SELECT RAISE(ABORT, 'synthetic metric failure'); END"
    )
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="synthetic metric failure"):
        rag_metrics_store.save_rag_metrics(
            "rag-transaction", "u1", "python", "question_gen", relevance=0.5,
        )

    _assert_failed_transaction_was_rolled_back(conn)
    assert conn.execute("SELECT COUNT(*) FROM rag_metrics").fetchone()[0] == 0


def test_rag_eval_commit_failure_rolls_back_run(isolated_db, monkeypatch):
    conn = isolated_db
    monkeypatch.setattr(rag_eval_store, "get_db", lambda: _CommitFailureConnection(conn))

    with pytest.raises(sqlite3.OperationalError, match="synthetic commit failure"):
        rag_eval_store.save_rag_eval_run(
            job_id="eval-transaction",
            user_id="u1",
            topic="python",
            scope="topic",
            n_questions=1,
            k=3,
            judge_mode="standard",
            hit_at_k=1.0,
            mrr=1.0,
            context_precision=1.0,
            context_recall=1.0,
            faithfulness=None,
            answer_relevancy=None,
            answer_correctness=None,
            status="completed",
        )

    assert conn.execute(
        "SELECT COUNT(*) FROM rag_eval_runs WHERE job_id='eval-transaction'"
    ).fetchone()[0] == 0
    _assert_failed_transaction_was_rolled_back(conn)


def test_write_tx_resets_stale_transaction_and_rolls_back_on_error(isolated_db):
    conn = isolated_db
    # Leave a stale uncommitted write on the thread-local connection.
    conn.execute("INSERT INTO audit_logs(event, detail) VALUES ('stale-before', '')")
    assert conn.in_transaction is True

    with database.write_tx(conn, immediate=True) as tx:
        tx.execute("INSERT INTO audit_logs(event, detail) VALUES ('committed-after', '')")

    assert conn.in_transaction is False
    events = [row[0] for row in conn.execute("SELECT event FROM audit_logs").fetchall()]
    assert events == ["committed-after"]

    with pytest.raises(RuntimeError, match="boom"):
        with database.write_tx(conn, immediate=True) as tx:
            tx.execute("INSERT INTO audit_logs(event, detail) VALUES ('rolled-back', '')")
            raise RuntimeError("boom")

    assert conn.in_transaction is False
    events = [row[0] for row in conn.execute("SELECT event FROM audit_logs").fetchall()]
    assert events == ["committed-after"]


def test_qa_save_message_rolls_back_insert_when_session_timestamp_update_fails(isolated_db):
    from backend.storage import qa_sessions

    conn = isolated_db
    sid = qa_sessions.create_session("u1", "qa")["id"]
    conn.execute(
        "CREATE TRIGGER fail_qa_session_update BEFORE UPDATE ON qa_sessions "
        "BEGIN SELECT RAISE(ABORT, 'synthetic qa_session update failure'); END"
    )
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="synthetic qa_session update failure"):
        qa_sessions.save_message(sid, "u1", "user", "hello")

    _assert_failed_transaction_was_rolled_back(conn)
    assert conn.execute(
        "SELECT COUNT(*) FROM qa_messages WHERE session_id = ?", (sid,)
    ).fetchone()[0] == 0


def test_commit_failures_roll_back_across_repositories(isolated_db, monkeypatch):
    from backend.storage import (
        algorithm,
        favorites,
        knowledge_cards,
        live_sessions,
        resume_card_index,
        sessions,
    )

    conn = isolated_db
    create_session("s1", "topic_drill", "python", user_id="u1")
    knowledge_cards.upsert_cards("u1", "python", "understand", [{
        "id": "card-1", "title": "t", "knowledge": "k", "source_refs": [],
    }])

    for mod in (sessions, live_sessions, algorithm, favorites, knowledge_cards, resume_card_index, rag_eval_store):
        monkeypatch.setattr(mod, "get_db", lambda: _CommitFailureConnection(conn))

    with pytest.raises(sqlite3.OperationalError):
        sessions.append_messages("s1", [{"role": "user", "content": "hi"}], user_id="u1")
    assert conn.in_transaction is False

    with pytest.raises(sqlite3.OperationalError):
        live_sessions.save_live_session("ls1", "drill", "u1", {"a": 1})
    assert conn.in_transaction is False

    with pytest.raises(sqlite3.OperationalError):
        algorithm.add_algorithm_card(user_id="u1", title="Two Sum", problem_text="desc")
    assert conn.in_transaction is False

    with pytest.raises(sqlite3.OperationalError):
        favorites.add_favorite(user_id="u1", question="What is GIL?")
    assert conn.in_transaction is False

    with pytest.raises(sqlite3.OperationalError):
        knowledge_cards.delete_card(user_id="u1", card_id="card-1")
    assert conn.in_transaction is False

    with pytest.raises(sqlite3.OperationalError):
        resume_card_index.mark_build_started("u1")
    assert conn.in_transaction is False

    with pytest.raises(sqlite3.OperationalError):
        rag_eval_store.claim_rag_eval_start_request("u1", "k1", "h1", "j1")
    assert conn.in_transaction is False


def test_explicit_begin_writers_survive_preexisting_stale_transaction(isolated_db):
    from backend.storage import (
        ai_runs,
        assistant_actions,
        assistant_chats,
        assistant_turns,
        learning_activity,
        qa_sessions,
        workspace,
    )

    conn = isolated_db
    create_session("act-sess", "topic_drill", "python", user_id="u1")

    def leave_stale():
        conn.execute("INSERT INTO audit_logs(event, detail) VALUES ('stale', '')")
        assert conn.in_transaction is True

    leave_stale()
    run = ai_runs.create_run("u1", "rk1", "interview", {"topic": "python"})
    assert run["status"] == "queued" and conn.in_transaction is False

    leave_stale()
    assert ai_runs.read_replay(run["run_id"], "u1") is not None
    assert conn.in_transaction is False

    leave_stale()
    target = workspace.save_target("u1", {"company": "Acme"})
    assert target["company"] == "Acme" and conn.in_transaction is False

    leave_stale()
    action_id = assistant_actions.create_action("u1", "topic_drill", "python")
    assert action_id and conn.in_transaction is False

    leave_stale()
    assistant_chats.clear_history("u1")
    assert conn.in_transaction is False

    leave_stale()
    turn_id = assistant_turns.create("u1")
    leave_stale()
    assert assistant_turns.detail(turn_id, "u1") is not None
    assert conn.in_transaction is False

    leave_stale()
    learning_activity.save_reflection("act-sess", "u1", "good", True)
    assert conn.in_transaction is False

    sid = qa_sessions.create_session("u1", "qa")["id"]
    leave_stale()
    assert qa_sessions.delete_session_checked(sid, "u1") == "deleted"
    assert conn.in_transaction is False


def test_required_indexes_and_sargable_telemetry_queries(isolated_db):
    conn = isolated_db
    ai_run_indexes = {row[1] for row in conn.execute("PRAGMA index_list(ai_runs)")}
    assert {"idx_ai_runs_active", "idx_ai_runs_user_session"} <= ai_run_indexes

    rag_metric_indexes = {row[1] for row in conn.execute("PRAGMA index_list(rag_metrics)")}
    assert "idx_rag_metrics_session" in rag_metric_indexes

    qa_ingest_indexes = {row[1] for row in conn.execute("PRAGMA index_list(qa_ingest_requests)")}
    assert "idx_qa_ingest_session" in qa_ingest_indexes

    usage_plan = " ".join(
        str(row["detail"])
        for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM llm_usage "
            "WHERE created_at >= datetime('now', '-24 hours')"
        ).fetchall()
    )
    assert "idx_llm_usage_created" in usage_plan

    attempts_plan = " ".join(
        str(row["detail"])
        for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM llm_attempts "
            "WHERE created_at >= datetime('now', '-24 hours')"
        ).fetchall()
    )
    assert "idx_llm_attempts_created" in attempts_plan


def test_utc_timestamps_in_rebuild_queue_and_markdown_exports(isolated_db):
    from backend.storage import algorithm, favorites, rebuild_queue

    conn = isolated_db
    conn.execute(
        "INSERT INTO pending_index_rebuilds "
        "(user_id, topic, reason, status, attempts, generation, force_invalidate, created_at, updated_at) "
        "VALUES ('u1', 'python', 'test', 'pending', 0, 'gen1', 0, 0.0, 0.0)"
    )
    conn.commit()
    pending = rebuild_queue.list_pending()
    assert pending[0]["updated_at_iso"] == "1970-01-01T00:00:00+00:00"

    algo_md = algorithm.export_algorithm_cards(user_id="u1", fmt="markdown")
    assert "UTC" in algo_md.splitlines()[1]

    fav_md = favorites.export_favorites(user_id="u1", fmt="markdown")
    assert "UTC" in fav_md.splitlines()[1]


def test_get_session_guards_nullable_json_columns(isolated_db):
    from backend.storage import sessions

    conn = isolated_db
    conn.execute(
        "INSERT INTO sessions "
        "(session_id, mode, topic, meta, questions, transcript, scores, weak_points, overall, reference_answers, user_id) "
        "VALUES ('null-json', 'topic_drill', 'python', NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'u1')"
    )
    conn.commit()

    loaded = sessions.get_session("null-json", user_id="u1")
    assert loaded is not None
    assert loaded["transcript"] == []
    assert loaded["questions"] == []
    assert loaded["scores"] == []
    assert loaded["weak_points"] == []
    assert loaded["meta"] == {}
    assert loaded["overall"] == {}
    assert loaded["reference_answers"] == {}


def test_index_build_logs_initialized_once_per_db_path_and_handles_db_switch(isolated_db, tmp_path, monkeypatch):
    conn = isolated_db
    # init_all_tables() already created index_build_logs and cached DB_PATH.
    tables = {
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "index_build_logs" in tables

    ddl_calls = []

    class _SpyConn:
        def __getattr__(self, name):
            return getattr(conn, name)

        def execute(self, sql, *args, **kwargs):
            if "CREATE TABLE" in sql and "index_build_logs" in sql:
                ddl_calls.append(sql)
            return conn.execute(sql, *args, **kwargs)

    # Swap _local.conn to our spy so _db_cache_key still sees the cached path.
    monkeypatch.setattr(database._local, "conn", _SpyConn())
    assert index_build_logs.record_index_build(scope="topic", topic="python") is True
    assert len(index_build_logs.list_recent_index_builds(limit=5)) == 1
    assert ddl_calls == []

    # Switching DB_PATH to a brand new DB file (without calling init_all_tables)
    # must still lazily initialize the table once.
    new_path = tmp_path / "other.db"
    monkeypatch.setattr(database, "DB_PATH", new_path)
    database._local.conn = None
    assert index_build_logs.record_index_build(scope="topic", topic="redis") is True
    assert len(index_build_logs.list_recent_index_builds(limit=5)) == 1
    database._local.conn.close()
    database._local.conn = conn


def test_rag_eval_lease_comparison_handles_mixed_sqlite_and_iso_utc_formats(isolated_db):
    from datetime import datetime, timezone

    conn = isolated_db
    # Same-day timestamp in SQLite space-separated UTC format:
    # lexicographically "YYYY-MM-DD 23:59:59" < "YYYY-MM-DDT00:00:01+00:00"
    # because ' ' (0x20) < 'T' (0x54), even though 23:59:59 is later!
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sqlite_future = f"{today} 23:59:59"
    # Only run same-day edge case if we're not literally at 23:59:59 UTC; otherwise use tomorrow.
    if datetime.now(timezone.utc).strftime("%H:%M:%S") >= "23:59:50":
        sqlite_future = "2099-01-01 23:59:59"

    state, job_id, token = rag_eval_store.claim_rag_eval_start_request(
        "u1", "k-mixed", "h-mixed", "j-mixed",
    )
    assert state == "claimed" and token
    conn.execute(
        "UPDATE rag_eval_start_requests SET lease_expires_at = ? "
        "WHERE user_id = 'u1' AND idempotency_key = 'k-mixed'",
        (sqlite_future,),
    )
    conn.commit()

    # Must recognize the SQLite-formatted future lease as active (not expired).
    row = rag_eval_store.get_rag_eval_start_request("u1", "k-mixed")
    assert row is not None and row["lease_active"] is True
    assert rag_eval_store.reclaim_rag_eval_start_request("u1", "k-mixed", "h-mixed", job_id) is None
    assert rag_eval_store.renew_rag_eval_start_request("u1", "k-mixed", "h-mixed", job_id, token) is True

    # Reset back to SQLite-formatted future timestamp and verify save_rag_eval_run accepts it.
    conn.execute(
        "UPDATE rag_eval_start_requests SET lease_expires_at = ? "
        "WHERE user_id = 'u1' AND idempotency_key = 'k-mixed'",
        (sqlite_future,),
    )
    conn.commit()
    run_id = rag_eval_store.save_rag_eval_run(
        job_id=job_id,
        user_id="u1",
        topic="python",
        scope="topic",
        n_questions=1,
        k=3,
        judge_mode="none",
        hit_at_k=1.0,
        mrr=1.0,
        context_precision=1.0,
        context_recall=1.0,
        faithfulness=None,
        answer_relevancy=None,
        answer_correctness=None,
        status="completed",
        durable_claim=("u1", "k-mixed", "h-mixed", job_id, token),
    )
    assert run_id > 0
