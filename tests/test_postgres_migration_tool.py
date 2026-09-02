from __future__ import annotations

import sqlite3

import pytest

from scripts.migrate_sqlite_to_postgres import (
    IDENTITY_COLUMNS,
    MigrationConversionError,
    SCHEMA_PATH,
    _inet,
    _boolean,
    _json_value,
    _reset_identity_sequences,
    run,
)


def test_postgres_migration_dry_run_quarantines_broken_ownership(tmp_path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT, password TEXT);
        CREATE TABLE sessions (
            session_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            mode TEXT NOT NULL
        );
        CREATE TABLE rag_metrics (
            id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            topic TEXT NOT NULL,
            stage TEXT NOT NULL
        );
        CREATE TABLE assistant_chats (
            id INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL
        );
        INSERT INTO users VALUES ('u1', 'u1@example.com', 'pw');
        INSERT INTO sessions VALUES ('s1', 'u1', 'resume');
        INSERT INTO rag_metrics VALUES (1, 'missing', 'u1', 'python', 'question_gen');
        INSERT INTO assistant_chats VALUES (1, 'missing-user', 'user', 'legacy');
        """
    )
    conn.commit()
    conn.close()

    report = run(source, None, dry_run=True)

    assert report["integrity_check"] == "ok"
    assert report["foreign_key_violations"] == 0
    assert report["quarantine_by_table"] == {
        "assistant_chats": 1,
        "rag_metrics": 1,
    }

    # The migration source remains usable and unchanged after preflight.
    check = sqlite3.connect(source)
    assert check.execute("SELECT COUNT(*) FROM rag_metrics").fetchone()[0] == 1
    check.close()


def test_dry_run_propagates_conversion_quarantine_to_children(tmp_path):
    """A malformed parent must not make the preflight look green while an FK
    child would abort the formal migration."""
    source = tmp_path / "source.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT, password TEXT);
        CREATE TABLE sessions (
            session_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            meta TEXT
        );
        CREATE TABLE live_sessions (
            session_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL
        );
        INSERT INTO users VALUES ('u1', 'u1@example.com', 'pw');
        INSERT INTO sessions VALUES ('s1', 'u1', 'not-json');
        INSERT INTO live_sessions VALUES ('s1', 'u1');
        """
    )
    conn.commit()
    conn.close()

    report = run(source, None, dry_run=True)

    assert report["quarantine_by_table"]["sessions"] == 1
    assert report["quarantine_by_table"]["live_sessions"] == 1


def test_dry_run_quarantines_target_not_null_rows_and_children(tmp_path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT, password TEXT);
        CREATE TABLE sessions (
            session_id TEXT PRIMARY KEY,
            user_id TEXT,
            mode TEXT,
            meta TEXT
        );
        CREATE TABLE live_sessions (
            session_id TEXT PRIMARY KEY,
            user_id TEXT,
            data TEXT
        );
        INSERT INTO users VALUES ('u1', 'u1@example.com', 'pw');
        INSERT INTO sessions VALUES ('s1', 'u1', NULL, '{}');
        INSERT INTO live_sessions VALUES ('s1', 'u1', '{}');
        """
    )
    conn.commit()
    conn.close()

    report = run(source, None, dry_run=True)

    assert report["quarantine_by_table"]["sessions"] == 1
    assert report["quarantine_by_table"]["live_sessions"] == 1


def test_dry_run_treats_empty_timestamp_as_null_for_not_null_target(tmp_path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (
            id TEXT PRIMARY KEY, email TEXT, password TEXT, created_at TEXT
        );
        INSERT INTO users VALUES ('u1', 'u1@example.com', 'pw', '');
        """
    )
    conn.commit()
    conn.close()

    report = run(source, None, dry_run=True)

    assert report["quarantine_by_table"]["users"] == 1


