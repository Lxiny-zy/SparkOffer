"""Durable SQLite telemetry for knowledge-base index embedding builds.

Self-initializes ``index_build_logs`` on ``get_db()`` and retains at most the
latest 500 rows so diagnostics can inspect build throughput, worker counts,
retries, and 429 rate-limit events without unbounded table growth.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timezone

from backend.storage import database
from backend.storage.database import get_db, write_tx

logger = logging.getLogger("uvicorn")

_MAX_ROWS = 500
_MAX_ERROR_CHARS = 300
_INIT_LOCK = threading.Lock()
_INITIALIZED_DB_PATHS: set[str] = set()


def _db_cache_key(conn: sqlite3.Connection) -> str | None:
    if conn is getattr(database._local, "conn", None):
        return str(database.DB_PATH)
    return None


def _is_initialized(conn: sqlite3.Connection) -> bool:
    key = _db_cache_key(conn)
    if key is None:
        return False
    with _INIT_LOCK:
        return key in _INITIALIZED_DB_PATHS


def _mark_initialized(conn: sqlite3.Connection) -> None:
    key = _db_cache_key(conn)
    if key is None:
        return
    with _INIT_LOCK:
        _INITIALIZED_DB_PATHS.add(key)


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS index_build_logs (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            scope            TEXT NOT NULL,
            topic            TEXT NOT NULL,
            status           TEXT NOT NULL DEFAULT 'completed',
            chunks           INTEGER NOT NULL DEFAULT 0,
            batches          INTEGER NOT NULL DEFAULT 0,
            batch_size       INTEGER NOT NULL DEFAULT 0,
            workers          INTEGER NOT NULL DEFAULT 1,
            elapsed_ms       REAL NOT NULL DEFAULT 0.0,
            retries          INTEGER NOT NULL DEFAULT 0,
            rate_limited_429 INTEGER NOT NULL DEFAULT 0,
            channel          TEXT NOT NULL DEFAULT '',
            error            TEXT NOT NULL DEFAULT '',
            created_at       TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_index_build_logs_created "
        "ON index_build_logs(id DESC)"
    )


def ensure_tables(conn: sqlite3.Connection | None = None) -> None:
    """Create the index_build_logs table and index. Called from init_all_tables."""
    resolved = get_db() if conn is None else conn
    with write_tx(resolved):
        _create_schema(resolved)
    _mark_initialized(resolved)


def _ensure_table(conn: sqlite3.Connection) -> None:
    if _is_initialized(conn):
        return
    _create_schema(conn)


def record_index_build(
    *,
    scope: str,
    topic: str,
    status: str = "completed",
    chunks: int = 0,
    batches: int = 0,
    batch_size: int = 0,
    workers: int = 1,
    elapsed_ms: float = 0.0,
    retries: int = 0,
    rate_limited_429: int = 0,
    channel: str = "",
    error: str = "",
) -> bool:
    """Persist one completed or failed index build record, capped at 500 rows."""
    try:
        conn = get_db()
        now_utc = datetime.now(timezone.utc).isoformat()
        with write_tx(conn):
            _ensure_table(conn)
            conn.execute(
                """
                INSERT INTO index_build_logs (
                    scope, topic, status, chunks, batches, batch_size, workers,
                    elapsed_ms, retries, rate_limited_429, channel, error, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(scope or "unknown")[:32],
                    str(topic or "")[:120],
                    str(status or "completed")[:24],
                    max(0, int(chunks)),
                    max(0, int(batches)),
                    max(0, int(batch_size)),
                    max(1, int(workers)),
                    round(max(0.0, float(elapsed_ms)), 2),
                    max(0, int(retries)),
                    max(0, int(rate_limited_429)),
                    str(channel or "")[:120],
                    str(error or "")[:_MAX_ERROR_CHARS],
                    now_utc,
                ),
            )
            conn.execute(
                """
                DELETE FROM index_build_logs
                WHERE id NOT IN (
                    SELECT id FROM index_build_logs ORDER BY id DESC LIMIT ?
                )
                """,
                (_MAX_ROWS,),
            )
        _mark_initialized(conn)
        return True
    except (sqlite3.Error, OSError) as exc:
        logger.warning("Failed to record index build log: %s", exc)
        return False


def list_recent_index_builds(limit: int = 20) -> list[dict]:
    """Return newest-first index build telemetry rows for diagnostics."""
    safe_limit = max(1, min(int(limit), _MAX_ROWS))
    try:
        conn = get_db()
        if not _is_initialized(conn):
            ensure_tables(conn)
        rows = conn.execute(
            """
            SELECT id, scope, topic, status, chunks, batches, batch_size, workers,
                   elapsed_ms, retries, rate_limited_429, channel, error, created_at
            FROM index_build_logs
            ORDER BY id DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
        return [dict(row) for row in rows]
    except (sqlite3.Error, OSError) as exc:
        logger.warning("Failed to list index build logs: %s", exc)
        return []
