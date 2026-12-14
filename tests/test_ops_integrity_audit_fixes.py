"""Regression tests for Storage Integrity, Maintenance, PostgreSQL Migration, and Infra fixes."""
from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import backend.storage.database as database
from backend.config import settings
from backend.storage import integrity, maintenance, profile_history_archive
from scripts import check_sqlite_integrity, migrate_sqlite_to_postgres, quarantine_sqlite_orphans

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def isolated_db(tmp_path):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "ops_audit.db"
    database._local.conn = None
    database.init_all_tables()
    profile_history_archive.ensure_tables()
    try:
        yield tmp_path
    finally:
        temp_conn = getattr(database._local, "conn", None)
        if temp_conn is not None:
            temp_conn.close()
        database.DB_PATH = original_path
        database._local.conn = original_conn


# ── H-12: SQLite integrity & topological orphan quarantine ──


def test_quarantine_orphans_deletes_children_before_parents_with_fk_and_triggers(isolated_db):
    """Orphaned parents + children (including cascaded children without user_id)
    must be archived and deleted strictly child-before-parent with FK=ON."""
    conn = database.get_db()
    # Disable FKs briefly only to seed pre-existing legacy corruption.
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("INSERT INTO users (id, email, password, name) VALUES ('good-u', 'good@example.com', 'pw', 'Good')")
    # Parent session owned by missing user + all dependent child tables
    conn.execute("INSERT INTO sessions (session_id, mode, user_id) VALUES ('bad-s', 'resume', 'ghost-u')")
    conn.execute("INSERT INTO live_sessions (session_id, session_type, user_id, data) VALUES ('bad-s', 'resume', 'ghost-u', '{}')")
    conn.execute("INSERT INTO rag_metrics (session_id, user_id, topic, stage) VALUES ('bad-s', 'ghost-u', 'python', 'question_gen')")
    conn.execute("INSERT INTO learning_activity (session_id, phase, bucket, active_ms) VALUES ('bad-s', 'training', 100, 5000)")
    conn.execute("INSERT INTO learning_reflections (session_id, note, acknowledged) VALUES ('bad-s', 'note', 1)")
    # Training plan + task owned by missing user (ON DELETE CASCADE on plan_id)
    conn.execute("INSERT INTO training_plans (id, user_id, day, scope, minutes) VALUES ('bad-plan', 'ghost-u', '2026-01-01', 'general', 30)")
    conn.execute(
        "INSERT INTO training_tasks (id, plan_id, user_id, position, data, session_id) "
        "VALUES ('bad-task', 'bad-plan', 'ghost-u', 0, '{}', 'bad-s')"
    )
    # QA session + children (RESTRICT trigger on qa_sessions)
    conn.execute("INSERT INTO qa_sessions (id, user_id, title) VALUES ('bad-qa', 'ghost-u', 't')")
    conn.execute("INSERT INTO qa_messages (session_id, user_id, role, content) VALUES ('bad-qa', 'ghost-u', 'user', 'hi')")
    conn.execute(
        "INSERT INTO qa_ingest_requests "
        "(user_id, session_id, idempotency_key, content_hash, idempotency_marker, claim_token, status, created_at, updated_at) "
        "VALUES ('ghost-u', 'bad-qa', 'k1', 'h1', 'm1', 'c1', 'complete', '2026-01-01', '2026-01-01')"
    )
    # AI run + event (event has no user_id)
    conn.execute(
        "INSERT INTO ai_runs (run_id, user_id, request_key, kind, payload, payload_hash) "
        "VALUES ('bad-run', 'ghost-u', 'rk1', 'drill', '{}', 'ph')"
    )
    conn.execute("INSERT INTO ai_run_events (run_id, seq, data) VALUES ('bad-run', 1, '{}')")
    # Assistant turn + step (step has no user_id)
    conn.execute("INSERT INTO assistant_turns (turn_id, user_id) VALUES ('bad-turn', 'ghost-u')")
    conn.execute(
        "INSERT INTO assistant_steps (turn_id, step_id, tool, effect, arguments, started) "
        "VALUES ('bad-turn', 'step-1', 'read_tool', 'read', '{}', 1.0)"
    )
    # Profile history archive batch + entry
    conn.execute(
        "INSERT INTO profile_history_archive_batches (user_id, batch_id, status) "
        "VALUES ('ghost-u', 'b1', 'published')"
    )
    conn.execute(
        "INSERT INTO profile_history_archive "
        "(user_id, weak_point_id, field, logical_key, version_key, payload, batch_id) "
        "VALUES ('ghost-u', 'wp1', 'evidence', 'lk1', 'vk1', '{}', 'b1')"
    )
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")

    preview = quarantine_sqlite_orphans.run(database.DB_PATH, apply=False)
    assert preview["applied"] is False
    for tbl in (
        "sessions", "live_sessions", "rag_metrics", "learning_activity",
        "learning_reflections", "training_plans", "training_tasks",
        "qa_sessions", "qa_messages", "qa_ingest_requests",
        "ai_runs", "ai_run_events", "assistant_turns", "assistant_steps",
        "profile_history_archive_batches", "profile_history_archive",
    ):
        assert preview["by_table"].get(tbl, 0) >= 1, f"missing {tbl} in preview"

    applied = quarantine_sqlite_orphans.run(database.DB_PATH, apply=True)
    assert applied["applied"] is True
    assert applied["candidates"] == preview["candidates"]

    # Every orphaned table must now be empty and clean.
    assert integrity.find_orphans(conn) == []
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    # Every affected row including cascaded children must be archived in integrity_quarantine.
    quarantined_tables = {
        row["source_table"]
        for row in conn.execute("SELECT source_table FROM integrity_quarantine").fetchall()
    }
    assert {
        "learning_activity", "learning_reflections", "ai_run_events",
        "assistant_steps", "training_tasks", "sessions", "training_plans",
        "qa_sessions", "ai_runs", "assistant_turns",
        "profile_history_archive", "profile_history_archive_batches",
    }.issubset(quarantined_tables)


