"""Per-call LLM token ledger — the measurement behind every cost claim.

Why this exists
---------------
The project already shapes messages for prompt-prefix caching (see
``graphs/resume_interview.py``: the resume / knowledge / profile prefix is built
once at ``init_interview`` and stays byte-identical across turns, while the
per-turn phase rides in a trailing message). That structural work was never
closed into a measurement: nothing read the ``usage`` block off a response, so
"the prefix is stable" could not be turned into "the cache actually hit".

This ledger closes that loop. Every LLM call records what the provider reported,
attributed to the ``request_id`` / ``stage`` that the observability contextvars
already carry, so cost is greppable along the same axis as errors and latency.

Honesty constraint that shapes the schema
-----------------------------------------
``cache_read_tokens`` is NULLABLE, and null means "the provider did not report a
cached-token count" — NOT "zero tokens were cached". Collapsing those two into 0
would manufacture a 0% cache-hit rate out of gateways that simply stay silent,
which is the precise failure mode this table is meant to rule out. Aggregations
therefore compute hit rate over ``reported`` calls only and surface the reported
/ total split alongside it, so a low number can always be read as either "cache
is not working" or "we cannot see it from here".

Writes are fault-isolated: a telemetry failure must never fail the LLM call that
produced it.
"""
from __future__ import annotations

import logging
import sqlite3

from backend.storage.database import get_db, write_tx

logger = logging.getLogger("uvicorn")

# Guards against a pathological provider payload poisoning the ledger.
_MAX_TOKENS = 100_000_000


def _clean_int(value: object) -> int | None:
    """Coerce a provider-reported token count to a sane int, else None.

    ``None`` is preserved rather than defaulted to 0 — see the module docstring:
    "not reported" and "zero" must stay distinguishable.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        out = int(value)
    except (TypeError, ValueError):
        return None
    if out < 0 or out > _MAX_TOKENS:
        return None
    return out


def record_usage(
    *,
    request_id: str = "",
    user_id: str = "",
    route: str = "",
    stage: str = "",
    channel: str = "",
    model: str = "",
    call_kind: str = "",
    input_tokens: object = None,
    cache_read_tokens: object = None,
    output_tokens: object = None,
    reasoning_tokens: object = None,
    latency_ms: float | None = None,
) -> bool:
    """Append one call to the ledger. Returns False on any failure, never raises.

    Called from the LLM failover wrapper on the success path only, so a row here
    means "one billable provider call completed".
    """
    try:
        with write_tx(get_db()) as conn:
            conn.execute(
                """
                INSERT INTO llm_usage (
                    request_id, user_id, route, stage, channel, model, call_kind,
                    input_tokens, cache_read_tokens, output_tokens, reasoning_tokens,
                    latency_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(request_id or "")[:64],
                    str(user_id or "")[:64],
                    str(route or "")[:200],
                    str(stage or "")[:64],
                    str(channel or "")[:120],
                    str(model or "")[:120],
                    str(call_kind or "")[:16],
                    _clean_int(input_tokens),
                    _clean_int(cache_read_tokens),
                    _clean_int(output_tokens),
                    _clean_int(reasoning_tokens),
                    round(float(latency_ms), 2) if latency_ms is not None else None,
                ),
            )
        return True
    except Exception as exc:  # telemetry must never break a call
        logger.warning("llm_usage write failed: %s: %s", type(exc).__name__, exc)
        return False


def _hit_rate(cached: int, prompt: int) -> float | None:
    """Cache-read tokens as a share of prompt tokens, over REPORTED calls only."""
    if prompt <= 0:
        return None
    return round(cached / prompt, 4)


