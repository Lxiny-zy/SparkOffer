"""Durable rebuild ledger + scheduled SQLite maintenance.

These two exist to close silent failure modes on a single-box deployment: a
rebuild lost to a restart, and a database that only grows. The tests pin the
behaviours that make them safe to run unattended — above all, that maintenance
never deletes the user's training history and never prunes a live interview's
graph state.
"""
import asyncio
import sqlite3
import time

import pytest

import backend.storage.database as database
from backend.config import settings
from backend.storage import maintenance, rebuild_queue


@pytest.fixture
def isolated_db(tmp_path):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "maintenance.db"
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


# ── rebuild ledger ──


def test_mark_and_clear_pending(isolated_db):
    rebuild_queue.mark_pending("u1", "python", reason="upload")
    items = rebuild_queue.list_pending()
    assert len(items) == 1
    assert items[0]["user_id"] == "u1"
    assert items[0]["topic"] == "python"
    assert items[0]["status"] == "pending"
    assert items[0]["reason"] == "upload"

    rebuild_queue.clear_pending("u1", "python", items[0]["generation"])
    assert rebuild_queue.list_pending() == []


def test_fresh_request_resets_budget_but_passive_read_preserves_it(isolated_db):
    first = rebuild_queue.mark_pending("u1", "python")
    rebuild_queue.record_failure("u1", "python", "boom", generation=first.generation)
    observed = rebuild_queue.mark_pending("u1", "python", passive=True)
    assert observed.generation == first.generation
    assert rebuild_queue.list_pending()[0]["attempts"] == 1
    second = rebuild_queue.mark_pending("u1", "python", reason="re-requested")

    row = rebuild_queue.list_pending()[0]
    assert second.generation != first.generation
    assert row["attempts"] == 0
    assert row["status"] == "pending"
    assert row["reason"] == "re-requested"


def test_mark_pending_preserves_the_original_reason(isolated_db):
    """Coalescing retains the original trigger for diagnostics."""
    rebuild_queue.mark_pending("u1", "python", reason="upload:3 files")
    rebuild_queue.mark_pending("u1", "python", reason="scheduled")

    row = rebuild_queue.list_pending()[0]
    assert row["reason"] == "upload:3 files"
    # An initially blank reason still accepts the first real one.
    rebuild_queue.mark_pending("u1", "agent")
    rebuild_queue.mark_pending("u1", "agent", reason="scheduled")
    agent_row = next(r for r in rebuild_queue.list_pending() if r["topic"] == "agent")
    assert agent_row["reason"] == "scheduled"


def test_record_failure_parks_row_at_ceiling(isolated_db):
    first = rebuild_queue.mark_pending("u1", "python")
    for i in range(rebuild_queue.MAX_ATTEMPTS):
        rebuild_queue.record_failure("u1", "python", f"failure-{i}", generation=first.generation)

    row = rebuild_queue.list_pending()[0]
    assert row["attempts"] == rebuild_queue.MAX_ATTEMPTS
    assert row["status"] == "failed"
    assert "failure-" in row["last_error"]
    # Still visible — the diagnostics page must be able to explain *why* a topic
    # has no index.
    assert rebuild_queue.stats() == {
        "pending": 0, "failed": 1, "max_attempts": rebuild_queue.MAX_ATTEMPTS,
    }


def test_record_failure_without_prior_marker_still_records(isolated_db):
    """A rebuild triggered by a path that never marked intent must still surface
    its failure rather than vanishing."""
    rebuild_queue.record_failure("u9", "golang", "no marker")
    row = rebuild_queue.list_pending()[0]
    assert row["user_id"] == "u9"
    assert row["attempts"] == 1
    assert row["last_error"] == "no marker"


def test_record_failure_truncates_long_errors(isolated_db):
    rebuild_queue.record_failure("u1", "python", "x" * 5000)
    assert len(rebuild_queue.list_pending()[0]["last_error"]) <= 500


