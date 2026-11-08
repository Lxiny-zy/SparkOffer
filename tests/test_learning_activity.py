import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.auth import get_current_user
from backend.routers import profile
from backend.storage import database, learning_activity
from backend.storage.sessions import create_session, delete_session


@pytest.fixture
def client(tmp_path, monkeypatch):
    previous = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "learning.db")
    database._local.conn = None
    database.init_all_tables()
    create_session("mine", "topic_drill", "python", user_id="u")
    create_session("other", "topic_drill", "python", user_id="other")
    app = FastAPI()
    app.include_router(profile.router)
    app.dependency_overrides[get_current_user] = lambda: "u"
    try:
        with TestClient(app) as http:
            yield http
    finally:
        database._local.conn.close()
        database._local.conn = previous


def test_activity_is_owned_bounded_and_deduplicated(client):
    base = "/api/interview/session/mine"
    sample = {"phase": "training", "bucket": int(time.time() // 15), "active_ms": 5000}
    assert client.post(base + "/activity", json=sample).status_code == 200
    assert client.post(base + "/activity", json=sample).status_code == 200
    assert client.post(base + "/activity", json={**sample, "active_ms": 8000}).status_code == 200
    assert client.get(base + "/learning").json()["training_active_seconds"] == 8
    assert client.post(base + "/activity", json={**sample, "bucket": sample["bucket"] - 100}).status_code == 422
    assert client.post(base + "/activity", json={**sample, "active_ms": 16000}).status_code == 422
    assert client.post(base.replace("mine", "other") + "/activity", json=sample).status_code == 404
    assert client.get(base.replace("mine", "other") + "/learning").status_code == 404


def test_reflection_is_explicit_and_deleted_with_session(client):
    base = "/api/interview/session/mine"
    assert client.get(base + "/learning").json()["training_active_seconds"] is None
    for _ in range(2):
        assert client.put(base + "/reflection", json={"note": "再练事务边界", "acknowledged": True}).status_code == 200
    assert client.get("/api/learning/summary").json()["reflected_sessions"] == 1
    assert client.put(base.replace("mine", "other") + "/reflection", json={"note": "x", "acknowledged": True}).status_code == 404
    delete_session("mine", user_id="u")
    assert client.get(base + "/learning").status_code == 404
    assert database.get_db().execute("SELECT COUNT(*) FROM learning_reflections").fetchone()[0] == 0


def test_completion_and_repractice_exclude_placeholder_evaluations(client):
    conn = database.get_db()
    create_session("again", "topic_drill", "python", user_id="u")
    create_session("failed", "topic_drill", "python", user_id="u")
    conn.execute("UPDATE sessions SET review='review',scores=? WHERE session_id IN ('mine','again')", (json.dumps([{"question_id":1,"score":6}]),))
    conn.execute("UPDATE sessions SET review='failure',scores=? WHERE session_id='failed'", (json.dumps([{"question_id":1,"score":None}]),))
    conn.commit()
    summary = learning_activity.summary("u")
    assert summary["completed_sessions"] == 2 and summary["repractice_sessions"] == 1
    assert summary["training_active_seconds"] is None
