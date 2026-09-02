"""Logging helpers for failures that process user/LLM content.

Never put the generated text or exception string on a log line.  Both may
contain resume/interview answers or provider echoes of the prompt.  Operators
still get the request correlation id, failure class and bounded size needed to
diagnose and correlate a retry.
"""
from __future__ import annotations

import logging
from typing import Any

from backend.utils import request_context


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
