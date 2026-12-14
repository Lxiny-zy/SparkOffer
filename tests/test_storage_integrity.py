from __future__ import annotations

import sqlite3

import pytest

import backend.storage.database as database
from backend.storage.integrity import find_orphans, quarantine_orphans
from backend.storage.live_sessions import save_live_session
from backend.storage import qa_sessions
from backend.storage.sessions import create_session, delete_session


@pytest.fixture
def isolated_db(tmp_path):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "integrity.db"
    database._local.conn = None
    database.init_all_tables()
    try:
        yield
    finally:
        temp_conn = getattr(database._local, "conn", None)
        if temp_conn is not None:
            temp_conn.close()
        database.DB_PATH = original_path
        database._local.conn = original_conn


def test_session_delete_removes_true_dependents_atomically(isolated_db):
    create_session("session-1", "topic_drill", user_id="user-1")
    save_live_session("session-1", "drill", "user-1", {"step": 1})
    conn = database.get_db()
    conn.execute(
        "INSERT INTO rag_metrics (session_id, user_id, topic, stage) "
        "VALUES (?, ?, ?, ?)",
        ("session-1", "user-1", "python", "question_gen"),
    )
    conn.commit()

    assert delete_session("session-1", user_id="user-1") is True
    assert conn.execute(
        "SELECT COUNT(*) FROM sessions WHERE session_id = ?", ("session-1",)
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM live_sessions WHERE session_id = ?", ("session-1",)
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM rag_metrics WHERE session_id = ?", ("session-1",)
    ).fetchone()[0] == 0


def test_session_delete_rolls_back_when_dependent_cleanup_fails(isolated_db):
    create_session("session-2", "topic_drill", user_id="user-1")
    save_live_session("session-2", "drill", "user-1", {"step": 1})
    conn = database.get_db()
    conn.execute(
        "INSERT INTO rag_metrics (session_id, user_id, topic, stage) "
        "VALUES (?, ?, ?, ?)",
        ("session-2", "user-1", "python", "question_gen"),
    )
    conn.execute(
        """CREATE TRIGGER block_rag_metric_delete
           BEFORE DELETE ON rag_metrics
           BEGIN SELECT RAISE(ABORT, 'test failure'); END"""
    )
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="test failure"):
        delete_session("session-2", user_id="user-1")

    assert conn.execute(
        "SELECT COUNT(*) FROM sessions WHERE session_id = ?", ("session-2",)
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM live_sessions WHERE session_id = ?", ("session-2",)
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM rag_metrics WHERE session_id = ?", ("session-2",)
    ).fetchone()[0] == 1


def test_session_delete_logs_checkpoint_cleanup_failure_without_undoing_delete(
    isolated_db, monkeypatch, caplog
):
    from backend.graphs import checkpointer

    create_session("session-checkpoint-failure", "resume", user_id="user-1")

    def fail_checkpoint_cleanup(_session_id):
        raise OSError("checkpoint database is temporarily unavailable")

    monkeypatch.setattr(checkpointer, "delete_thread_checkpoints", fail_checkpoint_cleanup)

    assert delete_session("session-checkpoint-failure", user_id="user-1") is True
    assert database.get_db().execute(
        "SELECT COUNT(*) FROM sessions WHERE session_id = ?",
        ("session-checkpoint-failure",),
    ).fetchone()[0] == 0
    assert "Could not prune LangGraph checkpoints" in caplog.text
    assert "checkpoint database is temporarily unavailable" in caplog.text


def test_database_restricts_direct_parent_delete_with_dependents(isolated_db):
    create_session("session-3", "topic_drill", user_id="user-1")
    save_live_session("session-3", "drill", "user-1", {"step": 1})
    conn = database.get_db()

    with pytest.raises(sqlite3.IntegrityError, match="delete children first"):
        conn.execute("DELETE FROM sessions WHERE session_id = ?", ("session-3",))
    conn.rollback()

    assert conn.execute(
        "SELECT COUNT(*) FROM sessions WHERE session_id = ?", ("session-3",)
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM live_sessions WHERE session_id = ?", ("session-3",)
    ).fetchone()[0] == 1


