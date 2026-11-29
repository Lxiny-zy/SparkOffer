"""Scheduled SQLite housekeeping — retention, WAL truncation, orphan pruning.

Motivation: on a small single-box deployment the database only ever grows. Three
separate leaks compound:

  1. **Telemetry tables** (``rag_metrics``, ``audit_logs``) and the two
     idempotency ledgers are append-only with no expiry.
  2. **WAL growth.** A long-running process with ``journal_mode=WAL`` never
     truncates the -wal file on its own; it can sit at hundreds of MB. Nothing in
     this codebase ever issued ``wal_checkpoint``.
  3. **Orphaned LangGraph checkpoints.** ``delete_thread_checkpoints`` runs only
     when a session is explicitly deleted, so an abandoned interview leaves its
     full per-turn state blobs in ``checkpoints.db`` forever.

Deliberately NOT deleted here: interview ``sessions``, ``qa_messages``,
``assistant_chats``, ``knowledge_cards``, ``rag_eval_runs``. That is the user's
training history — it feeds the long-term profile, the trend charts and SM-2
scheduling, so silently expiring it would destroy the product's core value. Their
sizes are reported by the diagnostics endpoint instead, so growth is visible and
deletion stays a human decision.

``VACUUM`` is also excluded from the scheduled path on purpose: it needs an
exclusive lock plus free disk equal to the database size. It is exposed as an
explicit admin action instead.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from backend.config import settings
from backend.storage.database import get_db

logger = logging.getLogger("uvicorn")

# Telemetry / transient tables that are safe to expire automatically, mapped to
# the column holding their age. ``julianday()`` is used for the comparison rather
# than string ordering because these columns hold a mix of SQLite's
# "YYYY-MM-DD HH:MM:SS" (DEFAULT CURRENT_TIMESTAMP) and Python's ISO "…T…" form;
# julianday parses both and yields NULL for anything it cannot read, so an
# unparseable row is kept rather than deleted.
_RETENTION_TABLES: tuple[tuple[str, str, str], ...] = (
    ("rag_metrics", "created_at", "retention_days_rag_metrics"),
    ("llm_usage", "created_at", "retention_days_llm_usage"),
    ("llm_attempts", "created_at", "retention_days_llm_usage"),
    ("audit_logs", "created_at", "retention_days_audit_logs"),
    ("qa_ingest_requests", "updated_at", "retention_days_idempotency"),
    ("rag_eval_start_requests", "updated_at", "retention_days_idempotency"),
)

# An orphaned checkpoint is only deleted after it has been *observed* orphaned
# for this long. Session rows are written before the first graph invoke, so the
# real race window is sub-second; this grace period means even an unforeseen
# ordering change cannot cost a live interview its state.
_ORPHAN_GRACE_SECONDS = 24 * 3600


@dataclass
class MaintenanceReport:
    """What one maintenance pass actually did. Returned to the admin endpoint."""

    started_at: float
    duration_ms: float = 0.0
    deleted_rows: dict[str, int] = field(default_factory=dict)
    wal_truncated: dict[str, bool] = field(default_factory=dict)
    checkpoints_pruned: int = 0
    orphans_watched: int = 0
    live_sessions_cleaned: int = 0
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "started_at": self.started_at,
            "started_at_iso": time.strftime(
                "%Y-%m-%dT%H:%M:%S", time.localtime(self.started_at)
            ),
            "duration_ms": round(self.duration_ms, 1),
            "deleted_rows": self.deleted_rows,
            "deleted_total": sum(self.deleted_rows.values()),
            "wal_truncated": self.wal_truncated,
            "checkpoints_pruned": self.checkpoints_pruned,
            "orphans_watched": self.orphans_watched,
            "live_sessions_cleaned": self.live_sessions_cleaned,
            "skipped": self.skipped,
            "errors": self.errors,
        }


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
    )


def ensure_maintenance_tables() -> None:
    """Create the orphan-watch table. Called from ``init_all_tables``."""
    conn = get_db()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS checkpoint_orphan_watch (
            thread_id     TEXT PRIMARY KEY,
            first_seen_at REAL NOT NULL
        )
        """
    )
    conn.commit()


# ── Retention ──


def run_retention() -> dict[str, int]:
    """Expire telemetry rows past their configured age. ``0 days`` = keep forever."""
    conn = get_db()
    deleted: dict[str, int] = {}
    for table, column, setting_name in _RETENTION_TABLES:
        days = int(getattr(settings, setting_name, 0) or 0)
        if days <= 0 or not _table_exists(conn, table):
            continue
        try:
            cursor = conn.execute(
                f"DELETE FROM {table} "
                f"WHERE {column} IS NOT NULL "
                f"  AND julianday({column}) IS NOT NULL "
                f"  AND julianday({column}) < julianday('now', ?)",
                (f"-{days} days",),
            )
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            logger.warning("Retention sweep failed for %s: %s", table, exc)
            continue
        if cursor.rowcount and cursor.rowcount > 0:
            deleted[table] = cursor.rowcount
    return deleted


