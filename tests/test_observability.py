"""Request-correlation plumbing: id propagation, error capture, diagnostics API.

Covers the contract the frontend relies on to debug a failure without shell
access: every response carries an ``X-Request-Id``, every error body repeats it,
and that id resolves to the captured backend failure via the diagnostics API.
"""
import asyncio
import json
import logging

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from backend.auth import require_owner
from backend.routers import diagnostics
from backend.utils import request_context
from backend.utils.error_store import ErrorCaptureHandler, ErrorStore, init_error_store
from backend.utils.safe_logging import log_content_failure
from backend.utils.obs_logging import (
    ContextTextFormatter,
    JsonLogFormatter,
    resolve_log_format,
)
from backend.utils.request_middleware import RequestContextMiddleware


# ── request id sanitizing ──


@pytest.mark.parametrize(
    "raw",
    [
        "abc123",
        "trace-id_1.2",
        "A" * 64,
    ],
)
def test_sanitize_accepts_safe_inbound_ids(raw):
    assert request_context.sanitize_request_id(raw) == raw


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "has space",
        "line\nbreak",
        "semi;colon",
        "<script>",
        "quote\"x",
        None,
        12345,
    ],
)
def test_sanitize_rejects_unsafe_inbound_ids(raw):
    assert request_context.sanitize_request_id(raw) == ""


def test_sanitize_truncates_overlong_ids():
    result = request_context.sanitize_request_id("b" * 200)
    assert len(result) == request_context.MAX_REQUEST_ID_LEN