def test_list_pending_filters_by_status(isolated_db):
    rebuild_queue.mark_pending("u1", "a")
    first = rebuild_queue.mark_pending("u1", "b")
    for _ in range(rebuild_queue.MAX_ATTEMPTS):
        rebuild_queue.record_failure("u1", "b", "err", generation=first.generation)

    assert [r["topic"] for r in rebuild_queue.list_pending(status="pending")] == ["a"]
    assert [r["topic"] for r in rebuild_queue.list_pending(status="failed")] == ["b"]


def test_requeue_pending_resubmits_and_skips_exhausted(isolated_db, monkeypatch):
    rebuild_queue.mark_pending("u1", "fresh")
    first = rebuild_queue.mark_pending("u1", "exhausted")
    for _ in range(rebuild_queue.MAX_ATTEMPTS):
        rebuild_queue.record_failure("u1", "exhausted", "err", generation=first.generation)

    submitted = []

    class _Result:
        submitted = True

    def fake_schedule(topic, user_id, **kwargs):
        submitted.append((user_id, topic))
        return _Result()

    monkeypatch.setattr(
        "backend.embedding_tasks.try_schedule_index_rebuild", fake_schedule,
    )
    result = rebuild_queue.requeue_pending()

    assert submitted == [("u1", "fresh")]
    assert result["requeued"] == 1


def test_mark_pending_ignores_blank_identifiers(isolated_db):
    rebuild_queue.mark_pending("", "python")
    rebuild_queue.mark_pending("u1", "")
    assert rebuild_queue.list_pending() == []


def _queue_without_workers(monkeypatch):
    """A deterministic real queue; the tests drive individual tasks inline."""
    from backend import embedding_tasks as et

    q = et.EmbeddingTaskQueue()
    q._queue = asyncio.PriorityQueue()
    q._started = True
    monkeypatch.setattr(et, "_task_queue", q)
    return q


def test_coalesced_generation_survives_old_completion_and_process_loss(isolated_db, monkeypatch):
    from backend import embedding_tasks as et, indexer

    built, forced = [], []
    monkeypatch.setattr(indexer, "build_topic_index", lambda *a, **kw: built.append(a))
    monkeypatch.setattr(indexer, "invalidate_topic_index", lambda *a: forced.append(a))
    q = _queue_without_workers(monkeypatch)
    assert et.try_schedule_index_rebuild("py", "u").submitted
    old = q._queue.get_nowait()
    assert et.try_schedule_index_rebuild("py", "u", force_invalidate=True).reason == "followup_queued"
    assert et.try_schedule_index_rebuild("py", "u").reason == "followup_queued"
    assert et.try_schedule_index_rebuild("py", "u", passive=True).reason == "already_queued"
    latest = q._followup_tasks[old.task_id]
    generation = latest.kwargs["intent_generation"]
    assert latest.kwargs["force_invalidate"]
    old.func(*old.args, **old.kwargs)
    q._record_durable_failure(old, "late failure cannot charge new intent")
    debt = rebuild_queue.list_pending()[0]
    assert debt["generation"] == generation and debt["attempts"] == 0
    # A lost in-memory follow-up is recoverable with the exact same scope/budget.
    rebuild_queue.record_failure("u", "py", "previous execution", generation=generation)
    new_queue = _queue_without_workers(monkeypatch)
    assert rebuild_queue.requeue_pending() == {"found": 1, "requeued": 1, "skipped": 0}
    resumed = new_queue._queue.get_nowait()
    assert resumed.kwargs == latest.kwargs
    assert rebuild_queue.list_pending()[0]["attempts"] == 1
    resumed.func(*resumed.args, **resumed.kwargs)
    assert rebuild_queue.list_pending() == [] and len(built) == 2 and len(forced) == 1
    # No ABA on delete then re-create, and old failures cannot resurrect old rows.
    q._record_durable_failure(old, "even later")
    assert rebuild_queue.list_pending() == []
    next_intent = rebuild_queue.mark_pending("u", "py")
    assert next_intent.generation != generation
    rebuild_queue.clear_pending("u", "py", generation)
    assert rebuild_queue.list_pending()[0]["generation"] == next_intent.generation


