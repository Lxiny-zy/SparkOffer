"""Published drill history is isolated, bounded, and read-only (real temporary SQLite)."""
import json

import pytest

from backend.storage import database
from backend.storage.live_sessions import save_live_session
from backend.storage.sessions import (
    create_session,
    delete_session,
    list_recent_drill_questions,
    save_drill_progress,
    save_review,
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "recent-drills.db")
    monkeypatch.setattr(database._local, "conn", None, raising=False)
    database.init_all_tables()
    conn = database.get_db()
    try:
        yield conn
    finally:
        conn.close()


def publish(db, sid, questions, created="2026-11-01 10:00:00", *, user="u", topic="redis", mode="topic_drill"):
    create_session(sid, mode, topic, questions=questions, user_id=user)
    db.execute("UPDATE sessions SET created_at = ?, updated_at = ? WHERE session_id = ?", (created, created, sid))
    db.commit()


def recent(**kwargs):
    return list_recent_drill_questions("redis", user_id="u", **kwargs)


def test_only_this_users_published_topic_drills_count_and_progress_does_not_refresh_age(db):
    publish(db, "older", [{"id": 1, "question": "older"}])
    publish(db, "newer", [{"id": 1, "question": "newer"}], "2026-11-02 10:00:00")
    publish(db, "wrong-user", ["private"], user="v")
    publish(db, "wrong-topic", ["other topic"], topic="java")
    publish(db, "wrong-mode", ["other mode"], mode="jd_prep")
    publish(db, "wrong-mode-2", ["resume"], mode="resume")
    save_live_session("preview-only", "drill", "u", {"topic": "redis", "questions": ["not published"]})
    assert recent() == ["older", "newer"]  # both have questions but neither has a review yet
    assert save_drill_progress("older", 0, {"1": "late answer"}, {}, user_id="u")
    assert save_review("older", "review not a question", user_id="u")
    assert recent(limit=1) == ["newer"]
    assert delete_session("newer", user_id="u") and recent() == ["older"]
    assert list_recent_drill_questions("redis", user_id="v") == ["private"]
    assert not list_recent_drill_questions("", user_id="u") and not list_recent_drill_questions("redis", user_id="")


def test_same_second_uses_stable_tie_break_and_latest_duplicate_spelling_wins(db):
    # Insert in reverse lexicographic order: second precision cannot recover
    # actual publication order, but the visible result must not depend on rowid.
    publish(db, "z", ["repeat   me", "new", {"id": 3, "question": "repeat  me "}, "last"])
    publish(db, "a", ["first", "REPEAT ME", "older"])
    assert recent() == ["first", "older", "new", "repeat  me", "last"]
    assert recent(limit=2) == ["repeat  me", "last"]
    assert recent(session_limit=1) == ["new", "repeat  me", "last"]


def test_empty_corrupt_or_wrong_shape_legacy_rows_are_skipped_without_unbounded_backfill(db):
    publish(db, "a", ["outside"])
    publish(db, "b", [None, {"answer": "never use answers"}, {"question": " "}, 1, {"question": " object stem "}, "legacy stem"])
    for sid, raw in [("c", "{"), ("d", json.dumps({"question": "not a batch"})), ("e", b"\xff"), ("f", "[]")]:
        publish(db, sid, [])
        db.execute("UPDATE sessions SET questions = ? WHERE session_id = ?", (raw, sid))
    db.commit()
    assert recent(session_limit=4) == []
    assert recent(session_limit=5) == ["object stem", "legacy stem"]
    assert recent(limit=0) == recent(session_limit=-1) == []


def test_session_and_question_caps_and_serving_query_plan(db):
    for i in range(36):
        publish(db, f"s{i:02}", [f"{i}:0", f"{i}:1"])
    statements = []
    db.execute("PRAGMA query_only = ON")
    before = db.total_changes
    db.set_trace_callback(statements.append)
    try:
        assert recent(limit=999, session_limit=999) == [f"{i}:{q}" for i in range(26, 36) for q in (0, 1)]
    finally:
        db.set_trace_callback(None)
    assert db.total_changes == before
    sql, = [s for s in statements if s != "SELECT 1"]  # get_db's existing connection liveness check
    assert sql.rstrip().endswith("LIMIT 12")
    details = [r["detail"] for r in db.execute("EXPLAIN QUERY PLAN " + sql)]
    assert any("idx_recent_drill_questions" in detail and "SEARCH" in detail for detail in details)
    assert not any("TEMP B-TREE" in detail for detail in details)
