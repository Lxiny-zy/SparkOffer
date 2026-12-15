"""Scheduled SQLite housekeeping — retention, WAL truncation, orphan pruning.

Motivation: on a small single-box deployment the database only ever grows. Three
separate leaks compound:

  1. **Telemetry tables** (``rag_metrics``, ``audit_logs``) and the two
     idempotency ledgers are append-only with no expiry.
  2. **WAL growth.** A long-running process with ``journal_mode=WAL`` never
     truncates the -wal file on its own; it can sit at hundreds of MB. Nothing in
     this codebase ever issued ``wal_checkpoint``.
  3. **LangGraph checkpoints.** A deleted session can leave an orphaned
     thread. An existing but completed or idle interview is NOT an orphan:
     it can be re-evaluated or resumed, so only redundant snapshots are trimmed.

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

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from backend.config import settings
from backend.storage.database import get_db, write_tx
from backend.utils import request_context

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

_TERMINAL_AI_RUN_STATUSES = ("succeeded", "failed", "interrupted", "deleted")
_PRUNABLE_AI_RUN_STATUSES = ("failed", "interrupted", "deleted")
_TERMINAL_AI_RUN_RETENTION_DAYS = 30
_ASSISTANT_TURN_RETENTION_DAYS = 30
_ASSISTANT_MIN_RECENT_TURNS = 10

# An orphaned checkpoint is only deleted after it has been *observed* orphaned
# for this long. Session rows are written before the first graph invoke, so the
# real race window is sub-second; this grace period means even an unforeseen
# ordering change cannot cost a live interview its state.
_ORPHAN_GRACE_SECONDS = 24 * 3600

# Per pass: cursor-scan only narrow primary keys, and bound the amount of
# graph history inspected/deleted. A small database usually finishes in one pass.
_RESUME_PAGE = 64
_RESUME_PLAN_LIMIT = 4
_RESUME_ROW_LIMIT = 64
_resume_sweep_lock = threading.Lock()


@dataclass
class MaintenanceReport:
    """What one maintenance pass actually did. Returned to the admin endpoint."""

    started_at: float
    duration_ms: float = 0.0
    deleted_rows: dict[str, int] = field(default_factory=dict)
    wal_truncated: dict[str, bool] = field(default_factory=dict)
    checkpoints_pruned: int = 0
    orphans_watched: int = 0
    resume_compaction_keys_examined: int = 0
    resume_candidates_planned: int = 0
    resume_threads_compacted: int = 0
    resume_snapshots_removed: int = 0
    resume_writes_removed: int = 0
    live_sessions_cleaned: int = 0
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "started_at": self.started_at,
            "started_at_iso": datetime.fromtimestamp(
                self.started_at, tz=timezone.utc
            ).isoformat(timespec="milliseconds"),
            "duration_ms": round(self.duration_ms, 1),
            "deleted_rows": self.deleted_rows,
            "deleted_total": sum(self.deleted_rows.values()),
            "wal_truncated": self.wal_truncated,
            "checkpoints_pruned": self.checkpoints_pruned,
            "orphans_watched": self.orphans_watched,
            "resume_compaction_keys_examined": self.resume_compaction_keys_examined,
            "resume_candidates_planned": self.resume_candidates_planned,
            "resume_threads_compacted": self.resume_threads_compacted,
            "resume_snapshots_removed": self.resume_snapshots_removed,
            "resume_writes_removed": self.resume_writes_removed,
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
    """Maintenance bookkeeping, not user history. Called from init_all_tables."""
    with write_tx(get_db()) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS checkpoint_orphan_watch (
                thread_id     TEXT PRIMARY KEY,
                first_seen_at REAL NOT NULL
            )
            """
        )
        conn.execute("CREATE TABLE IF NOT EXISTS checkpoint_compaction_cursor ("
                     "id INTEGER PRIMARY KEY CHECK(id = 1), after_id TEXT NOT NULL)")


# ── Retention ──