def test_new_request_id_is_unique_and_safe():
    ids = {request_context.new_request_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(request_context.sanitize_request_id(i) == i for i in ids)


# ── contextvar binding ──


def test_stage_contextmanager_restores_previous_value():
    tokens = request_context.bind(request_id="rid", stage="outer")
    try:
        with request_context.stage("inner"):
            assert request_context.get_stage() == "inner"
        assert request_context.get_stage() == "outer"
    finally:
        request_context.unbind(tokens)
    assert request_context.get_stage() == ""


def test_snapshot_omits_empty_fields():
    tokens = request_context.bind(request_id="rid", user_id="", route="/x")
    try:
        snapshot = request_context.snapshot()
    finally:
        request_context.unbind(tokens)
    assert snapshot == {"request_id": "rid", "route": "/x"}


def test_context_propagates_into_to_thread():
    """Retrieval runs via asyncio.to_thread; the id must survive the hop or the
    log lines from LlamaIndex-side failures would be uncorrelated."""

    async def scenario():
        tokens = request_context.bind(request_id="thread-rid")
        try:
            return await asyncio.to_thread(request_context.get_request_id)
        finally:
            request_context.unbind(tokens)

    assert asyncio.run(scenario()) == "thread-rid"


# ── error store ──


def test_error_store_captures_context_and_traceback():
    store = ErrorStore(ring_size=10)
    tokens = request_context.bind(
        request_id="rid-1", user_id="user-1", route="/api/x", stage="rag_retrieve",
    )
    try:
        try:
            raise ValueError("boom")
        except ValueError as exc:
            store.record(
                level="ERROR",
                message="failed",
                exc_info=(type(exc), exc, exc.__traceback__),
            )
    finally:
        request_context.unbind(tokens)

    items = store.list()
    assert len(items) == 1
    record = items[0]
    assert record["request_id"] == "rid-1"
    assert record["user_id"] == "user-1"
    assert record["stage"] == "rag_retrieve"
    assert record["error_type"] == "ValueError"
    assert "boom" in record["traceback_tail"]
    assert record["ts_iso"]


def test_safe_content_failure_logs_only_bounded_metadata(caplog):
    logger = logging.getLogger("safe-content-test")
    with caplog.at_level(logging.ERROR, logger="safe-content-test"):
        try:
            raise ValueError("secret answer must never be logged")
        except ValueError as exc:
            log_content_failure(logger, "LLM parse failed", exc=exc, content="secret answer")
    rendered = " ".join(record.getMessage() for record in caplog.records)
    assert "secret answer" not in rendered
    assert "ValueError" in rendered
    assert "content_len=13" in rendered


def test_error_store_is_bounded_but_keeps_lifetime_totals():
    store = ErrorStore(ring_size=3)
    for i in range(10):
        store.record(level="WARNING", message=f"msg-{i}")
    items = store.list(limit=50)
    assert len(items) == 3
    # Newest first.
    assert items[0]["message"] == "msg-9"
    stats = store.stats()
    assert stats["buffered"] == 3
    assert stats["observed_total"] == 10


def test_error_store_filters_by_request_id():
    store = ErrorStore(ring_size=20)
    for rid in ("a", "b", "a"):
        tokens = request_context.bind(request_id=rid)
        try:
            store.record(level="ERROR", message=f"from-{rid}")
        finally:
            request_context.unbind(tokens)

    assert len(store.list(request_id="a")) == 2
    assert len(store.list(request_id="b")) == 1
    assert store.list(request_id="missing") == []


def test_error_store_filters_by_level():
    store = ErrorStore(ring_size=20)
    store.record(level="WARNING", message="w")
    store.record(level="ERROR", message="e")
    assert [r["message"] for r in store.list(level="error")] == ["e"]


def test_capture_handler_records_existing_warning_call_sites():
    """The point of the handler: untouched `logger.warning(...)` lines throughout
    the codebase become queryable without any change at the call site."""
    store = init_error_store(50)
    logger = logging.getLogger("test-capture-target")
    logger.handlers = [ErrorCaptureHandler()]
    logger.propagate = False
    logger.setLevel(logging.INFO)

    logger.info("not captured — below threshold")
    logger.warning("retrieval failed for topic=%s", "python")
    try:
        raise RuntimeError("inner")
    except RuntimeError:
        logger.exception("rebuild crashed")

    messages = [r["message"] for r in store.list()]
    assert "retrieval failed for topic=python" in messages
    assert "rebuild crashed" in messages
    assert not any("below threshold" in m for m in messages)
    crash = next(r for r in store.list() if r["message"] == "rebuild crashed")
    assert crash["error_type"] == "RuntimeError"


def test_capture_handler_never_raises_on_bad_record():
    store = init_error_store(5)
    handler = ErrorCaptureHandler()
    bad = logging.LogRecord(
        name="x", level=logging.ERROR, pathname="", lineno=0,
        msg="%d", args=("not-an-int",), exc_info=None,
    )
    handler.emit(bad)  # must not raise
    assert store.stats()["observed_total"] >= 0


def test_capture_handler_skips_records_already_saved_by_exception_handler():
    store = init_error_store(5)
    handler = ErrorCaptureHandler()
    record = logging.LogRecord(
        name="uvicorn", level=logging.ERROR, pathname=__file__, lineno=1,
        msg="duplicate", args=(), exc_info=None,
    )
    record._error_store_recorded = True

    handler.emit(record)

    assert store.list() == []


# ── log formatters ──


def _record(msg="hello", **kwargs):
    return logging.LogRecord(
        name="uvicorn", level=logging.INFO, pathname="", lineno=0,
        msg=msg, args=(), exc_info=None, **kwargs,
    )


def test_json_formatter_emits_context_fields():
    import json

    tokens = request_context.bind(request_id="rid-json", route="/api/y", stage="llm")
    try:
        line = JsonLogFormatter().format(_record())
    finally:
        request_context.unbind(tokens)
    payload = json.loads(line)
    assert payload["msg"] == "hello"
    assert payload["request_id"] == "rid-json"
    assert payload["route"] == "/api/y"
    assert payload["stage"] == "llm"
    assert payload["level"] == "INFO"


def test_json_formatter_survives_bad_format_args():
    import json

    record = logging.LogRecord(
        name="uvicorn", level=logging.INFO, pathname="", lineno=0,
        msg="%d items", args=("nope",), exc_info=None,
    )
    payload = json.loads(JsonLogFormatter().format(record))
    assert "%d items" in payload["msg"]


def test_json_formatter_forwards_extra_fields():
    import json

    record = _record()
    record.duration_ms = 12.5
    record.http_status = 200
    payload = json.loads(JsonLogFormatter().format(record))
    assert payload["duration_ms"] == 12.5
    assert payload["http_status"] == 200


def test_text_formatter_inlines_request_id():
    tokens = request_context.bind(request_id="rid-text", stage="drill")
    try:
        line = ContextTextFormatter().format(_record())
    finally:
        request_context.unbind(tokens)
    assert "rid-text" in line
    assert "drill" in line


def test_resolve_log_format_defaults_by_environment():
    assert resolve_log_format("", is_development=True) == "text"
    assert resolve_log_format("", is_development=False) == "json"
    # Explicit configuration wins in both directions.
    assert resolve_log_format("json", is_development=True) == "json"
    assert resolve_log_format("TEXT", is_development=False) == "text"
    # An unrecognized value falls back to the environment default rather than
    # crashing startup on a typo.
    assert resolve_log_format("yaml", is_development=False) == "json"


# ── middleware ──


def _run_middleware(headers=None, app=None):
    """Drive the raw ASGI middleware and return the sent messages."""
    sent = []

    async def default_app(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    middleware = RequestContextMiddleware(app or default_app)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/thing",
        "headers": headers or [],
    }
    asyncio.run(middleware(scope, receive, send))
    return sent


def _header_value(sent, name: bytes):
    start = next(m for m in sent if m["type"] == "http.response.start")
    for key, value in start["headers"]:
        if key.lower() == name:
            return value.decode()
    return None


def test_middleware_stamps_generated_request_id():
    sent = _run_middleware()
    value = _header_value(sent, b"x-request-id")
    assert value and request_context.sanitize_request_id(value) == value


def test_middleware_honors_valid_inbound_id():
    sent = _run_middleware(headers=[(b"x-request-id", b"upstream-123")])
    assert _header_value(sent, b"x-request-id") == "upstream-123"


def test_middleware_replaces_malicious_inbound_id():
    """An injected newline would let a caller forge log lines, so a rejected id is
    replaced by a generated one rather than passed through."""
    sent = _run_middleware(headers=[(b"x-request-id", b"bad\nvalue")])
    value = _header_value(sent, b"x-request-id")
    assert value != "bad\nvalue"
    assert request_context.sanitize_request_id(value) == value


def test_middleware_unbinds_context_after_response():
    _run_middleware()
    assert request_context.get_request_id() == ""


def test_middleware_answers_unhandled_exception_with_the_request_id():
    """The whole point of the plumbing: a 500 must be resolvable by its id.

    Starlette's ServerErrorMiddleware is unconditionally outside this middleware,
    so a `@app.exception_handler(Exception)` response would be built after the
    contextvar was already unbound (no id in the body) and would bypass
    send_wrapper (no X-Request-Id header). The middleware therefore answers itself.
    """
    store = init_error_store(10)

    async def failing_app(_scope, _receive, _send):
        raise RuntimeError("asgi exploded")

    sent = _run_middleware(
        headers=[(b"x-request-id", b"trace-500")], app=failing_app,
    )

    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 500
    assert _header_value(sent, b"x-request-id") == "trace-500"

    body = json.loads(
        b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    )
    assert body == {"detail": "Internal server error", "request_id": "trace-500"}

    # Captured exactly once, with the id and the traceback attached.
    items = store.list()
    assert len(items) == 1
    assert items[0]["error_type"] == "RuntimeError"
    assert items[0]["request_id"] == "trace-500"
    assert "asgi exploded" in items[0]["traceback_tail"]
    assert "/api/thing" in items[0]["message"]


def test_middleware_reraises_when_the_response_already_started():
    """Mid-stream failures cannot be answered — headers are already on the wire.

    Re-raising lets uvicorn tear the connection down; swallowing it would leave a
    truncated 200 that the client reads as a successful, complete response.
    """
    store = init_error_store(10)

    async def failing_mid_stream(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"partial", "more_body": True})
        raise RuntimeError("died mid-stream")

    with pytest.raises(RuntimeError, match="died mid-stream"):
        _run_middleware(app=failing_mid_stream)

    items = store.list()
    assert len(items) == 1
    assert items[0]["extra"]["response_started"] is True


