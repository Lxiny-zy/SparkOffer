"""Regression tests for Wave 1 post-review security and reasoning-probe fixes."""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from pathlib import Path

import anyio
import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from backend import auth, llm_provider
from backend.reasoning_probe import (
    INVALID_EFFORT,
    _classify_negative_control_error,
    probe_reasoning_effort,
)
from backend.routers import settings_router
from backend.utils import obs_logging, outbound, request_context, safe_logging
from backend.utils.error_store import redact_secrets, redact_value
from backend.utils.request_limits import RequestBodyLimitMiddleware
from backend.utils.request_middleware import RequestContextMiddleware

REPO_ROOT = Path(__file__).resolve().parent.parent
PUBLIC_API_BASE = "https://93.184.216.34/v1"


@pytest.fixture(autouse=True)
def _reset_probe_rate_state():
    with settings_router._probe_state_lock:
        settings_router._probe_active_counts.clear()
        settings_router._probe_rate_history.clear()
    yield
    with settings_router._probe_state_lock:
        settings_router._probe_active_counts.clear()
        settings_router._probe_rate_history.clear()


# ── H-01: Thread-safe user_id cell across sync Depends ──────────────────────


def test_h01_user_id_propagates_from_anyio_worker_thread_and_sync_depends(monkeypatch):
    async def scenario():
        tokens = request_context.bind(request_id="rid-h01", user_id="", route="/api/me")
        try:
            await anyio.to_thread.run_sync(request_context.set_user_id, "user-from-thread")
            assert request_context.get_user_id() == "user-from-thread"
            assert request_context.snapshot()["user_id"] == "user-from-thread"
        finally:
            request_context.unbind(tokens)
        assert request_context.get_user_id() == ""
        assert "user_id" not in request_context.snapshot()

    asyncio.run(scenario())

    # Full FastAPI + RequestContextMiddleware + sync def auth.get_current_user
    monkeypatch.setattr(auth.settings, "jwt_secret", "test-secret-for-h01")
    monkeypatch.setattr(
        auth,
        "get_user_by_id",
        lambda uid: {"id": uid, "email": "u@example.com", "name": "U", "_token_version": 0},
    )
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.get("/api/check-user")
    async def check_user(user_id: str = Depends(auth.get_current_user)):
        return {
            "dep_user": user_id,
            "ctx_user": request_context.get_user_id(),
            "snap": request_context.snapshot(),
        }

    token = auth.create_token("deadbeef", 0)
    client = TestClient(app)
    resp = client.get("/api/check-user", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["dep_user"] == "deadbeef"
    assert body["ctx_user"] == "deadbeef"
    assert body["snap"]["user_id"] == "deadbeef"


# ── H-02: IPv6 CVE-2024-4032 SSRF guard ─────────────────────────────────────


@pytest.mark.parametrize(
    "address",
    [
        "::127.0.0.1",
        "::100.100.100.200",
        "::169.254.169.254",
        "::ffff:0:127.0.0.1",
        "fec0::1",
        "ff02::1",
        "100::1",
        "2001:db8::1",
        "2001::1",
    ],
)
def test_h02_is_public_ip_rejects_ipv6_cve_2024_4032_ranges(address):
    assert outbound._is_public_ip(address) is False


@pytest.mark.parametrize(
    "address",
    [
        "93.184.216.34",
        "1.1.1.1",
        "::ffff:93.184.216.34",
        "2606:2800:220:1:248:1893:25c8:1946",
        "2001:4860:4860::8888",
    ],
)
def test_h02_is_public_ip_keeps_valid_public_addresses(address):
    assert outbound._is_public_ip(address) is True


# ── H-03: Nginx X-Forwarded-Proto allowlist & proxy-trust docs ──────────────


def test_h03_nginx_forwarded_proto_and_proxy_trust_docs_and_eol():
    for rel_path in ("frontend/nginx.conf", "docker-compose.yml", "DEPLOYMENT.md"):
        raw = (REPO_ROOT / rel_path).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{rel_path} must not have UTF-8 BOM"
        assert b"\r\n" not in raw, f"{rel_path} must use LF line endings"

    nginx_conf = (REPO_ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert "map $http_x_real_ip $forwarded_real_ip" in nginx_conf
    assert "map $http_x_forwarded_proto $forwarded_proto" in nginx_conf
    assert nginx_conf.count("proxy_set_header X-Forwarded-Proto $forwarded_proto;") == 5

    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "FRONTEND_BIND_ADDRESS=127.0.0.1" in compose
    assert "TRUSTED_PROXY_CIDRS=172.30.10.10/32" in compose

    doc = (REPO_ROOT / "DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "172.30.10.1/32" in doc
    assert "172.30.10.10/32" in doc
    assert "FRONTEND_BIND_ADDRESS=127.0.0.1" in doc


# ── H-04: Secret redaction, bounded redact_value, strict JSON logging ───────


def test_h04_redact_secrets_handles_token_userinfo_and_quoted_keys():
    url_msg = "failed proxy https://secret_token_only@proxy.example/path"
    assert "secret_token_only" not in redact_secrets(url_msg)
    assert "secret_token_only" not in safe_logging.redact_secrets(url_msg)

    inline = (
        '"api_key": "k1", \'apikey\': \'k2\', "password": "p1", '
        'current_password=p2, new_password="p3", "secret": "s1", '
        'jwt_secret=j1, access_token="a1", invite_code=inv1'
    )
    scrubbed = redact_secrets(inline)
    for leaked in ("k1", "k2", "p1", "p2", "p3", "s1", "j1", "a1", "inv1"):
        assert leaked not in scrubbed
    # Idempotency on [REDACTED]
    assert redact_secrets("api_key=[REDACTED]") == "api_key=[REDACTED]"


def test_h04_redact_value_bounds_cycles_dags_types_and_sensitive_keys():
    # Cycle vs shared DAG
    cyc: list = []
    cyc.append(cyc)
    shared = ["ok"]
    dag = {"a": shared, "b": shared}

    class CustomObj:
        def __str__(self) -> str:
            return "Custom secret=topsecret_obj " + ("x" * 600)

    class BrokenStr:
        def __str__(self) -> str:
            raise RuntimeError("boom")

    deep: dict = {}
    cur = deep
    for _ in range(15):
        nxt: dict = {}
        cur["n"] = nxt
        cur = nxt
    cur["leaf"] = "too-deep"

    payload = {
        "cycle": cyc,
        "dag": dag,
        "deep": deep,
        "api_key": "raw-api-key",
        "APIKEY": "raw-apikey",
        "password": "raw-password",
        "current_password": "raw-cur-password",
        "new_password": "raw-new-password",
        "secret": "raw-secret",
        "jwt_secret": "raw-jwt-secret",
        "token": "raw-token",
        "access_token": "raw-access",
        "refresh_token": "raw-refresh",
        "Authorization": "Bearer abc",
        "Proxy-Authorization": "Basic xyz",
        "invite_code": "raw-invite",
        "keys": ["k1", "k2"],
        "credentials": {"u": "p"},
        "nan_val": float("nan"),
        "inf_val": float("inf"),
        "ninf_val": float("-inf"),
        "raw_bytes": b"Bearer byte_secret_123 " + (b"b" * 700),
        "raw_ba": bytearray(b"password=ba_secret"),
        "raw_mv": memoryview(b"secret=mv_secret"),
        "a_set": {"alpha", "beta"},
        "a_frozenset": frozenset({"gamma"}),
        "a_path": Path("/tmp/demo"),
        "custom": CustomObj(),
        "broken": BrokenStr(),
        "long_str": "z" * 2500,
        "big_list": list(range(100)),
        "big_dict": {f"k{i}": i for i in range(100)},
    }

    clean = redact_value(payload)
    encoded = json.dumps(clean, allow_nan=False)
    for leaked in (
        "raw-api-key", "raw-apikey", "raw-password", "raw-cur-password",
        "raw-new-password", "raw-secret", "raw-jwt-secret", "raw-token",
        "raw-access", "raw-refresh", "raw-invite", "topsecret_obj",
        "byte_secret_123", "ba_secret", "mv_secret",
    ):
        assert leaked not in encoded

    assert clean["cycle"] == ["[CIRCULAR]"]
    assert clean["dag"] == {"a": ["ok"], "b": ["ok"]}
    assert len(clean["long_str"]) <= 2000
    assert len(clean["raw_bytes"]) <= 500
    assert len(clean["custom"]) <= 500
    assert clean["broken"] == "<BrokenStr>"
    assert len(clean["big_list"]) == 64
    assert len(clean["big_dict"]) == 64
    assert isinstance(clean["a_set"], list)
    assert isinstance(clean["a_frozenset"], list)
    assert clean["nan_val"] == "nan"
    assert clean["inf_val"] == "inf"
    assert clean["ninf_val"] == "-inf"

    # Verify depth >= 12 turns into "[TRUNCATED]"
    node = clean["deep"]
    for _ in range(11):
        node = node["n"]
    assert node == "[TRUNCATED]"


def test_h04_obs_logging_strict_json_with_nan():
    formatter = obs_logging.JsonLogFormatter()
    rec = logging.LogRecord(
        name="uvicorn", level=logging.INFO, pathname="", lineno=0,
        msg="metric", args=(), exc_info=None,
    )
    rec.metric = float("nan")
    rec.inf_metric = float("inf")
    line = formatter.format(rec)
    parsed = json.loads(line)
    assert parsed["metric"] == "nan"
    assert parsed["inf_metric"] == "inf"


# ── M-08 & L-06: RequestBodyLimitMiddleware & legacy mixed-case email ───────


@pytest.mark.parametrize(
    "bad_headers",
    [
        [(b"content-length", b"4"), (b"content-length", b"100")],
        [(b"content-length", b"-1")],
        [(b"content-length", b"abc")],
        [(b"content-length", b"+5")],
    ],
)
def test_m08_request_limits_fail_closed_on_invalid_or_conflicting_content_length(bad_headers):
    called = False
    sent: list[dict] = []

    async def app(_scope, _receive, _send):
        nonlocal called
        called = True

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    mw = RequestBodyLimitMiddleware(app, max_bytes=16)
    tokens = request_context.bind(request_id="rid-m08")
    try:
        asyncio.run(mw(
            {"type": "http", "method": "POST", "path": "/api/test", "headers": bad_headers},
            receive,
            send,
        ))
    finally:
        request_context.unbind(tokens)

    assert called is False
    assert sent[0]["status"] == 400
    body = json.loads(sent[1]["body"].decode("utf-8"))
    assert body["request_id"] == "rid-m08"


def test_m08_request_limits_413_includes_request_id():
    sent: list[dict] = []

    async def app(_scope, _receive, _send):
        pass

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    mw = RequestBodyLimitMiddleware(app, max_bytes=4)
    tokens = request_context.bind(request_id="rid-413")
    try:
        asyncio.run(mw(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/test",
                "headers": [(b"content-length", b"10")],
            },
            receive,
            send,
        ))
    finally:
        request_context.unbind(tokens)

    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"].decode("utf-8"))["request_id"] == "rid-413"


def test_l06_update_user_profile_handles_legacy_mixed_case_email(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE, password TEXT, "
        "name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, "
        "token_version INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        ("u-legacy", " Legacy@Example.com ", auth._hash_password("ValidPass!123"), "Legacy"),
    )
    conn.commit()
    monkeypatch.setattr(auth, "get_db", lambda: conn)

    updated = auth.update_user_profile(
        "u-legacy",
        name="Updated",
        email="new@example.com",
        current_password="ValidPass!123",
    )
    assert updated["email"] == "new@example.com"
    assert updated["_token_version"] == 1


# ── M-09 & M-10: Outbound URLs, proxy normalization, reasoning probe ────────


def test_m09_trailing_delimiters_and_ipv6_redaction_and_proxy_normalization():
    for bad in ("https://93.184.216.34/v1#", "https://93.184.216.34/v1?"):
        with pytest.raises(outbound.OutboundTargetError):
            outbound.validate_api_base(bad, resolve_host=False)

    with pytest.raises(outbound.OutboundTargetError):
        outbound.validate_proxy("http://93.184.216.34:8080#", resolve_host=False)

    redacted = outbound.redact_url_credentials("http://u:secret-pass@[2001:db8::1]:8080/v1?k=v")
    assert "[2001:db8::1]:8080" in redacted
    assert "secret-pass" not in redacted

    normalized = llm_provider._normalize_proxy_url(
        "http://user%40name:p%40ss@[2001:db8::1]:8080"
    )
    assert normalized == "http://user%40name:p%40ss@[2001:db8::1]:8080"


def test_m10_classify_negative_control_error_prioritizes_unsupported():
    assert _classify_negative_control_error(
        "invalid_request_error",
        "reasoning_effort",
        "Invalid parameter: reasoning_effort is not supported by this model.",
    ) == "unsupported"
    assert _classify_negative_control_error(
        "invalid_request_error",
        "reasoning_effort",
        "Invalid reasoning_effort",
    ) == "unknown"
    assert _classify_negative_control_error(
        "invalid_request_error",
        "reasoning_effort",
        "Invalid value for reasoning_effort; must be one of low, medium, high.",
    ) == "rejected_value"


def test_m10_probe_catches_client_factory_and_aenter_failures():
    secret = "sk-factorysecret123456"

    def bad_factory(_proxy, timeout=None):
        raise RuntimeError(f"proxy init failed for {secret}")

    res1 = asyncio.run(
        probe_reasoning_effort(
            api_base=PUBLIC_API_BASE,
            api_key=secret,
            api_model="o3-mini",
            client_factory=bad_factory,
        )
    )
    assert res1["status"] == "failed"
    assert secret not in res1["detail"]

    class BadAenterClient:
        async def __aenter__(self):
            raise RuntimeError(f"enter failed {secret}")

        async def __aexit__(self, *_a):
            return False

    res2 = asyncio.run(
        probe_reasoning_effort(
            api_base=PUBLIC_API_BASE,
            api_key=secret,
            api_model="o3-mini",
            client_factory=lambda *_a, **_kw: BadAenterClient(),
        )
    )
    assert res2["status"] == "failed"
    assert secret not in res2["detail"]


def test_m10_step1_200_envelope_and_step2_fallback_min_budget_and_unrelated_errors():
    # Case 1: HTTP 200 {"error": ...} max_completion_tokens fallback in Step 1 + Step 2 min-budget retry
    payloads: list[dict] = []

    def handler_budget(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        effort = body.get("reasoning_effort")
        if "max_completion_tokens" in body:
            return httpx.Response(
                200,
                json={"error": {"param": "max_completion_tokens", "message": "Unknown parameter: max_completion_tokens"}},
            )
        if effort == INVALID_EFFORT:
            return httpx.Response(
                400,
                json={"error": {"code": "invalid_value", "param": "reasoning_effort", "message": "Invalid value"}},
            )
        if body.get("max_tokens", 0) < 1024:
            return httpx.Response(
                400,
                json={"error": {"param": "max_tokens", "message": "max_tokens minimum is 1024 for thinking"}},
            )
        return httpx.Response(200, json={"id": "ok", "choices": [{"message": {"content": "OK"}}]})

    async def run_budget():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_budget)) as client:
            return await probe_reasoning_effort(
                api_base=PUBLIC_API_BASE,
                api_key="sk-test-1234567890",
                api_model="thinking-model",
                client=client,
            )

    res = asyncio.run(run_budget())
    assert res["status"] == "supported"
    assert res["values"] == ["low", "medium", "high"]
    assert any(p.get("max_tokens") == 1024 for p in payloads)

    # Case 2: Step 2 max_completion_tokens fallback on first effort call + unrelated quota failure -> "failed"
    seen_step2: list[dict] = []

    def handler_step2(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_step2.append(body)
        effort = body.get("reasoning_effort")
        if effort == INVALID_EFFORT:
            return httpx.Response(
                400,
                json={"error": {"code": "invalid_value", "param": "reasoning_effort", "message": "Invalid value"}},
            )
        if "max_completion_tokens" in body:
            return httpx.Response(
                400,
                json={"error": {"param": "max_completion_tokens", "message": "Unknown field max_completion_tokens"}},
            )
        return httpx.Response(
            400,
            json={"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}},
        )

    async def run_step2_fail():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_step2)) as client:
            return await probe_reasoning_effort(
                api_base=PUBLIC_API_BASE,
                api_key="sk-test-1234567890",
                api_model="o3-mini",
                client=client,
            )

    res_fail = asyncio.run(run_step2_fail())
    assert res_fail["status"] == "failed"
    assert "quota" in res_fail["detail"].lower()
    assert seen_step2[1].get("max_completion_tokens") == 16
    assert seen_step2[2].get("max_tokens") == 16


# ── M-11 & L-05: settings_router test_api_key, overrides, rate limit, audit ─


def test_m11_resolve_test_api_key_respects_explicit_empty_api_key(monkeypatch):
    from backend import channel_manager

    monkeypatch.setattr(
        channel_manager,
        "get_all_channels",
        lambda _section: [{"id": "c1", "api_base": PUBLIC_API_BASE, "proxy": "", "keys": ["stored-secret"]}],
    )
    # Explicit empty api_key with no masked key in keys -> "" (never falls back to stored)
    assert settings_router._resolve_test_api_key(
        "llm", {"id": "c1", "api_base": PUBLIC_API_BASE, "proxy": "", "api_key": "", "keys": []},
    ) == ""
    assert settings_router._resolve_test_api_key(
        "llm", {"id": "c1", "api_base": PUBLIC_API_BASE, "proxy": "", "api_key": ""},
    ) == ""
    # Masked key or omitted keys+api_key still resolves stored key
    assert settings_router._resolve_test_api_key(
        "llm", {"id": "c1", "api_base": PUBLIC_API_BASE, "proxy": ""},
    ) == "stored-secret"
    assert settings_router._resolve_test_api_key(
        "llm", {"id": "c1", "api_base": PUBLIC_API_BASE, "proxy": "", "api_key": "", "keys": ["********#0"]},
    ) == "stored-secret"


def test_m11_probe_reasoning_preserves_explicit_empty_overrides(monkeypatch):
    from backend import channel_manager
    from backend import reasoning_probe as reasoning_probe_mod

    owner_id = auth._default_user_id(auth.settings.default_email)
    monkeypatch.setattr(
        channel_manager,
        "get_all_channels",
        lambda _s: [{"id": "llm-1", "api_base": PUBLIC_API_BASE, "proxy": "http://93.184.216.34:8080", "keys": ["stored-k"]}],
    )
    captured: dict = {}

    async def fake_probe(**kwargs):
        captured.update(kwargs)
        return {"status": "supported", "values": ["low"], "requests": 2, "detail": "ok"}

    monkeypatch.setattr(reasoning_probe_mod, "probe_reasoning_effort", fake_probe)
    monkeypatch.setattr(settings_router, "log_event", lambda *_a, **_kw: None)

    app = FastAPI()
    app.include_router(settings_router.router)
    app.dependency_overrides[auth.get_current_user] = lambda: owner_id
    client = TestClient(app)

    resp = client.post(
        "/api/settings/ai/channels/probe-reasoning",
        json={
            "section": "llm",
            "api_key": "",
            "proxy": "",
            "channel": {
                "id": "llm-1",
                "api_base": PUBLIC_API_BASE,
                "api_key": "********#0",
                "model": "o3-mini",
                "proxy": "http://93.184.216.34:8080",
            },
        },
    )
    assert resp.status_code == 200
    assert captured["api_key"] == ""
    assert captured["proxy"] == ""


def test_l05_probe_endpoints_enforce_rate_concurrency_and_audit(monkeypatch):
    import backend.reasoning_probe as reasoning_probe_mod

    owner_id = auth._default_user_id(auth.settings.default_email)
    audit_calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        settings_router,
        "log_event",
        lambda event, **kwargs: audit_calls.append((event, kwargs)),
    )

    async def fake_probe(**_kwargs):
        return {"status": "supported", "values": ["low"], "requests": 2, "detail": "ok"}

    monkeypatch.setattr(reasoning_probe_mod, "probe_reasoning_effort", fake_probe)

    app = FastAPI()
    app.include_router(settings_router.router)
    app.dependency_overrides[auth.get_current_user] = lambda: owner_id
    client = TestClient(app)

    # Audit log redacts URL credentials and keys
    resp = client.post(
        "/api/settings/ai/channels/probe-reasoning",
        json={
            "section": "llm",
            "api_base": PUBLIC_API_BASE,
            "api_key": "sk-supersecretkey123456",
            "api_model": "o3-mini",
            "proxy": "http://puser:ppass@93.184.216.34:8080",
        },
    )
    assert resp.status_code == 200
    assert len(audit_calls) == 1
    ev_name, ev_kw = audit_calls[0]
    assert ev_name == "channel_probed"
    serialized = json.dumps(ev_kw["detail"])
    assert "sk-supersecretkey123456" not in serialized
    assert "ppass" not in serialized
    assert "<redacted>@93.184.216.34:8080" in serialized

    # Concurrency limit (max 3 active) and rate limit (20/60s, bounded dict <= 1000)
    monkeypatch.setattr(settings_router, "_PROBE_RATE_LIMIT", 2)
    monkeypatch.setattr(settings_router, "_PROBE_MAX_TRACKED_OWNERS", 5)

    for i in range(10):
        with settings_router._probe_guard(f"owner-{i}"):
            pass
    assert len(settings_router._probe_rate_history) <= 5

    # Exceed rate limit -> 429
    with settings_router._probe_guard("rate-user"):
        pass
    with settings_router._probe_guard("rate-user"):
        pass
    with (
        pytest.raises(Exception) as exc_rate,
        settings_router._probe_guard("rate-user"),
    ):
        pass
    assert getattr(exc_rate.value, "status_code", None) == 429

    # Exceed concurrency limit -> 429
    monkeypatch.setattr(settings_router, "_PROBE_RATE_LIMIT", 20)
    with (
        settings_router._probe_guard("conc-user"),
        settings_router._probe_guard("conc-user"),
        settings_router._probe_guard("conc-user"),
    ):
        with (
            pytest.raises(Exception) as exc_conc,
            settings_router._probe_guard("conc-user"),
        ):
            pass
        assert getattr(exc_conc.value, "status_code", None) == 429