def _prune_ai_runs_and_events(conn: sqlite3.Connection, deleted: dict[str, int]) -> None:
    """Prune old ai_run_events for terminal runs and old failed/interrupted/deleted ai_runs."""
    if not _table_exists(conn, "ai_runs"):
        return
    event_days_raw = getattr(settings, "retention_days_idempotency", None)
    event_days = 14 if event_days_raw is None else int(event_days_raw)
    if event_days > 0 and _table_exists(conn, "ai_run_events"):
        try:
            with write_tx(conn):
                cursor = conn.execute(
                    """
                    DELETE FROM ai_run_events
                    WHERE created_at IS NOT NULL
                      AND julianday(created_at) IS NOT NULL
                      AND julianday(created_at) < julianday('now', ?)
                      AND EXISTS (
                          SELECT 1 FROM ai_runs AS r
                          WHERE r.run_id = ai_run_events.run_id
                            AND r.status IN ('succeeded', 'failed', 'interrupted', 'deleted')
                            AND COALESCE(r.updated_at, r.created_at) IS NOT NULL
                            AND julianday(COALESCE(r.updated_at, r.created_at)) IS NOT NULL
                            AND julianday(COALESCE(r.updated_at, r.created_at)) < julianday('now', ?)
                      )
                    """,
                    (f"-{event_days} days", f"-{event_days} days"),
                )
            if cursor.rowcount and cursor.rowcount > 0:
                deleted["ai_run_events"] = deleted.get("ai_run_events", 0) + cursor.rowcount
        except sqlite3.Error as exc:
            logger.warning("Retention sweep failed for ai_run_events: %s", exc)

    pending_resume_guard = ""
    if _table_exists(conn, "sessions"):
        pending_resume_guard = (
            " AND NOT EXISTS ("
            "SELECT 1 FROM sessions AS s "
            "WHERE s.user_id = ai_runs.user_id "
            "  AND s.session_id = ai_runs.session_id "
            "  AND s.mode = 'resume' "
            "  AND json_extract(COALESCE(NULLIF(s.meta, ''), '{}'), '$.initialization_status') = 'pending'"
            ")"
        )
    try:
        with write_tx(conn):
            expired_runs = [
                str(row[0])
                for row in conn.execute(
                    f"""
                    SELECT run_id FROM ai_runs
                    WHERE status IN ('failed', 'interrupted', 'deleted')
                      AND COALESCE(updated_at, created_at) IS NOT NULL
                      AND julianday(COALESCE(updated_at, created_at)) IS NOT NULL
                      AND julianday(COALESCE(updated_at, created_at)) < julianday('now', ?)
                      {pending_resume_guard}
                    """,
                    (f"-{_TERMINAL_AI_RUN_RETENTION_DAYS} days",),
                ).fetchall()
            ]
            if expired_runs:
                placeholders = ",".join("?" for _ in expired_runs)
                if _table_exists(conn, "ai_run_events"):
                    ev_cur = conn.execute(
                        f"DELETE FROM ai_run_events WHERE run_id IN ({placeholders})",
                        expired_runs,
                    )
                    if ev_cur.rowcount and ev_cur.rowcount > 0:
                        deleted["ai_run_events"] = (
                            deleted.get("ai_run_events", 0) + ev_cur.rowcount
                        )
                run_cur = conn.execute(
                    f"DELETE FROM ai_runs WHERE run_id IN ({placeholders})",
                    expired_runs,
                )
                if run_cur.rowcount and run_cur.rowcount > 0:
                    deleted["ai_runs"] = deleted.get("ai_runs", 0) + run_cur.rowcount
    except sqlite3.Error as exc:
        logger.warning("Retention sweep failed for ai_runs: %s", exc)


