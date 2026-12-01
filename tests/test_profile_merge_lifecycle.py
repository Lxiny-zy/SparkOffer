"""Lifecycle decisions use real temp profile transactions, never a model or embedding server."""
import asyncio
import copy
import json
from datetime import date
from types import SimpleNamespace

import pytest

from backend import memory, spaced_repetition as sr, vector_memory


def point(pid, text, topic="redis", **state):
    return {"id": pid, "topic": topic, "point": text, "times_seen": 2, "improved": False, **state}


def evidence(text="RDB", topic="redis", score=3, qid="q7"):
    return {"topic": topic, "weak_point": text, "score": score, "question_id": qid}


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "_profile_path", lambda user: tmp_path / (user + ".json"))

    async def no_artifacts(**kwargs):
        pass

    monkeypatch.setattr(memory, "_ensure_profile_artifacts", no_artifacts)
    monkeypatch.setattr(memory, "get_langchain_llm", lambda: pytest.fail("unexpected model invocation"))
    monkeypatch.setattr(vector_memory, "find_similar_weak_point_sync", lambda *a, **kw: pytest.fail("unexpected sync embedding"))

    def seed(*points, strong=()):
        with memory.profile_transaction("u") as profile:
            profile["weak_points"] = list(points)
            profile["strong_points"] = list(strong)

    return seed


def model(monkeypatch, reply, before=None):
    prompts = []

    class Stub:
        async def ainvoke(self, messages, **kwargs):
            prompts.append(messages[-1].content)
            if before and len(prompts) == 1:
                before()
            return SimpleNamespace(content=json.dumps(reply) if isinstance(reply, dict) else reply)

    monkeypatch.setattr(memory, "get_langchain_llm", lambda: Stub())
    return prompts


def run(weak, *, topic="redis", strong=(), rows=(), session="s2"):
    return asyncio.run(memory.llm_update_profile("topic_drill", topic, list(weak), list(strong), {}, {}, "u",
                       operation_id=f"session-sync:{session}:profile" if session else None,
                       question_evidence=list(rows)))


def test_dispute_is_immutable_even_with_new_evidence_and_other_topic_homonym(install, monkeypatch):
    original = point("d", "RDB", review_status="disputed", user_reviews=[{"note": "not accurate"}],
                     evidence=[{"session_id": "old", "operation_id": "old"}])
    install(copy.deepcopy(original))
    prompts = model(monkeypatch, {"weak_point_ops": [{"action": "UPDATE", "index": 0, "new_point": "rewritten"},
        {"action": "ADD", "topic": "redis", "point": "RDB"}, {"action": "ADD", "topic": "database", "point": "RDB"}],
        "improvements": [{"weak_index": 0}]})
    # Same disputed text without an independent source is not a new weak point.
    run([" RDB "], session="old", rows=[evidence()])
    assert prompts == []
    # A separately attributable new occurrence stays a reference, not an
    # active clone of the old judgment. The other topic can still acquire it.
    args = [{"point": "rdb", "topic": "redis"}, {"point": "RDB", "topic": "database"}]
    run(args, rows=[evidence()]); run(args, rows=[evidence()])
    p = memory._load_profile("u")
    assert p["weak_points"][0] == original
    assert [(x["topic"], x["point"]) for x in p["weak_points"]] == [("redis", "RDB"), ("database", "RDB")]
    refs = p["disputed_point_observations"]["d"]
    assert len(refs) == 1 and refs[0]["session_id"] == "s2" and refs[0]["questions"] == [{"question_id": "q7", "score": 3}]


@pytest.mark.parametrize("ingress", ["batch", "realtime"])
def test_recurrence_needs_evidence_preserves_id_history_and_restarts_due(install, ingress):
    old_sr = {"repetitions": 4, "consecutive_high": 3, "ease_factor": 2.2, "next_review": "2099-01-01"}
    old = point("stable", "RDB", improved=True, improved_reason="spaced_repetition_mastery", improved_at="2026-08-01",
                attempts=4, sr=old_sr, user_reviews=[{"note": "prior accepted observation"}],
                evidence=[{"session_id": "already-seen"}])
    install(old, strong=[{"topic": "redis", "point": "已掌握: RDB"}, {"topic": "other", "point": "已掌握: RDB"}])
    if ingress == "batch":
        run(["RDB"], session="already-seen", rows=[evidence()])
        run(["RDB"], session="wrong-domain", rows=[evidence(topic="other")])
        run(["RDB"], session="unclear", rows=[evidence(score=9)])
        run(["RDB"], session="no-identity", rows=[evidence(qid=None)])
        assert memory._load_profile("u")["weak_points"][0] == old
        run([], session="s2", rows=[evidence()]); run([], session="s2", rows=[evidence()])
    else:
        memory.update_profile_realtime("qa", "redis", "u", weak_point="RDB", score_entry={"score": 3})
        assert memory._load_profile("u")["weak_points"][0] == old
        memory.update_profile_realtime("qa", "redis", "u", weak_point="RDB", score_entry={"score": 3, "question_id": "q7", "session_id": "s2"})
    profile = memory._load_profile("u")
    wp, = profile["weak_points"]
    assert wp["id"] == "stable" and wp["times_seen"] == 3 and wp["attempts"] == 4 and not wp["improved"]
    assert wp["user_reviews"] == old["user_reviews"] and wp["evidence"][0] == old["evidence"][0]
    assert wp["sr"]["repetitions"] == wp["sr"]["consecutive_high"] == 0
    assert wp["sr"]["next_review"] == date.today().isoformat() and sr.get_due_reviews("u", "redis")[0]["id"] == "stable"
    assert wp["lifecycle_history"][0]["previous_sr"] == old_sr
    assert profile["strong_points"] == [{"topic": "other", "point": "已掌握: RDB"}]


