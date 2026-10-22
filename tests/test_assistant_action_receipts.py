import pytest

from backend.storage import database, assistant_actions as actions
from backend.storage.sessions import create_session


@pytest.fixture
def db(tmp_path, monkeypatch):
    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "actions.db")
    database._local.conn = None
    database.init_all_tables()
    yield database.get_db()
    database._local.conn.close()
    database._local.conn = old_conn


def test_success_receipt_is_verified_and_idempotent(db):
    action = actions.create_action("u1", "topic_drill", "python")
    create_session("s1", "topic_drill", "python", questions=[{"id": 1}], user_id="u1")
    assert actions.record_result(action, "u1", True, "s1")["reused"] is False
    assert actions.record_result(action, "u1", True, "s1")["reused"] is True
    assert db.execute("SELECT count(*) FROM assistant_chats").fetchone()[0] == 1
    with pytest.raises(ValueError): actions.record_result(action, "u1", False, None)


def test_receipt_cannot_claim_another_users_action_or_session(db):
    action = actions.create_action("u1", "topic_drill", "python")
    create_session("s2", "topic_drill", "python", questions=[{"id": 1}], user_id="u2")
    with pytest.raises(LookupError): actions.record_result(action, "u2", True, "s2")
    with pytest.raises(ValueError): actions.record_result(action, "u1", True, "s2")
    assert db.execute("SELECT status FROM assistant_actions").fetchone()[0] == "pending"


@pytest.mark.parametrize("mode,topic,questions,meta", [
    ("topic_drill", "java", [{"id": 1}], {}),
    ("topic_drill", "python", [], {}),
    ("resume", None, [], {"initialization_status": "pending"}),
])
def test_receipt_requires_matching_ready_session(db, mode, topic, questions, meta):
    action = actions.create_action("u1", mode, "python" if mode == "topic_drill" else None)
    create_session("s", mode, topic, questions=questions, meta=meta, user_id="u1")
    with pytest.raises(ValueError): actions.record_result(action, "u1", True, "s")


def test_failed_receipt_does_not_claim_session_was_never_created(db):
    action = actions.create_action("u1", "resume", None)
    result = actions.record_result(action, "u1", False, None)
    assert "尚未确认" in result["message"]
    assert result["status"] == "failed"
