"""Crash-safe outbox for profile → vector memory synchronization.

Mirrors ``rebuild_queue.py``: ``EmbeddingTaskQueue`` is an in-process
``asyncio.PriorityQueue`` whose pending items die on container restart, OOM kill,
or queue overflow. Persisting the sync intent in SQLite *before* enqueueing
closes the silent window where ``profile.json`` updated successfully while the
corresponding vector memory chunk was lost.

Lifecycle:
    profile/session sync ──▶ mark_pending()      (durable intent + generation hash)
                         ──▶ queue.submit()      (in-process async worker)
    vector write ok      ──▶ clear_pending()     (fenced by expected_hash)
    terminal failure     ──▶ record_failure()    (attempts++, parks at MAX_ATTEMPTS)
    process startup      ──▶ requeue_pending()   (re-submits unfinished pending rows)
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone

from backend.storage.database import get_db, write_tx

logger = logging.getLogger("uvicorn")

MAX_ATTEMPTS = 5
_MAX_ERROR_CHARS = 500

_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@")
_URL_QUERY_SECRET_RE = re.compile(
    r"([?&](?:api[-_]?key|key|access[-_]?token|auth[-_]?token|token|secret|password|passwd|sig|signature)=)([^&#\s\"']+)",
    flags=re.IGNORECASE,
)
_BEARER_SECRET_RE = re.compile(r"(Bearer\s+)[^\s,;\"')\]]+", flags=re.IGNORECASE)
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")


def _redact_error(error: object) -> str:
    """Redact credentials/tokens and truncate error text before storing in SQLite."""
    text = str(error or "")
    try:
        from backend.ai_config import get_effective
        from backend.channel_manager import get_all_channels
        from backend.llm_provider import _redact_channel_error

        for section in ("embedding", "llm"):
            for ch in get_all_channels(section):
                text = _redact_channel_error(text, ch)
            env_key = get_effective(section, "api_key")
            if env_key:
                text = text.replace(str(env_key), "[redacted]")
    except Exception:
        pass
    text = _URL_USERINFO_RE.sub(r"\1[redacted]@", text)
    text = _URL_QUERY_SECRET_RE.sub(r"\1[redacted]", text)
    text = _BEARER_SECRET_RE.sub(r"\1[redacted]", text)
    text = _SK_TOKEN_RE.sub("[redacted]", text)
    return text[:_MAX_ERROR_CHARS]


def _make_payload_hash(payload_json: str) -> str:
    """Combine content hash with a unique generation nonce to prevent ABA races."""
    digest = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()[:16]
    return f"{digest}:{uuid.uuid4().hex[:16]}"


def ensure_tables() -> None:
    """Create the outbox table and index. Called from ``init_all_tables``."""
    with write_tx(get_db()) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_memory_sync (
                user_id         TEXT NOT NULL,
                session_id      TEXT NOT NULL,
                operation_id    TEXT NOT NULL DEFAULT '',
                topic           TEXT NOT NULL DEFAULT '',
                payload_json    TEXT NOT NULL,
                payload_hash    TEXT NOT NULL DEFAULT '',
                status          TEXT NOT NULL DEFAULT 'pending',
                attempts        INTEGER NOT NULL DEFAULT 0,
                last_error      TEXT NOT NULL DEFAULT '',
                created_at      REAL NOT NULL,
                updated_at      REAL NOT NULL,
                PRIMARY KEY (user_id, session_id)
            )
            """
        )
        conn.execute(
            "UPDATE pending_memory_sync SET status = 'failed' "
            "WHERE status = 'pending' AND attempts >= ?",
            (MAX_ATTEMPTS,),
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pending_memory_sync_status "
            "ON pending_memory_sync(status, updated_at)"
        )


