"""Durable archive for weak-point evidence histories.

``profile.json`` remains the editable current-state projection. The archive is
an additive, append-only copy of evidence, reviews, lifecycle events, and
disputed-point observations; it is not part of automatic retention. The caller
must archive first and only then publish a bounded JSON projection.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from collections import Counter
from typing import Any

HISTORY_FIELDS = ("evidence", "user_reviews", "lifecycle_history")
DISPUTED_OBSERVATIONS = "disputed_point_observations"
PROFILE_HISTORY_LIMIT = 20
_TABLE = "profile_history_archive"
_BATCH_TABLE = "profile_history_archive_batches"
_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY: set[str] = set()


def _connection(*, initialize_wal: bool = False) -> sqlite3.Connection:
    # Use a short-lived connection so archive transactions do not commit or
    # roll back unrelated work on database.get_db()'s thread-local connection.
    from backend.storage import database

    database.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(database.DB_PATH), timeout=5.0)
    conn.execute("PRAGMA busy_timeout=5000")
    if initialize_wal:
        conn.execute("PRAGMA journal_mode=WAL")
    # A staged commit must reach disk before its source rows are removed from
    # JSON. This is connection-local; leave the application's default alone.
    conn.execute("PRAGMA synchronous=FULL")
    return conn


def ensure_tables() -> None:
    """Create the additive archive table and its user/point lookup index."""
    from backend.storage import database

    db_key = str(database.DB_PATH.resolve())
    if db_key in _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if db_key in _SCHEMA_READY:
            return
        conn = _connection(initialize_wal=True)
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(f"""
                    CREATE TABLE IF NOT EXISTS {_BATCH_TABLE} (
                        user_id TEXT NOT NULL,
                        batch_id TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (status IN ('staged', 'published')),
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY(user_id, batch_id)
                    )
                """)
                conn.execute(f"""
                    CREATE TABLE IF NOT EXISTS {_TABLE} (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id TEXT NOT NULL,
                        weak_point_id TEXT NOT NULL,
                        field TEXT NOT NULL CHECK (field IN (
                            'evidence', 'user_reviews', 'lifecycle_history',
                            'disputed_point_observations'
                        )),
                        logical_key TEXT NOT NULL,
                        version_key TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        batch_id TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(user_id, weak_point_id, field, logical_key, version_key, batch_id)
                    )
                """)
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{_TABLE}_user_point ON "
                    f"{_TABLE}(user_id, weak_point_id, field, id)"
                )
        finally:
            conn.close()
        _SCHEMA_READY.add(db_key)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _logical_identity(field: str, item: Any, version: str) -> str:
    """Stable event identity when present; otherwise identity is exact content.

    Training observations are fenced by operation_id. Review/lifecycle records
    have timestamps and source IDs. Their full payload is separately versioned,
    so an edited hot projection adds an archived version instead of overwriting
    the original source row.
    """
    if isinstance(item, dict):
        if field == "evidence":
            if isinstance(item.get("operation_id"), str) and item["operation_id"]:
                return "operation:" + _hash(item["operation_id"])
            stable = [item.get(key) for key in ("session_id", "observed_at", "source", "rule_version")]
            if any(value is not None for value in stable):
                return "evidence:" + _hash(_json(stable))
        elif field == "user_reviews":
            if isinstance(item.get("at"), str) and item["at"]:
                return "review:" + _hash(_json([item.get("source"), item["at"]]))
        elif field == "lifecycle_history":
            stable = [item.get(key) for key in ("event", "session_id", "at")]
            if any(value is not None for value in stable):
                return "lifecycle:" + _hash(_json(stable))
        elif field == DISPUTED_OBSERVATIONS:
            if isinstance(item.get("session_id"), str) and item["session_id"]:
                return "session:" + _hash(item["session_id"])
    return "content:" + version


def _history_lists(profile: dict):
    for point in profile.get("weak_points", []):
        if not isinstance(point, dict) or not isinstance(point.get("id"), str) or not point["id"]:
            continue
        point_id = point["id"]
        for field in HISTORY_FIELDS:
            items = point.get(field)
            if isinstance(items, list):
                yield point_id, field, items
    disputed = profile.get(DISPUTED_OBSERVATIONS)
    if isinstance(disputed, dict):
        for point_id, items in disputed.items():
            if isinstance(point_id, str) and point_id and isinstance(items, list):
                yield point_id, DISPUTED_OBSERVATIONS, items


def _iter_entries(profile: dict):
    for point_id, field, items in _history_lists(profile):
        counts: Counter[tuple[str, str]] = Counter()
        for item in items:
            payload = _json(item)
            version = _hash(payload)
            logical = _logical_identity(field, item, version)
            identity = (logical, version)
            occurrence = counts[identity]
            counts[identity] += 1
            # Preserve exact duplicates in legacy JSON even when a session or
            # operation was already recorded. Replaying a bounded projection
            # does not generate additional copies of a stored item.
            if occurrence:
                logical = f"{logical}:{occurrence}"
            yield point_id, field, logical, version, payload


def archive_profile_history(
    user_id: str, profile: dict, *, previous_batch_id: str | None = None,
) -> str | None:
    """Durably insert all source rows before any hot projection is truncated.

    The unique event+version key makes retries idempotent. Previous payloads
    remain in the table if a manually edited/updated projection changes a row.
    """
    entries = list(_iter_entries(profile))
    if not entries:
        return previous_batch_id
    ensure_tables()
    conn = _connection()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            # Only a staged generation that never reached the atomic JSON
            # publication token is discardable. The caller holds this user's
            # cross-process profile lock; all authoritative rows stay intact.
            if previous_batch_id:
                conn.execute(
                    f"""DELETE FROM {_TABLE} WHERE user_id = ? AND batch_id IN (
                        SELECT batch_id FROM {_BATCH_TABLE}
                        WHERE user_id = ? AND status = 'staged' AND batch_id <> ?
                    )""",
                    (user_id, user_id, previous_batch_id),
                )
                conn.execute(
                    f"""DELETE FROM {_BATCH_TABLE}
                        WHERE user_id = ? AND status = 'staged' AND batch_id <> ?""",
                    (user_id, previous_batch_id),
                )
            else:
                conn.execute(
                    f"""DELETE FROM {_TABLE} WHERE user_id = ? AND batch_id IN (
                        SELECT batch_id FROM {_BATCH_TABLE}
                        WHERE user_id = ? AND status = 'staged'
                    )""",
                    (user_id, user_id),
                )
                conn.execute(
                    f"DELETE FROM {_BATCH_TABLE} WHERE user_id = ? AND status = 'staged'",
                    (user_id,),
                )
            published = set(conn.execute(
                f"""SELECT entry.weak_point_id, entry.field, entry.logical_key, entry.version_key
                    FROM {_TABLE} AS entry
                    JOIN {_BATCH_TABLE} AS batch
                      ON batch.user_id = entry.user_id AND batch.batch_id = entry.batch_id
                    WHERE entry.user_id = ? AND batch.status = 'published'""",
                (user_id,),
            ))
            pending = [row for row in entries if row[:4] not in published]
            if not pending:
                return previous_batch_id

            batch_id = uuid.uuid4().hex
            conn.execute(
                f"INSERT INTO {_BATCH_TABLE}(user_id, batch_id, status) VALUES (?, ?, 'staged')",
                (user_id, batch_id),
            )
            conn.executemany(
                f"""INSERT INTO {_TABLE}
                    (user_id, weak_point_id, field, logical_key, version_key, payload, batch_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                ((user_id, *row, batch_id) for row in pending),
            )
            return batch_id
    finally:
        conn.close()