def test_middleware_ignores_non_http_scopes():
    calls = []

    async def app(scope, _receive, _send):
        calls.append(scope["type"])

    async def receive():
        return {}

    async def send(_message):
        pass

    asyncio.run(RequestContextMiddleware(app)({"type": "lifespan"}, receive, send))
    assert calls == ["lifespan"]


# ── diagnostics API ──


@pytest.fixture()
def diag_client():
    app = FastAPI()
    app.include_router(diagnostics.router)
    app.dependency_overrides[require_owner] = lambda: "owner"
    return TestClient(app)


def test_diagnostics_errors_returns_ring_buffer(diag_client):
    store = init_error_store(20)
    tokens = request_context.bind(request_id="lookup-me", route="/api/interview/x")
    try:
        store.record(level="ERROR", message="the failure", logger_name="test")
    finally:
        request_context.unbind(tokens)

    response = diag_client.get("/api/diagnostics/errors", params={"request_id": "lookup-me"})
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["message"] == "the failure"
    assert body["items"][0]["route"] == "/api/interview/x"
    assert body["stats"]["buffered"] >= 1


def test_diagnostics_errors_unknown_request_id_is_empty_not_error(diag_client):
    init_error_store(20)
    response = diag_client.get("/api/diagnostics/errors", params={"request_id": "nope"})
    assert response.status_code == 200
    assert response.json()["items"] == []


def test_diagnostics_clear_errors(diag_client):
    store = init_error_store(20)
    store.record(level="ERROR", message="x")
    assert diag_client.delete("/api/diagnostics/errors").json()["cleared"] == 1
    assert store.list() == []


def test_validation_errors_never_echo_rejected_input():
    import backend.main as main
    from fastapi.exceptions import RequestValidationError
    from starlette.requests import Request

    store = init_error_store(20)
    sentinel = "password-sentinel-should-never-leak"
    request = Request({
        "type": "http", "method": "GET", "path": "/api/test",
        "query_string": b"", "headers": [],
    })
    exc = RequestValidationError([{
        "type": "string_too_long",
        "loc": ("query", "request_id"),
        "msg": f"invalid value {sentinel}",
        "input": sentinel + ("z" * 100),
        "ctx": {"max_length": 64},
    }])
    response = asyncio.run(main.validation_exception_handler(request, exc))
    body = json.loads(response.body)

    assert response.status_code == 422
    assert sentinel not in json.dumps(body)
    assert all(sentinel not in item["message"] for item in store.list())


