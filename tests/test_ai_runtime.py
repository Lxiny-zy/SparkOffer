import asyncio
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from backend import ai_runtime, channel_manager, llm_provider
from backend.context_assembler import ContextBudgetExceeded, request_tokens, validate_request
from backend.utils import request_context


@pytest.fixture
def runtime(monkeypatch):
    gate = ai_runtime.Admission()
    monkeypatch.setattr(llm_provider, "admission", gate)
    monkeypatch.setattr(ai_runtime.settings, "ai_task_timeout_seconds", 1)
    monkeypatch.setattr(ai_runtime.settings, "llm_max_attempts", 3)
    monkeypatch.setattr(llm_provider, "_SAME_CHANNEL_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(llm_provider, "_record_usage", lambda *a: None)
    monkeypatch.setattr(llm_provider, "_record_usage_fields", lambda *a: None)
    monkeypatch.setattr("backend.storage.llm_attempts.start_attempt", lambda **kw: None)
    monkeypatch.setattr("backend.storage.llm_attempts.finish_attempt", lambda *a, **kw: None)
    return gate


def model_with_channels(monkeypatch, count=4):
    model = llm_provider.ResilientChatModel()
    channels = [{"id": str(i), "name": str(i), "context_window": 20000, "max_tokens": 1000} for i in range(count)]
    monkeypatch.setattr(model, "_select_channel", lambda tried: next((c for c in channels if c["id"] not in tried), None))
    return model


def test_sdk_retry_is_disabled(monkeypatch):
    captured = {}
    monkeypatch.setattr(llm_provider, "ChatOpenAI", lambda **kw: captured.update(kw))
    monkeypatch.setattr(llm_provider, "_build_http_clients", lambda *a, **kw: (None, None))
    llm_provider.ResilientChatModel()._make_llm({})
    assert captured["max_retries"] == 0


@pytest.mark.parametrize("mode", ["invoke", "ainvoke", "astream"])
def test_total_attempt_budget_spans_channels(monkeypatch, runtime, mode):
    model = model_with_channels(monkeypatch)
    calls = []
    class Failing:
        def invoke(self, messages):
            calls.append(1)
            raise httpx.ConnectError("offline")
        async def ainvoke(self, messages):
            return self.invoke(messages)
        async def astream(self, messages):
            self.invoke(messages)
            yield None
    monkeypatch.setattr(model, "_make_and_bind", lambda c: Failing())
    with pytest.raises(ai_runtime.AIDeadlineExceeded):
        if mode == "invoke":
            model.invoke([])
        else:
            async def run():
                if mode == "ainvoke":
                    await model.ainvoke([])
                else:
                    async for _ in model.astream([]):
                        pass
            asyncio.run(run())
    assert len(calls) == 3
    assert runtime.active == 0


def test_stream_never_switches_after_first_chunk(monkeypatch, runtime):
    model = model_with_channels(monkeypatch)
    calls = []
    class Partial:
        async def astream(self, messages):
            calls.append(1)
            yield SimpleNamespace(content="partial")
            raise httpx.ReadError("broken")
    monkeypatch.setattr(model, "_make_and_bind", lambda c: Partial())
    async def run():
        seen = []
        with pytest.raises(httpx.ReadError):
            async for chunk in model.astream([]):
                seen.append(chunk.content)
        return seen
    assert asyncio.run(run()) == ["partial"]
    assert len(calls) == 1
    assert runtime.active == 0


def test_cancelled_stream_releases_slot(monkeypatch, runtime):
    model = model_with_channels(monkeypatch)
    class Stream:
        async def astream(self, messages):
            yield SimpleNamespace(content="first")
            await asyncio.sleep(10)
    monkeypatch.setattr(model, "_make_and_bind", lambda c: Stream())
    async def run():
        iterator = model.astream([])
        await anext(iterator)
        assert runtime.active == 1
        await iterator.aclose()
    asyncio.run(run())
    assert runtime.active == 0


def test_deadline_stops_slow_call_without_retry(monkeypatch, runtime):
    model = model_with_channels(monkeypatch)
    calls = []
    class Slow:
        async def ainvoke(self, messages):
            calls.append(1)
            await asyncio.sleep(10)
    monkeypatch.setattr(model, "_make_and_bind", lambda c: Slow())
    async def run():
        token = ai_runtime.bind_deadline(0.03)
        try:
            with pytest.raises(ai_runtime.AIDeadlineExceeded):
                await model.ainvoke([])
        finally:
            ai_runtime.reset_deadline(token)
    asyncio.run(run())
    assert len(calls) == 1
    assert runtime.active == 0


def test_sync_timeout_keeps_slot_until_worker_finishes(monkeypatch, runtime):
    release = threading.Event()
    started = threading.Event()
    def work():
        started.set()
        release.wait(1)
        return "late"
    budget = ai_runtime.CallBudget(time.monotonic() + 0.03)
    try:
        with pytest.raises(ai_runtime.AIDeadlineExceeded):
            runtime.run_sync("one", budget, work)
        assert started.is_set()
        assert runtime.active == 1
    finally:
        release.set()
    until = time.monotonic() + 1
    while runtime.active and time.monotonic() < until:
        time.sleep(0.005)
    assert runtime.active == 0


def test_shared_channel_limit_applies_across_users(monkeypatch, runtime):
    monkeypatch.setattr(ai_runtime.settings, "llm_channel_concurrency", 2)
    active = 0
    peak = 0
    async def worker(user):
        nonlocal active, peak
        tokens = request_context.bind(user_id=user)
        try:
            admitted = await runtime.acquire("channel", ai_runtime.CallBudget.start())
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            runtime.release("channel", admitted)
        finally:
            request_context.unbind(tokens)
    async def run():
        await asyncio.gather(*(worker(str(i)) for i in range(8)))
    asyncio.run(run())
    assert peak == 2
    assert runtime.active == runtime.waiters == 0


def test_complete_request_counts_tools_and_image_budget():
    channel = {"context_window": 4500, "max_tokens": 1000}
    validate_request([{"role": "user", "content": "hello"}], channel)
    with pytest.raises(ContextBudgetExceeded):
        validate_request([{"role": "user", "content": "hello"}], channel, tools=[{"description": "long " * 4000}])
    image = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + "a" * 10000}}]}
    assert 6000 < request_tokens([image]) < 6200
    with pytest.raises(ContextBudgetExceeded):
        validate_request([image], channel)


