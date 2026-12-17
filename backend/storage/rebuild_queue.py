"""Durable record of index rebuilds that still owe work.

The embedding task queue is an in-process ``asyncio.PriorityQueue``: correct for
its job, but its contents die with the process. On a single-box deployment
restarts are routine (deploy, OOM kill, host reboot), and the failure mode was
silent and user-visible in the worst way — a knowledge file is uploaded, the
rebuild is queued, the container restarts, and retrieval quietly returns empty
context forever while the UI still says the upload succeeded.

This table is the crash-safe intent log sitting next to that queue:

    request path / upload  ──▶  mark_pending()      (durable "this owes a rebuild")
                           ──▶  queue.submit()      (in-process execution)
    rebuild succeeds       ──▶  clear_pending()
    rebuild fails          ──▶  record_failure()    (attempts++, stays visible)
    startup                ──▶  requeue_pending()   (re-submit what never finished)

Rows are keyed by ``(user_id, topic)`` because that is the rebuild's identity —
the same key the queue itself deduplicates on. A row that keeps failing is
retained with ``status='failed'`` rather than deleted, so the diagnostics page can
show *why* a topic has no index instead of leaving the operator to guess.
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from backend.storage.database import get_db, write_tx

logger = logging.getLogger("uvicorn")

# After this many unsuccessful attempts a row stops being auto-requeued. Without
# a ceiling, a topic whose source documents are genuinely broken would re-submit a
# doomed full re-embed on every single startup — the most expensive possible way
# to fail repeatedly on a 2-core box.
MAX_ATTEMPTS = 5

_MAX_ERROR_CHARS = 500

_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@")
_URL_QUERY_SECRET_RE = re.compile(
    r"([?&](?:api[-_]?key|key|access[-_]?token|auth[-_]?token|token|secret|password|passwd|sig|signature)=)([^&#\s\"']+)",
    flags=re.IGNORECASE,
)
_BEARER_SECRET_RE = re.compile(r"(Bearer\s+)[^\s,;\"')\]]+", flags=re.IGNORECASE)
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")


def _sanitize_rebuild_error(error: object) -> str:
    """Redact API keys, bearer tokens, and URL credentials before persisting last_error."""
    from backend.utils.safe_logging import redact_secrets

    text = str(error or "")
    try:
        from backend.ai_config import get_effective
        from backend.channel_manager import get_all_channels
        from backend.llm_provider import _redact_channel_error

        for ch in get_all_channels("embedding"):
            text = _redact_channel_error(text, ch)
        env_key = get_effective("embedding", "api_key")
        if env_key:
            text = text.replace(str(env_key), "[redacted]")
        text = _redact_channel_error(text)
    except Exception:
        pass
    text = _URL_USERINFO_RE.sub(r"\1[redacted]@", text)
    text = _URL_QUERY_SECRET_RE.sub(r"\1[redacted]", text)
    text = _BEARER_SECRET_RE.sub(r"\1[redacted]", text)
    text = _SK_TOKEN_RE.sub("[redacted]", text)
    text = redact_secrets(text)
    return text[:_MAX_ERROR_CHARS]


@dataclass(frozen=True)
class RebuildIntent:
    generation: str
    force_invalidate: bool
    status: str


def ensure_tables() -> None:
    """Create the table + index. Called from ``init_all_tables``."""
    with write_tx(get_db()) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_index_rebuilds (
                user_id    TEXT NOT NULL,
                topic      TEXT NOT NULL,
                reason     TEXT DEFAULT '',
                status     TEXT NOT NULL DEFAULT 'pending'
                           CHECK (status IN ('pending', 'failed')),
                attempts   INTEGER NOT NULL DEFAULT 0,
                generation TEXT NOT NULL DEFAULT 'legacy',
                force_invalidate INTEGER NOT NULL DEFAULT 0,
                last_error TEXT DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (user_id, topic)
            )
            """
        )
        columns = {r[1] for r in conn.execute("PRAGMA table_info(pending_index_rebuilds)")}
        if "generation" not in columns:
            conn.execute("ALTER TABLE pending_index_rebuilds ADD COLUMN generation TEXT NOT NULL DEFAULT 'legacy'")
        if "force_invalidate" not in columns:
            conn.execute("ALTER TABLE pending_index_rebuilds ADD COLUMN force_invalidate INTEGER NOT NULL DEFAULT 0")
        # Old versions could set an exhausted row to 'pending' without resetting
        # its counter, leaving a supposedly pending intent that startup never ran.
        conn.execute("UPDATE pending_index_rebuilds SET status='failed' WHERE status='pending' AND attempts >= ?", (MAX_ATTEMPTS,))
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pending_rebuilds_status "
            "ON pending_index_rebuilds(status, updated_at)"
        )


