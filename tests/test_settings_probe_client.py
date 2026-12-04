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


@pytest.mark.parametrize("section,param", [("llm", "http_async_client"), ("embedding", "async_http_client")])
def test_channel_probe_passes_async_client(capture_sdk_kwargs, section, param):
    req = models.TestChannelRequest(section=section, channel={
        "api_base": "https://api.example.com/v1", "api_key": "sk-x", "model": "m", "api_model": "e",
    })
    result = asyncio.run(settings_router.test_channel(req, user_id="owner"))
    assert result["ok"] is False
    _assert_async_client(capture_sdk_kwargs, param)


def _install_saved_probe_channel(monkeypatch, *, api_base="https://api.example.com/v1",
                                 proxy="http://proxy-user:probe-secret@proxy.example:8080"):
    import backend.channel_manager as channel_manager

    stored = {
        "id": "llm-1", "api_base": api_base, "proxy": proxy,
        "keys": ["stored-provider-key"], "model": "m",
    }
    monkeypatch.setattr(channel_manager, "get_all_channels", lambda _section: [stored])
    return stored


@pytest.mark.parametrize("changed_field", ["api_base", "proxy"])
@pytest.mark.parametrize("api_key", [None, "********#0"])
def test_masked_or_missing_probe_key_cannot_follow_changed_target(
    monkeypatch, changed_field, api_key,
):
    _install_saved_probe_channel(monkeypatch)
    channel = {
        "id": "llm-1", "api_base": "https://api.example.com/v1",
        "proxy": "http://<redacted>@proxy.example:8080", "model": "m",
    }
    if api_key is not None:
        channel["api_key"] = api_key
    channel[changed_field] = (
        "https://other.example/v1" if changed_field == "api_base"
        else "http://other-proxy.example:8080"
    )

    with pytest.raises(settings_router._MaskedTestCredentialTargetChange):
        settings_router._resolve_test_api_key("llm", channel)


def test_explicit_test_key_can_be_used_with_changed_target(monkeypatch):
    _install_saved_probe_channel(monkeypatch)
    channel = {
        "id": "llm-1", "api_base": "https://other.example/v1",
        "proxy": "http://other-proxy.example:8080", "api_key": "fresh-key",
    }

    assert settings_router._resolve_test_api_key("llm", channel) == "fresh-key"


@pytest.mark.parametrize("api_key", [None, "********#0"])
def test_matching_saved_target_allows_masked_fallback_and_restores_proxy(api_key, monkeypatch):
    _install_saved_probe_channel(monkeypatch)
    channel = {
        "id": "llm-1", "api_base": "https://api.example.com/v1",
        "proxy": "http://<redacted>@proxy.example:8080",
    }
    if api_key is not None:
        channel["api_key"] = api_key

    restored = settings_router._restore_masked_test_target_urls("llm", channel)
    assert restored["proxy"] == "http://proxy-user:probe-secret@proxy.example:8080"
    assert settings_router._resolve_test_api_key("llm", restored) == "stored-provider-key"


def test_probe_rejects_changed_target_before_network_validation(monkeypatch):
    _install_saved_probe_channel(monkeypatch)
    monkeypatch.setattr(
        settings_router, "_validate_test_network",
        lambda *_args, **_kwargs: pytest.fail("mismatched saved key must not reach validation or probe"),
    )
    req = models.TestChannelRequest(section="llm", channel={
        "id": "llm-1", "api_base": "https://api.example.com/v1",
        "proxy": "http://other-proxy.example:8080", "api_key": "********#0", "model": "m",
    })

    result = asyncio.run(settings_router.test_channel(req, user_id="owner"))
    assert result["ok"] is False
    assert "enter the key again" in result["error"]