def test_live_session_cannot_cross_user_overwrite(isolated_db):
    save_live_session("same-id", "drill", "user-1", {"owner": 1})

    with pytest.raises(RuntimeError, match="ownership conflict"):
        save_live_session("same-id", "drill", "user-2", {"owner": 2})

    row = database.get_db().execute(
        "SELECT user_id, data FROM live_sessions WHERE session_id = ?",
        ("same-id",),
    ).fetchone()
    assert row["user_id"] == "user-1"
    assert row["data"] == '{"owner": 1}'


def test_orphan_report_is_read_only(isolated_db):
    conn = database.get_db()
    conn.execute(
        "INSERT INTO rag_metrics (session_id, user_id, topic, stage) "
        "VALUES (?, ?, ?, ?)",
        ("missing-session", "missing-user", "python", "question_gen"),
    )
    conn.commit()

    findings = find_orphans(conn)
    assert {item["kind"] for item in findings} == {"missing_parent", "missing_user"}
    assert conn.execute(
        "SELECT COUNT(*) FROM rag_metrics WHERE session_id = ?",
        ("missing-session",),
    ).fetchone()[0] == 1


def test_profile_history_archive_tables_are_user_scoped_for_orphan_report(isolated_db):
    from backend.storage.profile_history_archive import ensure_tables

    ensure_tables()
    conn = database.get_db()
    conn.execute(
        """INSERT INTO profile_history_archive
           (user_id, weak_point_id, field, logical_key, version_key, payload, batch_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        ("missing-owner", "point-1", "disputed_point_observations", "session:s1", "v1", "{}", "b1"),
    )
    conn.execute(
        "INSERT INTO profile_history_archive_batches (user_id, batch_id, status) VALUES (?, ?, ?)",
        ("missing-owner", "b1", "published"),
    )
    conn.commit()

    findings = find_orphans(conn)
    archive_findings = [row for row in findings if row["child"].startswith("profile_history_archive")]
    assert {(row["child"], row["kind"], row["count"]) for row in archive_findings} == {
        ("profile_history_archive", "missing_user", 1),
        ("profile_history_archive_batches", "missing_user", 1),
    }


def test_orphan_quarantine_is_atomic_and_recoverable(isolated_db):
    conn = database.get_db()
    conn.execute(
        "INSERT INTO assistant_chats (user_id, role, content) VALUES (?, ?, ?)",
        ("missing-user", "user", "private payload"),
    )
    conn.commit()

    preview = quarantine_orphans(conn)
    assert preview["candidates"] == 1
    assert conn.execute("SELECT COUNT(*) FROM assistant_chats").fetchone()[0] == 1

    applied = quarantine_orphans(conn, apply=True)
    assert applied["candidates"] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM assistant_chats WHERE user_id = ?",
        ("missing-user",),
    ).fetchone()[0] == 0
    row = conn.execute(
        "SELECT source_table, reason, payload FROM integrity_quarantine"
    ).fetchone()
    assert row["source_table"] == "assistant_chats"
    assert row["reason"] == "missing_user:users"
    assert "private payload" in row["payload"]
    assert find_orphans(conn) == []


def test_orphan_quarantine_supports_connections_without_row_factory(tmp_path):
    path = tmp_path / "plain.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY);
        CREATE TABLE assistant_chats (
            id INTEGER PRIMARY KEY, user_id TEXT, role TEXT, content TEXT
        );
        INSERT INTO assistant_chats VALUES (1, 'missing-user', 'user', 'payload');
        """
    )
    conn.commit()
    result = quarantine_orphans(conn, apply=True)
    assert result["candidates"] == 1
    assert conn.execute("SELECT COUNT(*) FROM assistant_chats").fetchone()[0] == 0
    conn.close()


def test_orphan_report_tolerates_legacy_missing_optional_tables():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
    conn.commit()
    try:
        assert find_orphans(conn) == []
    finally:
        conn.close()


