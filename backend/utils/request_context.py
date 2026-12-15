"""Per-request correlation context.

One ``request_id`` follows a request through middleware → router → graph → LLM
provider → log lines → SSE frames → the browser's error card, so a user-visible
failure can be traced back to the exact backend stack without grepping container
logs.

Everything lives in :mod:`contextvars`, which means:
  - ``asyncio`` tasks spawned inside a request inherit the context automatically
    (``asyncio.to_thread`` copies it too, so LlamaIndex retrieval keeps the id).
  - Background workers run outside any request and simply observe empty values,
    so nothing has to special-case them.

The background embedding queue is the one place that must re-bind explicitly.
Its workers are long-lived tasks created once at startup, so they carry the
*startup* context — a task handed to an already-running worker inherits nothing
from the request that queued it. ``EmbeddingTaskQueue.submit`` therefore captures
the current id onto the task and the worker re-binds it around execution, which
is what keeps the two halves of a deferred failure linked: an upload answered
with id X and the rebuild that fails 30s later both resolve to X on the
diagnostics page. Deferred work is told apart by its ``stage`` (``bg:rebuild``)
and its empty ``route``, not by a separate id.
"""
from __future__ import annotations

import contextvars
import string
import uuid
from contextlib import contextmanager

_REQUEST_ID: contextvars.ContextVar[str] = contextvars.ContextVar("sparkoffer_request_id", default="")
_USER_ID: contextvars.ContextVar[str] = contextvars.ContextVar("sparkoffer_ctx_user", default="")
_USER_CELL: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar(
    "sparkoffer_ctx_user_cell", default=None
)
_ROUTE: contextvars.ContextVar[str] = contextvars.ContextVar("sparkoffer_ctx_route", default="")
_STAGE: contextvars.ContextVar[str] = contextvars.ContextVar("sparkoffer_ctx_stage", default="")
_RUN_ID: contextvars.ContextVar[str] = contextvars.ContextVar("sparkoffer_ctx_run", default="")
_SESSION_ID: contextvars.ContextVar[str] = contextvars.ContextVar("sparkoffer_ctx_session", default="")

# An inbound X-Request-Id is attacker-controllable and ends up in log lines and
# JSON bodies, so it is never trusted verbatim: cap the length and allow only
# characters that cannot break a log line or inject markup.
MAX_REQUEST_ID_LEN = 64
_SAFE_CHARS = frozenset(string.ascii_letters + string.digits + "-_.")

HEADER_NAME = "X-Request-Id"


def new_request_id() -> str:
    """A fresh short id. 16 hex chars (64 bits) — collision-free at this scale
    and short enough to read aloud off a screenshot."""
    return uuid.uuid4().hex[:16]


def sanitize_request_id(raw: object) -> str:
    """Normalize a caller-supplied id, or return "" if it is unusable."""
    if not isinstance(raw, str):
        return ""
    candidate = raw.strip()[:MAX_REQUEST_ID_LEN]
    if not candidate or any(ch not in _SAFE_CHARS for ch in candidate):
        return ""
    return candidate


def get_request_id() -> str:
    return _REQUEST_ID.get()


def get_user_id() -> str:
    cell = _USER_CELL.get()
    if cell is not None:
        return cell[0]
    return _USER_ID.get()


def get_route() -> str:
    return _ROUTE.get()


def get_stage() -> str:
    return _STAGE.get()


def get_run_id() -> str:
    return _RUN_ID.get()


def set_run_id(run_id: str):
    _RUN_ID.set(run_id or "")


def get_session_id() -> str:
    return _SESSION_ID.get()


def set_session_id(session_id: str):
    _SESSION_ID.set(session_id)


def set_user_id(user_id: str) -> None:
    """Attach the authenticated user to the current context.

    Called from the auth dependency, i.e. after the middleware has already bound
    the request id — the log lines emitted before that point simply carry no user.
    """
    val = user_id or ""
    _USER_ID.set(val)
    cell = _USER_CELL.get()
    if cell is not None:
        cell[0] = val


def set_stage(stage: str) -> None:
    _STAGE.set(stage or "")


@contextmanager
def stage(name: str):
    """Mark the pipeline stage for every log line emitted inside the block.

    Makes "where did this request die" answerable from a single log record —
    ``stage="rag_retrieve"`` versus ``stage="llm_generate"`` is the difference
    between a Qdrant problem and a provider problem.
    """
    token = _STAGE.set(name or "")
    try:
        yield
    finally:
        _STAGE.reset(token)


def bind(
    *,
    request_id: str | None = None,
    user_id: str | None = None,
    route: str | None = None,
    stage: str | None = None,
    run_id: str | None = None,
    session_id: str | None = None,
) -> list[tuple[contextvars.ContextVar, object]]:
    """Bind context values and return reset tokens for :func:`unbind`."""
    tokens: list[tuple[contextvars.ContextVar, object]] = []
    for var, value in (
        (_REQUEST_ID, request_id),
        (_USER_ID, user_id),
        (_ROUTE, route),
        (_STAGE, stage),
        (_RUN_ID, run_id),
        (_SESSION_ID, session_id),
    ):
        if value is not None:
            tokens.append((var, var.set(value)))
    if user_id is not None:
        tokens.append((_USER_CELL, _USER_CELL.set([user_id or ""])))
    elif _USER_CELL.get() is None:
        tokens.append((_USER_CELL, _USER_CELL.set([_USER_ID.get()])))
    return tokens


def unbind(tokens: list[tuple[contextvars.ContextVar, object]]) -> None:
    """Reset in reverse bind order so nested binds unwind correctly."""
    for var, token in reversed(tokens):
        try:
            var.reset(token)
        except ValueError:
            # The token was created in a different context (e.g. the caller
            # bound inside a task and unbinds outside it). Losing the reset is
            # harmless — the context itself is discarded with the task.
            pass


def snapshot() -> dict:
    """Current context as a dict, empty keys omitted. Used by the log formatter
    and the error store."""
    out = {}
    for key, value in (
        ("request_id", _REQUEST_ID.get()),
        ("user_id", get_user_id()),
        ("route", _ROUTE.get()),
        ("stage", _STAGE.get()),
        ("run_id", _RUN_ID.get()),
        ("session_id", _SESSION_ID.get()),
    ):
        if value:
            out[key] = value
    return out
