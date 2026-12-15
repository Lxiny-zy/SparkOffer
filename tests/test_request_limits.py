import asyncio
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI

from backend.utils.request_limits import RequestBodyLimitMiddleware


async def _run_request(messages, *, headers=None, limit=4, path="/",
                       pre_parse_guard=None):
    called = False
    sent = []
    queue = list(messages)

    async def app(_scope, receive, send):
        nonlocal called
        called = True
        while True:
            message = await receive()
            if message["type"] != "http.request" or not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return queue.pop(0)

    async def send(message):
        sent.append(message)

    middleware = RequestBodyLimitMiddleware(
        app, max_bytes=limit, pre_parse_guard=pre_parse_guard,
    )
    await middleware(
        {
            "type": "http",
            "method": "POST",
            "path": path,
            "headers": headers or [],
        },
        receive,
        send,
    )
    return called, sent


def test_content_length_over_limit_is_rejected_before_endpoint():
    called, sent = asyncio.run(_run_request(
        [{"type": "http.request", "body": b"", "more_body": False}],
        headers=[(b"content-length", b"5")],
    ))

    assert called is False
    assert sent[0]["status"] == 413


def test_pre_parse_authorizer_rejects_before_body_receive_or_endpoint():
    calls = []

    @asynccontextmanager
    async def authorize(scope):
        calls.append(scope["path"])
        yield (401, "Not authenticated")

    called, sent = asyncio.run(_run_request(
        [{"type": "http.request", "body": b"large multipart payload", "more_body": False}],
        headers=[(b"content-length", b"24")],
        limit=32,
        path="/api/knowledge/python/upload",
        pre_parse_guard=authorize,
    ))

    assert calls == ["/api/knowledge/python/upload"]
    assert called is False
    assert sent[0]["status"] == 401


def test_main_path_limits_keep_only_documented_large_body_routes_exempt():
    from backend.main import _effective_body_limit, _request_limit_for_path

    assert _request_limit_for_path("/api/knowledge/python/upload") == _effective_body_limit("max_knowledge_upload_request_bytes")
    assert _request_limit_for_path("/api/resume/upload") == _effective_body_limit("max_resume_upload_request_bytes")
    assert _request_limit_for_path("/api/qa-arena/sessions/session-1/chat") == _effective_body_limit("max_qa_chat_request_bytes")
    assert _request_limit_for_path("/api/profile") is None


@pytest.mark.parametrize("configured,expected", [
    ((40 << 20, 512 << 20, 128 << 20, 128 << 20), (1 << 20, 64 << 20, 32 << 20, 40 << 20)),
    ((4, 6, 7, 8), (4, 6, 7, 8)),
])
def test_asgi_effective_caps_from_env(monkeypatch, configured, expected):
    from backend import main
    from backend.config import Settings

    for key, value in zip(("MAX_REQUEST_BODY_BYTES", "MAX_KNOWLEDGE_UPLOAD_REQUEST_BYTES",
                           "MAX_RESUME_UPLOAD_REQUEST_BYTES", "MAX_QA_CHAT_REQUEST_BYTES"), configured):
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(main, "settings", Settings(_env_file=None))
    middleware = RequestBodyLimitMiddleware(None, max_bytes=main._effective_body_limit("max_request_body_bytes"),
                                           path_limit_resolver=main._request_limit_for_path)
    paths = ("/api/profile", "/api/knowledge/python/upload", "/api/resume/upload/", "/api/qa-arena/sessions/s/chat")
    # Inspect the actual ASGI per-route limits; no body allocation or network.
    assert tuple(middleware._limit_for_scope({"path": path}) for path in paths) == expected


@pytest.mark.parametrize("path", ["/api/knowledge/python/upload", "/api/resume/upload/", "/api/qa-arena/sessions/s/chat"])
def test_large_body_routes_authenticate_before_receive(path, monkeypatch):
    from fastapi import HTTPException
    from backend import auth
    from backend.main import _large_body_guard

    seen = []

    def accept(credentials):
        seen.append((credentials.scheme, credentials.credentials))
        return "user-1"

    monkeypatch.setattr(auth, "get_current_user", accept)
    def request(token, messages=()):
        return asyncio.run(_run_request(
            messages, path=path, headers=[(b"authorization", token), (b"content-length", b"2")],
            pre_parse_guard=_large_body_guard,
        ))

    # An empty receive queue raises if the guard ever touches the body.
    called, sent = request(b"")
    assert not called and sent[0]["status"] == 401
    called, sent = request(b"Bearer valid-token", [{"type": "http.request", "body": b"ok"}])
    assert called and sent[0]["status"] == 200
    assert seen == [("Bearer", "valid-token")]

    def reject(_credentials):
        raise HTTPException(401, "Invalid or expired token")

    monkeypatch.setattr(auth, "get_current_user", reject)
    called, sent = request(b"Bearer stale-token")
    assert not called and sent[0]["status"] == 401


def test_upload_capacity_is_reserved_before_parsing_and_freed_on_cancellation(monkeypatch):
    from backend import auth, main

    monkeypatch.setattr(auth, "get_current_user", lambda credentials: credentials.credentials)
    monkeypatch.setattr(main.settings, "knowledge_upload_concurrency", 2)

    def guard(user):
        return main._large_body_guard({"path": "/api/knowledge/test/upload",
                                       "headers": [(b"authorization", b"Bearer " + user)]})

    async def run():
        async with guard(b"alice") as first:
            assert first is None
            async with guard(b"alice") as duplicate:
                assert duplicate[0] == 429
            with pytest.raises(asyncio.CancelledError):
                async with guard(b"bob") as second:
                    assert second is None
                    async with guard(b"carol") as full:
                        assert full[0] == 429
                    raise asyncio.CancelledError
            async with guard(b"carol") as freed:
                assert freed is None

    asyncio.run(run())


def test_chunked_body_over_limit_is_rejected():
    called, sent = asyncio.run(_run_request([
        {"type": "http.request", "body": b"abc", "more_body": True},
        {"type": "http.request", "body": b"de", "more_body": False},
    ]))

    assert called is True
    assert sent[0]["status"] == 413


def test_fastapi_chunked_json_over_limit_returns_413():
    app = FastAPI()
    called = False

    @app.post("/")
    async def endpoint(payload: dict):
        nonlocal called
        called = True
        return payload

    app.add_middleware(RequestBodyLimitMiddleware, max_bytes=4)
    messages = [
        {"type": "http.request", "body": b'{"a"', "more_body": True},
        {"type": "http.request", "body": b":1}", "more_body": False},
    ]
    sent = []

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    asyncio.run(app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1234),
            "server": ("testserver", 80),
        },
        receive,
        send,
    ))

    assert called is False
    assert sent[0]["status"] == 413