def test_one_terminal_failure_not_three_internal_attempts(isolated_db, monkeypatch):
    from backend import embedding_tasks as et, indexer

    q = _queue_without_workers(monkeypatch)
    monkeypatch.setattr(et, "_queue_circuit_breaker", et.EmbeddingCircuitBreaker())
    attempts = []

    def fail(*a, **kw):
        attempts.append(1)
        raise ValueError("bad input")

    monkeypatch.setattr(indexer, "build_topic_index", fail)
    monkeypatch.setattr(q, "_spawn_retry", lambda *a: None)
    assert et.try_schedule_index_rebuild("py", "u").submitted
    task = q._queue.get_nowait()
    for expected in [0, 0, 1]:
        asyncio.run(q._execute_task(task))
        debt = rebuild_queue.list_pending()[0]
        assert debt["attempts"] == expected
    assert len(attempts) == 3 and "bad input" in debt["last_error"]
    for _ in range(rebuild_queue.MAX_ATTEMPTS - 1):
        rebuild_queue.record_failure("u", "py", "bad", generation=debt["generation"])
    _queue_without_workers(monkeypatch)
    assert et.try_schedule_index_rebuild("py", "u", passive=True).reason == "retry_exhausted"
    assert rebuild_queue.requeue_pending()["requeued"] == 0
    assert et.try_schedule_index_rebuild("py", "u").submitted
    fresh = rebuild_queue.list_pending()[0]
    assert fresh["generation"] != debt["generation"] and fresh["attempts"] == 0
    assert fresh["last_error"] == "" and fresh["status"] == "pending"


def test_upgrade_legacy_pending_rebuilds_preserves_data_and_exhaustion(isolated_db):
    conn = database.get_db()
    conn.execute("DROP TABLE pending_index_rebuilds")  # isolated legacy database fixture only
    conn.execute("""CREATE TABLE pending_index_rebuilds (user_id TEXT,topic TEXT,reason TEXT,status TEXT,
        attempts INTEGER,last_error TEXT,created_at REAL,updated_at REAL,PRIMARY KEY(user_id,topic))""")
    conn.executemany("INSERT INTO pending_index_rebuilds VALUES ('u',?,'upload','pending',?,'error',1,2)",
                     [("active", 2), ("exhausted", rebuild_queue.MAX_ATTEMPTS)])
    conn.commit()
    rebuild_queue.ensure_tables()
    rebuild_queue.ensure_tables()
    active, exhausted = sorted(rebuild_queue.list_pending(), key=lambda r: r["topic"])
    assert (active["attempts"], active["generation"], active["force_invalidate"]) == (2, "legacy", 0)
    assert exhausted["status"] == "failed" and exhausted["reason"] == "upload"


# ── retention ──


def _insert_metric(user_id: str, session_id: str, created_at: str):
    database.get_db().execute(
        "INSERT INTO rag_metrics (session_id, user_id, topic, stage, created_at) "
        "VALUES (?, ?, 'python', 'question_gen', ?)",
        (session_id, user_id, created_at),
    )
    database.get_db().commit()


def test_retention_expires_old_telemetry(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "retention_days_rag_metrics", 30)
    _insert_metric("u1", "old", "2000-01-01 00:00:00")
    _insert_metric("u1", "new", time.strftime("%Y-%m-%d %H:%M:%S"))

    deleted = maintenance.run_retention()

    assert deleted.get("rag_metrics") == 1
    remaining = database.get_db().execute(
        "SELECT session_id FROM rag_metrics"
    ).fetchall()
    assert [r[0] for r in remaining] == ["new"]


def test_retention_zero_days_keeps_everything(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "retention_days_rag_metrics", 0)
    _insert_metric("u1", "ancient", "1999-01-01 00:00:00")

    assert maintenance.run_retention().get("rag_metrics") is None
    assert database.get_db().execute("SELECT COUNT(*) FROM rag_metrics").fetchone()[0] == 1