def summary(window_hours: int = 24) -> dict:
    """Aggregate the ledger for the diagnostics panel.

    The returned ``prefix_cache`` block deliberately exposes three numbers
    instead of one headline percentage:

    ``calls_total``      every recorded call in the window
    ``calls_reported``   calls whose provider actually returned a cached-token count
    ``token_hit_rate``   cache_read / prompt_tokens across the reported calls only

    A ``token_hit_rate`` of null with ``calls_reported == 0`` is the "gateway is
    silent" case and must be read as unmeasured, not as a cache miss.
    """
    conn = get_db()
    cutoff = f"-{max(1, int(window_hours))} hours"
    valid_cache = (
        "cache_read_tokens IS NOT NULL "
        "AND input_tokens IS NOT NULL "
        "AND input_tokens >= cache_read_tokens"
    )
    try:
        overall = conn.execute(
            f"""
            SELECT
                COUNT(*)                                          AS calls_total,
                COALESCE(SUM(CASE WHEN {valid_cache}
                         THEN 1 ELSE 0 END), 0)                   AS calls_reported,
                COALESCE(SUM(input_tokens), 0)                    AS input_tokens,
                COALESCE(SUM(output_tokens), 0)                   AS output_tokens,
                COALESCE(SUM(reasoning_tokens), 0)                AS reasoning_tokens,
                COALESCE(SUM(cache_read_tokens), 0)               AS cache_read_tokens,
                COALESCE(SUM(CASE WHEN {valid_cache}
                         THEN cache_read_tokens ELSE 0 END), 0)   AS reported_cache_read_tokens,
                COALESCE(SUM(CASE WHEN {valid_cache}
                         THEN input_tokens ELSE 0 END), 0)        AS reported_input_tokens
            FROM llm_usage
            WHERE created_at >= datetime('now', ?)
            """,
            (cutoff,),
        ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("llm_usage summary failed: %s", exc)
        return {"available": False, "error": str(exc)}

    calls_total = int(overall["calls_total"] or 0)
    calls_reported = int(overall["calls_reported"] or 0)
    reported_input = int(overall["reported_input_tokens"] or 0)
    reported_cache_read = int(overall["reported_cache_read_tokens"] or 0)
    cache_read = int(overall["cache_read_tokens"] or 0)

    try:
        stage_rows = conn.execute(
            f"""
            SELECT stage,
                   COUNT(*)                                          AS calls,
                   COALESCE(SUM(CASE WHEN {valid_cache}
                            THEN 1 ELSE 0 END), 0)                   AS calls_reported,
                   COALESCE(SUM(input_tokens), 0)                    AS input_tokens,
                   COALESCE(SUM(output_tokens), 0)                   AS output_tokens,
                   COALESCE(SUM(cache_read_tokens), 0)               AS cache_read_tokens,
                   COALESCE(SUM(CASE WHEN {valid_cache}
                            THEN input_tokens ELSE 0 END), 0)        AS reported_input_tokens,
                   COALESCE(SUM(CASE WHEN {valid_cache}
                            THEN cache_read_tokens ELSE 0 END), 0)   AS reported_cache_read_tokens,
                   ROUND(AVG(latency_ms), 1)                         AS avg_latency_ms
            FROM llm_usage
            WHERE created_at >= datetime('now', ?)
            GROUP BY stage
            ORDER BY input_tokens DESC
            LIMIT 20
            """,
            (cutoff,),
        ).fetchall()
        by_stage = []
        for row in stage_rows:
            stage_calls_reported = int(row["calls_reported"] or 0)
            stage_reported_input = int(row["reported_input_tokens"] or 0)
            stage_reported_cache_read = int(row["reported_cache_read_tokens"] or 0)
            by_stage.append(
                {
                    "stage": str(row["stage"] or "(unset)"),
                    "calls": int(row["calls"] or 0),
                    "calls_reported": stage_calls_reported,
                    "input_tokens": int(row["input_tokens"] or 0),
                    "output_tokens": int(row["output_tokens"] or 0),
                    "cache_read_tokens": int(row["cache_read_tokens"] or 0),
                    "reported_input_tokens": stage_reported_input,
                    "reported_cache_read_tokens": stage_reported_cache_read,
                    "token_hit_rate": (
                        _hit_rate(stage_reported_cache_read, stage_reported_input)
                        if stage_calls_reported > 0
                        else None
                    ),
                    "avg_latency_ms": row["avg_latency_ms"],
                }
            )
    except sqlite3.Error:
        by_stage = []

    return {
        "available": True,
        "window_hours": int(window_hours),
        "calls": calls_total,
        "tokens": {
            "input": int(overall["input_tokens"] or 0),
            "output": int(overall["output_tokens"] or 0),
            "reasoning": int(overall["reasoning_tokens"] or 0),
            "cache_read": cache_read,
        },
        "prefix_cache": {
            "calls_total": calls_total,
            "calls_reported": calls_reported,
            # Explicit so the UI never has to infer it from a null rate.
            "provider_reports_cache": calls_reported > 0,
            "reported_input_tokens": reported_input,
            "cache_read_tokens": reported_cache_read,
            "token_hit_rate": _hit_rate(reported_cache_read, reported_input),
        },
        "by_stage": by_stage,
    }
