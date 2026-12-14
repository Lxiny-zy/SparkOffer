"""进行中的会话持久化 (SQLite)，服务器重启后可恢复。"""
import json
from datetime import datetime, timezone

from backend.storage.database import get_db, write_tx


def save_live_session(session_id: str, session_type: str, user_id: str, data: dict):
    # UTC-aware, so the stored value carries its own offset ("…+00:00").
    # cleanup_expired_sessions compares in UTC, and the column's
    # DEFAULT CURRENT_TIMESTAMP is UTC too — a naive local timestamp here would
    # make the two disagree by the host's UTC offset.
    now = datetime.now(timezone.utc).isoformat()
    with write_tx(get_db()) as conn:
        cursor = conn.execute(
            """INSERT INTO live_sessions (session_id, session_type, user_id, data, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET
                 data=excluded.data, updated_at=excluded.updated_at
               WHERE live_sessions.user_id = excluded.user_id
                 AND live_sessions.session_type = excluded.session_type""",
            (session_id, session_type, user_id, json.dumps(data, ensure_ascii=False), now, now),
        )
        if cursor.rowcount == 0:
            raise RuntimeError(
                f"live session ownership conflict for session_id={session_id!r}"
            )


def load_live_session(
    session_id: str, user_id: str, session_type: str | None = None
) -> dict | None:
    """Load a live session's persisted data blob.

    ``session_type`` scopes the lookup to one kind of live session. All live
    stores (drill / job_prep / resume / algorithm) share this single table keyed
    by ``session_id``, so a type-blind read lets one mode's ``get_live`` claim
    another mode's row — e.g. the drill branch of ``end_interview`` grabbing a
    ``resume`` row (which has no ``questions`` key → ``KeyError`` → HTTP 500).
    Callers that know the expected type MUST pass it so a cross-type row is never
    returned.
    """
    conn = get_db()
    if session_type is None:
        row = conn.execute(
            "SELECT data FROM live_sessions WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT data FROM live_sessions "
            "WHERE session_id = ? AND user_id = ? AND session_type = ?",
            (session_id, user_id, session_type),
        ).fetchone()
    if row:
        return json.loads(row["data"])
    return None


def delete_live_session(session_id: str, user_id: str):
    with write_tx(get_db()) as conn:
        conn.execute(
            "DELETE FROM live_sessions WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        )


def cleanup_expired_sessions(max_age_hours: int = 24) -> int:
    """Delete live sessions untouched for ``max_age_hours``; returns rows removed.

    ``julianday()`` rather than a string comparison against an isoformat cutoff:
    the column carries two shapes — ``save_live_session``'s UTC-aware ISO
    ("…T…+00:00") and the ``DEFAULT CURRENT_TIMESTAMP`` form ("… …", also UTC) —
    so a legacy/default-written row would sort against a "T" cutoff purely on the
    separator byte (" " < "T") and be expired regardless of its real age.
    julianday parses both shapes, and yields NULL for anything unparseable — an
    unreadable timestamp is then kept instead of silently deleted.

    The cutoff is UTC (no ``'localtime'``) to match both shapes. Rows written by
    the pre-UTC version of ``save_live_session`` hold a naive *local* timestamp
    and are therefore misread by the host's UTC offset; that self-corrects on
    their first re-save, and worst case an already-stale transient row expires up
    to one offset early.
    """
    with write_tx(get_db()) as conn:
        cursor = conn.execute(
            "DELETE FROM live_sessions "
            "WHERE updated_at IS NOT NULL "
            "  AND julianday(updated_at) IS NOT NULL "
            "  AND julianday(updated_at) < julianday('now', ?)",
            (f"-{int(max_age_hours)} hours",),
        )
    return max(0, cursor.rowcount)
