"""Structured logging setup.

Two output modes over the same log calls:

  - ``text`` (development): the readable single-line format, with the request id
    prefixed so a local tail is still correlatable.
  - ``json``  (production): one JSON object per line, so `docker logs` output can
    be grepped by field (``request_id``, ``stage``, ``route``) instead of by
    substring, and so the diagnostics page and the log file agree on vocabulary.

Deliberately does NOT add a logging dependency (structlog / loguru): a formatter
subclass is ~60 lines, and on a 2-core box a third-party logging pipeline is pure
overhead. Existing call sites are untouched — every ``logger.info("… %s", x)``
across the codebase keeps working and simply gains context fields.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

from backend.utils import request_context
from backend.utils.error_store import ErrorCaptureHandler, redact_secrets, redact_value

# Attributes present on every LogRecord. Anything outside this set was passed by
# a call site via `extra={...}` and is worth forwarding into the JSON payload.
_STANDARD_ATTRS = frozenset(
    """args asctime created exc_info exc_text filename funcName levelname levelno
    lineno module msecs message msg name pathname process processName relativeCreated
    stack_info thread threadName taskName""".split()
)

_MAX_JSON_MESSAGE_CHARS = 4000

# Loggers this project actually writes through. uvicorn's own loggers do not
# propagate to root by default, so they need the handler attached directly or
# every access/error line would keep the old format.
_MANAGED_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


def _clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + "…"


class JsonLogFormatter(logging.Formatter):
    """One JSON object per line, context fields merged in."""

    def format(self, record: logging.LogRecord) -> str:
        try:
            message = record.getMessage()
        except Exception:
            # A bad %-format in a log call must not take down the request that
            # emitted it; surface the raw template instead.
            message = str(record.msg)
        message = redact_secrets(message)

        payload: dict = {
            "ts": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": _clip(message, _MAX_JSON_MESSAGE_CHARS),
        }
        payload.update(request_context.snapshot())

        if record.exc_info:
            exc_type = record.exc_info[0]
            payload["error_type"] = getattr(exc_type, "__name__", str(exc_type))
            payload["traceback"] = _clip(
                redact_secrets(self.formatException(record.exc_info)), 4000
            )

        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS or key.startswith("_") or key in payload:
                continue
            try:
                scrubbed = redact_value(value)
                json.dumps(scrubbed, allow_nan=False)
                payload[key] = scrubbed
            except (TypeError, ValueError):
                payload[key] = redact_secrets(repr(value))[:200]

        try:
            return json.dumps(payload, ensure_ascii=False, allow_nan=False)
        except Exception:
            try:
                return json.dumps(redact_value(payload), ensure_ascii=False, allow_nan=False)
            except Exception:
                # Last-resort: never lose a log line to a serialization problem.
                return json.dumps(
                    {"level": record.levelname, "logger": record.name, "msg": message[:500]},
                    ensure_ascii=False,
                    allow_nan=False,
                )


class ContextTextFormatter(logging.Formatter):
    """Human-readable format with the request id inlined."""

    converter = time.gmtime

    def __init__(self):
        super().__init__(
            fmt="%(asctime)s %(levelname)-7s %(name)s %(ctx)s%(message)s",
            datefmt="%H:%M:%S",
        )

    def format(self, record: logging.LogRecord) -> str:
        ctx = request_context.snapshot()
        parts = []
        if rid := ctx.get("request_id"):
            parts.append(rid)
        if stage := ctx.get("stage"):
            parts.append(stage)
        # Assigned onto the record because the fmt string references it; the
        # attribute is per-record so concurrent formatting cannot cross-talk.
        record.ctx = f"[{' '.join(parts)}] " if parts else ""
        return redact_secrets(super().format(record))


def resolve_log_format(configured: str, is_development: bool) -> str:
    """Explicit LOG_FORMAT wins; otherwise json in production, text in dev."""
    choice = (configured or "").strip().lower()
    if choice in {"json", "text"}:
        return choice
    return "text" if is_development else "json"


def install_structured_logging(
    *,
    log_format: str,
    level: str = "INFO",
    capture_errors: bool = True,
) -> str:
    """Point every managed logger at one formatter, and attach error capture.

    Reformats the handlers uvicorn already installed rather than replacing them,
    so uvicorn keeps owning stream lifetime and we only own presentation.
    Idempotent: safe to call twice (a second call re-formats and does not stack a
    second capture handler).

    Returns the resolved format name for the startup log line.
    """
    formatter = JsonLogFormatter() if log_format == "json" else ContextTextFormatter()

    resolved_level = getattr(logging, (level or "INFO").strip().upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(resolved_level)

    targets = [root] + [logging.getLogger(name) for name in _MANAGED_LOGGERS]
    seen_handlers: set[int] = set()
    for target in targets:
        for handler in target.handlers:
            if id(handler) in seen_handlers or isinstance(handler, ErrorCaptureHandler):
                continue
            seen_handlers.add(id(handler))
            handler.setFormatter(formatter)

    # Root may have no handler at all when the app is imported outside uvicorn
    # (pytest, scripts) — give it one so context-aware output still appears.
    if not root.handlers:
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        root.addHandler(stream)

    if capture_errors:
        # Attach only where propagation STOPS, so each record is captured exactly
        # once. uvicorn sets propagate=False on "uvicorn"/"uvicorn.access" but
        # leaves "uvicorn.error" propagating into "uvicorn" — attaching to every
        # managed logger would file that logger's records twice.
        for target in targets:
            if target is not root and target.propagate:
                continue
            if not any(isinstance(h, ErrorCaptureHandler) for h in target.handlers):
                target.addHandler(ErrorCaptureHandler())

    return log_format
