"""Drive actual configuration, selection and OpenAI SDK serialization; no network."""
import asyncio
import json

import httpx
import pytest

from backend import ai_config, channel_manager, llm_provider
from backend.ai_runtime import AIDeadlineExceeded
from backend.models import LLMChannelConfig, TestChannelRequest as ProbeRequest
from backend.routers import settings_router


@pytest.fixture
def provider(monkeypatch):
    calls = []
    failures = {}

    def handle(request):
        key = request.headers["authorization"].removeprefix("Bearer ")
        body = json.loads(request.content)
        calls.append((key, body))
        if key in failures:
            return httpx.Response(failures[key], json={"error": {"message": "rejected", "type": "provider_error"}})
        reply = {"id": "example", "created": 1, "model": "fake"}
        if body.get("stream"):
            chunk = {**reply, "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")
        return httpx.Response(200, json={**reply, "object": "chat.completion", "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]})

    transport = httpx.MockTransport(handle)
    with httpx.Client(transport=transport) as sync:
        async_client = httpx.AsyncClient(transport=transport)
        monkeypatch.setattr(llm_provider, "_build_http_clients", lambda *a, **kw: (sync, async_client))
        monkeypatch.setattr(settings_router, "_validate_test_network", lambda *a: None)
        monkeypatch.setattr(settings_router, "_probe_client", lambda *a, **kw: httpx.AsyncClient(transport=transport))
        monkeypatch.setattr(channel_manager, "_manager", channel_manager.ChannelManager())
        monkeypatch.setattr(ai_config, "_cache", {})
        monkeypatch.setattr(ai_config.settings, "api_base", "https://fake.invalid/v1")
        monkeypatch.setattr(ai_config.settings, "model", "fake")
        monkeypatch.setattr(ai_config.settings, "api_key", "env-test")
        monkeypatch.setattr(ai_config.settings, "llm_provider_max_tokens", None)
        monkeypatch.setattr(ai_config.settings, "llm_max_attempts", 4)
        try:
            yield calls, failures
        finally:
            asyncio.run(async_client.aclose())


def configured(keys, **fields):
    return {"id": "primary", "name": "primary", "model": "fake", "keys": keys, "api_base": "https://fake.invalid/v1", **fields}


def ask(method="invoke"):
    model = llm_provider.ResilientChatModel()
    if method == "invoke":
        return model.invoke("hello").content

    async def run():
        if method == "ainvoke":
            return (await model.ainvoke("hello")).content
        return "".join([chunk.content async for chunk in model.astream("hello")])

    return asyncio.run(run())


@pytest.mark.parametrize("source,fields,wire", [
    ("env", {}, None), ("env", {"provider_max_tokens": 107}, 107),
    ("fallback", {}, None), ("fallback", {"provider_max_tokens": 108}, 108),
    ("json", {}, None), ("json", {"max_output_tokens": 128000}, None),
    ("json", {"max_output_tokens": 4000}, None),
    ("json", {"max_tokens": 0}, None), ("json", {"max_tokens": 128000}, None),
    ("json", {"max_tokens": 2048}, 2048), ("json", {"max_tokens": 2048, "provider_max_tokens": None}, None),
    ("json", {"max_output_tokens": 128000, "provider_max_tokens": 128000}, 128000),
    ("flat", {"max_tokens": 1024}, 1024),
])
def test_config_to_wire_for_runtime_and_probe(provider, monkeypatch, source, fields, wire):
    calls, _ = provider
    if source in {"env", "fallback"}:
        monkeypatch.setattr(ai_config.settings, "llm_provider_max_tokens", fields.get("provider_max_tokens"))
        if source == "env":
            ai_config._reload_channel_manager()
    else:
        if source == "flat":
            ai_config._cache["llm"] = {"api_key": "wire-test", "api_base": "https://fake.invalid/v1", "model": "fake", **fields}
            assert ai_config._migrate_flat_to_channels(ai_config._cache)
        else:
            ai_config._cache["llm"] = {"channels": [configured(["wire-test"], **fields)]}
        ai_config._reload_channel_manager()
    assert ask() == "ok"
    channel = llm_provider.ResilientChatModel()._select_channel(set())
    result = asyncio.run(settings_router.test_channel(ProbeRequest(section="llm", channel=channel), user_id="owner"))
    assert result["ok"] is True
    assert len(calls) == 2
    for _, body in calls:
        assert "max_tokens" not in body
        if wire is None:
            assert "max_completion_tokens" not in body
        else:
            assert body["max_completion_tokens"] == wire


def test_wire_override_does_not_exceed_capacity():
    with pytest.raises(ValueError):
        LLMChannelConfig(max_output_tokens=2000, provider_max_tokens=3000)


@pytest.mark.parametrize("method", ["invoke", "ainvoke", "astream"])
@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_uses_another_key_then_skips_rejected_key(provider, method, status):
    calls, failures = provider
    ai_config._cache["llm"] = {"channels": [configured(["rejected", "rejected", "valid"])]}
    ai_config._reload_channel_manager()
    failures["rejected"] = status
    assert ask(method) == "ok"
    assert ask(method) == "ok"
    assert [key for key, _ in calls] == ["rejected", "valid", "valid"]


@pytest.mark.parametrize("status,expected", [(401, ["first", "second", "backup"]), (404, ["first", "backup"]), (400, ["first"]), (422, ["first"])])
def test_rotation_is_bounded_and_routing_errors_differ_from_shape_errors(provider, status, expected):
    calls, failures = provider
    primary = configured(["first", "second", "third"])
    ai_config._cache["llm"] = {"channels": [primary, configured(["backup"], id="backup", priority=2)]}
    ai_config._reload_channel_manager()
    failures.update({k: status for k in primary["keys"]})
    if status in (400, 422):
        from openai import APIStatusError
        with pytest.raises(APIStatusError):
            ask()
    else:
        assert ask() == "ok"
    assert [key for key, _ in calls] == expected


def test_rotation_cannot_bypass_attempt_budget(provider, monkeypatch):
    calls, failures = provider
    ai_config._cache["llm"] = {"channels": [configured(["rejected", "valid"])]}
    ai_config._reload_channel_manager()
    monkeypatch.setattr(ai_config.settings, "llm_max_attempts", 1)
    failures["rejected"] = 401
    with pytest.raises(AIDeadlineExceeded):
        ask()
    assert [key for key, _ in calls] == ["rejected"]


def test_stale_key_failure_and_late_success_cannot_change_replacement(provider):
    manager = channel_manager._manager
    manager.load_channels("llm", [configured(["old"])])
    old = manager.get_channel("llm")
    assert not manager.reject_llm_key(old)
    assert manager.get_channel("llm") is None
    manager.load_channels("llm", [configured(["new"])])
    assert not manager.reject_llm_key(old)
    assert manager.get_channel("llm")["api_key"] == "new"
    new = manager.get_channel("llm")
    assert not manager.reject_llm_key(new)
    manager.report_success("llm", "primary", generation=old["_generation"])
    assert not manager.get_health("llm")[0]["healthy"]


def test_current_generation_late_success_restores_only_its_key(provider):
    manager = channel_manager._manager
    manager.load_channels("llm", [configured(["one", "two"])])
    first = manager.get_channel("llm")
    second = manager.get_channel("llm")
    assert manager.reject_llm_key(first)
    assert not manager.reject_llm_key(second)
    assert manager.get_channel("llm") is None
    manager.report_success("llm", "primary", generation=second["_generation"], key_index=second["_key_index"])
    assert [manager.get_channel("llm")["api_key"] for _ in range(3)] == ["two"] * 3