def test_diagnostics_summary_is_fault_isolated(diag_client, monkeypatch):
    """One broken subsystem must not blank the whole page — the operator needs the
    other sections precisely when something is failing."""
    monkeypatch.setattr(
        diagnostics, "_channel_health", lambda: (_ for _ in ()).throw(RuntimeError("nope")),
    )
    response = diag_client.get("/api/diagnostics/summary")
    assert response.status_code == 200
    body = response.json()
    assert "RuntimeError" in body["channels"]["error"]
    # Unrelated sections still rendered.
    assert "git_sha" in body["process"]
    assert "uptime_seconds" in body["process"]


def test_diagnostics_summary_reports_expected_sections(diag_client):
    body = diag_client.get("/api/diagnostics/summary").json()
    for section in (
        "process", "disk", "database", "maintenance", "channels",
        "circuit_breakers", "embedding_queue", "cache", "index_cache",
        "vector_store", "rebuilds", "errors",
    ):
        assert section in body, f"missing diagnostics section: {section}"


# ── end-to-end contract on the real app ──
# These pin what the frontend depends on. TestClient is used WITHOUT its context
# manager so lifespan (embeddings, DB, warmup) never runs — these paths are served
# by middleware and exception handlers alone.


@pytest.fixture(scope="module")
def app_client():
    import backend.main

    return TestClient(backend.main.app)


def test_every_response_carries_the_request_id_header(app_client):
    response = app_client.get("/version")
    assert response.headers.get("X-Request-Id")


def test_error_body_repeats_the_request_id(app_client):
    """The frontend reads this to show a copyable id on its error card."""
    response = app_client.get("/api/definitely-not-a-route")
    assert response.status_code == 404
    body = response.json()
    # Existing shape preserved (callers already read `detail`), id merely added.
    assert body["detail"] == "Not Found"
    assert body["request_id"] == response.headers["X-Request-Id"]


def test_inbound_request_id_flows_through_to_the_error_body(app_client):
    response = app_client.get(
        "/api/definitely-not-a-route", headers={"X-Request-Id": "browser-trace-9"},
    )
    assert response.headers["X-Request-Id"] == "browser-trace-9"
    assert response.json()["request_id"] == "browser-trace-9"


def test_version_endpoint_exposes_build_identity(app_client):
    body = app_client.get("/version").json()
    assert body["name"] == "SparkOffer"
    assert "git_sha" in body
    assert "version" in body


# ── the 500 contract, end to end on the real middleware stack ──
# This is the case the whole diagnostics feature exists for, and the one the
# middleware ordering used to break. Kept as an app-level test because the bug was
# entirely a product of WHERE each layer sits, which a unit test cannot see.


@pytest.fixture(scope="module")
def boom_client():
    import backend.main

    @backend.main.app.get("/__test_boom", include_in_schema=False)
    def _boom():
        raise RuntimeError("kaboom")

    # raise_server_exceptions=False so the response is returned rather than
    # re-raised into the test, which is what a real client sees.
    client = TestClient(backend.main.app, raise_server_exceptions=False)
    yield client
    backend.main.app.router.routes = [
        r for r in backend.main.app.router.routes
        if getattr(r, "path", None) != "/__test_boom"
    ]


def test_unhandled_500_carries_the_request_id_in_body_and_header(boom_client):
    store = init_error_store(20)
    response = boom_client.get(
        "/__test_boom", headers={"X-Request-Id": "trace-the-500"},
    )

    assert response.status_code == 500
    assert response.headers.get("X-Request-Id") == "trace-the-500"
    assert response.json() == {
        "detail": "Internal server error", "request_id": "trace-the-500",
    }

    # …and that id resolves to the traceback on the diagnostics page.
    captured = store.list(request_id="trace-the-500")
    assert len(captured) == 1, "an unhandled 500 must be captured exactly once"
    assert captured[0]["error_type"] == "RuntimeError"
    assert "kaboom" in captured[0]["traceback_tail"]
    assert captured[0]["route"] == "/__test_boom"


def test_unhandled_500_is_readable_cross_origin(boom_client):
    """CORS must decorate the 500 too, or a split-origin frontend cannot read the
    very error it needs — which is why CORSMiddleware sits outside the context
    middleware that generates it."""
    response = boom_client.get("/__test_boom", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 500
    assert response.headers.get("access-control-allow-origin")
    assert "X-Request-Id" in (response.headers.get("access-control-expose-headers") or "")