def test_retention_handles_both_timestamp_formats(isolated_db, monkeypatch):
    """created_at carries a mix of SQLite's "… …" default and Python's "…T…"
    isoformat. A string comparison would mis-order the two; julianday must not."""
    monkeypatch.setattr(settings, "retention_days_rag_metrics", 30)
    _insert_metric("u1", "old-space", "2001-01-01 00:00:00")
    _insert_metric("u1", "old-iso", "2001-01-01T00:00:00")

    assert maintenance.run_retention().get("rag_metrics") == 2


def test_retention_keeps_unparseable_timestamps(isolated_db, monkeypatch):
    """An unreadable timestamp is ambiguous, so it is kept — deleting on a parse
    failure would be an unrecoverable guess."""
    monkeypatch.setattr(settings, "retention_days_rag_metrics", 1)
    _insert_metric("u1", "garbage", "not-a-timestamp")

    maintenance.run_retention()
    assert database.get_db().execute("SELECT COUNT(*) FROM rag_metrics").fetchone()[0] == 1


# ── live-session expiry: both timestamp shapes are UTC, so the cutoff must be ──


def test_live_session_cleanup_agrees_with_both_timestamp_shapes(isolated_db):
    """``save_live_session`` writes UTC-aware ISO; the column default writes UTC
    "YYYY-MM-DD HH:MM:SS". A localtime cutoff would compare one of them against a
    clock offset by the host's timezone, expiring fresh rows early (or keeping
    stale ones) purely as a function of where the box happens to be."""
    from backend.storage.live_sessions import cleanup_expired_sessions, save_live_session

    conn = database.get_db()
    conn.execute("INSERT INTO users (id, email, password) VALUES ('u1', 'u@x', 'x')")
    conn.commit()

    # Fresh, written through the real API (UTC-aware ISO).
    save_live_session("fresh-iso", "drill", "u1", {"topic": "python"})
    # Fresh, written the way DEFAULT CURRENT_TIMESTAMP does (UTC, space separator).
    conn.execute(
        "INSERT INTO live_sessions (session_id, session_type, user_id, data, "
        "created_at, updated_at) VALUES ('fresh-default', 'drill', 'u1', '{}', "
        "datetime('now'), datetime('now'))"
    )
    # Genuinely stale, one row in each shape.
    conn.execute(
        "INSERT INTO live_sessions (session_id, session_type, user_id, data, "
        "created_at, updated_at) VALUES ('stale-default', 'drill', 'u1', '{}', "
        "datetime('now','-40 hours'), datetime('now','-40 hours'))"
    )
    conn.execute(
        "INSERT INTO live_sessions (session_id, session_type, user_id, data, "
        "created_at, updated_at) VALUES ('stale-iso', 'drill', 'u1', '{}', "
        "strftime('%Y-%m-%dT%H:%M:%S+00:00','now','-40 hours'), "
        "strftime('%Y-%m-%dT%H:%M:%S+00:00','now','-40 hours'))"
    )
    conn.commit()

    assert cleanup_expired_sessions(max_age_hours=24) == 2

    survivors = {
        row[0] for row in conn.execute("SELECT session_id FROM live_sessions")
    }
    assert survivors == {"fresh-iso", "fresh-default"}


def test_live_session_cleanup_keeps_unparseable_timestamps(isolated_db):
    from backend.storage.live_sessions import cleanup_expired_sessions

    conn = database.get_db()
    conn.execute(
        "INSERT INTO live_sessions (session_id, session_type, user_id, data, "
        "created_at, updated_at) VALUES ('junk', 'drill', 'u1', '{}', "
        "'nonsense', 'nonsense')"
    )
    conn.commit()

    assert cleanup_expired_sessions(max_age_hours=1) == 0
    assert conn.execute("SELECT COUNT(*) FROM live_sessions").fetchone()[0] == 1


