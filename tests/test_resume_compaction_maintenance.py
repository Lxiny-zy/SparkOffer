"""Selection, publication fences and fair scheduling for existing sessions."""
import json
import sqlite3
import threading
import time

import pytest

from backend.config import settings
from backend.storage import database, maintenance


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "sessions.db")
    monkeypatch.setattr(database, "_local", threading.local())
    monkeypatch.setattr(settings, "checkpoint_db_path", tmp_path / "graph.db")
    monkeypatch.setattr(settings, "checkpoint_idle_after_days", 30)
    monkeypatch.setattr(settings, "checkpoint_completed_after_days", 1)
    settings.checkpoint_db_path.touch()  # only the scheduler's graph planner is stubbed here
    database.init_all_tables()
    try:
        yield database.get_db()
    finally:
        database.get_db().close()


def add(db, sid, *, owner="u", mode="resume", review=None, meta=None, age="2000-01-01"):
    state = {"initialization_status": "ready", **(meta or {})}
    db.execute("INSERT INTO sessions(session_id,user_id,mode,meta,transcript,review,updated_at) VALUES(?,?,?,?,?,?,?)",
               (sid, owner, mode, json.dumps(state), '[{"role":"assistant","content":"opening"}]', review, age))
    db.commit()


def sweep():
    report = maintenance.MaintenanceReport(started_at=time.time())
    maintenance.compact_resume_history(report)
    return report


def test_maintenance_excludes_recent_claimed_incomplete_and_ambiguous_sessions(db, monkeypatch):
    from backend.storage import checkpoint_retention

    for sid, kwargs in {
        "done": {"review": "report", "meta": {"synced_at": "2000-01-01T00:00:00"}}, "idle": {},
        "new": {"age": "2999-01-01"}, "bad-date": {"age": "unknown"}, "wrong-mode": {"mode": "jd_prep"},
        "pending": {"meta": {"initialization_status": "pending"}}, "claim": {"meta": {"resume_turn_claim_token": "current"}},
        "eval": {"meta": {"evaluation_claim_token": "current"}}, "sync": {"meta": {"sync_pending_at": "x"}},
        "premature": {"review": "not synced"}, "bad-owner": {"owner": ""}, "read-only-active": {}, "foreign-live": {},
        "unfinished-legacy": {"meta": {"sync_steps": {"profile": "done"}}},
        "bad-marker": {"review": "report", "meta": {"synced_at": "not a timestamp"}},
    }.items():
        add(db, sid, **kwargs)
    db.execute("INSERT INTO learning_activity VALUES(?, 'training', ?, 1000)", ("read-only-active", int(time.time()/15)))
    db.execute("INSERT INTO live_sessions(session_id,session_type,user_id,data,updated_at) VALUES(?, 'resume', 'other','{}','2000-01-01')", ("foreign-live",))
    db.commit()
    planned = []
    def plan(_file, sid, *, completed, transcript, max_delete, publish_guard):
        with publish_guard() as valid:
            assert valid and transcript[0]["content"] == "opening"
            planned.append((sid, completed))
        return 5, 7

    monkeypatch.setattr(checkpoint_retention, "compact_resume_checkpoints", plan)
    report = sweep()
    assert planned == [("done", True), ("idle", False)]
    assert report.resume_threads_compacted == 2 and report.resume_snapshots_removed == 10
    assert report.resume_writes_removed == 14 and report.checkpoints_pruned == 0
    assert db.execute("SELECT updated_at FROM sessions WHERE session_id='idle'").fetchone()[0] == "2000-01-01"


@pytest.mark.parametrize("change", ["claimed", "changed-owner", "new-activity", "transcript", "deleted"])
def test_guard_rechecks_across_planning_without_holding_a_main_db_writer(db, monkeypatch, change):
    from backend.storage import checkpoint_retention

    add(db, "target")
    decisions = []
    def plan(_file, sid, *, publish_guard, **_kw):
        # A separate writer must succeed during planning, before publication.
        if change == "claimed":
            db.execute("UPDATE sessions SET meta=json_set(meta,'$.evaluation_claim_token','new') WHERE session_id=?", (sid,))
        elif change == "changed-owner":
            db.execute("UPDATE sessions SET user_id='other' WHERE session_id=?", (sid,))
        elif change == "new-activity":
            db.execute("INSERT INTO learning_activity VALUES(?, 'training', ?, 1000)", (sid, int(time.time()/15)))
        elif change == "transcript":
            db.execute("UPDATE sessions SET transcript='[]' WHERE session_id=?", (sid,))
        else:
            db.execute("DELETE FROM sessions WHERE session_id=?", (sid,))
        db.commit()
        with publish_guard() as valid:
            decisions.append(valid)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                db.execute("PRAGMA busy_timeout=0")
                db.execute("BEGIN IMMEDIATE")
        return 0, 0

    monkeypatch.setattr(checkpoint_retention, "compact_resume_checkpoints", plan)
    assert sweep().resume_snapshots_removed == 0 and decisions == [False]


def test_scan_resumes_after_noop_candidates_and_wraps_without_changing_sessions(db, monkeypatch):
    from backend.storage import checkpoint_retention

    for sid in "abcd": add(db, sid)
    visited = []
    def noop(_path, sid, **_kw):
        visited.append(sid)
        return 0, 0
    monkeypatch.setattr(checkpoint_retention, "compact_resume_checkpoints", noop)
    monkeypatch.setattr(maintenance, "_RESUME_PLAN_LIMIT", 2)
    sweep(); sweep(); sweep(); sweep()
    assert visited == list("abcdab")
    monkeypatch.setattr(settings, "checkpoint_completed_after_days", 0)
    monkeypatch.setattr(settings, "checkpoint_idle_after_days", 0)
    assert sweep().resume_compaction_keys_examined == 0