def test_qa_delete_removes_children_atomically(isolated_db):
    session_id = qa_sessions.create_session("user-1", "qa")['id']
    assert qa_sessions.save_message(session_id, "user-1", "user", "hello")
    state, _, token = qa_sessions.claim_ingest_request(
        session_id, "user-1", "delete-qa", "a" * 64, "b" * 64,
    )
    assert state == "claimed" and token

    assert qa_sessions.delete_session_checked(session_id, "user-1") == "busy"
    database.get_db().execute(
        "UPDATE qa_ingest_requests SET updated_at = ? WHERE session_id = ?",
        ("2000-01-01T00:00:00+00:00", session_id),
    )
    database.get_db().commit()
    assert qa_sessions.delete_session_checked(session_id, "user-1") == "deleted"

    conn = database.get_db()
    assert conn.execute(
        "SELECT COUNT(*) FROM qa_sessions WHERE id = ?", (session_id,)
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM qa_messages WHERE session_id = ?", (session_id,)
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM qa_ingest_requests WHERE session_id = ?", (session_id,)
    ).fetchone()[0] == 0


def test_qa_delete_rolls_back_when_child_cleanup_fails(isolated_db):
    session_id = qa_sessions.create_session("user-1", "qa")['id']
    assert qa_sessions.save_message(session_id, "user-1", "user", "hello")
    conn = database.get_db()
    conn.execute(
        """CREATE TRIGGER block_qa_message_delete
           BEFORE DELETE ON qa_messages
           BEGIN SELECT RAISE(ABORT, 'test failure'); END"""
    )
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="test failure"):
        qa_sessions.delete_session_checked(session_id, "user-1")

    assert conn.execute(
        "SELECT COUNT(*) FROM qa_sessions WHERE id = ?", (session_id,)
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM qa_messages WHERE session_id = ?", (session_id,)
    ).fetchone()[0] == 1


def test_database_restricts_direct_qa_parent_delete_with_dependents(isolated_db):
    session_id = qa_sessions.create_session("user-1", "qa")['id']
    assert qa_sessions.save_message(session_id, "user-1", "user", "hello")
    conn = database.get_db()

    with pytest.raises(sqlite3.IntegrityError, match="delete children first"):
        conn.execute("DELETE FROM qa_sessions WHERE id = ?", (session_id,))
    conn.rollback()

    assert conn.execute(
        "SELECT COUNT(*) FROM qa_sessions WHERE id = ?", (session_id,)
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM qa_messages WHERE session_id = ?", (session_id,)
    ).fetchone()[0] == 1


def test_qa_delete_fails_closed_on_cross_user_child_collision(isolated_db):
    session_id = qa_sessions.create_session("user-1", "qa")['id']
    conn = database.get_db()
    conn.execute(
        "INSERT INTO qa_messages (session_id, user_id, role, content) "
        "VALUES (?, ?, ?, ?)",
        (session_id, "user-2", "user", "foreign row"),
    )
    conn.commit()

    with pytest.raises(RuntimeError, match="ownership conflict"):
        qa_sessions.delete_session_checked(session_id, "user-1")

    assert conn.execute(
        "SELECT COUNT(*) FROM qa_sessions WHERE id = ?", (session_id,)
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM qa_messages WHERE session_id = ?", (session_id,)
    ).fetchone()[0] == 1


def test_qa_delete_missing_parent_does_not_delete_children(isolated_db):
    conn = database.get_db()
    conn.execute(
        "INSERT INTO qa_messages (session_id, user_id, role, content) "
        "VALUES (?, ?, ?, ?)",
        ("missing-qa", "user-1", "user", "orphan"),
    )
    conn.commit()

    assert qa_sessions.delete_session_checked("missing-qa", "user-1") == "missing"
    assert conn.execute(
        "SELECT COUNT(*) FROM qa_messages WHERE session_id = ?", ("missing-qa",)
    ).fetchone()[0] == 1
