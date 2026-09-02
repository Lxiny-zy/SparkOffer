"""Two silent-failure seams in the async parts of the chain.

Both share a shape: the work succeeds, nothing raises, and the only symptom is a
number that never appears. They are tested together because both are about state
crossing an async boundary — one across the embedding queue's worker hop, one
across the knowledge cache.
"""
import asyncio
import logging

import pytest

from backend.graphs import drill_pipeline
from backend.graphs.drill_pipeline import DrillPipeline
from backend.graphs.rag_retrieval import RetrievalStats
from backend.utils import request_context
from backend.utils.error_store import ErrorCaptureHandler, init_error_store


def test_terminal_queue_failure_records_durable_rebuild_attempt(monkeypatch):
    from backend.embedding_tasks import EmbeddingTask, EmbeddingTaskQueue, TaskPriority

    seen = []
    monkeypatch.setattr(
        "backend.storage.rebuild_queue.record_failure",
        lambda user_id, topic, error: seen.append((user_id, topic, error)),
    )
    task = EmbeddingTask(
        priority=TaskPriority.LOW.value,
        task_id="rebuild:u1:python",
        func=lambda: None,
        user_id="u1",
        topic="python",
    )

    EmbeddingTaskQueue._record_durable_failure(task, "queue full")

    assert seen == [("u1", "python", "queue full")]


# ── 1. the correlation id must survive the background-queue hop ──
# Workers are long-lived tasks created at startup, so they carry the STARTUP
# context. A task handed to an already-running worker inherits nothing from the
# request that queued it — the id has to ride on the task itself.


@pytest.fixture
def queue():
    from backend.embedding_tasks import EmbeddingTaskQueue

    return EmbeddingTaskQueue(max_workers=1, max_queue_size=10)


def test_submit_captures_the_queueing_requests_id(queue):
    """Capture happens on the submitter's stack, which is the only place the id
    still exists. Asserted through the coalesce branch because it stores the built
    task object and needs no running loop — the enqueue paths hand it straight to
    a worker, which is what the next test covers."""
    # Pre-reserve the id so submit() takes the follow-up branch.
    queue._pending_ids.add("rebuild:u1:python")

    tokens = request_context.bind(request_id="upload-abc", user_id="u1")
    try:
        assert queue.submit(
            "rebuild:u1:python", lambda: None,
            user_id="u1", topic="python", coalesce=True,
        ) is True
    finally:
        request_context.unbind(tokens)

    task = queue._followup_tasks["rebuild:u1:python"]
    assert task.origin_request_id == "upload-abc"


def test_submit_outside_a_request_records_no_origin(queue):
    """Restart recovery queues rebuilds with no request in scope; an empty origin
    is the honest answer, not a fabricated id."""
    queue._pending_ids.add("rebuild:u1:agent")
    assert queue.submit(
        "rebuild:u1:agent", lambda: None, user_id="u1", topic="agent", coalesce=True,
    ) is True
    assert queue._followup_tasks["rebuild:u1:agent"].origin_request_id == ""


def test_worker_rebinds_the_origin_id_so_deferred_failures_stay_linked():
    """The payoff case: an upload answered with id X, and the rebuild that fails
    30s later, must both resolve to X on the diagnostics page."""
    from backend.embedding_tasks import EmbeddingTaskQueue

    store = init_error_store(20)
    root = logging.getLogger()
    handler = ErrorCaptureHandler()
    root.addHandler(handler)

    seen: dict = {}

    def failing_rebuild():
        # Runs via asyncio.to_thread inside the worker — the context must have
        # been copied across that hop too.
        seen["request_id_inside_task"] = request_context.get_request_id()
        seen["stage_inside_task"] = request_context.get_stage()
        logging.getLogger("uvicorn").warning("rebuild failed: index is broken")
        raise RuntimeError("index is broken")

    async def scenario():
        q = EmbeddingTaskQueue(max_workers=1, max_queue_size=10)
        await q.start()
        # Submit from inside a bound "request", then let the worker pick it up.
        tokens = request_context.bind(request_id="upload-xyz", user_id="u7")
        try:
            q.submit(
                "rebuild:u7:python", failing_rebuild,
                user_id="u7", topic="python", max_retries=0,
            )
        finally:
            request_context.unbind(tokens)
        # The submitting context is gone now — exactly the production situation.
        assert request_context.get_request_id() == ""
        for _ in range(100):
            await asyncio.sleep(0.02)
            if q._stats["failed"]:
                break
        await q.stop()

    try:
        asyncio.run(scenario())
    finally:
        root.removeHandler(handler)

    assert seen["request_id_inside_task"] == "upload-xyz"
    assert seen["stage_inside_task"] == "bg:rebuild"

    # …and the WARNING the rebuild logged is queryable by the upload's id.
    linked = store.list(request_id="upload-xyz")
    assert linked, "the deferred failure must be reachable from the upload's id"
    assert any("index is broken" in (r["message"] or "") for r in linked)
    # Deferred work is told apart by stage + empty route, not a separate id.
    record = next(r for r in linked if "index is broken" in (r["message"] or ""))
    assert record["stage"] == "bg:rebuild"
    assert record["route"] == ""
    assert record["user_id"] == "u7"


