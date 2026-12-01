"""Cross-generation review decisions, using per-user temporary profile files."""
import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from backend import memory
from backend import memory_dreaming as dream
from backend.storage import sessions

GAP = "I expected cancellation to terminate the underlying worker thread immediately."
OTHER = "I check the unique constraint before handling concurrent updates."
CLAIM = "Assumes cancelling a task will stop the underlying worker."
PARAPHRASE = "Expects the worker thread to exit as soon as the waiting coroutine is cancelled."


def sources(*ids):
    return [{"session_id": sid, "created_at": str(i), "evidence": [
        {"question_id": 1, "answer": f"{GAP} {OTHER}"},
        {"question_id": 2, "answer": GAP},
    ]} for i, sid in enumerate(ids)]


def item(claim=CLAIM, refs=("s1", "s2"), quote=GAP, question=1):
    return {"claim": claim, "category": "recurring_gap", "evidence": [
        {"session_id": sid, "question_id": question, "quote": quote} for sid in refs]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "_profile_path", lambda user: tmp_path / f"{user}.json")
    data = sources("s1", "s2")
    monkeypatch.setattr(sessions, "list_topic_memory_sources", lambda *a, **kw: copy.deepcopy(data))
    return data


def run(*items, user="alice", topic="async"):
    class Model:
        async def ainvoke(self, messages):
            return SimpleNamespace(content=json.dumps({"items": items}))
    return asyncio.run(dream.consolidate_topic_memory(user, topic, llm=Model()))


def current(user="alice", topic="async"):
    return memory.get_profile(user)["topic_memories"][topic]


def decide(row, status, user="alice", topic="async"):
    return dream.review_topic_memory(user, topic, row["id"], status=status,
                                    expected_claim=row["claim"], note="user decision")


def test_rewording_does_not_revive_a_dispute_or_block_unrelated_passages_in_same_sessions(env):
    run(item()); original = current()["items"][0]
    decide(original, "disputed")
    env.append(sources("s3")[0])
    unrelated = "Explains how a unique constraint prevents duplicate updates."
    run(item(PARAPHRASE, quote=GAP[2:-5]), item(unrelated, quote=OTHER),
        item("Independent answers from another question support an observation.", question=2))
    rows = current()["items"]
    assert [(r["id"], r["review_status"]) for r in rows[:1]] == [(original["id"], "disputed")]
    assert [r["review_status"] for r in rows[1:]] == ["candidate", "candidate"]
    rendered = dream.render_topic_dream_memory(memory.get_profile("alice"), "async")
    assert len(rendered) == 2 and unrelated in rendered[0] and not any(PARAPHRASE in row for row in rendered)


def test_review_isolation_and_independent_new_support_never_inherit_a_verdict(env):
    run(item()); original = current()["items"][0]; decide(original, "disputed")
    for user, topic in [("bob", "async"), ("alice", "other")]:
        run(item(PARAPHRASE), user=user, topic=topic)
        assert current(user, topic)["items"][0]["review_status"] == "candidate"
    env.extend(sources("s3", "s4"))
    run(item(CLAIM, refs=("s1", "s2", "s3", "s4")))
    new = current()["items"][0]
    assert new["id"] != original["id"] and new["review_status"] == "candidate"
    assert {r["session_id"] for r in new["evidence"]} == {"s3", "s4"}
    assert current()["reviews"][original["id"]]["status"] == "disputed"


def test_rerun_after_window_rollover_and_explicit_archived_restore(env):
    run(item()); original = current()["items"][0]; decide(original, "disputed")
    env[:] = sources("s3", "s4"); run(); assert not current()["items"]
    env[:] = sources("s1", "s2"); run(item(PARAPHRASE))
    assert current()["items"][0]["review_status"] == "disputed"
    env[:] = sources("s3", "s4"); run()
    assert decide(original, "accepted")["review_status"] == "accepted"
    env[:] = sources("s1", "s2"); run(item())
    restored = current()["items"][0]
    assert restored["id"] == original["id"] and restored["review_status"] == "accepted"
    assert [r["status"] for r in restored["user_reviews"]] == ["disputed", "accepted"]
    assert "用户已核对" in dream.render_topic_dream_memory(memory.get_profile("alice"), "async")[0]


def test_model_in_flight_cannot_undo_a_new_review_or_explicit_restore(env):
    run(item()); original = current()["items"][0]

    async def race(status, model_item):
        entered, release = asyncio.Event(), asyncio.Event()
        class Slow:
            async def ainvoke(self, messages):
                entered.set(); await release.wait()
                return SimpleNamespace(content=json.dumps({"items": [model_item]}))
        task = asyncio.create_task(dream.consolidate_topic_memory("alice", "async", llm=Slow()))
        await asyncio.wait_for(entered.wait(), 2)
        decide(original, status); release.set()
        return await asyncio.wait_for(task, 2)

    env.extend(sources("s3")); asyncio.run(race("disputed", item(PARAPHRASE)))
    assert current()["items"][0]["review_status"] == "disputed"
    env.extend(sources("s4")); asyncio.run(race("accepted", item()))
    assert current()["items"][0]["review_status"] == "accepted"


def test_legacy_visible_dispute_is_backfilled_and_bounded_decisions_are_never_silently_evicted(env, monkeypatch):
    run(item()); old = current()["items"][0]
    legacy_id = dream._digest([old["category"], dream._normalized_quote(old["claim"])])
    with memory.profile_transaction("alice") as profile:
        row = profile["topic_memories"]["async"]["items"][0]
        row.update(id=legacy_id, review_status="disputed")
    env.extend(sources("s3")); run(item(PARAPHRASE), item("Also describes handling conflicting unique constraints.", quote=OTHER))
    disputed, independent = current()["items"]
    assert disputed["id"] == legacy_id and disputed["review_status"] == "disputed"
    monkeypatch.setattr(dream, "MAX_TOPIC_REVIEWS", 1)
    with pytest.raises(ValueError, match="已满"):
        decide(independent, "disputed")
    assert current()["reviews"][legacy_id]["anchor"]["evidence"] == old["evidence"]
    monkeypatch.setattr(dream, "MAX_MEMORY_TOPICS", 1)
    assert run(item(PARAPHRASE), topic="other")["status"] == "reviewed_topics_full"
    assert "other" not in memory.get_profile("alice")["topic_memories"]


def test_disputing_visible_claim_immediately_suppresses_existing_reworded_sibling(env):
    run(item(), item(PARAPHRASE), item("Also checks constraints before attempting a write.", quote=OTHER))
    original = current()["items"][0]
    decide(original, "disputed")
    assert [(r["id"], r["review_status"]) for r in current()["items"]][:1] == [(original["id"], "disputed")]
    assert len(current()["items"]) == 2 and len(dream.render_topic_dream_memory(memory.get_profile("alice"), "async")) == 1