def test_find_orphans_checks_new_fk_edges_and_allows_null_task_session(isolated_db):
    conn = database.get_db()
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("INSERT INTO users (id, email, password, name) VALUES ('u1', 'u1@example.com', 'pw', 'U1')")
    conn.execute("INSERT INTO training_plans (id, user_id, day, scope, minutes) VALUES ('p1', 'u1', '2026-01-01', 'general', 20)")
    # Valid planned task with NULL session_id must NOT be flagged.
    conn.execute("INSERT INTO training_tasks (id, plan_id, user_id, position, data, session_id) VALUES ('t-ok', 'p1', 'u1', 0, '{}', NULL)")
    # Broken FK rows for each newly added edge:
    conn.execute("INSERT INTO learning_activity (session_id, phase, bucket, active_ms) VALUES ('missing-s', 'training', 1, 1000)")
    conn.execute("INSERT INTO learning_reflections (session_id, note, acknowledged) VALUES ('missing-s', 'x', 0)")
    conn.execute("INSERT INTO training_tasks (id, plan_id, user_id, position, data, session_id) VALUES ('t-bad-plan', 'missing-plan', 'u1', 0, '{}', NULL)")
    conn.execute("INSERT INTO training_tasks (id, plan_id, user_id, position, data, session_id) VALUES ('t-bad-sess', 'p1', 'u1', 1, '{}', 'missing-s')")
    conn.execute(
        "INSERT INTO profile_history_archive "
        "(user_id, weak_point_id, field, logical_key, version_key, payload, batch_id) "
        "VALUES ('u1', 'wp1', 'evidence', 'lk1', 'vk1', '{}', 'missing-batch')"
    )
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")

    findings = integrity.find_orphans(conn)
    edges = {(f["child"], f["parent"], f["count"]) for f in findings if f["kind"] == "missing_parent"}
    assert ("learning_activity", "sessions", 1) in edges
    assert ("learning_reflections", "sessions", 1) in edges
    assert ("training_tasks", "training_plans", 1) in edges
    assert ("training_tasks", "sessions", 1) in edges
    assert ("profile_history_archive", "profile_history_archive_batches", 1) in edges


def test_primary_key_fallbacks_and_quarantine_script_pragmas():
    assert integrity._PRIMARY_KEY_FALLBACKS["assistant_steps"] == ("turn_id", "step_id")
    assert integrity._PRIMARY_KEY_FALLBACKS["ai_run_events"] == ("run_id", "seq")
    src = (REPO_ROOT / "scripts" / "quarantine_sqlite_orphans.py").read_text(encoding="utf-8")
    assert "PRAGMA foreign_keys = ON" in src
    assert "PRAGMA busy_timeout = 5000" in src


