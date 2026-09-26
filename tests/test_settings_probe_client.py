"""Connection probes await the SDKs' async paths, so they must hand over an
*async* httpx client. A sync client passed as ``http_client`` is ignored on
``ainvoke`` and the SDK default follows redirects, bypassing the SSRF guard."""
import asyncio

import httpx
import pytest

from backend.routers import settings_router
from backend import models


def test_probe_client_is_async_and_never_follows_redirects():
    client = settings_router._probe_client()
    try:
        assert isinstance(client, httpx.AsyncClient)
        assert client.follow_redirects is False
    finally:
        asyncio.run(client.aclose())


def test_probe_client_cannot_be_told_to_follow_redirects():
    client = settings_router._probe_client(follow_redirects=True)
    try:
        assert client.follow_redirects is False
    finally:
        asyncio.run(client.aclose())


class _Captured(Exception):
    pass


@pytest.fixture
def capture_sdk_kwargs(monkeypatch):
    """Stop each SDK at construction and record the client it was given."""
    seen: dict = {}

    def fake_chat(**kwargs):
        seen.update(kwargs)
        seen["client_open"] = not kwargs["http_async_client"].is_closed
        raise _Captured

    def fake_embed(**kwargs):
        seen.update(kwargs)
        seen["client_open"] = not kwargs["async_http_client"].is_closed
        raise _Captured

    import langchain_openai
    import llama_index.embeddings.openai as li_openai
    monkeypatch.setattr(langchain_openai, "ChatOpenAI", fake_chat)
    monkeypatch.setattr(li_openai, "OpenAIEmbedding", fake_embed)
    monkeypatch.setattr(settings_router, "_validate_test_network", lambda *a, **k: None)
    return seen


def _assert_async_client(seen: dict, param: str):
    assert "http_client" not in seen
    client = seen[param]
    assert isinstance(client, httpx.AsyncClient)
    assert client.follow_redirects is False
    assert seen["client_open"] is True      # usable during the probe…
    assert client.is_closed                 # …and closed afterwards


def test_llm_probe_passes_async_client(capture_sdk_kwargs):
    req = models.TestLLMRequest(api_base="https://api.example.com/v1", api_key="sk-x", model="m")
    result = asyncio.run(settings_router.test_llm_connection(req, user_id="owner"))
    assert result["ok"] is False
    _assert_async_client(capture_sdk_kwargs, "http_async_client")


def test_embedding_probe_passes_async_client(capture_sdk_kwargs):
    req = models.TestEmbeddingRequest(backend="api", api_base="https://api.example.com/v1", api_key="sk-x", api_model="e")
    result = asyncio.run(settings_router.test_embedding_connection(req, user_id="owner"))
    assert result["ok"] is False
    _assert_async_client(capture_sdk_kwargs, "async_http_client")


@pytest.mark.parametrize("section,param", [("llm", "http_async_client"), ("embedding", "async_http_client")])
def test_channel_probe_passes_async_client(capture_sdk_kwargs, section, param):
    req = models.TestChannelRequest(section=section, channel={
        "api_base": "https://api.example.com/v1", "api_key": "sk-x", "model": "m", "api_model": "e",
    })
    result = asyncio.run(settings_router.test_channel(req, user_id="owner"))
    assert result["ok"] is False
    _assert_async_client(capture_sdk_kwargs, param)
