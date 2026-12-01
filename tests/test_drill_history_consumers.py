"""Two published drills through real generation, validators, repair and SQLite storage."""
import asyncio
import json
import threading

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk

from backend import llm_provider, memory, redis_cache, vector_memory
from backend.config import settings
from backend.graphs import drill_pipeline, seed_pool
from backend.storage import database, sessions

OLD = "How can a caller distinguish a successful retry from a repeated side effect?"
FRESH_SEED = "What evidence would distinguish queue backlog from provider latency?"
REPLACEMENT = "How would you measure the memory budget of a bounded worker pool?"
FIRST = [OLD, "How should a failed journal update be recovered?", "What is graceful shutdown?",
         "How would you select a timeout?", "What makes a cache key stable?"]
OTHER_USER = "Unpublished to Alice: compare two distributed leader election algorithms."
OTHER_TOPIC = "Unrelated topic: what happens when a rendering surface changes size?"
# The latter two do exist in SQLite, just not in this user's topic. They must
# survive the *actual validator*, not merely be absent from prompt text.
SECOND = [OLD, "How should an idle stream signal liveness?", OTHER_USER, OTHER_TOPIC]


def batch(texts):
    return [{"id": i, "question": text, "difficulty": 2} for i, text in enumerate(texts, 1)]


class LocalModel:
    def __init__(self):
        self.generations = []
        self.prompts = []
        self.repairs = []
        self.replacement = REPLACEMENT

    async def astream(self, messages):
        self.prompts.append(messages[-1].content)
        yield AIMessageChunk(content=json.dumps(batch(self.generations.pop(0))))

    async def ainvoke(self, messages):
        self.repairs.append(messages[-1].content)
        return AIMessage(content=json.dumps(batch([self.replacement])))


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "sessions.sqlite")
    monkeypatch.setattr(database, "_local", threading.local())
    database.init_all_tables()
    monkeypatch.setattr(drill_pipeline, "drill_sessions", {})
    monkeypatch.setattr(redis_cache, "_instance", redis_cache.RedisCache())  # actual isolated LRU, no Redis
    monkeypatch.setattr(seed_pool, "_POOL_CACHE", {})
    monkeypatch.setattr(vector_memory, "search_memory_sync", lambda **kw: [])

    async def no_rag(**kw):
        return [], None

    monkeypatch.setattr(drill_pipeline, "retrieve_for_drill", no_rag)
    monkeypatch.setattr(drill_pipeline, "topic_index_exists", lambda *_: False)

    class LocalEmbedding:
        # Give every distinct text an orthogonal unit vector. The real history
        # and in-batch duplicate checks/repair decisions are deliberately NOT mocked.
        text_cache_identity = "fixture:distinct-questions"

        def __init__(self):
            self.indices = {}

        def get_text_embedding(self, text):
            index = self.indices.setdefault(text, len(self.indices))
            result = [0.0] * 64
            result[index] = 1.0
            return result

    embedding, model = LocalEmbedding(), LocalModel()
    monkeypatch.setattr(llm_provider, "get_embedding", lambda: embedding)
    monkeypatch.setattr(drill_pipeline, "get_langchain_llm", lambda: model)
    yield model
    database.get_db().close()


def publish():
    pipeline = drill_pipeline.DrillPipeline("python", "alice", question_count=5)

    async def drain():
        return [json.loads(frame.removeprefix("data: ").strip()) async for frame in pipeline.run()]

    events = asyncio.run(drain())
    assert not [event for event in events if event["type"] == "error"], events
    complete, = [event["data"] for event in events if event["type"] == "complete"]
    return events, sessions.get_session(complete["session_id"], user_id="alice")


