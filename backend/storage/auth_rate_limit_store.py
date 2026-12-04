"""Durable SQLite sliding-window limits for login and registration.

This store deliberately uses a short-lived, independent SQLite connection per
operation. ``BEGIN IMMEDIATE`` serializes competing admissions across threads
and worker processes; a limiter write failure raises instead of allowing the
authentication attempt to proceed unmetered.
"""
from __future__ import annotations

import hashlib
import hmac
import sqlite3
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from time import time as _utc_epoch_now
from uuid import uuid4

from backend.config import settings
from backend.storage import database

_TABLE = "auth_rate_limit_events"
_MAX_ACTIVE_EVENTS = 100_000
_BUSY_TIMEOUT_SECONDS = 5.0
_SCHEMA_LOCK = Lock()
_SCHEMA_READY: set[str] = set()


class RateLimitStoreUnavailable(RuntimeError):
    """The durable limiter could not safely admit or record an attempt."""


class RateLimitCapacityExceeded(RuntimeError):
    """The global active-event ceiling is full; do not evict live limits."""


def _db_path() -> Path:
    """Resolve the current database path (also keeps isolated tests simple)."""
    return Path(database.DB_PATH)


def _bucket_digest(key: str) -> str:
    """Persist a keyed digest instead of plaintext email/IP bucket keys.

    The digest namespace follows ``JWT_SECRET``: rotating that secret also
    resets still-active limiter buckets (and, intentionally, invalidates JWTs).
    """
    secret = settings.jwt_secret.encode("utf-8")
    material = b"sparkoffer:auth-rate-limit:v1\0" + key.encode("utf-8")
    return hmac.new(secret, material, hashlib.sha256).hexdigest()


def _connect() -> sqlite3.Connection:
    path = _db_path()
    # Authentication should never create a fresh, empty database when the
    # initialized application database is missing or the mounted volume fails.
    conn = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=rw",
        uri=True,
        timeout=_BUSY_TIMEOUT_SECONDS,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(_BUSY_TIMEOUT_SECONDS * 1000)}")
        return conn
    except sqlite3.Error:
        conn.close()
        raise


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {_TABLE} (
            bucket_hash TEXT NOT NULL,
            event_id TEXT NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            PRIMARY KEY (bucket_hash, event_id)
        )
    """)
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_{_TABLE}_expiry ON {_TABLE}(expires_at)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_{_TABLE}_bucket_expiry "
        f"ON {_TABLE}(bucket_hash, expires_at)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS auth_rate_limit_state (
            singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
            active_events INTEGER NOT NULL CHECK (active_events >= 0)
        )
    """)
    # A missing state row indicates first creation or upgrade from the original
    # event-only schema. Recount once inside the writer transaction.
    conn.execute(f"""
        INSERT OR IGNORE INTO auth_rate_limit_state(singleton_id, active_events)
        SELECT 1, COUNT(*) FROM {_TABLE}
    """)


def _write(operation: Callable[[sqlite3.Connection, float], object]):
    conn = None
    try:
        path_key = str(_db_path().resolve())
        conn = _connect()
        # Acquire the writer reservation before reading counts. This prevents
        # two workers from both observing the same free slot and exceeding the
        # configured threshold.
        conn.execute("BEGIN IMMEDIATE")
        now = _utc_epoch_now()  # UTC epoch wall clock survives process restarts.
        with _SCHEMA_LOCK:
            schema_ready = path_key in _SCHEMA_READY
        if not schema_ready:
            _ensure_schema(conn)
        deleted = conn.execute(
            f"DELETE FROM {_TABLE} WHERE expires_at < ?", (now,),
        ).rowcount
        if deleted:
            conn.execute(
                "UPDATE auth_rate_limit_state "
                "SET active_events = MAX(0, active_events - ?)",
                (deleted,),
            )
        result = operation(conn, now)
        conn.commit()
        if not schema_ready:
            with _SCHEMA_LOCK:
                _SCHEMA_READY.add(path_key)
        return result
    except (sqlite3.Error, OSError) as exc:
        if conn is not None:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        raise RateLimitStoreUnavailable(
            "Authentication rate-limit storage is unavailable"
        ) from exc
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        raise
    finally:
        if conn is not None:
            conn.close()


def _active_count(conn: sqlite3.Connection, bucket_hash: str, now: float) -> int:
    row = conn.execute(
        f"SELECT COUNT(*) FROM {_TABLE} WHERE bucket_hash = ? AND expires_at >= ?",
        (bucket_hash, now),
    ).fetchone()
    return int(row[0])


