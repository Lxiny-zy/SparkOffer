"""Execution attempts, including failure and absent usage; never stores prompts."""
import logging

from backend.storage.database import get_db, reset_stale_transaction
from backend.storage.llm_usage_store import _clean_int

logger = logging.getLogger("uvicorn")


def start_attempt(**fields):
    conn = None
    try:
        conn = get_db()
        columns = ("attempt_id", "call_id", "run_id", "request_id", "user_id", "session_id", "route", "stage", "channel", "model", "call_kind", "attempt_number")
        versions = ("prompt_version", "schema_version", "retrieval_version", "channel_policy_version")
        columns += versions
        conn.execute(f"INSERT INTO llm_attempts ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                     [fields.get(column) if column == "attempt_number" or column in versions else str(fields.get(column) or "")[:200] for column in columns])
        conn.commit()
    except Exception:
        if conn is not None:
            try:
                reset_stale_transaction(conn)
            except Exception:
                logger.debug("Could not roll back failed attempt telemetry", exc_info=True)
        logger.debug("Attempt telemetry unavailable", exc_info=True)


def finish_attempt(attempt_id, *, status, error_type, queue_ms, first_output_ms, latency_ms, usage):
    conn = None
    try:
        conn = get_db()
        conn.execute("""UPDATE llm_attempts SET status=?, error_type=?, queue_ms=?, first_output_ms=?, latency_ms=?,
            input_tokens=?, output_tokens=?, cache_read_tokens=?, reasoning_tokens=?, finished_at=CURRENT_TIMESTAMP
            WHERE attempt_id=?""", (status, error_type, queue_ms, first_output_ms, latency_ms,
                *[_clean_int(usage.get(key)) for key in ("input_tokens", "output_tokens", "cache_read_tokens", "reasoning_tokens")], attempt_id))
        conn.commit()
    except Exception:
        if conn is not None:
            try:
                reset_stale_transaction(conn)
            except Exception:
                logger.debug("Could not roll back failed attempt completion telemetry", exc_info=True)
        logger.debug("Attempt completion telemetry unavailable", exc_info=True)


def recent(run_id: str | None = None, limit=30):
    conn = get_db()
    where, args = ("WHERE run_id=?", [run_id]) if run_id else ("", [])
    return [dict(row) for row in conn.execute(
        f"SELECT * FROM llm_attempts {where} ORDER BY created_at DESC, rowid DESC LIMIT ?", [*args, max(1, min(100, limit))],
    ).fetchall()]


def summary(window_hours=24):
    conn = get_db()
    cutoff = f"-{max(1, int(window_hours))} hours"
    row = conn.execute("""SELECT COUNT(*) AS attempts, COUNT(DISTINCT call_id) AS calls,
        COALESCE(SUM(status='succeeded'), 0) AS succeeded,
        COALESCE(SUM(status='running'), 0) AS unfinished,
        COALESCE(SUM(status NOT IN ('succeeded','running')), 0) AS failed,
        COALESCE(SUM(input_tokens IS NOT NULL OR output_tokens IS NOT NULL), 0) AS usage_reported,
        AVG(queue_ms) AS avg_queue_ms
        FROM llm_attempts WHERE created_at>=datetime('now',?)""", (cutoff,)).fetchone()
    quantiles = conn.execute("""WITH samples AS (
        SELECT latency_ms, ROW_NUMBER() OVER (ORDER BY latency_ms) AS position, COUNT(*) OVER () AS total
        FROM llm_attempts WHERE created_at>=datetime('now',?) AND status = 'succeeded' AND latency_ms IS NOT NULL
    ) SELECT MAX(CASE WHEN position=(total+1)/2 THEN latency_ms END) AS p50_ms,
             MAX(CASE WHEN position=(total*95+99)/100 THEN latency_ms END) AS p95_ms FROM samples""", (cutoff,)).fetchone()
    return {"available": True, "window_hours": window_hours, **dict(row), **dict(quantiles),
            "percentile_method": "nearest_rank", "recent": recent(limit=12)}