def test_published_history_filters_seed_and_repairs_actual_duplicate_not_a_new_question(offline, tmp_path):
    # Exercise the personalized path without planting any score_history.question
    # entries. A user can already have mastery while leaving the latest drill ungraded.
    with memory.profile_transaction("alice") as profile:
        profile.setdefault("topic_mastery", {})["python"] = {"score": 40}
    offline.generations = [FIRST, SECOND]
    _events, first = publish()
    assert [q["question"] for q in first["questions"]] == FIRST and not first.get("review")
    sessions.create_session("other-person", "topic_drill", "python", questions=batch([OTHER_USER]), user_id="bob")
    sessions.create_session("other-topic", "topic_drill", "graphics", questions=batch([OTHER_TOPIC]), user_id="alice")

    # Two rows for three available seed slots: without historical filtering
    # both *must* be selected, regardless of random shuffle order.
    pool = tmp_path / "data/seed_pool/python.jsonl"
    pool.parent.mkdir(parents=True, exist_ok=True)
    pool.write_text("\n".join(json.dumps(q) for q in batch([OLD, FRESH_SEED])), encoding="utf-8")
    events, second = publish()
    assert len(offline.prompts) == 2 and not offline.generations
    assert all(q in offline.prompts[1] for q in FIRST)
    assert OTHER_USER not in offline.prompts[1] and OTHER_TOPIC not in offline.prompts[1]
    seeds = [e["data"]["question"] for e in events if e["type"] == "question" and e["data"].get("source") == "seed_pool"]
    assert seeds == [FRESH_SEED]
    failed, = [e for e in events if e["type"] == "validate_failed"]
    assert failed["bad_ids"] == [2] and len(offline.repairs) == 1
    assert OLD in offline.repairs[0] and failed["reasons"][0] in offline.repairs[0]
    updates = [e["data"] for e in events if e["type"] == "question_update" and e.get("repaired")]
    assert [(q["id"], q["question"]) for q in updates] == [(2, REPLACEMENT)]
    assert [q["question"] for q in second["questions"]] == [FRESH_SEED, REPLACEMENT, *SECOND[1:]]
    quality = second["meta"]["question_quality"]
    assert quality["status"] == "passed" and not quality["bad_ids"]


def test_cold_user_second_ungraded_diagnostic_also_sees_first_published_questions(offline):
    fresh_batch = [f"New diagnostic question: {n}?" for n in range(5)]
    offline.generations = [FIRST, fresh_batch]
    _events, first = publish()
    assert not first.get("review") and OLD not in offline.prompts[0]
    _events, second = publish()
    assert OLD in offline.prompts[1]
    assert not offline.repairs
    assert [q["question"] for q in second["questions"]] == fresh_batch


@pytest.mark.parametrize("fixed,expected", [(REPLACEMENT, "passed"), (OLD, "degraded")])
def test_second_cold_diagnostic_checks_duplicates_only_and_rechecks_its_one_repair(offline, fixed, expected):
    offline.replacement = fixed
    offline.generations = [FIRST, [OLD, *(f"Another new diagnostic #{n}?" for n in range(4))]]
    _, first = publish()
    assert first["meta"]["question_quality"]["status"] == "not_applicable"  # pristine first visit
    events, second = publish()
    failed, = [e for e in events if e["type"] == "validate_failed"]
    assert len(offline.repairs) == 1 and len(offline.prompts) == 2
    assert failed["bad_ids"] == [1] and failed["reasons"][0] in offline.repairs[0]
    # FIRST[-1] is not in the faulty new batch; seeing it in the repair prompt
    # proves the stored history itself arrived, not only the duplicate's reason.
    assert FIRST[-1] in offline.repairs[0]
    quality = second["meta"]["question_quality"]
    assert [c.split("=", 1)[0] for c in quality["checks"]] == ["semantic_duplicate"]
    assert quality["status"] == expected and quality["bad_ids"] == ([] if expected == "passed" else [1])
    assert second["questions"][0]["question"] == fixed


def test_exact_repeat_is_repaired_but_missing_semantic_checks_are_not_certified(offline, monkeypatch):
    offline.generations = [FIRST, [OLD, *(f"Different diagnostic {n}?" for n in range(4))]]
    publish()
    def offline_embeddings():
        raise ConnectionError("no embedding service")
    monkeypatch.setattr(llm_provider, "get_embedding", offline_embeddings)
    events, final = publish()
    failed, = [e for e in events if e["type"] == "validate_failed"]
    assert failed["bad_ids"] == [1] and len(offline.repairs) == 1
    assert final["questions"][0]["question"] == REPLACEMENT
    quality = final["meta"]["question_quality"]
    assert quality["status"] == "degraded" and quality["reason"] == "validation_incomplete"
    assert not quality["bad_ids"]  # a missing semantic verdict is not evidence the replacement is bad


def test_targeted_repair_preserves_the_selected_skill_without_reusing_the_old_question(offline):
    target = "Multi-tenant cache invalidation"
    pipeline = drill_pipeline.DrillPipeline("python", "alice", question_count=5,
        session_meta={"practice_target": {"point": target, "weak_point_id": "reviewed-target"}})
    pipeline.questions = batch([OLD])
    pipeline.ctx = {"topic_name": "Python", "all_weak": [target],
                    "drill_ctx": {"mastery_info": "", "recent_questions": [OLD, FIRST[-1]]}}
    result = asyncio.run(pipeline._repair_partial([1], {1: "重复题目，保留重点换一个场景"}))
    assert result[0]["id"] == 1
    assert f"<practice_target>{target}</practice_target>" in offline.repairs[0]
    assert FIRST[-1] in offline.repairs[0]
