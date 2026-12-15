"""Bounded in-memory store of recent backend errors, indexed by request_id.

Why this exists: a health dashboard answers "is the system OK right now"; it can
never answer "why did *my* request just fail". That needs the failure itself kept
somewhere the frontend can query. Docker logs technically hold it, but reaching
them means SSH + `docker logs | grep`, which is exactly the loop we are removing.

Deliberately in-memory and bounded:
  - This runs on a 2C2G box. A ring buffer of the last N errors costs ~1-2 MB and
    zero disk I/O; an errors *table* would add write amplification to the same
    SQLite file that serves every request, for data whose value decays in hours.
  - The tradeoff is that a restart clears the buffer. Failures that must outlive a
    restart are the durable ones already persisted elsewhere (failed rebuild rows,
    audit events); this store is for live debugging.

Filled automatically by :class:`ErrorCaptureHandler`, so *any* `logger.warning`
/ `logger.error` / `logger.exception` anywhere in the backend shows up without
the call site knowing this module exists.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
import traceback
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from backend.utils import request_context

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # URL userinfo credentials: https://user:pass@host, https://token@host, redis://:pass@host
    (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/\s@]+)@"), r"\1[REDACTED]@"),
    # Authorization Bearer tokens
    (
        re.compile(
            r"(?i)\b(Bearer\s+)(?!token(?:\s|$|[.,;:!?\)\]'\"`]))[A-Za-z0-9._~+/=-]{4,}"
        ),
        r"\1[REDACTED]",
    ),
    # Authorization Basic credentials
    (
        re.compile(
            r"(?i)(Authorization['\"]?\s*[:=]\s*['\"]?Basic\s+)[A-Za-z0-9+/=]{4,}"
        ),
        r"\1[REDACTED]",
    ),
    # Raw JWTs (header.payload.signature)
    (
        re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),
        "[REDACTED]",
    ),
    # Vendor sk-... API keys (OpenAI / Anthropic / DeepSeek / DashScope / SiliconFlow)
    (re.compile(r"\bsk-[A-Za-z0-9_-]{6,}\b"), "sk-[REDACTED]"),
    # URL query parameters ?api_key=... / ?key=... / ?token=... / ?access_token=... / ?secret=... / ?password=...
    (
        re.compile(
            r"(?i)([?&](?:api[_-]?key|key|access[_-]?token|token|secret|password)=)([^&#\s'\"<>]+)"
        ),
        r"\1[REDACTED]",
    ),
    # Inline key=value or "key": "value" for common credential fields
    (
        re.compile(
            r"(?i)(?<![A-Za-z0-9_])(['\"]?(?:api[_-]?key|apikey|current_password|new_password|password|jwt_secret|secret|access[_-]?token|invite[_-]?code)['\"]?\s*[=:]\s*['\"]?)(?!\[(?:REDACTED|redacted)\])([^'\"&\s,;)\]}]+)"
        ),
        r"\1[REDACTED]",
    ),
)

_MAX_VALUE_DEPTH = 12
_MAX_VALUE_STRING_CHARS = 2000
_MAX_VALUE_OBJECT_CHARS = 500
_MAX_CONTAINER_ITEMS = 64
_SENSITIVE_DICT_KEYS = frozenset({
    "api_key",
    "apikey",
    "password",
    "current_password",
    "new_password",
    "secret",
    "jwt_secret",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "proxy_authorization",
    "invite_code",
    "keys",
    "credentials",
})


def _clip_to_max(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1] + "…"


def _safe_str(value: object) -> str:
    try:
        return str(value)
    except Exception:
        return f"<{type(value).__name__}>"


def _is_sensitive_dict_key(raw_key: str) -> bool:
    normalized = raw_key.strip().lower().replace("-", "_")
    return normalized in _SENSITIVE_DICT_KEYS


def redact_secrets(text: object) -> str:
    """Scrub common inline credentials from log messages and exception strings."""
    if text is None:
        return ""
    value = text if isinstance(text, str) else _safe_str(text)
    if not value:
        return ""
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def redact_value(
    value: object,
    *,
    _depth: int = 0,
    _seen: set[int] | None = None,
) -> object:
    """Recursively scrub secrets and bound values into JSON-safe primitives."""
    if _depth >= _MAX_VALUE_DEPTH:
        return "[TRUNCATED]"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        return float(value)
    if isinstance(value, str):
        return _clip_to_max(redact_secrets(value), _MAX_VALUE_STRING_CHARS)
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw_bytes = value.tobytes() if isinstance(value, memoryview) else bytes(value)
        decoded = raw_bytes[:16384].decode("utf-8", errors="replace")
        return _clip_to_max(redact_secrets(decoded), _MAX_VALUE_OBJECT_CHARS)

    seen = _seen if _seen is not None else set()
    if isinstance(value, dict):
        obj_id = id(value)
        if obj_id in seen:
            return "[CIRCULAR]"
        seen.add(obj_id)
        try:
            out: dict[str, object] = {}
            for _, (k, v) in zip(range(_MAX_CONTAINER_ITEMS), value.items()):
                raw_k = k if isinstance(k, str) else _safe_str(k)
                key_limit = _MAX_VALUE_STRING_CHARS if isinstance(k, str) else _MAX_VALUE_OBJECT_CHARS
                safe_k = _clip_to_max(redact_secrets(raw_k), key_limit)
                if _is_sensitive_dict_key(raw_k):
                    out[safe_k] = "[REDACTED]"
                else:
                    out[safe_k] = redact_value(v, _depth=_depth + 1, _seen=seen)
            return out
        finally:
            seen.discard(obj_id)

    if isinstance(value, (list, tuple, set, frozenset)):
        obj_id = id(value)
        if obj_id in seen:
            return "[CIRCULAR]"
        seen.add(obj_id)
        try:
            return [
                redact_value(item, _depth=_depth + 1, _seen=seen)
                for _, item in zip(range(_MAX_CONTAINER_ITEMS), value)
            ]
        finally:
            seen.discard(obj_id)

    return _clip_to_max(redact_secrets(_safe_str(value)), _MAX_VALUE_OBJECT_CHARS)

# Per-field caps. A traceback tail is far more useful than a traceback head (the
# innermost frame is where it broke), and 2 KB comfortably covers the last ~20
# frames while bounding worst-case memory at ring_size × ~3 KB.
_MAX_MESSAGE_CHARS = 1200
_MAX_TRACEBACK_CHARS = 2000
_DEFAULT_RING_SIZE = 300


@dataclass
class ErrorRecord:
    """One captured failure. Serialized straight to JSON for the admin API."""

    seq: int
    ts: float
    level: str
    logger_name: str
    message: str
    request_id: str = ""
    user_id: str = ""
    run_id: str = ""
    session_id: str = ""
    route: str = ""
    method: str = ""
    stage: str = ""
    status: int | None = None
    error_type: str = ""
    traceback_tail: str = ""
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        out = asdict(self)
        # ISO timestamp alongside the epoch value: the UI renders one and sorts
        # on the other.
        out["ts_iso"] = datetime.fromtimestamp(
            self.ts, tz=timezone.utc
        ).isoformat(timespec="milliseconds")
        return out


def _clip(text: object, limit: int) -> str:
    if text is None:
        return ""
    value = text if isinstance(text, str) else str(text)
    if len(value) <= limit:
        return value
    return value[:limit] + f"…(+{len(value) - limit} chars)"


def _traceback_tail(exc_info) -> tuple[str, str]:
    """Return ``(error_type, traceback tail)`` for an exc_info triple."""
    if not exc_info or exc_info is True or exc_info[0] is None:
        return "", ""
    exc_type, exc_value, exc_tb = exc_info
    error_type = getattr(exc_type, "__name__", str(exc_type))
    try:
        formatted = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    except Exception:
        return error_type, ""
    formatted = redact_secrets(formatted)
    # Keep the TAIL: the innermost frames plus the exception line.
    if len(formatted) > _MAX_TRACEBACK_CHARS:
        formatted = "…(truncated)\n" + formatted[-_MAX_TRACEBACK_CHARS:]
    return error_type, formatted


class ErrorStore:
    """Thread-safe ring buffer. Written from request tasks and worker threads."""

    def __init__(self, ring_size: int = _DEFAULT_RING_SIZE):
        self._records: deque[ErrorRecord] = deque(maxlen=max(1, ring_size))
        self._lock = threading.Lock()
        self._seq = 0
        # Lifetime totals survive ring eviction, so "37 errors dropped off the
        # buffer" is still visible as a count even after the details age out.
        self._totals: dict[str, int] = {}

    def record(
        self,
        *,
        level: str,
        message: str,
        logger_name: str = "",
        exc_info=None,
        status: int | None = None,
        method: str = "",
        extra: dict | None = None,
    ) -> ErrorRecord:
        error_type, tb_tail = _traceback_tail(exc_info)
        ctx = request_context.snapshot()
        with self._lock:
            self._seq += 1
            record = ErrorRecord(
                seq=self._seq,
                ts=time.time(),
                level=level,
                logger_name=logger_name,
                message=_clip(redact_secrets(message), _MAX_MESSAGE_CHARS),
                request_id=ctx.get("request_id", ""),
                user_id=ctx.get("user_id", ""),
                run_id=ctx.get("run_id", ""),
                session_id=ctx.get("session_id", ""),
                route=ctx.get("route", ""),
                method=method,
                stage=ctx.get("stage", ""),
                status=status,
                error_type=error_type,
                traceback_tail=tb_tail,
                extra=redact_value(dict(extra or {})) if extra else {},
            )
            self._records.append(record)
            key = error_type or level
            self._totals[key] = self._totals.get(key, 0) + 1
            return record

    def list(
        self,
        *,
        limit: int = 50,
        request_id: str | None = None,
        level: str | None = None,
        route: str | None = None,
        since_seconds: float | None = None,
    ) -> list[dict]:
        """Newest-first, filtered. Filters compose (AND)."""
        cutoff = time.time() - since_seconds if since_seconds else None
        wanted_level = level.upper() if level else None
        with self._lock:
            candidates = list(self._records)
        out: list[dict] = []
        for record in reversed(candidates):
            if request_id and record.request_id != request_id:
                continue
            if wanted_level and record.level.upper() != wanted_level:
                continue
            if route and route not in record.route:
                continue
            if cutoff is not None and record.ts < cutoff:
                continue
            out.append(record.as_dict())
            if len(out) >= max(1, limit):
                break
        return out

    def stats(self, window_seconds: float = 3600.0) -> dict:
        cutoff = time.time() - window_seconds
        with self._lock:
            records = list(self._records)
            totals = dict(self._totals)
            capacity = self._records.maxlen
            observed = self._seq
        recent = [r for r in records if r.ts >= cutoff]
        by_level: dict[str, int] = {}
        by_route: dict[str, int] = {}
        for record in recent:
            by_level[record.level] = by_level.get(record.level, 0) + 1
            if record.route:
                by_route[record.route] = by_route.get(record.route, 0) + 1
        return {
            "buffered": len(records),
            "capacity": capacity,
            "observed_total": observed,
            "window_seconds": int(window_seconds),
            "in_window": len(recent),
            "by_level": by_level,
            "top_routes": sorted(by_route.items(), key=lambda kv: -kv[1])[:5],
            "by_type_lifetime": sorted(totals.items(), key=lambda kv: -kv[1])[:10],
            "newest_ts": records[-1].ts if records else None,
        }

    def clear(self) -> int:
        with self._lock:
            count = len(self._records)
            self._records.clear()
            return count


_store: ErrorStore | None = None
_store_lock = threading.Lock()


def get_error_store() -> ErrorStore:
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = ErrorStore()
    return _store


def init_error_store(ring_size: int) -> ErrorStore:
    global _store
    with _store_lock:
        _store = ErrorStore(ring_size)
    return _store


class ErrorCaptureHandler(logging.Handler):
    """Feeds every WARNING+ log record into the ring buffer.

    Attaching this to the root logger is what makes the whole thing work without
    touching call sites: the existing ``logger.warning("retrieval failed …")``
    lines scattered through indexer/graphs/providers become queryable rows.
    """

    def __init__(self, level: int = logging.WARNING):
        super().__init__(level=level)

    def emit(self, record: logging.LogRecord) -> None:
        # A logging handler must never raise, and must never log — either would
        # turn one backend error into an infinite loop.
        try:
            if getattr(record, "_error_store_recorded", False):
                return
            try:
                message = record.getMessage()
            except Exception:
                message = str(record.msg)
            get_error_store().record(
                level=record.levelname,
                message=message,
                logger_name=record.name,
                exc_info=record.exc_info,
            )
        except Exception:
            pass