def _require_global_capacity(conn: sqlite3.Connection, amount: int) -> None:
    row = conn.execute(
        "SELECT active_events FROM auth_rate_limit_state WHERE singleton_id = 1"
    ).fetchone()
    if row is None:
        raise RateLimitStoreUnavailable("Authentication rate-limit state is missing")
    if int(row[0]) + amount > _MAX_ACTIVE_EVENTS:
        raise RateLimitCapacityExceeded(
            "Authentication rate-limit capacity is temporarily exhausted"
        )


def check_and_record(key: str, max_attempts: int, window_seconds: float) -> bool:
    """Atomically check and count an attempt, including failed registrations."""
    if max_attempts <= 0 or window_seconds <= 0:
        return False

    bucket_hash = _bucket_digest(key)

    def operation(conn: sqlite3.Connection, now: float) -> bool:
        if _active_count(conn, bucket_hash, now) >= max_attempts:
            return False
        _require_global_capacity(conn, 1)
        conn.execute(
            f"INSERT INTO {_TABLE}(bucket_hash, event_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (bucket_hash, uuid4().hex, now, now + window_seconds),
        )
        conn.execute(
            "UPDATE auth_rate_limit_state SET active_events = active_events + 1 "
            "WHERE singleton_id = 1"
        )
        return True

    return bool(_write(operation))


def reserve_many(
    limits: list[tuple[str, int, float]],
) -> tuple[bool, str | None]:
    """Atomically reserve matching events across all buckets under one token."""
    if not limits:
        return True, None

    unique_limits: list[tuple[str, int, float]] = []
    seen_keys: set[str] = set()
    for key, max_attempts, window_seconds in limits:
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique_limits.append((key, max_attempts, window_seconds))
    if any(max_attempts <= 0 or window_seconds <= 0 for _, max_attempts, window_seconds in unique_limits):
        return False, None

    token = uuid4().hex
    digested = [
        (_bucket_digest(key), max_attempts, window_seconds)
        for key, max_attempts, window_seconds in unique_limits
    ]

    def operation(conn: sqlite3.Connection, now: float) -> tuple[bool, str | None]:
        if any(
            _active_count(conn, bucket_hash, now) >= max_attempts
            for bucket_hash, max_attempts, _window in digested
        ):
            return False, None
        _require_global_capacity(conn, len(digested))
        conn.executemany(
            f"INSERT INTO {_TABLE}(bucket_hash, event_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            [
                (bucket_hash, token, now, now + window_seconds)
                for bucket_hash, _max_attempts, window_seconds in digested
            ],
        )
        conn.execute(
            "UPDATE auth_rate_limit_state SET active_events = active_events + ? "
            "WHERE singleton_id = 1",
            (len(digested),),
        )
        return True, token

    return _write(operation)


def release_many(keys: list[str], reservation_token: str | None) -> int:
    """Release this request's events across its buckets in one transaction.

    A reservation token is scoped to the exact bucket digests supplied; it
    cannot remove attempts belonging to a concurrent login or another bucket.
    """
    if not keys or not reservation_token:
        return 0
    bucket_hashes = list(dict.fromkeys(_bucket_digest(key) for key in keys))
    placeholders = ", ".join("?" for _ in bucket_hashes)

    def operation(conn: sqlite3.Connection, _now: float) -> int:
        cursor = conn.execute(
            f"DELETE FROM {_TABLE} WHERE event_id = ? AND bucket_hash IN ({placeholders})",
            (reservation_token, *bucket_hashes),
        )
        if cursor.rowcount:
            conn.execute(
                "UPDATE auth_rate_limit_state "
                "SET active_events = MAX(0, active_events - ?) WHERE singleton_id = 1",
                (cursor.rowcount,),
            )
        return int(cursor.rowcount)

    return int(_write(operation))


def release_record(key: str, reservation_token: str | None = None) -> int:
    """Compatibility helper; token releases are always bucket-scoped and exact."""
    bucket_hash = _bucket_digest(key)

    def operation(conn: sqlite3.Connection, _now: float) -> int:
        if reservation_token is not None:
            cursor = conn.execute(
                f"DELETE FROM {_TABLE} WHERE bucket_hash = ? AND event_id = ?",
                (bucket_hash, reservation_token),
            )
        else:
            cursor = conn.execute(
                f"DELETE FROM {_TABLE} WHERE rowid = ("
                f"SELECT rowid FROM {_TABLE} WHERE bucket_hash = ? "
                "ORDER BY created_at DESC, event_id DESC LIMIT 1)",
                (bucket_hash,),
            )
        if cursor.rowcount:
            conn.execute(
                "UPDATE auth_rate_limit_state "
                "SET active_events = MAX(0, active_events - ?) WHERE singleton_id = 1",
                (cursor.rowcount,),
            )
        return int(cursor.rowcount)

    return int(_write(operation))
