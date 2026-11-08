from datetime import date
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.auth import get_current_user
from backend.routers import workspace as api
from backend.storage import database, workspace as store
from backend.storage.sessions import create_session, delete_session, get_session, save_review
from backend.workspace import recommend_tasks


@pytest.fixture
def isolated_db(tmp_path):
    old_path = database.DB_PATH
    old_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "workspace.db"
    database._local.conn = None
    database.init_all_tables()
    yield
    database._local.conn.close()
    database.DB_PATH = old_path
    database._local.conn = old_conn


def target_data(**changes):
    return {
        "company": "Acme", "position": "Backend engineer", "jd_text": "Python and distributed services. " * 5,
        "interview_date": "2026-09-10", "daily_minutes": 60, "use_resume": False,
        "preview": {"focus_areas": [{"area": "Python", "priority": "high", "reason": "Required by JD"}]},
        **changes,
    }


def make_task(user="u1", target=None):
    candidates = [{"kind": "topic_drill", "topic": "python", "title": "Python review",
                   "reason": "Due", "estimated_minutes": 30, "target": target}]
    return store.create_plan(user, "2026-09-05", store.plan_scope(target), 30, candidates)["tasks"][0]


def test_target_switch_and_archive_are_user_scoped(isolated_db):
    first = store.save_target("u1", target_data())
    second = store.save_target("u1", target_data(position="Agent engineer"))
    foreign = store.save_target("u2", target_data())
    assert not store.get_target("u1", first["id"])["is_current"]
    assert store.get_target("u1", second["id"])["is_current"]
    assert store.get_target("u1", foreign["id"]) is None
    with pytest.raises(store.WorkspaceConflict):
        store.set_current_target("u1", foreign["id"])
    assert store.get_target("u1", second["id"])["is_current"]
    store.archive_target("u1", second["id"], True)
    assert not store.get_target("u1", second["id"])["is_current"]
    with pytest.raises(store.WorkspaceConflict):
        store.set_current_target("u1", second["id"])
    store.set_current_target("u1", None)
    assert store.get_target("u2", foreign["id"])["is_current"]


def test_target_edit_conflict_and_frozen_plan(isolated_db):
    target = store.save_target("u1", target_data())
    task = make_task(target=target)
    updated = store.save_target("u1", target_data(jd_text="New role requirements. " * 6), target["id"], target["version"])
    assert updated["version"] == 2
    with pytest.raises(store.WorkspaceConflict):
        store.save_target("u1", target_data(), target["id"], 1)
    frozen = store.get_task("u1", task["id"], private=True)["target"]
    assert frozen["version"] == 1
    assert frozen["jd_text"] == target["jd_text"]
    assert "target" not in store.get_task("u1", task["id"])
    assert store.get_plan("u1", "2026-09-05", store.plan_scope(updated)) is None


def test_plan_is_idempotent_and_completion_requires_review(isolated_db):
    task = make_task()
    assert make_task()["id"] == task["id"]
    token = store.claim_task("u1", task["id"])
    assert store.get_task("u1", task["id"])["status"] == "generating"
    with pytest.raises(store.WorkspaceConflict):
        store.claim_task("u1", task["id"])
    create_session("s1", "topic_drill", "python", user_id="u1", task_claim=(task["id"], token))
    assert store.get_task("u1", task["id"])["status"] == "in_progress"
    save_review("s1", "review", overall={"avg_score": 8}, user_id="u1")
    completed = store.get_task("u1", task["id"])
    assert completed["status"] == "completed"
    assert completed["avg_score"] == 8
    assert len(store.list_tasks("u1", store.get_plan("u1", "2026-09-05", "general")["id"])) == 1
    delete_session("s1", user_id="u1")
    assert store.get_task("u1", task["id"])["status"] == "planned"


