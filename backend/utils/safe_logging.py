"""Logging helpers for failures that process user/LLM content.

Never put the generated text or exception string on a log line.  Both may
contain resume/interview answers or provider echoes of the prompt.  Operators
still get the request correlation id, failure class and bounded size needed to
diagnose and correlate a retry.
"""
from __future__ import annotations

from collections.abc import Iterable
import logging
import re
from typing import Any
from urllib.parse import quote, quote_plus, unquote, urlsplit

from backend.utils import request_context

_BEARER_RE = re.compile(r"(?i)(Bearer\s+)\S+")
_SK_KEY_RE = re.compile(r"sk-[A-Za-z0-9_-]{12,}")
_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]*:)[^@\s/]+(@)")
_URL_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:api_key|key|token|secret|password)=)[^&\s'\"]+"
)


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Redact tokens, API keys, URL userinfo/query secrets, and caller secrets."""
    if not isinstance(text, str):
        text = str(text)
    if not text:
        return ""

    raw_items = (
        [extra_secrets]
        if isinstance(extra_secrets, (str, bytes))
        else extra_secrets
    )
    candidates: set[str] = set()
    for item in raw_items:
        if item is None:
            continue
        secret = (
            item.decode("utf-8", errors="ignore")
            if isinstance(item, bytes)
            else str(item)
        )
        if not secret:
            continue
        candidates.add(secret)
        candidates.add(quote(secret, safe=""))
        candidates.add(quote_plus(secret))
        if "://" in secret:
            try:
                parsed = urlsplit(secret)
                for cred in (
                    parsed.password,
                    unquote(parsed.password) if parsed.password else None,
                ):
                    if cred:
                        candidates.add(cred)
                        candidates.add(quote(cred, safe=""))
                        candidates.add(quote_plus(cred))
            except ValueError:
                pass

    result = _URL_USERINFO_RE.sub(r"\1[redacted]\2", text)
    result = _URL_QUERY_SECRET_RE.sub(r"\1[redacted]", result)
    result = _BEARER_RE.sub(r"\1[redacted]", result)
    result = _SK_KEY_RE.sub("[redacted]", result)
    for candidate in sorted(candidates, key=len, reverse=True):
        if candidate:
            result = result.replace(candidate, "[redacted]")
    return result


def log_content_failure(
    logger: logging.Logger,
    event: str,
    *,
    exc: BaseException | None = None,
    content: Any = None,
    level: int = logging.ERROR,
    **fields: Any,
) -> None:
    """Emit a safe failure summary without content or exception text."""
    context = request_context.snapshot()
    details: dict[str, Any] = {
        "error_type": type(exc).__name__ if exc is not None else "",
        "content_len": len(content) if isinstance(content, (str, bytes, bytearray)) else 0,
        "request_id": context.get("request_id", ""),
    }
    details.update({key: value for key, value in fields.items() if value is not None})
    suffix = " ".join(f"{key}={value}" for key, value in details.items() if value != "")
    logger.log(level, "%s%s", event, f" ({suffix})" if suffix else "")