def publish_profile_history_batch(user_id: str, batch_id: str | None) -> None:
    """Finalize an archived batch after its token is in the replaced JSON file."""
    if not batch_id:
        return
    ensure_tables()
    conn = _connection()
    try:
        with conn:
            conn.execute(
                f"UPDATE {_BATCH_TABLE} SET status = 'published' "
                "WHERE user_id = ? AND batch_id = ? AND status = 'staged'",
                (user_id, batch_id),
            )
    finally:
        conn.close()


def load_profile_history(
    user_id: str, *, published_batch_id: str | None = None,
) -> dict[str, dict[str, list[Any]]]:
    """Read published history plus a batch vouched for by the JSON token.

    The token closes the crash window between atomic JSON replacement and the
    SQLite finalize write. Unpublished batches without it stay invisible.
    """
    ensure_tables()
    conn = _connection()
    try:
        if published_batch_id:
            token = conn.execute(
                f"SELECT status FROM {_BATCH_TABLE} WHERE user_id = ? AND batch_id = ?",
                (user_id, published_batch_id),
            ).fetchone()
            if token is None:
                raise ValueError("profile history archive generation is missing")
        rows = conn.execute(
            f"""SELECT entry.weak_point_id, entry.field, entry.logical_key,
                       entry.version_key, entry.payload
                FROM {_TABLE} AS entry
                JOIN {_BATCH_TABLE} AS batch
                  ON batch.user_id = entry.user_id AND batch.batch_id = entry.batch_id
                WHERE entry.user_id = ?
                  AND (batch.status = 'published' OR entry.batch_id = ?)
                ORDER BY entry.id""",
            (user_id, published_batch_id or ""),
        ).fetchall()
    finally:
        conn.close()
    result: dict[str, dict[str, list[Any]]] = {}
    seen: set[tuple[str, str, str, str]] = set()
    for point_id, field, logical_key, version_key, payload in rows:
        identity = (point_id, field, logical_key, version_key)
        if identity in seen:
            continue
        seen.add(identity)
        try:
            value = json.loads(payload)
        except (TypeError, json.JSONDecodeError):
            # Rows are written only from valid profile JSON. Do not silently
            # discard a corrupt durable row: surface it to the caller.
            raise ValueError(f"invalid archived profile history for {point_id}/{field}")
        result.setdefault(point_id, {}).setdefault(field, []).append(value)
    return result