def test_worker_leaves_no_context_behind_between_tasks():
    """A long-lived worker must not leak one task's id into the next."""
    from backend.embedding_tasks import EmbeddingTaskQueue

    observed: list[str] = []

    def record_id():
        observed.append(request_context.get_request_id())

    async def scenario():
        q = EmbeddingTaskQueue(max_workers=1, max_queue_size=10)
        await q.start()
        tokens = request_context.bind(request_id="first-request")
        try:
            q.submit("a:1", record_id)
        finally:
            request_context.unbind(tokens)
        # Queued with NO request context at all (restart recovery does this).
        q.submit("b:1", record_id)
        for _ in range(100):
            await asyncio.sleep(0.02)
            if len(observed) == 2:
                break
        await q.stop()

    asyncio.run(scenario())

    assert observed == ["first-request", ""], observed


# ── 2. a knowledge-cache hit must still report retrieval health ──
# The cache key is (topic, sorted weak_points[:5]) and that set only changes after
# an evaluation updates the profile, so every drill after the first in a sitting
# hits the cache. Dropping metrics there does not just thin the dashboard, it
# biases it: only cold-cache runs are ever sampled.


class _FakeCache:
    def __init__(self):
        self.data: dict = {}

    def get_json(self, key):
        return self.data.get(key)

    def set_json(self, key, value, _ttl=None):
        self.data[key] = value


_LIVE_STATS = RetrievalStats(
    queries=5, raw_chunks=25, fused_chunks=18, final_chunks=10,
    embed_cache_hits=2, embed_cache_misses=16, reranker_status="applied",
    rag_metrics={"relevance": 0.58, "coverage": 0.71, "diversity": 0.8,
                 "chunk_details": [{"rank": 1}]},
)


def _run_retrieve(pipeline: DrillPipeline) -> None:
    async def drive():
        async for _ in pipeline._stage_retrieve():
            pass

    asyncio.run(drive())


@pytest.fixture
def drill_env(monkeypatch):
    cache = _FakeCache()
    monkeypatch.setattr(drill_pipeline, "get_cache", lambda: cache)
    monkeypatch.setattr(drill_pipeline, "topic_index_exists", lambda *_a, **_k: True)
    monkeypatch.setattr(
        drill_pipeline, "get_retrieval_setting",
        lambda key: 100 if key == "end_to_end_timeout" else 5,
    )

    async def fake_retrieve(**_kwargs):
        return ["chunk a", "chunk b"], _LIVE_STATS

    monkeypatch.setattr(drill_pipeline, "retrieve_for_drill", fake_retrieve)
    return cache


def _fresh_pipeline() -> DrillPipeline:
    pipeline = DrillPipeline("python", "u1")
    pipeline.ctx = {"all_weak": ["GIL 理解不牢", "asyncio 事件循环"],
                    "topic_name": "Python"}
    return pipeline


def test_cache_hit_still_reports_retrieval_metrics(drill_env):
    first = _fresh_pipeline()
    _run_retrieve(first)
    assert first.ctx["knowledge_cache_hit"] is False
    assert first.ctx["retrieval_stats"].rag_metrics["relevance"] == 0.58

    second = _fresh_pipeline()
    _run_retrieve(second)

    assert second.ctx["knowledge_cache_hit"] is True
    stats = second.ctx["retrieval_stats"]
    assert stats is not None, "a cache hit used to drop the metrics entirely"
    assert stats.rag_metrics["relevance"] == 0.58
    assert stats.rag_metrics["coverage"] == 0.71
    assert stats.final_chunks == 2
    # Flagged as reused so the dashboard can separate it from a fresh measurement.
    assert stats.rag_metrics["from_cache"] is True
    # The SSE timeline payload is populated too.
    assert second._rag_metrics_payload()["rag_metrics"]["relevance"] == 0.58


def test_cache_hit_detail_says_the_metrics_are_reused(drill_env):
    _run_retrieve(_fresh_pipeline())
    second = _fresh_pipeline()
    _run_retrieve(second)

    detail = second._stage_detail("retrieve")
    assert "缓存命中" in detail
    assert "沿用缓存" in detail
    # The original run's fan-out counters must NOT be rendered as this round's.
    assert "路检索" not in detail


def test_pre_upgrade_cache_entries_do_not_fabricate_metrics(drill_env):
    """Entries written before rag_metrics was cached simply behave as before,
    rather than logging an all-zeros row that looks like collapsed retrieval."""
    pipeline = _fresh_pipeline()
    key = pipeline._knowledge_cache_key(pipeline.ctx["all_weak"])
    drill_env.data[key] = {"knowledge_ctx": "old", "chunks": 3, "queries": 4}

    _run_retrieve(pipeline)

    assert pipeline.ctx["knowledge_cache_hit"] is True
    assert pipeline.ctx["retrieval_stats"] is None
    assert pipeline._rag_metrics_payload() == {}


def test_failed_retrieval_is_not_cached_so_metrics_are_not_poisoned(drill_env, monkeypatch):
    async def exploding_retrieve(**_kwargs):
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(drill_pipeline, "retrieve_for_drill", exploding_retrieve)
    pipeline = _fresh_pipeline()
    _run_retrieve(pipeline)

    assert pipeline.ctx["knowledge_chunks"] == 0
    assert pipeline.ctx["retrieval_stats"] is None
    assert drill_env.data == {}, "an empty/failed retrieval must never be cached"
