"""Tests for bounded negative-control reasoning_effort probing and its settings route."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import auth
from backend.reasoning_probe import (
    INVALID_EFFORT,
    PROBE_EFFORTS,
    probe_reasoning_effort,
)
from backend.routers import settings_router

PUBLIC_API_BASE = "https://93.184.216.34/v1"


def _make_mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_negative_control_200_returns_unknown_in_one_request():
    seen_efforts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_efforts.append(body.get("reasoning_effort"))
        return httpx.Response(
            200,
            json={"id": "chatcmpl-1", "choices": [{"message": {"content": "OK"}}]},
        )

    async def _run():
        async with _make_mock_client(handler) as client:
            return await probe_reasoning_effort(
                api_base=PUBLIC_API_BASE,
                api_key="sk-test-1234567890abcdef",
                api_model="gpt-4o-mini",
                client=client,
            )

    result = asyncio.run(_run())
    assert result["status"] == "unknown"
    assert result["values"] == []
    assert result["requests"] == 1
    assert seen_efforts == [INVALID_EFFORT]
    assert "静默忽略" in result["detail"]


def test_negative_control_unsupported_parameter_stops_after_one_request():
    seen_efforts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_efforts.append(body.get("reasoning_effort"))
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "unsupported_parameter",
                    "param": "reasoning_effort",
                    "message": "Unsupported parameter: 'reasoning_effort' is not supported with this model.",
                }
            },
        )

    async def _run():
        async with _make_mock_client(handler) as client:
            return await probe_reasoning_effort(
                api_base=PUBLIC_API_BASE,
                api_key="sk-test-1234567890abcdef",
                api_model="gpt-4o",
                client=client,
            )

    result = asyncio.run(_run())
    assert result["status"] == "unsupported"
    assert result["values"] == []
    assert result["requests"] == 1
    assert seen_efforts == [INVALID_EFFORT]


def test_negative_control_invalid_value_then_probes_efforts():
    seen_efforts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        effort = body.get("reasoning_effort")
        seen_efforts.append(effort)
        if effort == INVALID_EFFORT:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": "invalid_value",
                        "param": "reasoning_effort",
                        "message": f"Invalid value: '{INVALID_EFFORT}'. Must be one of: low, medium.",
                    }
                },
            )
        if effort in ("low", "medium"):
            return httpx.Response(
                200,
                json={"id": f"chatcmpl-{effort}", "choices": [{"message": {"content": "OK"}}]},
            )
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "unsupported_value",
                    "param": "reasoning_effort",
                    "message": f"Unsupported value '{effort}' for reasoning_effort.",
                }
            },
        )

    async def _run():
        async with _make_mock_client(handler) as client:
            return await probe_reasoning_effort(
                api_base=PUBLIC_API_BASE,
                api_key="sk-test-1234567890abcdef",
                api_model="o3-mini",
                client=client,
            )

    result = asyncio.run(_run())
    assert result["status"] == "supported"
    assert result["values"] == ["low", "medium"]
    assert result["requests"] == 4
    assert seen_efforts == [INVALID_EFFORT, *PROBE_EFFORTS]


def test_negative_control_error_redacts_secrets():
    secret_key = "sk-verysecretproviderkey1234567890"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": f"Incorrect API key provided: Bearer {secret_key}"}},
        )

    async def _run():
        async with _make_mock_client(handler) as client:
            return await probe_reasoning_effort(
                api_base=PUBLIC_API_BASE,
                api_key=secret_key,
                api_model="o3-mini",
                client=client,
            )

    result = asyncio.run(_run())
    assert result["status"] == "failed"
    assert result["requests"] == 1
    assert secret_key not in result["detail"]


def test_legacy_gateway_max_completion_tokens_fallback():
    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        if "max_completion_tokens" in body:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": "unsupported_parameter",
                        "param": "max_completion_tokens",
                        "message": "Unknown parameter: max_completion_tokens",
                    }
                },
            )
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "unsupported_parameter",
                    "param": "reasoning_effort",
                    "message": "Unsupported parameter: reasoning_effort",
                }
            },
        )

    async def _run():
        async with _make_mock_client(handler) as client:
            return await probe_reasoning_effort(
                api_base=PUBLIC_API_BASE,
                api_key="sk-test-1234567890abcdef",
                api_model="legacy-model",
                client=client,
            )

    result = asyncio.run(_run())
    assert result["status"] == "unsupported"
    assert result["requests"] == 2
    assert "max_completion_tokens" in seen_payloads[0]
    assert "max_tokens" in seen_payloads[1]


@pytest.mark.parametrize(
    "bad_base",
    [
        "http://127.0.0.1/v1",
        "https://[::ffff:100.100.100.200]/v1",
        "https://169.254.169.254/v1",
        "http://93.184.216.34/v1",
    ],
)
def test_ssrf_guard_blocks_private_metadata_and_plain_http(bad_base: str):
    def fail_if_called(_request: httpx.Request) -> httpx.Response:
        pytest.fail("SSRF-blocked target must never open an outbound HTTP request")

    async def _run():
        async with _make_mock_client(fail_if_called) as client:
            return await probe_reasoning_effort(
                api_base=bad_base,
                api_key="sk-test-1234567890abcdef",
                api_model="o3-mini",
                client=client,
            )

    result = asyncio.run(_run())
    assert result["status"] == "failed"
    assert result["values"] == []
    assert result["requests"] == 0
    assert result["detail"]


def _make_settings_test_app(user_id: str) -> FastAPI:
    app = FastAPI()
    app.include_router(settings_router.router)
    app.dependency_overrides[auth.get_current_user] = lambda: user_id
    return app


def test_probe_reasoning_route_enforces_require_owner():
    app = _make_settings_test_app("non-owner-user-id-1234567890abcd")
    client = TestClient(app)
    resp = client.post(
        "/api/settings/ai/channels/probe-reasoning",
        json={
            "section": "llm",
            "channel_id": "llm-1",
            "api_base": PUBLIC_API_BASE,
            "api_key": "sk-test-1234567890abcdef",
            "api_model": "o3-mini",
        },
    )
    assert resp.status_code == 403


def test_probe_reasoning_route_blocks_masked_key_api_base_substitution(monkeypatch):
    import backend.channel_manager as channel_manager
    import backend.reasoning_probe as reasoning_probe_mod

    owner_id = auth._default_user_id(auth.settings.default_email)
    stored = {
        "id": "llm-1",
        "api_base": PUBLIC_API_BASE,
        "proxy": "",
        "keys": ["stored-secret-key"],
        "model": "o3-mini",
    }
    monkeypatch.setattr(channel_manager, "get_all_channels", lambda _section: [stored])

    async def fail_probe(**_kwargs):
        pytest.fail("probe_reasoning_effort must not run when masked key target changed")

    monkeypatch.setattr(reasoning_probe_mod, "probe_reasoning_effort", fail_probe)

    app = _make_settings_test_app(owner_id)
    client = TestClient(app)
    resp = client.post(
        "/api/settings/ai/channels/probe-reasoning",
        json={
            "section": "llm",
            "channel_id": "llm-1",
            "api_base": "https://93.184.216.35/v1",
            "api_key": "********#0",
            "api_model": "o3-mini",
            "proxy": "",
        },
    )
    assert resp.status_code in (400, 422)
    assert "enter the key again" in resp.text


def test_probe_reasoning_route_resolves_saved_key_and_uses_probe_client(monkeypatch):
    import backend.channel_manager as channel_manager
    import backend.reasoning_probe as reasoning_probe_mod

    owner_id = auth._default_user_id(auth.settings.default_email)
    stored = {
        "id": "llm-1",
        "api_base": PUBLIC_API_BASE,
        "proxy": "http://proxy-user:proxy-pass@93.184.216.34:8080",
        "keys": ["stored-secret-key"],
        "model": "o3-mini",
    }
    monkeypatch.setattr(channel_manager, "get_all_channels", lambda _section: [stored])

    captured: dict = {}

    async def fake_probe(**kwargs):
        captured.update(kwargs)
        return {
            "status": "supported",
            "values": ["low", "medium", "high"],
            "requests": 4,
            "detail": "ok",
        }

    monkeypatch.setattr(reasoning_probe_mod, "probe_reasoning_effort", fake_probe)

    app = _make_settings_test_app(owner_id)
    client = TestClient(app)
    resp = client.post(
        "/api/settings/ai/channels/probe-reasoning",
        json={
            "section": "llm",
            "channel_id": "llm-1",
            "api_base": PUBLIC_API_BASE,
            "api_key": "********#0",
            "api_model": "o3-mini",
            "proxy": "http://<redacted>@93.184.216.34:8080",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "supported"
    assert captured["api_key"] == "stored-secret-key"
    assert captured["proxy"] == "http://proxy-user:proxy-pass@93.184.216.34:8080"
    assert captured["client_factory"] is settings_router._probe_client