def test_stale_generator_cannot_create_or_link_a_session(isolated_db):
    task = make_task()
    first_token = store.claim_task("u1", task["id"])
    conn = database.get_db()
    conn.execute("UPDATE training_tasks SET claim_until = 0 WHERE id = ?", (task["id"],))
    conn.commit()
    current_token = store.claim_task("u1", task["id"])
    with pytest.raises(store.WorkspaceConflict):
        create_session("stale", "topic_drill", user_id="u1", task_claim=(task["id"], first_token))
    assert get_session("stale", user_id="u1") is None
    store.release_task("u1", task["id"], first_token)
    assert store.get_task("u1", task["id"])["status"] == "generating"
    with pytest.raises(store.WorkspaceConflict):
        create_session("foreign", "topic_drill", user_id="u2", task_claim=(task["id"], current_token))
    assert get_session("foreign", user_id="u2") is None
    create_session("current", "topic_drill", user_id="u1", task_claim=(task["id"], current_token))
    assert store.get_task("u1", task["id"])["session_id"] == "current"


def test_skip_cannot_override_an_active_generator(isolated_db):
    task = make_task()
    assert store.skip_task("u1", task["id"], True)["status"] == "skipped"
    with pytest.raises(store.WorkspaceConflict):
        store.claim_task("u1", task["id"])
    store.skip_task("u1", task["id"], False)
    token = store.claim_task("u1", task["id"])
    with pytest.raises(store.WorkspaceConflict):
        store.skip_task("u1", task["id"], True)
    store.release_task("u1", task["id"], token)
    assert store.skip_task("u1", task["id"], True)["status"] == "skipped"


def test_recommendations_prioritize_due_and_obey_budget():
    topics = {"python": {"name": "Python"}, "java": {"name": "Java"}}
    profile = {"weak_points": [{"point": "Concurrency", "topic": "java", "sr": {"next_review": "2026-09-01"}}]}
    tasks = recommend_tasks(topics, profile, None, date(2026, 9, 5), 30)
    assert len(tasks) == 1 and tasks[0]["topic"] == "java"
    assert sum(task["estimated_minutes"] for task in tasks) <= 30
    target = {**target_data(interview_date="2026-09-06"), "id": "job", "version": 1}
    tasks = recommend_tasks(topics, profile, target, date(2026, 9, 5), 60)
    assert [task["kind"] for task in tasks] == ["jd_prep", "topic_drill"]
    assert tasks[1]["topic"] == "java"
    assert recommend_tasks({}, {}, None, date(2026, 9, 5), 30) == []


@pytest.mark.parametrize("minutes,count", [(15, 5), (30, 10), (90, 15)])
def test_training_budget_changes_actual_question_spec(minutes, count):
    tasks = recommend_tasks({"python": {"name": "Python"}}, {}, None, date(2026, 11, 8), minutes)
    assert tasks[0]["question_count"] == count
    assert tasks[0]["estimated_minutes"] == count * 3


def test_large_budget_is_not_capped_at_ninety_minutes():
    topics = {f"topic{i}": {"name": f"Topic {i}"} for i in range(5)}
    tasks = recommend_tasks(topics, {}, None, date(2026, 11, 8), 180)
    assert sum(task["estimated_minutes"] for task in tasks) == 180


@pytest.fixture
def client(isolated_db, monkeypatch):
    monkeypatch.setattr(api, "load_topics", lambda _uid: {"python": {"name": "Python"}})
    monkeypatch.setattr(api, "get_profile", lambda _uid: {"stats": {"total_sessions": 0}})
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_current_user] = lambda: "u1"
    with TestClient(app) as test_client:
        yield test_client


def test_api_target_validation_ownership_and_versions(client):
    assert client.post("/api/job-targets", json=target_data(position=" ")).status_code == 422
    assert client.post("/api/job-targets", json=target_data(daily_minutes=5)).status_code == 422
    assert client.post("/api/job-targets", json=target_data(preview={"focus_areas": "wrong"})).status_code == 422
    target = client.post("/api/job-targets", json=target_data()).json()
    response = client.put(f"/api/job-targets/{target['id']}", json=target_data(version=1, position="Senior"))
    assert response.status_code == 200
    assert client.put(f"/api/job-targets/{target['id']}", json=target_data(version=1)).status_code == 409
    foreign = store.save_target("u2", target_data())
    assert client.get(f"/api/job-targets/{foreign['id']}").status_code == 404
    assert client.patch(f"/api/job-targets/{foreign['id']}/archive", json={"archived": True}).status_code == 404
    assert client.post("/api/workspace/plan", json={"day": "2026-09-05", "target_id": target["id"], "target_version": 1}).status_code == 409