@pytest.mark.parametrize("dispute_during_merge", [False, True])
def test_slow_model_indices_bind_to_id_and_recheck_fresh_review(install, monkeypatch, dispute_during_merge):
    install(point("original", "visible"), point("unrelated", "visible", topic="other"),
            point("hidden", "disputed marker", review_status="disputed"), point("graduated", "mastered marker", improved=True))

    def edit_while_waiting():
        with memory.profile_transaction("u") as p:
            if dispute_during_merge:
                p["weak_points"][0]["review_status"] = "disputed"
            p["weak_points"].insert(0, point("concurrent", "visible"))

    prompts = model(monkeypatch, {"weak_point_ops": [{"action": "UPDATE", "index": 0, "new_point": "more precise"}],
                                  "improvements": [{"weak_index": 0}]}, edit_while_waiting)
    run(["new signal"], strong=["different strength"])
    assert "[0] visible" in prompts[0] and "disputed marker" not in prompts[0] and "mastered marker" not in prompts[0]
    wp = {r["id"]: r for r in memory._load_profile("u")["weak_points"]}
    assert wp["concurrent"]["times_seen"] == wp["unrelated"]["times_seen"] == 2
    assert wp["original"]["point"] == ("visible" if dispute_during_merge else "more precise")
    assert wp["original"]["times_seen"] == (2 if dispute_during_merge else 3)
    if dispute_during_merge:
        assert not wp["original"]["improved"]


@pytest.mark.parametrize("ingress", ["fallback", "realtime"])
def test_semantic_match_never_retargets_when_candidate_review_changes(install, monkeypatch, ingress):
    install(point("selected", "before"), point("wrong-topic", "before", "other"), point("closed", "past", improved=True),
            point("disputed", "old", review_status="disputed"))
    def during_embedding(value, candidates, **kwargs):
        assert [p["id"] for p in candidates] == ["selected"]
        with memory.profile_transaction("u") as p:
            p["weak_points"][0]["review_status"] = "disputed"
            p["weak_points"].insert(0, point("new", "before"))
        return 0
    if ingress == "realtime":
        monkeypatch.setattr(vector_memory, "find_similar_weak_point_sync", during_embedding)
        memory.update_profile_realtime("qa", "redis", "u", weak_point="novel")
    else:
        model(monkeypatch, "invalid JSON")
        async def embedding(*args, **kwargs):
            return during_embedding(*args, **kwargs)
        monkeypatch.setattr(vector_memory, "find_similar_weak_point", embedding)
        run(["novel"])
    result = memory._load_profile("u")["weak_points"]
    assert len(result) == 5 and all(p["times_seen"] == 2 for p in result)


def test_legacy_disputed_alias_and_ambiguous_graduated_label_are_not_reactivated(install):
    disputed = point("d", "historically rewritten", review_status="disputed",
                     user_reviews=[{"disputed": True, "point": "original wording"}])
    improved = point("grad", "RDB", improved=True)
    active = point("still-open", "rdb")
    install(disputed, improved, active)
    run(["original wording", "RDB"], rows=[evidence()])
    assert memory._load_profile("u")["weak_points"] == [disputed, improved, active]


def test_slow_add_reuses_unique_concurrent_point_of_the_right_topic(install, monkeypatch):
    install(point("other", "RDB", "other"))
    def concurrent_add():
        with memory.profile_transaction("u") as p:
            p["weak_points"].append(point("same-scope", "RDB"))
    model(monkeypatch, {"weak_point_ops": [{"action": "ADD", "point": "rdb"}]}, concurrent_add)
    run([{"topic": "redis", "point": "rdb"}], topic=None)
    result = memory._load_profile("u")["weak_points"]
    assert [(p["id"], p["times_seen"]) for p in result] == [("other", 2), ("same-scope", 3)]


@pytest.mark.parametrize("claimed", [{}, {"topic": "sql"}])
def test_mixed_update_cannot_put_a_redis_finding_on_sql_target(install, monkeypatch, claimed):
    install(point("r", "persistence", "redis"), point("s", "transaction isolation", "sql"))
    prompts = model(monkeypatch, {"weak_point_ops": [
        {"action": "UPDATE", "index": 1, "new_point": "aof rewrite", **claimed}],
        "improvements": [{"weak_index": 1, "reason": "redis strength"}]})
    run([{"topic": "redis", "point": "AOF rewrite"}, {"topic": "sql", "point": "MVCC"}], topic=None,
        strong=[{"topic": "redis", "point": "redis strength"}, {"topic": "sql", "point": "sql strength"}])
    assert len(prompts) == 1
    wp = memory._load_profile("u")["weak_points"]
    assert wp[1] == point("s", "transaction isolation", "sql")
    assert {(p["topic"], p["point"]) for p in wp[2:]} == {("redis", "AOF rewrite"), ("sql", "MVCC")}


def test_mixed_update_accepts_independent_input_proof_for_each_domain(install, monkeypatch):
    install(point("r", "persistence", "redis"), point("s", "transaction isolation", "sql"))
    prompts = model(monkeypatch, {"weak_point_ops": [
        {"action": "UPDATE", "index": 0, "new_point": "aof rewrite"},
        {"action": "UPDATE", "index": 1, "new_point": "MVCC"}]})
    run([{"topic": "redis", "point": "AOF rewrite"}, {"topic": "sql", "point": "MVCC"}], topic=None)
    assert len(prompts) == 1
    wp = memory._load_profile("u")["weak_points"]
    assert [(p["id"], p["point"], p["times_seen"]) for p in wp] == [("r", "aof rewrite", 3), ("s", "MVCC", 3)]
