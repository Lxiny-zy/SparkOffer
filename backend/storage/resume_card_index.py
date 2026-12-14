"""Persistence for the per-user resume knowledge index (聚合模式).

One row per user. ``payload`` holds the last successful index and is never
cleared by a failed or interrupted rebuild, so card generation keeps working
on the previous index while a new one is being built.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from backend.storage.database import get_db, write_tx

BUILD_IDLE = "idle"
BUILD_RUNNING = "building"
BUILD_SUCCEEDED = "succeeded"
BUILD_FAILED = "failed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_dict(row) -> dict[str, Any]:
    data = dict(row)
    raw = data.pop("payload", "") or ""
    data["index"] = json.loads(raw) if raw else None
    return data


def get_index_row(user_id: str) -> dict[str, Any] | None:
    row = get_db().execute(
        "SELECT * FROM resume_card_indexes WHERE user_id = ?", (user_id,),
    ).fetchone()
    return _row_to_dict(row) if row else None


def mark_build_started(user_id: str) -> None:
    now = _now()
    with write_tx(get_db()) as conn:
        conn.execute(
            "INSERT INTO resume_card_indexes (user_id, build_status, build_error, build_started_at, updated_at) "
            "VALUES (?, ?, '', ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET build_status = excluded.build_status, "
            " build_error = '', build_started_at = excluded.build_started_at, "
            " updated_at = excluded.updated_at",
            (user_id, BUILD_RUNNING, now, now),
        )


def save_index(
    user_id: str,
    *,
    index: dict[str, Any],
    resume_sha256: str,
    resume_filename: str,
    kb_signature: str,
) -> None:
    now = _now()
    with write_tx(get_db()) as conn:
        conn.execute(
            "UPDATE resume_card_indexes SET build_status = ?, build_error = '', payload = ?, "
            " resume_sha256 = ?, resume_filename = ?, kb_signature = ?, built_at = ?, updated_at = ? "
            "WHERE user_id = ?",
            (
                BUILD_SUCCEEDED, json.dumps(index, ensure_ascii=False),
                resume_sha256, resume_filename, kb_signature, now, now, user_id,
            ),
        )


def mark_build_failed(user_id: str, message: str) -> None:
    with write_tx(get_db()) as conn:
        conn.execute(
            "UPDATE resume_card_indexes SET build_status = ?, build_error = ?, updated_at = ? "
            "WHERE user_id = ?",
            (BUILD_FAILED, message[:500], _now(), user_id),
        )


def mark_interrupted_if_running(user_id: str, message: str) -> bool:
    """Close a ``building`` row whose worker no longer exists (process restart).

    Returns True when a row was changed. The previous payload stays intact.
    """
    with write_tx(get_db()) as conn:
        cur = conn.execute(
            "UPDATE resume_card_indexes SET build_status = ?, build_error = ?, updated_at = ? "
            "WHERE user_id = ? AND build_status = ?",
            (BUILD_FAILED, message[:500], _now(), user_id, BUILD_RUNNING),
        )
    return cur.rowcount > 0