# ── WAL truncation ──


def checkpoint_wal(db_path: Path) -> bool:
    """``wal_checkpoint(TRUNCATE)`` on one database file.

    Uses a short-lived private connection rather than the thread-local one: on
    the shared connection a TRUNCATE checkpoint can be blocked by that same
    connection's own read state, and a private connection also keeps a busy
    database from stalling the maintenance pass.
    """
    if not db_path.exists():
        return False
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        # row = (busy, log_pages, checkpointed_pages); busy=1 means a reader held
        # it back — not an error, just retry next pass.
        return bool(row) and row[0] == 0
    except sqlite3.Error as exc:
        logger.warning("wal_checkpoint(TRUNCATE) failed for %s: %s", db_path.name, exc)
        return False
    finally:
        conn.close()


# ── Orphaned LangGraph checkpoints ──


def _checkpoint_thread_ids(db_path: Path) -> set[str]:
    if not db_path.exists():
        return set()
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        thread_ids: set[str] = set()
        for (table_name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall():
            columns = {
                row[1]
                for row in conn.execute(
                    f'PRAGMA table_info("{table_name.replace(chr(34), chr(34) * 2)}")'
                )
            }
            if "thread_id" not in columns:
                continue
            quoted = table_name.replace('"', '""')
            for (thread_id,) in conn.execute(
                f'SELECT DISTINCT thread_id FROM "{quoted}"'
            ).fetchall():
                if thread_id:
                    thread_ids.add(str(thread_id))
        return thread_ids
    except sqlite3.Error as exc:
        logger.warning("Could not enumerate checkpoint threads: %s", exc)
        return set()
    finally:
        conn.close()


def prune_orphan_checkpoints(report: MaintenanceReport) -> None:
    """Delete checkpoint state whose session row no longer exists.

    Two-pass with a grace period: a thread is recorded on first sighting and only
    deleted if it is *still* orphaned a day later.
    """
    checkpoint_path = settings.checkpoint_db_path
    thread_ids = _checkpoint_thread_ids(checkpoint_path)
    conn = get_db()
    if not thread_ids:
        # Nothing to watch — clear stale markers so the table cannot grow after a
        # checkpoint database reset.
        conn.execute("DELETE FROM checkpoint_orphan_watch")
        conn.commit()
        return

    session_count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    if not session_count:
        # An empty sessions table next to a populated checkpoint database means
        # the two files are out of sync (restored backup, wiped DB, wrong volume).
        # Mass-deleting here would be exactly the wrong move.
        report.skipped.append(
            "checkpoint_orphan_prune: sessions table is empty; refusing to prune"
        )
        return

    existing = {
        row[0]
        for row in conn.execute(
            "SELECT session_id FROM sessions WHERE session_id IS NOT NULL"
        ).fetchall()
    }
    orphans = {tid for tid in thread_ids if tid not in existing}

    watched = {
        row[0]: float(row[1])
        for row in conn.execute(
            "SELECT thread_id, first_seen_at FROM checkpoint_orphan_watch"
        ).fetchall()
    }

    now = time.time()
    stale_markers = [tid for tid in watched if tid not in orphans]
    for thread_id in stale_markers:
        conn.execute(
            "DELETE FROM checkpoint_orphan_watch WHERE thread_id = ?", (thread_id,)
        )

    from backend.graphs.checkpointer import delete_thread_checkpoints

    pruned = 0
    for thread_id in sorted(orphans):
        first_seen = watched.get(thread_id)
        if first_seen is None:
            conn.execute(
                "INSERT OR REPLACE INTO checkpoint_orphan_watch (thread_id, first_seen_at) "
                "VALUES (?, ?)",
                (thread_id, now),
            )
            continue
        if now - first_seen < _ORPHAN_GRACE_SECONDS:
            continue
        try:
            delete_thread_checkpoints(thread_id)
        except Exception as exc:
            report.errors.append(f"checkpoint prune {thread_id}: {exc}")
            continue
        conn.execute(
            "DELETE FROM checkpoint_orphan_watch WHERE thread_id = ?", (thread_id,)
        )
        pruned += 1
    conn.commit()

    report.checkpoints_pruned = pruned
    report.orphans_watched = len(orphans) - pruned


# ── Sizes (diagnostics) ──


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def database_sizes() -> dict:
    """Per-file byte sizes including WAL/SHM sidecars, plus row counts.

    Row counts come from the tables this module deliberately never expires, so
    the diagnostics page can show growth the operator is expected to judge.
    """
    out: dict = {"files": {}, "rows": {}}
    for label, path in (
        ("interviews.db", settings.db_path),
        ("checkpoints.db", settings.checkpoint_db_path),
    ):
        main = _file_size(path)
        wal = _file_size(path.with_name(path.name + "-wal"))
        shm = _file_size(path.with_name(path.name + "-shm"))
        out["files"][label] = {
            "bytes": main,
            "wal_bytes": wal,
            "shm_bytes": shm,
            "total_bytes": main + wal + shm,
        }

    conn = get_db()
    for table in (
        "sessions", "qa_messages", "qa_sessions", "assistant_chats",
        "knowledge_cards", "resume_card_indexes", "favorites", "algorithm_cards",
        "memory_vectors", "question_embeddings",
        "rag_metrics", "rag_eval_runs", "audit_logs",
    ):
        if not _table_exists(conn, table):
            continue
        try:
            out["rows"][table] = conn.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
        except sqlite3.Error:
            continue

    try:
        page_count = conn.execute("PRAGMA page_count").fetchone()[0]
        free_pages = conn.execute("PRAGMA freelist_count").fetchone()[0]
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        out["reclaimable_bytes"] = int(free_pages) * int(page_size)
        out["page_count"] = int(page_count)
    except sqlite3.Error:
        pass
    return out


def vacuum_main_db() -> dict:
    """Full ``VACUUM`` — explicit admin action only.

    Takes an exclusive lock and needs free disk roughly equal to the database
    size, which is why it is never on the scheduled path. Uses a private
    connection because VACUUM cannot run inside a transaction and the shared
    thread-local connection may hold one open.
    """
    path = settings.db_path
    before = _file_size(path)
    conn = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        started = time.perf_counter()
        conn.execute("VACUUM")
        elapsed_ms = (time.perf_counter() - started) * 1000
    finally:
        conn.close()
    after = _file_size(path)
    return {
        "ok": True,
        "before_bytes": before,
        "after_bytes": after,
        "reclaimed_bytes": max(0, before - after),
        "duration_ms": round(elapsed_ms, 1),
    }


# ── Composite pass ──


def run_scheduled_maintenance() -> MaintenanceReport:
    """Retention + live-session cleanup + orphan prune + WAL truncation.

    Never raises: a maintenance failure must not take down the app or abort the
    remaining steps. Each failure is collected into the report (and, being logged
    at WARNING, also lands in the error ring buffer).
    """
    report = MaintenanceReport(started_at=time.time())
    started = time.perf_counter()

    try:
        report.deleted_rows = run_retention()
    except Exception as exc:
        report.errors.append(f"retention: {exc}")
        logger.warning("Retention sweep failed: %s", exc)

    try:
        from backend.storage.live_sessions import cleanup_expired_sessions

        cleaned = cleanup_expired_sessions()
        report.live_sessions_cleaned = int(cleaned or 0)
    except Exception as exc:
        report.errors.append(f"live_sessions: {exc}")
        logger.warning("Live-session cleanup failed: %s", exc)

    try:
        prune_orphan_checkpoints(report)
    except Exception as exc:
        report.errors.append(f"checkpoint_prune: {exc}")
        logger.warning("Checkpoint orphan prune failed: %s", exc)

    # WAL truncation last: it reclaims the space freed by everything above.
    for label, path in (
        ("interviews.db", settings.db_path),
        ("checkpoints.db", settings.checkpoint_db_path),
    ):
        try:
            report.wal_truncated[label] = checkpoint_wal(path)
        except Exception as exc:
            report.errors.append(f"wal_checkpoint {label}: {exc}")

    report.duration_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "Maintenance pass done: deleted=%d checkpoints_pruned=%d duration=%.0fms",
        sum(report.deleted_rows.values()),
        report.checkpoints_pruned,
        report.duration_ms,
        extra={"maintenance": report.as_dict()},
    )
    _remember(report)
    return report


_last_report: MaintenanceReport | None = None


def get_last_report() -> dict | None:
    return _last_report.as_dict() if _last_report else None


def _remember(report: MaintenanceReport) -> MaintenanceReport:
    global _last_report
    _last_report = report
    return report


async def maintenance_loop() -> None:
    """Background periodic maintenance. Cancelled on shutdown by the lifespan.

    The first pass is delayed rather than run at boot: startup already competes
    for both cores with embedding warmup and index loading, and nothing here is
    urgent enough to join that queue.
    """
    import asyncio

    interval_hours = max(1, int(settings.maintenance_interval_hours or 6))
    first_delay = min(600.0, interval_hours * 3600 / 2)
    try:
        await asyncio.sleep(first_delay)
        while True:
            # to_thread: every step is blocking sqlite3 work and must not stall
            # the event loop serving SSE heartbeats.
            await asyncio.to_thread(run_scheduled_maintenance)
            await asyncio.sleep(interval_hours * 3600)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # A crashed loop would silently stop all housekeeping, so make it loud.
        logger.error("Maintenance loop stopped unexpectedly: %s", exc, exc_info=True)
