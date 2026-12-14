"""ASGI middleware that binds the per-request correlation context.

Implemented as a raw ASGI middleware rather than a ``BaseHTTPMiddleware``
subclass on purpose:

  - ``BaseHTTPMiddleware`` wraps every request in an extra anyio task pair. On a
    2-core box serving long-lived SSE streams that is measurable overhead for no
    benefit, and it has a history of interfering with client-disconnect handling
    mid-stream — which is exactly this app's hot path (30s-heartbeat SSE).
  - The raw form also lets us stamp ``X-Request-Id`` onto *every* response,
    including the ones FastAPI's own exception handlers generate.

This middleware — not a ``@app.exception_handler(Exception)`` — is also what
answers an unhandled exception. Starlette hoists that handler into
``ServerErrorMiddleware``, which is unconditionally the OUTERMOST layer: outside
this middleware (so the contextvar is already unbound and the id is lost, and the
response bypasses ``send_wrapper`` so it carries no ``X-Request-Id``) and outside
``CORSMiddleware`` (so a browser cannot even read it cross-origin). Handling the
failure here instead is what makes a 500 — the one error class the diagnostics
page exists for — actually resolvable by its id.
"""
from __future__ import annotations

import json
import logging
import time

from starlette.datastructures import MutableHeaders

from backend.utils import request_context
from backend.utils.error_store import get_error_store
from backend.ai_runtime import bind_deadline, reset_deadline
from backend.config import settings

logger = logging.getLogger("uvicorn")

# Probes fire every 30s per service. Logging them would bury real traffic in a
# `docker logs` tail and evict useful lines from any bounded log ring.
_QUIET_PATH_PREFIXES = ("/health/",)

# Slow-request threshold for the access log's `slow` flag. LLM turns legitimately
# take tens of seconds, so this is set well above interactive latency: it marks
# "worth a look", not "broken".
_SLOW_REQUEST_SECONDS = 20.0


class RequestContextMiddleware:
    """Assigns/propagates a request id and records it on the response."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "")

        inbound = ""
        for raw_name, raw_value in scope.get("headers", []):
            if raw_name == b"x-request-id":
                inbound = request_context.sanitize_request_id(
                    raw_value.decode("latin-1", errors="ignore")
                )
                break
        request_id = inbound or request_context.new_request_id()

        tokens = request_context.bind(
            request_id=request_id, route=path, user_id="", stage="",
            run_id=request_context.new_request_id(), session_id="",
        )
        deadline_token = bind_deadline(settings.ai_task_timeout_seconds)
        started = time.perf_counter()
        state = {"status": None, "response_started": False}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                state["status"] = message.get("status")
                state["response_started"] = True
                MutableHeaders(scope=message)[request_context.HEADER_NAME] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            # The single capture point for unhandled failures. The context is
            # still bound here (the `finally` below has not run yet), so the
            # record carries the request id — which is the whole point.
            get_error_store().record(
                level="ERROR",
                message=f"Unhandled {type(exc).__name__} on {method} {path}",
                logger_name="unhandled",
                exc_info=(type(exc), exc, exc.__traceback__),
                status=500,
                method=method,
                extra={
                    "response_started": state["response_started"],
                    "error_type": type(exc).__name__,
                },
            )
            logger.error(
                "Unhandled exception on %s %s", method, path,
                exc_info=(type(exc), exc, exc.__traceback__),
                # Recorded above with full context; mark the record so the
                # capture handler on the root logger does not file it twice.
                extra={"_error_store_recorded": True},
            )
            if state["response_started"]:
                # Headers are already on the wire (a failure mid-SSE-stream), so
                # no status or body can still be sent. Re-raise and let
                # ServerErrorMiddleware/uvicorn tear the connection down.
                raise
            await self._send_error(send_wrapper, request_id)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            if not path.startswith(_QUIET_PATH_PREFIXES):
                status = state["status"]
                level = logging.WARNING if (status or 0) >= 500 else logging.INFO
                logger.log(
                    level,
                    "%s %s -> %s (%.0fms)",
                    method, path, status if status is not None else "aborted", elapsed_ms,
                    extra={
                        "http_status": status,
                        "http_method": method,
                        "duration_ms": round(elapsed_ms, 1),
                        "slow": elapsed_ms > _SLOW_REQUEST_SECONDS * 1000,
                    },
                )
            request_context.unbind(tokens)
            reset_deadline(deadline_token)

    @staticmethod
    async def _send_error(send, request_id: str) -> None:
        """Answer an unhandled exception with the correlation id in the body.

        Raw ASGI messages rather than a ``JSONResponse``: the body shape matches
        what every other error path returns (``detail`` plus ``request_id``), and
        the frontend prefers the body's id over the header because a body survives
        proxies that strip unknown headers.
        """
        body = json.dumps(
            {"detail": "Internal server error", "request_id": request_id}
        ).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": 500,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": body})