def test_dry_run_quarantines_target_unique_and_check_conflicts(tmp_path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT, email TEXT, password TEXT);
        CREATE TABLE qa_ingest_requests (
            user_id TEXT, session_id TEXT, idempotency_key TEXT,
            content_hash TEXT, idempotency_marker TEXT, claim_token TEXT,
            status TEXT, created_at TEXT, updated_at TEXT
        );
        INSERT INTO users VALUES ('u1', 'same@example.com', 'pw');
        INSERT INTO users VALUES ('u2', 'same@example.com', 'pw');
        INSERT INTO qa_ingest_requests VALUES
            ('u1','s1','k1','h1','m1','c1','broken','2025-01-01','2025-01-01');
        """
    )
    conn.commit()
    conn.close()

    report = run(source, None, dry_run=True)

    assert report["quarantine_by_table"]["users"] == 2
    assert report["quarantine_by_table"]["qa_ingest_requests"] == 1


def test_dry_run_quarantines_legacy_rows_missing_target_required_columns(tmp_path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY);
        INSERT INTO users VALUES ('u1');
        """
    )
    conn.commit()
    conn.close()

    report = run(source, None, dry_run=True)

    assert report["quarantine_by_table"]["users"] == 1


def test_dry_run_propagates_quarantined_user_to_children(tmp_path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT, email TEXT, password TEXT);
        CREATE TABLE assistant_chats (
            id INTEGER PRIMARY KEY, user_id TEXT, role TEXT, content TEXT
        );
        INSERT INTO users VALUES ('u1', 'same@example.com', 'pw');
        INSERT INTO users VALUES ('u2', 'same@example.com', 'pw');
        INSERT INTO assistant_chats VALUES (1, 'u2', 'user', 'legacy');
        """
    )
    conn.commit()
    conn.close()

    report = run(source, None, dry_run=True)

    assert report["quarantine_by_table"]["users"] == 2
    assert report["quarantine_by_table"]["assistant_chats"] == 1


def test_migration_conversion_rejects_lossy_values():
    assert _json_value("audit_logs", "detail", "") == {}
    with pytest.raises(MigrationConversionError, match="invalid_json"):
        _json_value("sessions", "meta", "not-json")
    with pytest.raises(MigrationConversionError, match="invalid_ip"):
        _inet("not-an-ip")
    assert _boolean("true") is True
    assert _boolean(0) is False
    with pytest.raises(MigrationConversionError, match="invalid_boolean"):
        _boolean("maybe")


class _FakeCursor:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _FakeSQL:
    @staticmethod
    def SQL(template):
        return _FakeTemplate(template)

    @staticmethod
    def Identifier(value):
        return value


class _FakeTemplate:
    def __init__(self, template):
        self.template = template

    def format(self, *args):
        return self.template.format(*args)


class _FakePostgres:
    def __init__(self):
        self.calls = []

    def execute(self, query, params=()):
        query = str(query)
        self.calls.append((query, params))
        if query.startswith("SELECT MAX"):
            return _FakeCursor((7,))
        if query.startswith("SELECT pg_get_serial_sequence"):
            table = params[0]
            return _FakeCursor((f"public.{table}_id_seq",))
        if query.startswith("SELECT setval"):
            return _FakeCursor((1,))
        raise AssertionError(f"unexpected query: {query}")


def test_identity_sequences_are_reset_to_maximum_explicit_id():
    pg = _FakePostgres()
    result = _reset_identity_sequences(pg, _FakeSQL)

    assert set(result) == set(IDENTITY_COLUMNS)
    setval_calls = [call for call in pg.calls if call[0].startswith("SELECT setval")]
    assert len(setval_calls) == len(IDENTITY_COLUMNS)
    assert all(call[1][1] == 7 for call in setval_calls)


def test_postgres_schema_does_not_use_broad_delete_cascades():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")

    # Destructive parent deletes must fail closed.  The only nullable ownership
    # edges intentionally detach are audit/legacy vector records via SET NULL.
    assert "ON DELETE CASCADE" not in schema
    assert schema.count("ON DELETE RESTRICT") >= 10
    assert schema.count("ON DELETE SET NULL") >= 2