def mark_pending(
    user_id: str,
    session_id: str,
    payload: dict,
    *,
    operation_id: str = "",
    topic: str = "",
) -> str:
    """Persist a durable memory-sync intent and return its generation hash token.

    A fresh write resets ``status='pending'``, ``attempts=0``, and ``last_error=''``
    with a new ``payload_hash`` so older in-flight workers cannot clear or charge it.
    """
    uid = str(user_id or "").strip()
    sid = str(session_id or "").strip()
    if not uid or not sid:
        return ""
    now = time.time()
    payload_json = json.dumps(payload if isinstance(payload, dict) else {}, ensure_ascii=False, sort_keys=True)
    payload_hash = _make_payload_hash(payload_json)
    op_id = str(operation_id or "").strip()
    topic_str = str(topic or "").strip()
    try:
        with write_tx(get_db()) as conn:
            conn.execute(
                """
                INSERT INTO pending_memory_sync (
                    user_id, session_id, operation_id, topic,
                    payload_json, payload_hash, status, attempts,
                    last_error, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, '', ?, ?)
                ON CONFLICT(user_id, session_id) DO UPDATE SET
                    operation_id = excluded.operation_id,
                    topic        = excluded.topic,
                    payload_json = excluded.payload_json,
                    payload_hash = excluded.payload_hash,
                    status       = 'pending',
                    attempts     = 0,
                    last_error   = '',
                    updated_at   = excluded.updated_at
                """,
                (uid, sid, op_id, topic_str, payload_json, payload_hash, now, now),
            )
        return payload_hash
    except Exception as exc:
        logger.warning("Could not mark pending memory sync %s/%s: %s", uid, sid, exc)
        return ""


def clear_pending(
    user_id: str,
    session_id: str,
    expected_hash: str | None = None,
) -> bool:
    """Delete a completed sync intent, optionally fenced by ``expected_hash``."""
    uid = str(user_id or "").strip()
    sid = str(session_id or "").strip()
    if not uid or not sid:
        return False
    try:
        with write_tx(get_db()) as conn:
            if expected_hash is None:
                cur = conn.execute(
                    "DELETE FROM pending_memory_sync WHERE user_id = ? AND session_id = ?",
                    (uid, sid),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM pending_memory_sync "
                    "WHERE user_id = ? AND session_id = ? AND payload_hash = ?",
                    (uid, sid, expected_hash),
                )
        return bool(cur.rowcount)
    except Exception as exc:
        logger.warning("Could not clear pending memory sync %s/%s: %s", uid, sid, exc)
        return False


def record_failure(
    user_id: str,
    session_id: str,
    error: str,
    *,
    expected_hash: str | None = None,
) -> None:
    """Charge one terminal sync failure; park as ``failed`` once attempts hit ceiling."""
    uid = str(user_id or "").strip()
    sid = str(session_id or "").strip()
    if not uid or not sid:
        return
    now = time.time()
    redacted = _redact_error(error)
    try:
        with write_tx(get_db()) as conn:
            if expected_hash is None:
                conn.execute(
                    """
                    UPDATE pending_memory_sync
                       SET attempts   = attempts + 1,
                           last_error = ?,
                           updated_at = ?,
                           status     = CASE WHEN attempts + 1 >= ? THEN 'failed' ELSE 'pending' END
                     WHERE user_id = ? AND session_id = ? AND status = 'pending'
                    """,
                    (redacted, now, MAX_ATTEMPTS, uid, sid),
                )
            else:
                conn.execute(
                    """
                    UPDATE pending_memory_sync
                       SET attempts   = attempts + 1,
                           last_error = ?,
                           updated_at = ?,
                           status     = CASE WHEN attempts + 1 >= ? THEN 'failed' ELSE 'pending' END
                     WHERE user_id = ? AND session_id = ? AND payload_hash = ? AND status = 'pending'
                    """,
                    (redacted, now, MAX_ATTEMPTS, uid, sid, expected_hash),
                )
    except Exception as exc:
        logger.warning("Could not record memory sync failure %s/%s: %s", uid, sid, exc)