# ── H-13: check_sqlite_integrity.py row_factory fix ──


def test_check_sqlite_integrity_reports_fk_violations_without_crashing(isolated_db):
    conn = database.get_db()
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "INSERT INTO learning_activity (session_id, phase, bucket, active_ms) "
        "VALUES ('ghost-session', 'training', 1, 1000)"
    )
    conn.commit()

    result = check_sqlite_integrity.run(database.DB_PATH)
    assert result["ok"] is False
    assert len(result["foreign_key_violations"]) == 1
    violation = result["foreign_key_violations"][0]
    assert violation["table"] == "learning_activity"
    assert violation["parent"] == "sessions"
    assert "rowid" in violation and "fkid" in violation


# ── H-14: PostgreSQL schema & migration completeness ──


def test_postgres_schema_and_migration_cover_all_sqlite_tables(isolated_db):
    from backend import auth
    from backend.storage import auth_rate_limit_store

    conn = database.get_db()
    auth._ensure_qdrant_cleanup_table(conn)
    auth_rate_limit_store._ensure_schema(conn)
    conn.commit()

    sqlite_tables = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    schema_sql = migrate_sqlite_to_postgres.SCHEMA_PATH.read_text(encoding="utf-8")
    mapped = set(migrate_sqlite_to_postgres.TABLE_ORDER) | set(
        migrate_sqlite_to_postgres._IGNORED_SOURCE_TABLES
    )
    missing_from_order = sqlite_tables - mapped
    assert missing_from_order == set(), f"Unmapped SQLite tables: {missing_from_order}"

    for table in migrate_sqlite_to_postgres.TABLE_ORDER:
        assert f"CREATE TABLE IF NOT EXISTS {table} " in schema_sql or f"CREATE TABLE IF NOT EXISTS {table}(" in schema_sql, (
            f"Missing PostgreSQL DDL for {table}"
        )


def test_migration_fails_on_unmapped_nonempty_sqlite_table_and_allows_empty_or_quarantine(tmp_path):
    source = tmp_path / "unmapped.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT, password TEXT, name TEXT);
        CREATE TABLE integrity_quarantine (id INTEGER PRIMARY KEY, source_table TEXT, source_key TEXT, reason TEXT, payload TEXT);
        CREATE TABLE empty_extra_table (id INTEGER PRIMARY KEY);
        INSERT INTO users VALUES ('u1', 'u1@example.com', 'pw', 'U1');
        INSERT INTO integrity_quarantine VALUES (1, 'sessions', 's0', 'missing_user:users', '{}');
        """
    )
    conn.commit()
    conn.close()

    # Empty unmapped table + non-empty integrity_quarantine must succeed cleanly.
    report = migrate_sqlite_to_postgres.run(source, None, dry_run=True)
    assert report["unmapped_nonempty_tables"] == {}

    # Adding a row to an unmapped user table must fail loudly.
    conn = sqlite3.connect(source)
    conn.execute("INSERT INTO empty_extra_table VALUES (1)")
    conn.commit()
    conn.close()

    with pytest.raises(RuntimeError, match="empty_extra_table"):
        migrate_sqlite_to_postgres.run(source, None, dry_run=True)


def test_migration_allows_algorithm_live_session_and_handles_date_and_users_name(tmp_path):
    source = tmp_path / "algo_and_dates.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT, password TEXT, name TEXT);
        CREATE TABLE sessions (session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, mode TEXT NOT NULL);
        CREATE TABLE live_sessions (
            session_id TEXT PRIMARY KEY, session_type TEXT NOT NULL,
            user_id TEXT NOT NULL, data TEXT NOT NULL
        );
        CREATE TABLE knowledge_cards (
            id TEXT NOT NULL, user_id TEXT NOT NULL, topic TEXT NOT NULL,
            title TEXT NOT NULL, knowledge TEXT NOT NULL, next_review TEXT,
            PRIMARY KEY (user_id, id)
        );
        INSERT INTO users VALUES ('u1', 'u1@example.com', 'pw', 'Alice');
        INSERT INTO users VALUES ('u2', 'u2@example.com', 'pw', NULL);
        INSERT INTO live_sessions VALUES ('algo-1', 'algorithm', 'u1', '{"problem":"two sum"}');
        INSERT INTO live_sessions VALUES ('orphan-drill', 'drill', 'u1', '{}');
        INSERT INTO knowledge_cards VALUES ('c1', 'u1', 'python', 'GIL', 'text', '2026-12-20');
        INSERT INTO knowledge_cards VALUES ('c2', 'u1', 'python', 'Bad', 'text', 'not-a-date');
        """
    )
    conn.commit()
    conn.close()

    report = migrate_sqlite_to_postgres.run(source, None, dry_run=True)
    assert report["quarantine_by_table"] == {
        "knowledge_cards": 1,
        "live_sessions": 1,
        "users": 1,
    }
    assert "name" in migrate_sqlite_to_postgres.TARGET_NOT_NULL["users"]
    assert "next_review" not in migrate_sqlite_to_postgres.TIMESTAMP_COLUMNS["knowledge_cards"]
    assert "next_review" in migrate_sqlite_to_postgres.DATE_COLUMNS["knowledge_cards"]
    assert migrate_sqlite_to_postgres._date("2026-12-20") == date(2026, 12, 20)

    schema_sql = migrate_sqlite_to_postgres.SCHEMA_PATH.read_text(encoding="utf-8")
    live_block = schema_sql.split("CREATE TABLE IF NOT EXISTS live_sessions", 1)[1].split(");", 1)[0]
    assert "REFERENCES sessions" not in live_block
    assert "next_review      date," in schema_sql