def test_retention_never_touches_user_training_history(isolated_db, monkeypatch):
    """The core safety property: sessions / qa_messages / assistant_chats feed the
    long-term profile and trend charts, so no retention setting may expire them."""
    for name in dir(settings):
        if name.startswith("retention_days_"):
            monkeypatch.setattr(settings, name, 1)

    conn = database.get_db()
    conn.execute(
        "INSERT INTO sessions (session_id, mode, topic, user_id, created_at) "
        "VALUES ('s-old', 'drill', 'python', 'u1', '1999-01-01 00:00:00')"
    )
    conn.execute(
        "INSERT INTO qa_messages (session_id, user_id, role, content, created_at) "
        "VALUES ('s-old', 'u1', 'user', 'hi', '1999-01-01 00:00:00')"
    )
    conn.execute(
        "INSERT INTO assistant_chats (user_id, role, content, created_at) "
        "VALUES ('u1', 'user', 'hi', '1999-01-01 00:00:00')"
    )
    conn.commit()

    maintenance.run_retention()

    for table in ("sessions", "qa_messages", "assistant_chats"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1, table


# ── orphaned checkpoints ──


def _make_checkpoint_db(path, thread_ids):
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE checkpoints (thread_id TEXT, checkpoint_id TEXT, blob TEXT)"
    )
    for thread_id in thread_ids:
        conn.execute(
            "INSERT INTO checkpoints VALUES (?, 'c1', 'state')", (thread_id,)
        )
    conn.commit()
    conn.close()


def test_orphan_checkpoints_are_watched_before_deletion(isolated_db, monkeypatch):
    """First sighting only records the orphan — a grace period means an unforeseen
    write-ordering change can never cost a live interview its state."""
    checkpoint_path = isolated_db / "checkpoints.db"
    _make_checkpoint_db(checkpoint_path, ["live-session", "orphan-session"])
    monkeypatch.setattr(settings, "checkpoint_db_path", checkpoint_path)

    conn = database.get_db()
    conn.execute(
        "INSERT INTO sessions (session_id, mode, user_id) "
        "VALUES ('live-session', 'resume', 'u1')"
    )
    conn.commit()

    report = maintenance.MaintenanceReport(started_at=time.time())
    maintenance.prune_orphan_checkpoints(report)

    assert report.checkpoints_pruned == 0
    assert report.orphans_watched == 1
    watched = conn.execute(
        "SELECT thread_id FROM checkpoint_orphan_watch"
    ).fetchall()
    assert [r[0] for r in watched] == ["orphan-session"]
    # Nothing deleted yet.
    cp = sqlite3.connect(str(checkpoint_path))
    assert cp.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] == 2
    cp.close()


def test_orphan_checkpoints_deleted_after_grace_period(isolated_db, monkeypatch):
    checkpoint_path = isolated_db / "checkpoints.db"
    _make_checkpoint_db(checkpoint_path, ["live-session", "orphan-session"])
    monkeypatch.setattr(settings, "checkpoint_db_path", checkpoint_path)

    conn = database.get_db()
    conn.execute(
        "INSERT INTO sessions (session_id, mode, user_id) "
        "VALUES ('live-session', 'resume', 'u1')"
    )
    # Backdate the sighting past the grace period.
    conn.execute(
        "INSERT INTO checkpoint_orphan_watch (thread_id, first_seen_at) VALUES (?, ?)",
        ("orphan-session", time.time() - maintenance._ORPHAN_GRACE_SECONDS - 60),
    )
    conn.commit()

    report = maintenance.MaintenanceReport(started_at=time.time())
    maintenance.prune_orphan_checkpoints(report)

    assert report.checkpoints_pruned == 1
    cp = sqlite3.connect(str(checkpoint_path))
    remaining = [r[0] for r in cp.execute("SELECT thread_id FROM checkpoints")]
    cp.close()
    assert remaining == ["live-session"]