def _prune_assistant_turns_and_steps(
    conn: sqlite3.Connection, deleted: dict[str, int],
) -> None:
    """Prune old non-running assistant turns/steps while keeping >= 10 recent turns per user."""
    if not _table_exists(conn, "assistant_turns"):
        return
    try:
        with write_tx(conn):
            expired_turns = [
                str(row[0])
                for row in conn.execute(
                    """
                    WITH ranked AS (
                        SELECT turn_id,
                               ROW_NUMBER() OVER (
                                   PARTITION BY user_id
                                   ORDER BY created_at DESC, rowid DESC
                               ) AS rn
                        FROM assistant_turns
                    )
                    SELECT t.turn_id
                    FROM assistant_turns AS t
                    JOIN ranked AS r ON r.turn_id = t.turn_id
                    WHERE t.status <> 'running'
                      AND r.rn > ?
                      AND COALESCE(t.finished_at, t.created_at) IS NOT NULL
                      AND julianday(COALESCE(t.finished_at, t.created_at)) IS NOT NULL
                      AND julianday(COALESCE(t.finished_at, t.created_at)) < julianday('now', ?)
                    """,
                    (_ASSISTANT_MIN_RECENT_TURNS, f"-{_ASSISTANT_TURN_RETENTION_DAYS} days"),
                ).fetchall()
            ]
            if expired_turns:
                placeholders = ",".join("?" for _ in expired_turns)
                if _table_exists(conn, "assistant_steps"):
                    step_cur = conn.execute(
                        f"DELETE FROM assistant_steps WHERE turn_id IN ({placeholders})",
                        expired_turns,
                    )
                    if step_cur.rowcount and step_cur.rowcount > 0:
                        deleted["assistant_steps"] = (
                            deleted.get("assistant_steps", 0) + step_cur.rowcount
                        )
                turn_cur = conn.execute(
                    f"DELETE FROM assistant_turns WHERE turn_id IN ({placeholders})",
                    expired_turns,
                )
                if turn_cur.rowcount and turn_cur.rowcount > 0:
                    deleted["assistant_turns"] = (
                        deleted.get("assistant_turns", 0) + turn_cur.rowcount
                    )
    except sqlite3.Error as exc:
        logger.warning("Retention sweep failed for assistant_turns: %s", exc)


def run_retention() -> dict[str, int]:
    """Expire telemetry rows past their configured age. ``0 days`` = keep forever."""
    conn = get_db()
    deleted: dict[str, int] = {}
    for table, column, setting_name in _RETENTION_TABLES:
        days = int(getattr(settings, setting_name, 0) or 0)
        if days <= 0 or not _table_exists(conn, table):
            continue
        try:
            with write_tx(conn):
                cursor = conn.execute(
                    f"DELETE FROM {table} "
                    f"WHERE {column} IS NOT NULL "
                    f"  AND julianday({column}) IS NOT NULL "
                    f"  AND julianday({column}) < julianday('now', ?)",
                    (f"-{days} days",),
                )
        except sqlite3.Error as exc:
            logger.warning("Retention sweep failed for %s: %s", table, exc)
            continue
        if cursor.rowcount and cursor.rowcount > 0:
            deleted[table] = cursor.rowcount
    _prune_ai_runs_and_events(conn, deleted)
    _prune_assistant_turns_and_steps(conn, deleted)
    if _table_exists(conn, "pending_memory_sync"):
        cutoff_ts = time.time() - 30 * 86400
        try:
            with write_tx(conn):
                cursor = conn.execute(
                    "DELETE FROM pending_memory_sync "
                    "WHERE status = 'failed' AND updated_at < ?",
                    (cutoff_ts,),
                )
            if cursor.rowcount and cursor.rowcount > 0:
                deleted["pending_memory_sync"] = cursor.rowcount
        except sqlite3.Error as exc:
            logger.warning("Retention sweep failed for pending_memory_sync: %s", exc)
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


def _checkpoint_thread_ids(db_path: Path) -> set[str] | None:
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
        return None
    finally:
        conn.close()


