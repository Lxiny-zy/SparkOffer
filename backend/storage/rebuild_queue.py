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
import time

from backend.storage.database import get_db

logger = logging.getLogger("uvicorn")

# After this many unsuccessful attempts a row stops being auto-requeued. Without
# a ceiling, a topic whose source documents are genuinely broken would re-submit a
# doomed full re-embed on every single startup — the most expensive possible way
# to fail repeatedly on a 2-core box.
MAX_ATTEMPTS = 5

_MAX_ERROR_CHARS = 500


def ensure_tables() -> None:
    """Create the table + index. Called from ``init_all_tables``."""
    conn = get_db()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pending_index_rebuilds (
            user_id    TEXT NOT NULL,
            topic      TEXT NOT NULL,
            reason     TEXT DEFAULT '',
            status     TEXT NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending', 'failed')),
            attempts   INTEGER NOT NULL DEFAULT 0,
            last_error TEXT DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (user_id, topic)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pending_rebuilds_status "
        "ON pending_index_rebuilds(status, updated_at)"
    )
    conn.commit()


def mark_pending(user_id: str, topic: str, reason: str = "") -> None:
    """Record that ``(user_id, topic)`` owes a rebuild.

    Idempotent. An existing row keeps its ``attempts`` and ``created_at`` (so the
    retry ceiling survives coalesced re-submissions) but is moved back to
    ``pending`` — a fresh request means the work is wanted again even if a previous
    attempt had been parked as failed.

    ``reason`` records why the work was *first* queued and is not overwritten:
    restart recovery re-submits through ``try_schedule_index_rebuild``, which
    marks intent again, so clobbering it would replace the original trigger (an
    upload, a topic migration) with the generic recovery label on every reboot —
    exactly when the diagnostics page is being read to find out what happened.
    """
    if not user_id or not topic:
        return
    now = time.time()
    conn = get_db()
    try:
        conn.execute(
            """
            INSERT INTO pending_index_rebuilds
                (user_id, topic, reason, status, attempts, created_at, updated_at)
            VALUES (?, ?, ?, 'pending', 0, ?, ?)
            ON CONFLICT(user_id, topic) DO UPDATE SET
                reason     = COALESCE(
                                 NULLIF(pending_index_rebuilds.reason, ''),
                                 excluded.reason
                             ),
                status     = 'pending',
                updated_at = excluded.updated_at
            """,
            (user_id, topic, reason[:200], now, now),
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        # Bookkeeping must never break the caller's real work (an upload, a
        # retrieval degrading to empty context). Losing a marker costs a restart's
        # worth of self-healing, not correctness.
        logger.warning("Could not mark pending rebuild %s/%s: %s", user_id, topic, exc)


def clear_pending(user_id: str, topic: str) -> None:
    """Drop the marker after a successful rebuild."""
    if not user_id or not topic:
        return
    conn = get_db()
    try:
        conn.execute(
            "DELETE FROM pending_index_rebuilds WHERE user_id = ? AND topic = ?",
            (user_id, topic),
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        logger.warning("Could not clear pending rebuild %s/%s: %s", user_id, topic, exc)


def record_failure(user_id: str, topic: str, error: str) -> None:
    """Increment the attempt counter, parking the row once it hits the ceiling."""
    if not user_id or not topic:
        return
    now = time.time()
    conn = get_db()
    try:
        # The row may be absent when a rebuild was triggered by a path that never
        # marked intent; INSERT-then-UPDATE keeps the failure visible either way.
        conn.execute(
            """
            INSERT INTO pending_index_rebuilds
                (user_id, topic, reason, status, attempts, last_error, created_at, updated_at)
            VALUES (?, ?, 'failure', 'pending', 0, '', ?, ?)
            ON CONFLICT(user_id, topic) DO NOTHING
            """,
            (user_id, topic, now, now),
        )
        conn.execute(
            """
            UPDATE pending_index_rebuilds
               SET attempts   = attempts + 1,
                   last_error = ?,
                   updated_at = ?,
                   status     = CASE WHEN attempts + 1 >= ? THEN 'failed' ELSE 'pending' END
             WHERE user_id = ? AND topic = ?
            """,
            (str(error)[:_MAX_ERROR_CHARS], now, MAX_ATTEMPTS, user_id, topic),
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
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
        item["updated_at_iso"] = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.localtime(item.get("updated_at") or 0)
        )
        out.append(item)
    return out


def stats() -> dict:
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM pending_index_rebuilds GROUP BY status"
        ).fetchall()
    except Exception:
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