def list_pending(*, include_failed: bool = True, limit: int = 100) -> list[dict]:
    """Newest-first outbox entries for diagnostics (raw ``payload_json`` omitted)."""
    conn = get_db()
    sql = (
        "SELECT user_id, session_id, operation_id, topic, payload_hash, "
        "status, attempts, last_error, created_at, updated_at "
        "FROM pending_memory_sync"
    )
    params: list = []
    if not include_failed:
        sql += " WHERE status = 'pending'"
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception as exc:
        logger.warning("Could not list pending memory sync rows: %s", exc)
        return []
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        item["updated_at_iso"] = datetime.fromtimestamp(
            float(item.get("updated_at") or 0), tz=timezone.utc
        ).isoformat(timespec="seconds")
        out.append(item)
    return out


def summary() -> dict:
    """Aggregate counts by status for diagnostics."""
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM pending_memory_sync GROUP BY status"
        ).fetchall()
    except Exception as exc:
        logger.warning("Could not read memory sync outbox summary: %s", exc)
        return {"pending": 0, "failed": 0, "total": 0, "max_attempts": MAX_ATTEMPTS}
    counts = {str(row["status"]): int(row["n"]) for row in rows}
    pending = counts.get("pending", 0)
    failed = counts.get("failed", 0)
    return {
        "pending": pending,
        "failed": failed,
        "total": pending + failed,
        "max_attempts": MAX_ATTEMPTS,
    }


def requeue_pending() -> dict:
    """Re-submit all unfinished ``status='pending'`` rows with ``attempts < MAX_ATTEMPTS``."""
    from backend import embedding_tasks

    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT user_id, session_id, operation_id, topic, payload_json, payload_hash, attempts
              FROM pending_memory_sync
             WHERE status = 'pending'
             ORDER BY updated_at ASC
             LIMIT 500
            """
        ).fetchall()
    except Exception as exc:
        logger.warning("Could not query pending memory sync rows for recovery: %s", exc)
        return {"found": 0, "requeued": 0, "skipped": 0}

    # Support callers/tests patching either schedule_memory_indexing or schedule_session_memory_index.
    orig = getattr(embedding_tasks, "_ORIG_SCHEDULE_SESSION_MEMORY_INDEX", None)
    alias = getattr(embedding_tasks, "schedule_memory_indexing", None)
    if callable(alias) and alias is not orig:
        scheduler = alias
    else:
        scheduler = embedding_tasks.schedule_session_memory_index

    requeued = 0
    skipped = 0
    for row in rows:
        user_id = str(row["user_id"] or "").strip()
        session_id = str(row["session_id"] or "").strip()
        if not user_id or not session_id:
            skipped += 1
            continue
        if int(row["attempts"] or 0) >= MAX_ATTEMPTS:
            skipped += 1
            continue
        payload_hash = str(row["payload_hash"] or "")
        try:
            payload = json.loads(row["payload_json"])
            if not isinstance(payload, dict):
                raise ValueError("outbox payload is not a JSON object")
        except Exception as exc:
            logger.warning("Corrupt memory sync outbox payload for %s/%s: %s", user_id, session_id, exc)
            record_failure(user_id, session_id, f"Corrupt outbox payload: {exc}", expected_hash=payload_hash or None)
            skipped += 1
            continue

        topic = payload.get("topic") if "topic" in payload else (row["topic"] or None)
        try:
            submitted = scheduler(
                session_id=session_id,
                topic=topic,
                summary=str(payload.get("summary") or ""),
                weak_points=payload.get("weak_points") or [],
                user_id=user_id,
                strong_points=payload.get("strong_points"),
                insight_text=str(payload.get("insight_text") or ""),
                operation_id=str(row["operation_id"] or ""),
                outbox_hash=payload_hash or None,
            )
        except Exception as exc:
            logger.warning("Memory sync requeue failed for %s/%s: %s", user_id, session_id, exc)
            skipped += 1
            continue

        if bool(getattr(submitted, "submitted", submitted)):
            requeued += 1
        else:
            skipped += 1

    if rows:
        logger.info(
            "Pending memory sync recovered after restart: found=%d requeued=%d skipped=%d",
            len(rows), requeued, skipped,
        )
    return {"found": len(rows), "requeued": requeued, "skipped": skipped}
