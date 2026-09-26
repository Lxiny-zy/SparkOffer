"""The drill pipeline must bind `stage` onto the request context.

`request_context.stage` is documented as the mechanism that makes "where did this
request die" answerable from a single log line, but for a long time nothing in any
request path ever set it — only the background embedding queue did. The SSE
timeline told the *user* which stage was slow while the server-side logs, captured
errors and cost rows all carried an empty stage.

These tests pin the binding so it cannot quietly regress to that state.
"""
import asyncio

import pytest

from backend.graphs.drill_pipeline import STAGE_NAMES, DrillPipeline
from backend.utils.request_context import get_stage, set_stage


@pytest.fixture(autouse=True)
def _clean_stage():
    set_stage("")
    yield
    set_stage("")


def test_run_binds_each_stage_before_yielding_its_start_event():
    """Every stage name observed by a log line must match the stage being run."""
    observed: list[str] = []

    pipeline = DrillPipeline(topic="python", user_id="u1")

    # Replace each stage handler with a no-op that records the bound stage. This
    # exercises run()'s binding loop without touching LLMs, retrieval or the DB.
    for name in STAGE_NAMES:
        async def _handler():
            observed.append(get_stage())
            return
            yield  # pragma: no cover — makes _handler an async generator
        setattr(pipeline, f"_stage_{name}", _handler)
    pipeline._stage_detail = lambda stage: ""
    pipeline._rag_metrics_payload = lambda: {}

    async def _drive():
        async for _event in pipeline.run():
            pass

    asyncio.run(_drive())

    assert observed == STAGE_NAMES


def test_stage_is_cleared_after_a_successful_run():
    """Later log lines on the same request must not be attributed to `finalize`."""
    pipeline = DrillPipeline(topic="python", user_id="u1")
    for name in STAGE_NAMES:
        async def _handler():
            return
            yield  # pragma: no cover
        setattr(pipeline, f"_stage_{name}", _handler)
    pipeline._stage_detail = lambda stage: ""
    pipeline._rag_metrics_payload = lambda: {}

    async def _drive():
        async for _event in pipeline.run():
            pass

    asyncio.run(_drive())
    assert get_stage() == ""


def test_failing_stage_leaves_its_own_name_bound_for_diagnosis():
    """When a stage raises, the stage that failed is the one worth attributing —
    the error log and cost rows for that request should point at it."""
    pipeline = DrillPipeline(topic="python", user_id="u1")
    captured: dict = {}

    async def _ok():
        return
        yield  # pragma: no cover

    async def _boom():
        captured["stage_at_failure"] = get_stage()
        raise RuntimeError("stage exploded")
        yield  # pragma: no cover

    for name in STAGE_NAMES:
        setattr(pipeline, f"_stage_{name}", _boom if name == "generate" else _ok)
    pipeline._stage_detail = lambda stage: ""
    pipeline._rag_metrics_payload = lambda: {}

    events: list[str] = []

    async def _drive():
        async for event in pipeline.run():
            events.append(event)

    asyncio.run(_drive())

    assert captured["stage_at_failure"] == "generate"
    # The pipeline reports the failure and stops rather than continuing.
    assert any("error" in e for e in events)
    assert not any("finalize" in e for e in events)