def test_api_plans_are_stable_and_derived_results_refresh(client):
    target = client.post("/api/job-targets", json=target_data()).json()
    payload = {"day": "2026-09-05", "minutes": 60, "target_id": target["id"], "target_version": 1}
    first = client.post("/api/workspace/plan", json=payload).json()
    second = client.post("/api/workspace/plan", json=payload).json()
    assert first["id"] == second["id"]
    assert [task["id"] for task in first["tasks"]] == [task["id"] for task in second["tasks"]]
    assert client.get("/api/workspace?day=2026-09-05").json()["plan"]["id"] == first["id"]
    foreign = make_task("u2")
    assert client.post(f"/api/workspace/tasks/{foreign['id']}/start").status_code == 404
    assert client.patch(f"/api/workspace/tasks/{foreign['id']}", json={"status": "skipped"}).status_code == 404


def test_task_generation_failure_releases_claim(client, monkeypatch):
    from backend.graphs.drill_pipeline import DrillPipeline

    async def failed_run(self):
        yield 'data: {"type":"error","message":"provider failed"}\n\n'

    monkeypatch.setattr(DrillPipeline, "run", failed_run)
    task = make_task()
    result = client.post(f"/api/workspace/tasks/{task['id']}/start")
    assert "provider failed" in result.text
    assert store.get_task("u1", task["id"])["status"] == "planned"


def test_task_stream_links_session_and_retry_resumes(client, monkeypatch):
    from backend.graphs.drill_pipeline import DrillPipeline

    async def successful_run(self):
        create_session("generated", self.mode, self.topic, user_id=self.user_id,
                       meta=self.session_meta, task_claim=self.task_claim)
        yield 'data: {"type":"complete","data":{"session_id":"generated"}}\n\n'
        yield 'data: {"type":"done"}\n\n'

    monkeypatch.setattr(DrillPipeline, "run", successful_run)
    task = make_task()
    result = client.post(f"/api/workspace/tasks/{task['id']}/start")
    events = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: ")]
    assert next(event["data"] for event in events if event["type"] == "complete")["session_id"] == "generated"
    retry = client.post(f"/api/workspace/tasks/{task['id']}/start")
    assert retry.json() == {"session_id": "generated", "status": "in_progress"}
    assert get_session("generated", user_id="u1")["meta"]["training_task_id"] == task["id"]


def test_jd_task_uses_saved_snapshot_and_links_session(client, monkeypatch):
    from backend.routers import job_prep
    from backend.graphs import job_prep as graph

    async def questions(*args, **kwargs):
        assert args[0] == target_data()["jd_text"].strip()
        yield "result", [{"id": 1, "question": "Explain async cancellation"}]

    monkeypatch.setattr(job_prep, "stream_generate_job_prep_questions", questions)
    monkeypatch.setattr(graph, "_match_jd_topics", lambda *_args: ["python"])
    target = client.post("/api/job-targets", json=target_data()).json()
    plan = client.post("/api/workspace/plan", json={"day": "2026-09-05", "target_id": target["id"], "target_version": 1}).json()
    task = plan["tasks"][0]
    assert task["kind"] == "jd_prep"
    store.save_target("u1", target_data(jd_text="Changed requirements. " * 6), target["id"], 1)
    result = client.post(f"/api/workspace/tasks/{task['id']}/start")
    events = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: ")]
    final = next(event["data"] for event in events if event["type"] == "complete")
    session = get_session(final["session_id"], user_id="u1")
    assert session["meta"]["job_target_version"] == 1
    assert session["meta"]["job_target_snapshot"]["jd_text"] == target_data()["jd_text"].strip()
    assert store.get_task("u1", task["id"])["session_id"] == session["session_id"]