def _merge_rows(saved: list[Any], current: list[Any]) -> list[Any]:
    if not saved:
        return list(current)
    if not current or saved[-len(current):] == current:
        # Common case: the JSON is the archive's existing hot projection.
        return list(saved)
    # Keep the largest observed multiplicity of each exact payload, without
    # coalescing distinct versions of an event. Preserve both the immutable
    # archive order and the order of newly supplied records.
    available = Counter(_json(item) for item in saved)
    merged = list(saved)
    for item in current:
        key = _json(item)
        if available[key]:
            available[key] -= 1
        else:
            merged.append(item)
    return merged


def merge_profile_history(profile: dict, archived: dict[str, dict[str, list[Any]]]) -> dict:
    """Merge current JSON arrays with archive rows by stable event+version.

    The archived versions are ordered first. Any item edited or newly added in
    the JSON projection is appended unless the exact event version is already
    archived. Thus a manual edit never erases its prior archived source.
    """
    for point in profile.get("weak_points", []):
        if not isinstance(point, dict) or not isinstance(point.get("id"), str):
            continue
        point_archive = archived.get(point["id"], {})
        for field in HISTORY_FIELDS:
            saved = point_archive.get(field, [])
            current = point.get(field, [])
            if saved:
                point[field] = _merge_rows(saved, current if isinstance(current, list) else [])

    disputed = profile.get(DISPUTED_OBSERVATIONS, {})
    if not isinstance(disputed, dict):
        disputed = {}
    has_archived_disputes = False
    for point_id, fields in archived.items():
        saved = fields.get(DISPUTED_OBSERVATIONS)
        if saved:
            has_archived_disputes = True
            current = disputed.get(point_id, [])
            disputed[point_id] = _merge_rows(saved, current if isinstance(current, list) else [])
    if disputed or has_archived_disputes or DISPUTED_OBSERVATIONS in profile:
        profile[DISPUTED_OBSERVATIONS] = disputed
    return profile


def has_uncompacted_history(profile: dict, *, limit: int = PROFILE_HISTORY_LIMIT) -> bool:
    """Return True if any weak-point history array exceeds the hot JSON window."""
    points = profile.get("weak_points")
    if isinstance(points, list):
        for point in points:
            if not isinstance(point, dict):
                continue
            for field in HISTORY_FIELDS:
                items = point.get(field)
                if isinstance(items, list) and len(items) > limit:
                    return True
    disputed = profile.get(DISPUTED_OBSERVATIONS)
    if isinstance(disputed, dict):
        for items in disputed.values():
            if isinstance(items, list) and len(items) > limit:
                return True
    return False


def compact_profile_history(profile: dict, *, limit: int = PROFILE_HISTORY_LIMIT) -> dict:
    """Build the JSON write projection without serializing the cold history."""
    def recent(items):
        return items[-limit:] if limit else []

    compact = dict(profile)
    points = profile.get("weak_points")
    if isinstance(points, list):
        compact["weak_points"] = [
            {field: recent(value) if field in HISTORY_FIELDS and isinstance(value, list) else value
             for field, value in point.items()}
            if isinstance(point, dict) and isinstance(point.get("id"), str) and point["id"] else point
            for point in points
        ]
    disputed = profile.get(DISPUTED_OBSERVATIONS)
    if isinstance(disputed, dict):
        compact[DISPUTED_OBSERVATIONS] = {
            point_id: recent(items) if isinstance(point_id, str) and point_id and isinstance(items, list) else items
            for point_id, items in disputed.items()
        }
    return compact