def test_migration_excludes_quarantined_users_when_nulling_nullable_user_fks(tmp_path, monkeypatch):
    source = tmp_path / "quarantined_user_audit.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT, email TEXT, password TEXT, name TEXT);
        CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, event TEXT, user_id TEXT, detail TEXT);
        INSERT INTO users VALUES ('u1', 'dup@example.com', 'pw', 'A');
        INSERT INTO users VALUES ('u2', 'dup@example.com', 'pw', 'B');
        INSERT INTO audit_logs VALUES (1, 'login', 'u2', '{}');
        """
    )
    conn.commit()
    conn.close()

    inserted_audit_rows: list[tuple] = []

    class _FakeCursor:
        def __init__(self, rows=None, rowcount=1):
            self._rows = rows or []
            self.rowcount = rowcount

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return list(self._rows)

    class _FakePG:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, query, params=()):
            q = str(query)
            if "SELECT EXISTS (SELECT 1 FROM" in q:
                return _FakeCursor([(False,)])
            if "information_schema.columns" in q:
                table = params[0]
                cols = {
                    "users": [("id",), ("email",), ("password",), ("name",)],
                    "audit_logs": [("id",), ("event",), ("user_id",), ("detail",)],
                }.get(table, [])
                return _FakeCursor(cols)
            if "INSERT INTO audit_logs" in q:
                inserted_audit_rows.append(tuple(params))
                return _FakeCursor(rowcount=1)
            if "INSERT INTO migration_quarantine" in q:
                return _FakeCursor(rowcount=1)
            if q.startswith("SELECT MAX"):
                return _FakeCursor([(None,)])
            return _FakeCursor()

        def commit(self):
            pass

    class _FakeSQL:
        @staticmethod
        def SQL(tmpl):
            return SimpleNamespace(
                format=lambda *a: tmpl.format(*a),
                join=lambda items: ", ".join(items),
            )

        @staticmethod
        def Identifier(val):
            return val

        @staticmethod
        def Placeholder():
            return "%s"

    fake_psycopg = SimpleNamespace(connect=lambda _dsn: _FakePG())
    monkeypatch.setattr(
        migrate_sqlite_to_postgres,
        "_load_psycopg",
        lambda: (fake_psycopg, _FakeSQL, lambda v: v),
    )

    report = migrate_sqlite_to_postgres.run(source, "postgresql://fake", dry_run=False)
    assert report["stats"]["quarantined"]["users"] == 2
    assert report["stats"]["migrated"]["audit_logs"] == 1
    assert len(inserted_audit_rows) == 1
    # user_id must be nulled because u2 was quarantined.
    assert "u2" not in inserted_audit_rows[0]
    assert None in inserted_audit_rows[0]


# ── M-14, M-15 & L-9: Storage maintenance fixes ──


def test_retention_prunes_old_terminal_ai_runs_and_events_conservatively(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "retention_days_idempotency", 7)
    conn = database.get_db()
    old_40d = (datetime.now(timezone.utc) - timedelta(days=40)).strftime("%Y-%m-%d %H:%M:%S")
    old_10d = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
    recent = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    runs = [
        ("run-failed-old", "failed", old_40d),
        ("run-interrupted-old", "interrupted", old_40d),
        ("run-deleted-old", "deleted", old_40d),
        ("run-succeeded-old", "succeeded", old_40d),
        ("run-failed-10d", "failed", old_10d),
        ("run-running-old", "running", old_40d),
        ("run-queued-old", "queued", old_40d),
        ("run-failed-recent", "failed", recent),
    ]
    for idx, (rid, status, ts) in enumerate(runs):
        conn.execute(
            "INSERT INTO ai_runs (run_id, user_id, request_key, kind, payload, payload_hash, status, created_at, updated_at) "
            "VALUES (?, 'u1', ?, 'drill', '{}', 'h', ?, ?, ?)",
            (rid, f"rk-{idx}", status, ts, ts),
        )
        conn.execute(
            "INSERT INTO ai_run_events (run_id, seq, data, created_at) VALUES (?, 1, '{}', ?)",
            (rid, ts),
        )
    # Also ensure protected user tables are untouched.
    conn.execute("INSERT INTO sessions (session_id, mode, user_id, created_at) VALUES ('s-old', 'resume', 'u1', ?)", (old_40d,))
    conn.execute(
        "INSERT INTO knowledge_cards (id, user_id, topic, title, knowledge, created_at) "
        "VALUES ('kc-old', 'u1', 'python', 't', 'k', ?)",
        (old_40d,),
    )
    conn.commit()

    deleted = maintenance.run_retention()
    assert deleted.get("ai_runs") == 3
    assert deleted.get("ai_run_events") == 5  # 3 old failed/int/del + old succeeded + 10d failed

    surviving_runs = {r[0] for r in conn.execute("SELECT run_id FROM ai_runs").fetchall()}
    assert surviving_runs == {
        "run-succeeded-old", "run-failed-10d", "run-running-old",
        "run-queued-old", "run-failed-recent",
    }
    surviving_events = {r[0] for r in conn.execute("SELECT run_id FROM ai_run_events").fetchall()}
    assert surviving_events == {"run-running-old", "run-queued-old", "run-failed-recent"}
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM knowledge_cards").fetchone()[0] == 1


def test_retention_prunes_old_assistant_turns_preserving_10_most_recent_per_user(isolated_db):
    conn = database.get_db()
    conn.execute("INSERT INTO users (id, email, password, name) VALUES ('u1', 'u1@example.com', 'pw', 'U1')")
    conn.execute("INSERT INTO users (id, email, password, name) VALUES ('u2', 'u2@example.com', 'pw', 'U2')")
    base = datetime.now(timezone.utc) - timedelta(days=60)
    # User 1: 14 old completed turns + 1 oldest running turn
    conn.execute(
        "INSERT INTO assistant_turns (turn_id, user_id, status, created_at, finished_at) "
        "VALUES ('u1-running', 'u1', 'running', ?, NULL)",
        ((base - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"),),
    )
    conn.execute(
        "INSERT INTO assistant_steps (turn_id, step_id, tool, effect, arguments, started) "
        "VALUES ('u1-running', 's0', 't', 'read', '{}', 1.0)"
    )
    for i in range(14):
        ts = (base + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S")
        tid = f"u1-turn-{i:02d}"
        conn.execute(
            "INSERT INTO assistant_turns (turn_id, user_id, status, created_at, finished_at) "
            "VALUES (?, 'u1', 'completed', ?, ?)",
            (tid, ts, ts),
        )
        conn.execute(
            "INSERT INTO assistant_steps (turn_id, step_id, tool, effect, arguments, started) "
            "VALUES (?, 'step-1', 't', 'read', '{}', 1.0)",
            (tid,),
        )
    # User 2: only 5 old completed turns — all must be preserved.
    for i in range(5):
        ts = (base + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S")
        tid = f"u2-turn-{i:02d}"
        conn.execute(
            "INSERT INTO assistant_turns (turn_id, user_id, status, created_at, finished_at) "
            "VALUES (?, 'u2', 'completed', ?, ?)",
            (tid, ts, ts),
        )
        conn.execute(
            "INSERT INTO assistant_steps (turn_id, step_id, tool, effect, arguments, started) "
            "VALUES (?, 'step-1', 't', 'read', '{}', 1.0)",
            (tid,),
        )
    conn.commit()

    deleted = maintenance.run_retention()
    assert deleted.get("assistant_turns") == 4
    assert deleted.get("assistant_steps") == 4

    u1_turns = {r[0] for r in conn.execute("SELECT turn_id FROM assistant_turns WHERE user_id='u1'").fetchall()}
    assert "u1-running" in u1_turns
    assert len(u1_turns) == 11  # 10 most recent completed + 1 running
    assert {f"u1-turn-{i:02d}" for i in range(4, 14)}.issubset(u1_turns)

    u2_turns = {r[0] for r in conn.execute("SELECT turn_id FROM assistant_turns WHERE user_id='u2'").fetchall()}
    assert len(u2_turns) == 5
    # No orphan assistant_steps left behind.
    assert integrity.find_orphans(conn) == []


def test_checkpoint_orphan_prune_keeps_watch_table_on_read_error(isolated_db, monkeypatch):
    bad_cp = isolated_db / "corrupt-checkpoints.db"
    bad_cp.write_bytes(b"not a valid sqlite database")
    monkeypatch.setattr(settings, "checkpoint_db_path", bad_cp)

    conn = database.get_db()
    conn.execute(
        "INSERT INTO checkpoint_orphan_watch (thread_id, first_seen_at) VALUES ('t1', ?)",
        (time.time() - 1000,),
    )
    conn.commit()

    assert maintenance._checkpoint_thread_ids(bad_cp) is None
    report = maintenance.MaintenanceReport(started_at=time.time())
    maintenance.prune_orphan_checkpoints(report)

    assert any("could not read checkpoint database" in s for s in report.skipped)
    # Existing watch entry must NOT be wiped on transient read error.
    remaining = conn.execute("SELECT thread_id FROM checkpoint_orphan_watch").fetchall()
    assert [r[0] for r in remaining] == ["t1"]


def test_checkpoint_orphan_prune_commits_main_db_before_checkpoint_delete(isolated_db, monkeypatch):
    cp_path = isolated_db / "checkpoints.db"
    cp = sqlite3.connect(str(cp_path))
    cp.execute("CREATE TABLE checkpoints (thread_id TEXT, checkpoint_id TEXT, blob TEXT)")
    cp.executemany(
        "INSERT INTO checkpoints VALUES (?, 'c1', 'x')",
        [("live-s",), ("due-orphan",), ("new-orphan",)],
    )
    cp.commit()
    cp.close()
    monkeypatch.setattr(settings, "checkpoint_db_path", cp_path)

    conn = database.get_db()
    conn.execute("INSERT INTO sessions (session_id, mode, user_id) VALUES ('live-s', 'resume', 'u1')")
    conn.execute(
        "INSERT INTO checkpoint_orphan_watch (thread_id, first_seen_at) VALUES (?, ?)",
        ("due-orphan", time.time() - maintenance._ORPHAN_GRACE_SECONDS - 60),
    )
    conn.execute(
        "INSERT INTO checkpoint_orphan_watch (thread_id, first_seen_at) VALUES (?, ?)",
        ("stale-gone", time.time() - 10),
    )
    conn.commit()

    tx_states: list[bool] = []
    from backend.graphs import checkpointer

    def fake_delete(thread_id: str):
        tx_states.append(database.get_db().in_transaction)
        c = sqlite3.connect(str(cp_path))
        c.execute("DELETE FROM checkpoints WHERE thread_id = ?", (thread_id,))
        c.commit()
        c.close()

    monkeypatch.setattr(checkpointer, "delete_thread_checkpoints", fake_delete)

    report = maintenance.MaintenanceReport(started_at=time.time())
    maintenance.prune_orphan_checkpoints(report)

    assert tx_states == [False]
    assert report.checkpoints_pruned == 1
    assert report.orphans_watched == 1
    watched = {r[0] for r in conn.execute("SELECT thread_id FROM checkpoint_orphan_watch").fetchall()}
    assert watched == {"new-orphan"}


def test_scheduled_maintenance_masks_extended_sqlite_busy_errorcode(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "db_path", database.DB_PATH)
    monkeypatch.setattr(settings, "checkpoint_db_path", isolated_db / "absent.db")

    def raise_extended_busy(_report):
        exc = sqlite3.OperationalError("database is locked")
        exc.sqlite_errorcode = 517  # SQLITE_BUSY_SNAPSHOT (517 & 255 == SQLITE_BUSY)
        raise exc

    monkeypatch.setattr(maintenance, "compact_resume_history", raise_extended_busy)

    report = maintenance.run_scheduled_maintenance()
    assert "resume_compaction_database_busy" in report.skipped
    assert not any("resume_compaction" in e for e in report.errors)


# ── H-21, H-22, M-32, M-33: Infra / Docker / Nginx / CI / clear_data.sh ──


def test_dockerfiles_and_compose_hardening():
    backend_df = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.11-slim-bookworm" in backend_df
    assert '"--timeout-graceful-shutdown", "15"' in backend_df

    frontend_df = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM node:22-alpine3.21 AS build" in frontend_df
    assert "FROM nginx:1.27-alpine" in frontend_df

    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert compose.count("stop_grace_period: 35s") >= 2
    assert "http://127.0.0.1:8000/health/ready', timeout=5" in compose


def test_nginx_configs_and_deployment_doc_alignment():
    outer = (REPO_ROOT / "deploy" / "nginx" / "offer-sse.conf").read_text(encoding="utf-8")
    assert "proxy_set_header Host $host;" in outer
    assert "proxy_set_header Host 127.0.0.1;" not in outer
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in outer
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in outer
    assert "gzip off;" in outer

    inner = (REPO_ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert inner.count("gzip off;") >= 4
    assert "zone=qa_chat_uploads:1m;" in inner
    assert "zone=resume_uploads:1m;" in inner
    assert "limit_conn qa_chat_uploads" in inner
    assert "limit_conn resume_uploads" in inner
    assert "map $http_x_real_ip $forwarded_real_ip" in inner

    doc = (REPO_ROOT / "DEPLOYMENT.md").read_text(encoding="utf-8")
    nginx_block = doc.split("```nginx", 1)[1].split("```", 1)[0]
    for directive in (
        "proxy_set_header Host $host;",
        "proxy_set_header X-Forwarded-Proto $scheme;",
        "proxy_set_header Connection '';",
        "proxy_read_timeout 720s;",
        "proxy_cache off;",
        "gzip off;",
    ):
        assert directive in nginx_block


def test_dockerignores_clear_data_and_ci_workflow():
    root_ignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for entry in (
        "releases", "*.tar.gz", "*.zip", ".coverage", ".coverage.*",
        "coverage.xml", "htmlcov", ".pytest_cache", ".ruff_cache",
        ".claude", ".reasonix", "data/topics.json", "data/eval/reports",
    ):
        assert entry in root_ignore

    fe_ignore = (REPO_ROOT / "frontend" / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for entry in (
        ".playwright-cli", ".tmp-ui-check", "test-results", "tests", "playwright.config.ts",
    ):
        assert entry in fe_ignore

    clear_bytes = (REPO_ROOT / "clear_data.sh").read_bytes()
    assert b"\r\n" not in clear_bytes
    clear_text = clear_bytes.decode("utf-8")
    assert "set -euo pipefail" in clear_text
    assert 'APP_ENV' in clear_text and 'production' in clear_text
    assert "2>/dev/null" not in clear_text
    assert "BEGIN IMMEDIATE;" in clear_text and "COMMIT;" in clear_text
    assert "checkpoints.db" in clear_text
    assert "Qdrant" in clear_text

    ci = (REPO_ROOT / ".github" / "workflows" / "checks.yml").read_text(encoding="utf-8")
    assert "ruff check backend scripts tests" in ci
    assert "docker compose" in ci and "config -q" in ci