def prune_orphan_checkpoints(report: MaintenanceReport) -> None:
    """Delete checkpoint state whose session row no longer exists.

    Two-pass with a grace period: a thread is recorded on first sighting and only
    deleted if it is *still* orphaned a day later.
    """
    checkpoint_path = settings.checkpoint_db_path
    thread_ids = _checkpoint_thread_ids(checkpoint_path)
    if thread_ids is None:
        # Read error on checkpoints.db — never clear existing watch markers, or
        # the grace-period timer would reset on every transient busy/I/O error.
        report.skipped.append(
            "checkpoint_orphan_prune: could not read checkpoint database"
        )
        return
    conn = get_db()
    if not thread_ids:
        # Nothing to watch — clear stale markers so the table cannot grow after a
        # checkpoint database reset.
        with write_tx(conn):
            conn.execute("DELETE FROM checkpoint_orphan_watch")
        return

    session_count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    user_count = (
        conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if _table_exists(conn, "users")
        else 0
    )
    if not session_count and not user_count:
        # Both sessions and users are empty beside a populated checkpoint DB:
        # the two files are out of sync (restored backup, wiped DB, wrong volume).
        # Mass-deleting here would be the worst move. When users > 0, registered
        # users legitimately deleted their sessions, so normal grace-period
        # watching/pruning applies.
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
    new_orphans = [tid for tid in sorted(orphans) if tid not in watched]
    due_to_prune = [
        tid for tid in sorted(orphans)
        if tid in watched and now - watched[tid] >= _ORPHAN_GRACE_SECONDS
    ]

    # Commit watch-list updates on interviews.db BEFORE touching checkpoints.db
    # so we never hold interviews.db's writer lock across cross-DB checkpoint I/O.
    if stale_markers or new_orphans:
        with write_tx(conn):
            for thread_id in stale_markers:
                conn.execute(
                    "DELETE FROM checkpoint_orphan_watch WHERE thread_id = ?",
                    (thread_id,),
                )
            for thread_id in new_orphans:
                conn.execute(
                    "INSERT OR REPLACE INTO checkpoint_orphan_watch "
                    "(thread_id, first_seen_at) VALUES (?, ?)",
                    (thread_id, now),
                )

    from backend.graphs.checkpointer import delete_thread_checkpoints

    pruned_ids: list[str] = []
    for thread_id in due_to_prune:
        try:
            delete_thread_checkpoints(thread_id)
        except Exception as exc:
            report.errors.append(f"checkpoint prune {thread_id}: {exc}")
            continue
        pruned_ids.append(thread_id)

    if pruned_ids:
        with write_tx(conn):
            for thread_id in pruned_ids:
                conn.execute(
                    "DELETE FROM checkpoint_orphan_watch WHERE thread_id = ?",
                    (thread_id,),
                )

    pruned = len(pruned_ids)
    report.checkpoints_pruned = pruned
    report.orphans_watched = len(orphans) - pruned


# ── Compact derived state belonging to EXISTING resume sessions ──


def _resume_candidate(conn, sid, cutoffs):
    # Don't load reports or arbitrary large blobs while searching. A fresh
    # activity sample matters even when the user has not yet submitted a turn.
    return conn.execute("""
        WITH candidate AS (
            SELECT session_id, user_id, meta, transcript, updated_at,
                   (review IS NOT NULL AND review != '') AS completed,
                   CASE WHEN review IS NOT NULL AND review != '' THEN :done ELSE :idle END AS cutoff
              FROM sessions WHERE session_id=:sid AND mode='resume'
               AND typeof(user_id)='text' AND length(trim(user_id))>0
               AND (review IS NULL OR review='' OR (typeof(review)='text' AND length(trim(review))>0))
               AND length(CAST(transcript AS BLOB)) BETWEEN 1 AND 2097152
               AND length(CAST(meta AS BLOB)) BETWEEN 1 AND 1048576
        )
        SELECT user_id, meta, transcript, updated_at, completed FROM candidate c
         WHERE julianday(updated_at) < julianday(c.cutoff, 'unixepoch')
           AND NOT EXISTS (SELECT 1 FROM live_sessions l WHERE l.session_id=c.session_id
             AND (l.user_id IS NOT c.user_id OR l.session_type IS NOT 'resume'
                  OR julianday(l.updated_at) IS NULL OR julianday(l.updated_at) >= julianday(c.cutoff, 'unixepoch')))
           AND NOT EXISTS (SELECT 1 FROM learning_activity a WHERE a.session_id=c.session_id
             AND a.phase='training' AND a.bucket >= CAST(c.cutoff/15 AS INTEGER) AND a.active_ms>0)
    """, {**cutoffs, "sid": sid}).fetchone()


