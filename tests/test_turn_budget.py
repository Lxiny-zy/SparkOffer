"""Tests for unified turn-level TurnBudget fence and ResilientChatModel integration."""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from backend import ai_runtime, channel_manager, llm_provider
from backend.ai_runtime import (
    TurnBudget,
    TurnBudgetExceeded,
    get_active_turn_budget,
    set_active_turn_budget,
    turn_budget_scope,
)


@pytest.fixture
def isolated_llm_runtime(monkeypatch):
    gate = ai_runtime.Admission()
    monkeypatch.setattr(llm_provider, "admission", gate)
    monkeypatch.setattr(ai_runtime.settings, "ai_task_timeout_seconds", 2)
    monkeypatch.setattr(ai_runtime.settings, "llm_max_attempts", 6)
    monkeypatch.setattr(llm_provider, "_SAME_CHANNEL_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(llm_provider, "_record_usage", lambda *a: None)
    monkeypatch.setattr(llm_provider, "_record_usage_fields", lambda *a: None)
    monkeypatch.setattr("backend.storage.llm_attempts.start_attempt", lambda **kw: None)
    monkeypatch.setattr("backend.storage.llm_attempts.finish_attempt", lambda *a, **kw: None)
    return gate


def _model_with_channels(monkeypatch, count: int = 3):
    model = llm_provider.ResilientChatModel()
    channels = [
        {
            "id": f"ch-{i}",
            "name": f"channel-{i}",
            "context_window": 20000,
            "max_tokens": 1000,
            "_probe_token": f"probe-{i}",
        }
        for i in range(count)
    ]
    monkeypatch.setattr(
        model,
        "_select_channel",
        lambda tried: next((c for c in channels if c["id"] not in tried), None),
    )
    return model, channels


# ── TurnBudget core behavior ──


def test_turn_budget_model_and_tool_caps():
    budget = TurnBudget(max_model_calls=2, max_tool_calls=1)

    assert budget.check_and_record_model_call("plan") == 1
    assert budget.check_and_record_model_call("answer") == 2
    with pytest.raises(TurnBudgetExceeded) as model_exc:
        budget.check_and_record_model_call("overflow")
    assert model_exc.value.code == "MODEL_CALL_BUDGET_EXCEEDED"
    assert model_exc.value.status_code == 409
    assert budget.model_calls == 2

    assert budget.check_and_record_tool_call("check_profile") == 1
    with pytest.raises(TurnBudgetExceeded) as tool_exc:
        budget.check_and_record_tool_call("list_topics")
    assert tool_exc.value.code == "TOOL_CALL_BUDGET_EXCEEDED"
    assert tool_exc.value.status_code == 409
    assert budget.tool_calls == 1

    snap = budget.snapshot()
    assert snap["model_calls"] == 2
    assert snap["max_model_calls"] == 2
    assert snap["tool_calls"] == 1
    assert snap["max_tool_calls"] == 1
    assert snap["cancelled"] is False
    assert snap["active_seconds"] >= 0.0
    assert budget.active_seconds() >= 0.0


def test_turn_budget_cancel_event_threading_and_asyncio():
    th_event = threading.Event()
    budget_sync = TurnBudget(max_model_calls=5, max_tool_calls=5, cancel_event=th_event)
    budget_sync.check_cancelled()
    th_event.set()
    with pytest.raises(TurnBudgetExceeded) as exc_sync:
        budget_sync.check_and_record_model_call("stage")
    assert exc_sync.value.code == "TURN_CANCELLED"
    assert exc_sync.value.status_code == 409
    assert budget_sync.model_calls == 0
    assert budget_sync.snapshot()["cancelled"] is True

    async def check_async_event():
        ev = asyncio.Event()
        budget_async = TurnBudget(max_tool_calls=5, cancel_event=ev)
        ev.set()
        with pytest.raises(TurnBudgetExceeded) as exc_async:
            budget_async.check_and_record_tool_call("navigate")
        assert exc_async.value.code == "TURN_CANCELLED"
        assert exc_async.value.status_code == 409

    asyncio.run(check_async_event())


def test_turn_budget_is_thread_safe_under_contention():
    budget = TurnBudget(max_model_calls=50)
    successes = []
    failures = []
    lock = threading.Lock()

    def worker():
        for _ in range(15):
            try:
                budget.check_and_record_model_call("parallel")
                with lock:
                    successes.append(1)
            except TurnBudgetExceeded as exc:
                assert exc.code == "MODEL_CALL_BUDGET_EXCEEDED"
                with lock:
                    failures.append(1)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(successes) == 50
    assert len(failures) == 40
    assert budget.model_calls == 50


def test_turn_budget_scope_nesting_and_asyncio_task_isolation():
    assert get_active_turn_budget() is None
    outer = TurnBudget(max_model_calls=10)
    inner = TurnBudget(max_model_calls=2)

    with turn_budget_scope(outer):
        assert get_active_turn_budget() is outer
        with turn_budget_scope(inner):
            assert get_active_turn_budget() is inner
        assert get_active_turn_budget() is outer
    assert get_active_turn_budget() is None

    # Direct set_active_turn_budget still resets cleanly.
    tok = set_active_turn_budget(outer)
    try:
        assert get_active_turn_budget() is outer
    finally:
        ai_runtime._ACTIVE_TURN_BUDGET.reset(tok)
    assert get_active_turn_budget() is None

    async def concurrent_tasks():
        b1 = TurnBudget(max_model_calls=3)
        b2 = TurnBudget(max_model_calls=5)

        async def run_one(budget: TurnBudget, calls: int, delay: float):
            with turn_budget_scope(budget):
                for _ in range(calls):
                    assert get_active_turn_budget() is budget
                    budget.check_and_record_model_call()
                    await asyncio.sleep(delay)
                return get_active_turn_budget().model_calls

        r1, r2 = await asyncio.gather(run_one(b1, 3, 0.01), run_one(b2, 4, 0.005))
        return r1, r2, b1.model_calls, b2.model_calls

    assert asyncio.run(concurrent_tasks()) == (3, 4, 3, 4)


# ── ResilientChatModel integration ──


@pytest.mark.parametrize("mode", ["invoke", "ainvoke", "astream"])
def test_resilient_chat_model_enforces_model_call_cap_without_channel_cooldown(
    monkeypatch, isolated_llm_runtime, mode
):
    model, _ = _model_with_channels(monkeypatch, count=2)
    dispatched = []
    errors_reported = []

    monkeypatch.setattr(channel_manager, "report_error", lambda *a, **kw: errors_reported.append((a, kw)))
    monkeypatch.setattr(channel_manager, "report_success", lambda *a, **kw: None)

    class OkLLM:
        def invoke(self, messages, **kwargs):
            dispatched.append("invoke")
            return SimpleNamespace(content="ok")

        async def ainvoke(self, messages, **kwargs):
            dispatched.append("ainvoke")
            return SimpleNamespace(content="ok")

        async def astream(self, messages, **kwargs):
            dispatched.append("astream")
            yield SimpleNamespace(content="chunk-1")

    monkeypatch.setattr(model, "_make_and_bind", lambda _ch: OkLLM())
    budget = TurnBudget(max_model_calls=1)

    def run_once():
        if mode == "invoke":
            return model.invoke([{"role": "user", "content": "hi"}]).content
        if mode == "ainvoke":
            return asyncio.run(model.ainvoke([{"role": "user", "content": "hi"}])).content

        async def consume():
            out = []
            async for chunk in model.astream([{"role": "user", "content": "hi"}]):
                out.append(chunk.content)
            return "".join(out)

        return asyncio.run(consume())

    with turn_budget_scope(budget):
        assert run_once() in {"ok", "chunk-1"}
        assert budget.model_calls == 1

        # Second call hits budget BEFORE channel selection / dispatch.
        with pytest.raises(TurnBudgetExceeded) as exc:
            run_once()
        assert exc.value.code == "MODEL_CALL_BUDGET_EXCEEDED"
        assert exc.value.status_code == 409

    assert len(dispatched) == 1
    assert errors_reported == []
    assert isolated_llm_runtime.active == 0


@pytest.mark.parametrize("mode", ["invoke", "ainvoke", "astream"])
def test_cancel_event_stops_failover_without_triggering_second_channel_or_cooldown(
    monkeypatch, isolated_llm_runtime, mode
):
    model, _ = _model_with_channels(monkeypatch, count=3)
    cancel_ev = threading.Event()
    attempted_channels: list[str] = []
    errors_reported = []
    probes_released = []

    monkeypatch.setattr(channel_manager, "report_error", lambda *a, **kw: errors_reported.append(a))
    monkeypatch.setattr(channel_manager, "report_success", lambda *a, **kw: None)
    monkeypatch.setattr(channel_manager, "release_probe", lambda *a, **kw: probes_released.append(a))

    class CancellingTransientLLM:
        def __init__(self, cid: str):
            self.cid = cid

        def invoke(self, messages, **kwargs):
            attempted_channels.append(self.cid)
            cancel_ev.set()
            raise httpx.ConnectError("transient network drop")

        async def ainvoke(self, messages, **kwargs):
            return self.invoke(messages, **kwargs)

        async def astream(self, messages, **kwargs):
            self.invoke(messages, **kwargs)
            yield None

    monkeypatch.setattr(model, "_make_and_bind", lambda ch: CancellingTransientLLM(ch["id"]))
    budget = TurnBudget(max_model_calls=5, cancel_event=cancel_ev)

    with turn_budget_scope(budget):
        with pytest.raises(TurnBudgetExceeded) as exc:
            if mode == "invoke":
                model.invoke([])
            elif mode == "ainvoke":
                asyncio.run(model.ainvoke([]))
            else:
                async def consume():
                    async for _ in model.astream([]):
                        pass

                asyncio.run(consume())

    assert exc.value.code == "TURN_CANCELLED"
    # Stopped before same-channel retry AND before failing over to ch-1 / ch-2.
    assert attempted_channels == ["ch-0"]
    assert errors_reported == []
    assert len(probes_released) == 1
    assert isolated_llm_runtime.active == 0


def test_turn_budget_exceeded_raised_inside_model_never_triggers_failover_or_cooldown(
    monkeypatch, isolated_llm_runtime
):
    model, _ = _model_with_channels(monkeypatch, count=3)
    attempted_channels: list[str] = []
    errors_reported = []
    probes_released = []

    monkeypatch.setattr(channel_manager, "report_error", lambda *a, **kw: errors_reported.append(a))
    monkeypatch.setattr(channel_manager, "release_probe", lambda *a, **kw: probes_released.append(a))

    class BudgetRaisingLLM:
        def __init__(self, cid: str):
            self.cid = cid

        async def ainvoke(self, messages, **kwargs):
            attempted_channels.append(self.cid)
            raise TurnBudgetExceeded("TURN_CANCELLED", "cancelled mid-call")

    monkeypatch.setattr(model, "_make_and_bind", lambda ch: BudgetRaisingLLM(ch["id"]))
    with pytest.raises(TurnBudgetExceeded) as exc:
        asyncio.run(model.ainvoke([]))

    assert exc.value.code == "TURN_CANCELLED"
    assert attempted_channels == ["ch-0"]
    assert errors_reported == []
    assert len(probes_released) == 1
    assert isolated_llm_runtime.active == 0


def test_astream_stops_mid_stream_when_cancelled(monkeypatch, isolated_llm_runtime):
    model, _ = _model_with_channels(monkeypatch, count=2)
    cancel_ev = threading.Event()
    errors_reported = []
    monkeypatch.setattr(channel_manager, "report_error", lambda *a, **kw: errors_reported.append(a))
    monkeypatch.setattr(channel_manager, "release_probe", lambda *a, **kw: None)

    class TwoChunkLLM:
        async def astream(self, messages, **kwargs):
            yield SimpleNamespace(content="part-1")
            cancel_ev.set()
            yield SimpleNamespace(content="part-2")

    monkeypatch.setattr(model, "_make_and_bind", lambda _ch: TwoChunkLLM())
    budget = TurnBudget(max_model_calls=2, cancel_event=cancel_ev)

    async def consume():
        seen = []
        with turn_budget_scope(budget):
            with pytest.raises(TurnBudgetExceeded) as exc:
                async for chunk in model.astream([]):
                    seen.append(chunk.content)
        return seen, exc.value.code

    seen, code = asyncio.run(consume())
    assert seen == ["part-1"]
    assert code == "TURN_CANCELLED"
    assert errors_reported == []
    assert isolated_llm_runtime.active == 0


def test_failover_counts_as_one_logical_model_call(monkeypatch, isolated_llm_runtime):
    model, _ = _model_with_channels(monkeypatch, count=2)
    monkeypatch.setattr(channel_manager, "report_error", lambda *a, **kw: None)
    monkeypatch.setattr(channel_manager, "report_success", lambda *a, **kw: None)

    class FlakyThenOkLLM:
        def __init__(self, cid: str):
            self.cid = cid

        async def ainvoke(self, messages, **kwargs):
            if self.cid == "ch-0":
                raise RuntimeError("ch-0 down")
            return SimpleNamespace(content="from-ch-1")

    monkeypatch.setattr(model, "_make_and_bind", lambda ch: FlakyThenOkLLM(ch["id"]))
    budget = TurnBudget(max_model_calls=1)

    with turn_budget_scope(budget):
        res = asyncio.run(model.ainvoke([]))

    assert res.content == "from-ch-1"
    assert budget.model_calls == 1
