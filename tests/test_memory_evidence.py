from datetime import date

import pytest

from backend import memory, memory_evidence
from backend.workspace import recommend_tasks


@pytest.fixture
def profile_path(tmp_path, monkeypatch):
    path = tmp_path / "profile.json"
    monkeypatch.setattr(memory, "_profile_path", lambda user: path if user == "u" else tmp_path / f"{user}.json")
    with memory.profile_transaction("u") as profile:
        profile["weak_points"] = [{"point": "Idempotency", "topic": "agent", "times_seen": 1, "mastery": 20}]
    return path


def test_stable_identity_and_user_correction_preserve_scores(profile_path):
    first = memory.get_profile("u")["weak_points"][0]
    assert first["id"] == memory.get_profile("u")["weak_points"][0]["id"]
    memory_evidence.review_point("u", first["id"], disputed=True, note="需要更具体的依据", expected_point=first["point"])
    current = memory.get_profile("u")["weak_points"][0]
    assert current["mastery"] == 20
    assert current.get("improved") is None
    assert current["review_status"] == "disputed"
    assert current["user_reviews"][0]["source"] == "user_correction"
    assert "Idempotency" not in memory.get_profile_summary("u")
    with pytest.raises(LookupError):
        memory_evidence.review_point("other", first["id"], disputed=True, note="", expected_point=first["point"])
    with pytest.raises(ValueError):
        memory_evidence.review_point("u", first["id"], disputed=False, note="", expected_point="stale text")
    memory_evidence.review_point("u", first["id"], disputed=False, note="已核对", expected_point=first["point"])
    assert "Idempotency" in memory.get_profile_summary("u")


def test_observations_attach_exact_session_only_when_available(profile_path):
    profile = memory.get_profile("u")
    before = memory_evidence.snapshot_points(profile)
    profile["weak_points"][0]["times_seen"] += 1
    memory_evidence.record_observations(profile, before, "u", "session-sync:sid:profile", "topic_drill", "2026-11-08")
    memory_evidence.record_observations(profile, before, "u", "session-sync:sid:profile", "topic_drill", "2026-11-08")
    evidence = profile["weak_points"][0]["evidence"]
    assert len(evidence) == 1
    assert evidence[0]["session_id"] == "sid"


def test_disputed_points_do_not_drive_due_recommendations_or_vector_assertions():
    profile = {"weak_points": [{"point": "Idempotency", "topic": "agent", "review_status": "disputed", "sr": {"next_review": "2020-01-01"}}]}
    tasks = recommend_tasks({"agent": {"name": "Agent"}}, profile, None, date(2026, 11, 8), 30)
    assert "到期" not in tasks[0]["reason"]
    assert memory_evidence.reviewed_memory_text("Idempotency", "agent", profile) is None
    assert "已标记不准确" in memory_evidence.reviewed_memory_text("历史观察 Idempotency", "agent", profile)


def test_question_evidence_requires_exact_identity_and_marks_rule_match(profile_path):
    from backend.spaced_repetition import update_weak_point_sr
    questions = [{"id": 1, "question": "Explain idempotency", "difficulty": 3}]
    scores = [{"question_id": "1", "score": 4, "weak_point": "Idempotency", "assessment": "重复请求边界遗漏"}]
    evidence = memory_evidence.score_evidence(questions, scores, "agent")
    assert len(evidence) == 1 and evidence[0]["question_id"] == 1
    assert memory_evidence.score_evidence(questions * 2, scores, "agent") == []
    assert memory_evidence.score_evidence(questions, [{**scores[0], "question_id": "unmatched"}], "agent") == []
    for _ in range(2):
        update_weak_point_sr("agent", "Idempotency", 4, "u", operation_id="session-sync:sid:sr:q1", question_evidence=evidence[0])
    observations = memory.get_profile("u")["weak_points"][0]["evidence"]
    assert len(observations) == 1
    assert observations[0]["questions"][0]["score"] == 4
    assert observations[0]["match_method"] == "exact_text"
