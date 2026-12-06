import asyncio
import json

import pytest

from backend import indexer, retrieval_identity
from backend.graphs import drill_pipeline, job_prep


@pytest.fixture
def isolated_knowledge(tmp_path, monkeypatch):
    monkeypatch.setattr(indexer.settings, "base_dir", tmp_path)
    monkeypatch.setattr(job_prep, "load_topics", lambda user: {"python": {"name": "Python"}})
    return tmp_path


def test_context_key_changes_on_source_mutation_and_index_publication(isolated_knowledge):
    pipeline = drill_pipeline.DrillPipeline("python", "cache-test")
    old = pipeline._knowledge_cache_key(["generators"])
    indexer.evict_topic_cache("python", "cache-test")
    edited = pipeline._knowledge_cache_key(["generators"])
    assert edited != old
    cache_dir = indexer.settings.user_index_cache_path("cache-test") / "python"
    indexer._save_manifest(cache_dir, {"doc.md": "new-content"})
    published = pipeline._knowledge_cache_key(["generators"])
    assert published != edited
    assert pipeline._knowledge_cache_key(["generators"]) == published


def test_retrieval_config_changes_both_cache_identities(isolated_knowledge, monkeypatch):
    old = job_prep._jd_cache_key("Python role", "cache-test")
    current = retrieval_identity.get_retrieval_setting
    monkeypatch.setattr(retrieval_identity, "get_retrieval_setting", lambda key: current(key) + 1 if key == "final_top_n" else current(key))
    assert job_prep._jd_cache_key("Python role", "cache-test") != old


def test_same_prefix_jds_do_not_share_assembled_context(isolated_knowledge):
    prefix = "Python role " + "x" * 1600
    assert job_prep._jd_cache_key(prefix + " PostgreSQL", "cache-test") != job_prep._jd_cache_key(prefix + " Kafka", "cache-test")
    assert job_prep._jd_cache_key(prefix, "cache-test") != job_prep._jd_cache_key(prefix, "another-user")


def test_generation_overwrites_untrusted_snapshot_and_eval_uses_persisted_evidence(monkeypatch):
    async def knowledge(*args, **kwargs):
        return "generation evidence"
    async def generate(*args, **kwargs):
        yield "result", json.dumps([{"question": f"question {i}", "difficulty": 3} for i in range(4)])
    monkeypatch.setattr(job_prep, "_get_knowledge_for_jd", knowledge)
    monkeypatch.setattr(job_prep, "_get_resume_context", lambda *args: ("", False))
    monkeypatch.setattr(job_prep, "get_profile_summary", lambda user: "")
    monkeypatch.setattr("backend.utils.sse_helpers.stream_llm_sse", generate)
    preview = {"jd_excerpt": "short", "_knowledge_snapshot": {"context": "untrusted"}}
    async def run_generation():
        return [event async for event in job_prep.stream_generate_job_prep_questions("full JD", preview, "cache-test", use_resume=False)]
    assert asyncio.run(run_generation())[-1][0] == "result"
    persisted = json.loads(json.dumps(preview))
    assert persisted["_knowledge_snapshot"]["context"] == "generation evidence"
    async def forbidden(*args, **kwargs):
        raise AssertionError("new-session evaluation must not retrieve different evidence")
    seen = []
    async def evaluate(model, messages):
        seen.append(messages[-1].content)
        yield "token", '{"scores":[],"overall":{}}'
    monkeypatch.setattr(job_prep, "_get_knowledge_for_jd", forbidden)
    monkeypatch.setattr(job_prep, "get_langchain_llm", lambda: object())
    monkeypatch.setattr(job_prep, "iter_llm_stream", evaluate)
    async def run_eval():
        return [event async for event in job_prep.stream_evaluate_job_prep_answers([], [], persisted, "cache-test")]
    asyncio.run(run_eval())
    assert "generation evidence" in seen[0]
    assert "_knowledge_snapshot" not in seen[0]


def test_retrieval_identity_rotates_on_sparse_top_k_and_tokenizer_version(isolated_knowledge, monkeypatch):
    base = retrieval_identity.retrieval_identity("cache-test", ["python"])
    current = retrieval_identity.get_retrieval_setting
    monkeypatch.setattr(
        retrieval_identity,
        "get_retrieval_setting",
        lambda key: 5 if key == "sparse_top_k" else current(key),
    )
    with_sparse = retrieval_identity.retrieval_identity("cache-test", ["python"])
    assert with_sparse != base

    monkeypatch.setattr(retrieval_identity, "LEXICAL_TOKENIZER_VERSION", "v999")
    bumped_tokenizer = retrieval_identity.retrieval_identity("cache-test", ["python"])
    assert bumped_tokenizer != with_sparse


def test_retrieval_identity_rotates_on_shared_seed_change(tmp_path, monkeypatch):
    from backend import seed_knowledge
    from backend.auth import _init_user_knowledge

    monkeypatch.setattr(indexer.settings, "base_dir", tmp_path)
    seed_dir = tmp_path / "data" / "knowledge" / "java"
    seed_dir.mkdir(parents=True)
    doc = seed_dir / "gc.md"
    doc.write_text("# GC\n\ninitial content", encoding="utf-8")
    (tmp_path / "data" / "topics.json").write_text(
        json.dumps({"java": {"name": "Java", "dir": "java"}}),
        encoding="utf-8",
    )
    _init_user_knowledge("shared-id")
    assert seed_knowledge.is_shared_seed_user("shared-id")

    before = retrieval_identity.retrieval_identity("shared-id", ["java"])
    doc.write_text("# GC\n\nupdated seed content", encoding="utf-8")
    with seed_knowledge._IDENTITY_LOCK:
        seed_knowledge._IDENTITY_CACHE.clear()
    after = retrieval_identity.retrieval_identity("shared-id", ["java"])
    assert after != before