def test_orphan_watch_marker_cleared_when_session_reappears(isolated_db, monkeypatch):
    checkpoint_path = isolated_db / "checkpoints.db"
    _make_checkpoint_db(checkpoint_path, ["recovered"])
    monkeypatch.setattr(settings, "checkpoint_db_path", checkpoint_path)

    conn = database.get_db()
    conn.execute(
        "INSERT INTO checkpoint_orphan_watch (thread_id, first_seen_at) VALUES (?, ?)",
        ("recovered", time.time() - maintenance._ORPHAN_GRACE_SECONDS - 60),
    )
    conn.execute(
        "INSERT INTO sessions (session_id, mode, user_id) "
        "VALUES ('recovered', 'resume', 'u1')"
    )
    conn.commit()

    report = maintenance.MaintenanceReport(started_at=time.time())
    maintenance.prune_orphan_checkpoints(report)

    assert report.checkpoints_pruned == 0
    assert conn.execute("SELECT COUNT(*) FROM checkpoint_orphan_watch").fetchone()[0] == 0


def test_orphan_prune_refuses_when_sessions_table_is_empty(isolated_db, monkeypatch):
    """An empty sessions table beside a populated checkpoint DB means the two files
    are out of sync (restored backup, wrong volume). Mass deletion would be the
    worst possible response."""
    checkpoint_path = isolated_db / "checkpoints.db"
    _make_checkpoint_db(checkpoint_path, ["a", "b"])
    monkeypatch.setattr(settings, "checkpoint_db_path", checkpoint_path)

    report = maintenance.MaintenanceReport(started_at=time.time())
    maintenance.prune_orphan_checkpoints(report)

    assert report.checkpoints_pruned == 0
    assert any("refusing to prune" in s for s in report.skipped)
    cp = sqlite3.connect(str(checkpoint_path))
    assert cp.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] == 2
    cp.close()


def test_orphan_prune_tolerates_missing_checkpoint_db(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "checkpoint_db_path", isolated_db / "absent.db")
    report = maintenance.MaintenanceReport(started_at=time.time())
    maintenance.prune_orphan_checkpoints(report)  # must not raise
    assert report.checkpoints_pruned == 0


# ── WAL / sizes / composite pass ──


def test_checkpoint_wal_truncates_and_tolerates_missing_file(isolated_db):
    assert maintenance.checkpoint_wal(database.DB_PATH) is True
    assert maintenance.checkpoint_wal(isolated_db / "nope.db") is False


def test_database_sizes_reports_files_and_rows(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "db_path", database.DB_PATH)
    monkeypatch.setattr(settings, "checkpoint_db_path", isolated_db / "checkpoints.db")
    _insert_metric("u1", "s1", "2024-01-01 00:00:00")

    sizes = maintenance.database_sizes()

    assert sizes["files"]["interviews.db"]["bytes"] > 0
    assert sizes["rows"]["rag_metrics"] == 1
    # Reported so growth in never-expired tables stays visible to the operator.
    assert "sessions" in sizes["rows"]


def test_scheduled_maintenance_never_raises_on_subsystem_failure(
    isolated_db, monkeypatch,
):
    monkeypatch.setattr(settings, "db_path", database.DB_PATH)
    monkeypatch.setattr(settings, "checkpoint_db_path", isolated_db / "checkpoints.db")
    monkeypatch.setattr(
        maintenance, "run_retention", lambda: (_ for _ in ()).throw(RuntimeError("nope")),
    )

    report = maintenance.run_scheduled_maintenance()

    assert any("retention" in e for e in report.errors)
    # The remaining steps still ran.
    assert "interviews.db" in report.wal_truncated
    assert maintenance.get_last_report() is None or isinstance(
        maintenance.get_last_report(), dict
    )


def test_vacuum_reports_reclaimed_space(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "db_path", database.DB_PATH)
    for i in range(200):
        _insert_metric("u1", f"s{i}", "2024-01-01 00:00:00")
    database.get_db().execute("DELETE FROM rag_metrics")
    database.get_db().commit()

    result = maintenance.vacuum_main_db()

    assert result["ok"] is True
    assert result["after_bytes"] > 0
    assert result["reclaimed_bytes"] >= 0