def _settled_resume_transcript(row):
    _, raw_meta, raw_transcript, _, done = row
    try:
        meta = json.loads(raw_meta)
        transcript = json.loads(raw_transcript)
        if (not isinstance(meta, dict) or meta.get("initialization_status") != "ready"
                or not isinstance(transcript, list) or not transcript):
            return None
        if done:
            # A non-empty placeholder is not evidence that side effects finished.
            datetime.fromisoformat(meta.get("synced_at") or "")
        elif meta.get("synced_at") is not None or meta.get("sync_steps"):
            return None  # includes partially synced pre-marker legacy sessions
    except (TypeError, ValueError, RecursionError):
        return None
    if any(meta.get(key) is not None for key in (
        "sync_pending_at", "sync_claim_token", "sync_claimed_at", "evaluation_claim_token",
        "evaluation_claimed_at", "resume_turn_claim_token", "resume_turn_claimed_at",
    )):
        return None
    return transcript


@contextmanager
def _resume_publish_guard(conn, sid, cutoffs, expected):
    # Only after graph planning. Lock order: main DB → checkpoint DB. No
    # graph deserialization under the application's writer lock.
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield _resume_candidate(conn, sid, cutoffs) == expected
    finally:
        conn.rollback()


def compact_resume_history(report: MaintenanceReport) -> None:
    """Round-robin over existing sessions; never change their contents/last activity."""
    from backend.storage import database
    from backend.storage.checkpoint_retention import compact_resume_checkpoints

    now = time.time()
    cutoffs = {key: now - days * 86400 if days else None for key, days in (
        ("done", settings.checkpoint_completed_after_days), ("idle", settings.checkpoint_idle_after_days))}
    if not any(v is not None for v in cutoffs.values()) or not settings.checkpoint_db_path.is_file():
        return
    if not _resume_sweep_lock.acquire(blocking=False):
        report.skipped.append("resume_compaction_already_running")
        return
    try:
        # Isolate BEGIN/ROLLBACK from the normal thread-local unit of work.
        uri = Path(database.DB_PATH).resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.1, isolation_level=None)) as conn:
            prior = conn.execute("SELECT after_id FROM checkpoint_compaction_cursor WHERE id=1").fetchone()
            after = prior[0] if prior else ""
            page = conn.execute("SELECT session_id,mode FROM sessions WHERE session_id>? "
                                "ORDER BY session_id LIMIT ?", (after, _RESUME_PAGE)).fetchall()
            cursor = ""
            for sid, mode in page:
                cursor = sid
                report.resume_compaction_keys_examined += 1
                row = _resume_candidate(conn, sid, cutoffs) if mode == "resume" else None
                if row is not None:
                    transcript = _settled_resume_transcript(row)
                    if transcript is None:
                        continue
                    report.resume_candidates_planned += 1
                    try:
                        removed, writes = compact_resume_checkpoints(
                            settings.checkpoint_db_path, sid, completed=bool(row[-1]), transcript=transcript,
                            max_delete=_RESUME_ROW_LIMIT - report.resume_snapshots_removed,
                            publish_guard=partial(_resume_publish_guard, conn, sid, cutoffs, row),
                        )
                    except sqlite3.Error as exc:
                        # A single busy/corrupt thread must not strand the cursor
                        # on that candidate and starve every following session.
                        if (getattr(exc, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                            report.skipped.append("resume_compaction_database_busy")
                        else:
                            report.errors.append(f"resume_compaction: {type(exc).__name__}")
                        removed, writes = 0, 0
                    report.resume_threads_compacted += int(removed > 0)
                    report.resume_snapshots_removed += removed
                    report.resume_writes_removed += writes
                if report.resume_candidates_planned >= _RESUME_PLAN_LIMIT or report.resume_snapshots_removed >= _RESUME_ROW_LIMIT:
                    break
            else:
                if len(page) < _RESUME_PAGE:
                    cursor = ""  # next pass starts a new sweep, including previously busy sessions
            if cursor != after:
                conn.execute("INSERT INTO checkpoint_compaction_cursor VALUES (1, ?) "
                             "ON CONFLICT(id) DO UPDATE SET after_id=excluded.after_id", (cursor,))
    finally:
        _resume_sweep_lock.release()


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
        "assistant_actions", "knowledge_cards", "resume_card_indexes",
        "favorites", "algorithm_cards", "job_targets", "training_plans", "training_tasks",
        "memory_vectors", "question_embeddings",
        "rag_metrics", "rag_eval_runs", "audit_logs",
        "llm_usage", "llm_attempts", "ai_runs", "ai_run_events",
        "assistant_turns", "assistant_steps",
        "auth_rate_limit_events", "profile_history_archive",
        "pending_memory_sync", "pending_index_rebuilds", "index_build_logs",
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


def _vacuum_sqlite_file(path: Path) -> tuple[int, int, float]:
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
    return before, after, elapsed_ms


def vacuum_checkpoint_db() -> dict:
    """Full ``VACUUM`` on LangGraph ``checkpoints.db`` when present."""
    cp_path = settings.checkpoint_db_path
    if not cp_path.is_file():
        return {
            "ok": True,
            "before_bytes": 0,
            "after_bytes": 0,
            "reclaimed_bytes": 0,
            "duration_ms": 0.0,
        }
    before, after, elapsed_ms = _vacuum_sqlite_file(cp_path)
    return {
        "ok": True,
        "before_bytes": before,
        "after_bytes": after,
        "reclaimed_bytes": max(0, before - after),
        "duration_ms": round(elapsed_ms, 1),
    }


def vacuum_main_db(*, include_checkpoints: bool = True) -> dict:
    """Full ``VACUUM`` — explicit admin action only.

    Takes an exclusive lock and needs free disk roughly equal to the database
    size, which is why it is never on the scheduled path. Uses a private
    connection because VACUUM cannot run inside a transaction and the shared
    thread-local connection may hold one open. Also vacuums ``checkpoints.db``
    when present so diagnostics maintenance reclaims checkpoint space too.
    """
    before, after, elapsed_ms = _vacuum_sqlite_file(settings.db_path)
    cp_result = (
        vacuum_checkpoint_db()
        if include_checkpoints
        else {"before_bytes": 0, "after_bytes": 0, "reclaimed_bytes": 0, "duration_ms": 0.0}
    )
    return {
        "ok": True,
        "before_bytes": before,
        "after_bytes": after,
        "reclaimed_bytes": max(0, before - after) + cp_result["reclaimed_bytes"],
        "main_reclaimed_bytes": max(0, before - after),
        "checkpoints_before_bytes": cp_result["before_bytes"],
        "checkpoints_after_bytes": cp_result["after_bytes"],
        "checkpoints_reclaimed_bytes": cp_result["reclaimed_bytes"],
        "duration_ms": round(elapsed_ms + cp_result["duration_ms"], 1),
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

    try:
        compact_resume_history(report)
    except sqlite3.OperationalError as exc:
        if ((getattr(exc, "sqlite_errorcode", 0) or 0) & 255) in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        ):
            report.skipped.append("resume_compaction_database_busy")
        else:
            report.errors.append(f"resume_compaction: {exc}")
            logger.warning("Resume checkpoint compaction failed: %s", exc)
    except Exception as exc:
        report.errors.append(f"resume_compaction: {type(exc).__name__}")
        logger.exception("Resume checkpoint compaction failed")

    # WAL truncation last; free main-file pages are reusable, not necessarily
    # returned to the OS (do not VACUUM automatically).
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
    outer_tokens = request_context.bind(
        request_id=request_context.get_request_id() or request_context.new_request_id(),
        route="",
        stage="bg:maintenance",
    )
    try:
        await asyncio.sleep(first_delay)
        while True:
            pass_tokens = request_context.bind(
                request_id=request_context.new_request_id(),
                route="",
                stage="bg:maintenance",
            )
            try:
                # to_thread: every step is blocking sqlite3 work and must not stall
                # the event loop serving SSE heartbeats.
                await asyncio.to_thread(run_scheduled_maintenance)
            finally:
                request_context.unbind(pass_tokens)
            await asyncio.sleep(interval_hours * 3600)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # A crashed loop would silently stop all housekeeping, so make it loud.
        logger.error("Maintenance loop stopped unexpectedly: %s", exc, exc_info=True)
    finally:
        request_context.unbind(outer_tokens)