def mark_pending(user_id: str, topic: str, reason: str = "", *, force_invalidate=False, passive=False) -> RebuildIntent | None:
    """New source changes/explicit requests get a fresh budget and fence.

    A passive missing-index read can create the first intent, but it cannot
    supersede an upload, reopen a parked failure or reset its retry budget.
    """
    if not user_id or not topic:
        return
    now = time.time()
    try:
        with write_tx(get_db()) as conn:
            conn.execute(
                """
                INSERT INTO pending_index_rebuilds
                    (user_id, topic, reason, status, attempts, created_at, updated_at, generation, force_invalidate)
                VALUES (?, ?, ?, 'pending', 0, ?, ?, ?, ?)
                ON CONFLICT(user_id, topic) """ + ("DO NOTHING" if passive else """DO UPDATE SET
                    reason     = COALESCE(
                                     NULLIF(pending_index_rebuilds.reason, ''),
                                     excluded.reason
                                 ),
                    status     = 'pending',
                    attempts   = 0,
                    last_error = '',
                    generation = excluded.generation,
                    force_invalidate = MAX(pending_index_rebuilds.force_invalidate, excluded.force_invalidate),
                    updated_at = excluded.updated_at
                """),
                (user_id, topic, reason[:200], now, now, uuid.uuid4().hex, int(force_invalidate)),
            )
            row = conn.execute("SELECT generation,force_invalidate,status FROM pending_index_rebuilds WHERE user_id=? AND topic=?", (user_id, topic)).fetchone()
        return RebuildIntent(row[0], bool(row[1]), row[2])
    except Exception as exc:
        # Bookkeeping must never break the caller's real work (an upload, a
        # retrieval degrading to empty context). Losing a marker costs a restart's
        # worth of self-healing, not correctness.
        logger.warning("Could not mark pending rebuild %s/%s: %s", user_id, topic, exc)


def clear_pending(user_id: str, topic: str, generation: str | None) -> None:
    """Drop only the work this task completed; a newer follow-up survives."""
    if not user_id or not topic or not generation:
        return
    try:
        with write_tx(get_db()) as conn:
            conn.execute(
                "DELETE FROM pending_index_rebuilds WHERE user_id = ? AND topic = ? AND generation = ?",
                (user_id, topic, generation),
            )
    except Exception as exc:
        logger.warning("Could not clear pending rebuild %s/%s: %s", user_id, topic, exc)


def delete_pending(user_id: str, topic: str) -> None:
    """Remove any pending or failed rebuild row for a deleted/unknown topic."""
    if not user_id or not topic:
        return
    try:
        with write_tx(get_db()) as conn:
            conn.execute(
                "DELETE FROM pending_index_rebuilds WHERE user_id = ? AND topic = ?",
                (user_id, topic),
            )
    except Exception as exc:
        logger.warning("Could not delete pending rebuild %s/%s: %s", user_id, topic, exc)


def record_failure(user_id: str, topic: str, error: str, *, generation: str | None = None) -> None:
    """Charge one terminal queue execution, not each in-process attempt."""
    if not user_id or not topic:
        return
    now = time.time()
    try:
        with write_tx(get_db()) as conn:
            if generation is None:
                # Legacy/direct scheduler with no marker: make its failure visible
                # but never charge an existing row that it cannot prove it owns.
                generation = uuid.uuid4().hex
                conn.execute("""INSERT INTO pending_index_rebuilds
                    (user_id,topic,generation,reason,created_at,updated_at) VALUES (?,?,?,'failure',?,?)
                    ON CONFLICT(user_id,topic) DO NOTHING""", (user_id, topic, generation, now, now))
            conn.execute(
                """
                UPDATE pending_index_rebuilds
                   SET attempts   = attempts + 1,
                       last_error = ?,
                       updated_at = ?,
                       status     = CASE WHEN attempts + 1 >= ? THEN 'failed' ELSE 'pending' END
                 WHERE user_id = ? AND topic = ? AND generation = ? AND status = 'pending'
                """,
                (_sanitize_rebuild_error(error), now, MAX_ATTEMPTS, user_id, topic, generation),
            )
    except Exception as exc:
        logger.warning("Could not record rebuild failure %s/%s: %s", user_id, topic, exc)


def list_pending(*, status: str | None = None, limit: int = 100) -> list[dict]:
    """Newest-first rebuild debt, for the diagnostics page."""
    conn = get_db()
    sql = "SELECT * FROM pending_index_rebuilds"
    params: list = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception as exc:
        logger.warning("Could not list pending rebuilds: %s", exc)
        return []
    out = []
    for row in rows:
        item = dict(row)
        item["updated_at_iso"] = datetime.fromtimestamp(
            float(item.get("updated_at") or 0), tz=timezone.utc
        ).isoformat(timespec="seconds")
        out.append(item)
    return out


def stats() -> dict:
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM pending_index_rebuilds GROUP BY status"
        ).fetchall()
    except Exception as exc:
        logger.warning("Could not read pending rebuild stats: %s", exc)
        return {"pending": 0, "failed": 0}
    counts = {str(row["status"]): int(row["n"]) for row in rows}
    return {
        "pending": counts.get("pending", 0),
        "failed": counts.get("failed", 0),
        "max_attempts": MAX_ATTEMPTS,
    }


def requeue_pending() -> dict:
    """Re-submit every unfinished rebuild into the in-process queue.

    Called once from the app lifespan, after the task queue is started. Rows over
    the attempt ceiling are skipped (they stay visible as ``failed``).
    """
    from backend.embedding_tasks import try_schedule_index_rebuild

    rows = list_pending(status="pending", limit=500)
    requeued, skipped = 0, 0
    for row in rows:
        user_id, topic = row.get("user_id"), row.get("topic")
        if not user_id or not topic:
            continue
        if int(row.get("attempts") or 0) >= MAX_ATTEMPTS:
            skipped += 1
            continue
        try:
            result = try_schedule_index_rebuild(
                topic, user_id, label=f"重建 {topic} 向量索引（重启恢复）",
                recovery_generation=row["generation"], force_invalidate=bool(row["force_invalidate"]),
            )
        except Exception as exc:
            logger.warning("Requeue failed for %s/%s: %s", user_id, topic, exc)
            skipped += 1
            continue
        if result.submitted:
            requeued += 1
        else:
            skipped += 1
    if rows:
        logger.info(
            "Pending index rebuilds recovered after restart: requeued=%d skipped=%d",
            requeued, skipped,
        )
    return {"found": len(rows), "requeued": requeued, "skipped": skipped}