def test_legacy_configuration_uses_same_runtime(monkeypatch):
    monkeypatch.setattr(channel_manager, "has_channels", lambda section: False)
    model = llm_provider.get_langchain_llm()
    assert isinstance(model, llm_provider.ResilientChatModel)
    assert model._select_channel(set())["id"] == "legacy"
    assert model._select_channel({"legacy"}) is None


def test_low_detail_is_provider_configured_not_assumed_to_be_85(monkeypatch):
    from backend.config import settings
    image = [{"role": "user", "content": [{"type": "input_image", "image_url": "data:image/png;base64,unused", "detail": "low"}]}]
    monkeypatch.setattr(settings, "image_low_detail_token_estimate", 9000)
    assert 9000 < request_tokens(image) < 9200


def test_capability_routing_skips_known_incompatible_channels(monkeypatch):
    pool = [
        {"id": "text", "name": "text", "capabilities": ["text"]},
        {"id": "tools", "name": "tools", "capabilities": ["text", "tools"]},
        {"id": "vision", "name": "vision", "capabilities": ["text", "vision"]},
    ]
    monkeypatch.setattr(channel_manager, "has_channels", lambda section: True)
    monkeypatch.setattr(channel_manager, "get_next_channel", lambda section, tried, tier=None: next((c for c in pool if c["id"] not in tried), None))
    tool_model = llm_provider.ResilientChatModel().bind_tools([{"type": "function", "function": {"name": "read"}}])
    assert tool_model._select_for_request(set(), [])["id"] == "tools"
    image = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,test"}}]}]
    assert llm_provider.ResilientChatModel()._select_for_request(set(), image)["id"] == "vision"
