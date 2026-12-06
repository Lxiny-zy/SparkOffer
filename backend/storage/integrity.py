"""Referential-integrity checks for the SQLite storage layer.

SQLite foreign keys are not present in the legacy schema, so the application
must detect broken ownership edges before a PostgreSQL migration (and before a
dangerous cleanup).  This module deliberately reports corruption but never
deletes rows automatically.
"""
from __future__ import annotations

import sqlite3
import base64
import json
from datetime import datetime
from typing import Any


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


# These are real ownership edges.  Favorites and memory_vectors are excluded:
# both intentionally retain snapshots/long-term memories after a source
# interview is deleted.  Algorithm solver sessions live only in live_sessions
# (and algorithm_cards when saved), never in sessions.
_RELATION_CHECKS: tuple[tuple[str, str, str, str, str | None, str | None], ...] = (
    (
        "live_sessions", "session_id", "sessions", "session_id",
        "user_id", "COALESCE(c.session_type, '') <> 'algorithm'",
    ),
    ("rag_metrics", "session_id", "sessions", "session_id", "user_id", None),
    ("qa_messages", "session_id", "qa_sessions", "id", "user_id", None),
    ("qa_ingest_requests", "session_id", "qa_sessions", "id", "user_id", None),
    ("assistant_steps", "turn_id", "assistant_turns", "turn_id", None, None),
    ("ai_run_events", "run_id", "ai_runs", "run_id", None, None),
)

_USER_SCOPED_TABLES = (
    "sessions",
    "favorites",
    "algorithm_cards",
    "live_sessions",
    "assistant_actions",
    "assistant_chats",
    "assistant_turns",
    "ai_runs",
    "job_targets",
    "training_plans",
    "training_tasks",
    "memory_vectors",
    "question_embeddings",
    "qa_sessions",
    "qa_messages",
    "qa_ingest_requests",
    "rag_metrics",
    "rag_eval_runs",
    "rag_eval_start_requests",
    "knowledge_cards",
    "pending_index_rebuilds",
    "resume_card_indexes",
    "profile_history_archive",
    "profile_history_archive_batches",
)

_PRIMARY_KEY_FALLBACKS = {
    "sessions": ("session_id",),
    "live_sessions": ("session_id",),
    "assistant_actions": ("action_id",),
    "assistant_turns": ("turn_id",),
    "assistant_steps": ("turn_id", "step_index"),
    "ai_runs": ("run_id",),
    "ai_run_events": ("id",),
    "job_targets": ("id",),
    "training_plans": ("id",),
    "training_tasks": ("id",),
    "qa_sessions": ("id",),
    "qa_messages": ("id",),
    "qa_ingest_requests": ("user_id", "session_id", "idempotency_key"),
    "pending_index_rebuilds": ("user_id", "topic"),
    "resume_card_indexes": ("user_id",),
}


def find_orphans(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return counts of broken ownership edges without changing the database."""
    findings: list[dict[str, Any]] = []
    existing_tables = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    for child, child_key, parent, parent_key, owner, child_filter in _RELATION_CHECKS:
        # Older databases may predate one of the optional feature tables. The
        # checker is also used before application startup creates new tables, so
        # absence means "not applicable", not an integrity failure.
        if child not in existing_tables or parent not in existing_tables:
            continue
        child_q = _quote_identifier(child)
        parent_q = _quote_identifier(parent)
        key_q = _quote_identifier(child_key)
        parent_key_q = _quote_identifier(parent_key)
        join_sql = f"c.{key_q} = p.{parent_key_q}"
        if owner:
            owner_q = _quote_identifier(owner)
            join_sql += f" AND c.{owner_q} = p.{owner_q}"
        where_sql = f"p.{parent_key_q} IS NULL"
        if child_filter:
            where_sql += f" AND ({child_filter})"
        count = conn.execute(
            f"SELECT COUNT(*) FROM {child_q} AS c "
            f"LEFT JOIN {parent_q} AS p ON {join_sql} "
            f"WHERE {where_sql}"
        ).fetchone()[0]
        if count:
            findings.append({
                "kind": "missing_parent",
                "child": child,
                "parent": parent,
                "count": int(count),
            })

    users_q = _quote_identifier("users")
    for table in _USER_SCOPED_TABLES:
        if table not in existing_tables or "users" not in existing_tables:
            continue
        table_q = _quote_identifier(table)
        count = conn.execute(
            f"SELECT COUNT(*) FROM {table_q} AS child "
            f"LEFT JOIN {users_q} AS owner ON child.user_id = owner.id "
            "WHERE child.user_id IS NOT NULL "
            "AND child.user_id <> '' AND owner.id IS NULL"
        ).fetchone()[0]
        if count:
            findings.append({
                "kind": "missing_user",
                "child": table,
                "parent": "users",
                "count": int(count),
            })

    return findings


def ensure_quarantine_table(conn: sqlite3.Connection) -> None:
    """Create the recoverable orphan quarantine table if it is absent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS integrity_quarantine (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_table TEXT NOT NULL,
            source_key TEXT NOT NULL,
            reason TEXT NOT NULL,
            payload TEXT NOT NULL,
            quarantined_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (source_table, source_key, reason)
        )
        """
    )


def _json_safe(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"__base64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (datetime,)):
        return value.isoformat()
    return value


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(row[1]) for row in conn.execute(
        f"PRAGMA table_info({_quote_identifier(table)})"
    )]


def _row_key_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    info = conn.execute(f"PRAGMA table_info({_quote_identifier(table)})").fetchall()
    primary = [str(row[1]) for row in sorted(info, key=lambda item: item[5]) if row[5]]
    return primary or list(_PRIMARY_KEY_FALLBACKS.get(table, ())) or _table_columns(conn, table)


def _row_key(conn: sqlite3.Connection, table: str, row: sqlite3.Row) -> str:
    columns = _row_key_columns(conn, table)
    names = _table_columns(conn, table)
    values = dict(zip(names, row)) if not hasattr(row, "keys") else row
    return "|".join(str(values[column]) for column in columns if column in names)


def _row_payload(conn: sqlite3.Connection, table: str, row: sqlite3.Row) -> dict[str, Any]:
    names = _table_columns(conn, table)
    return dict(row) if hasattr(row, "keys") else dict(zip(names, row))


def collect_orphan_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return concrete orphan rows and reasons for an operator repair run."""
    existing_tables = {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    rows: list[dict[str, Any]] = []

    def add(table: str, row: sqlite3.Row, reason: str) -> None:
        raw_payload = _row_payload(conn, table, row)
        key_columns = _row_key_columns(conn, table)
        rows.append({
            "table": table,
            "source_key": _row_key(conn, table, row),
            "reason": reason,
            "payload": _json_safe(raw_payload),
            "_delete_values": [raw_payload.get(column) for column in key_columns],
        })

    for child, child_key, parent, parent_key, owner, child_filter in _RELATION_CHECKS:
        if child not in existing_tables or parent not in existing_tables:
            continue
        child_q = _quote_identifier(child)
        parent_q = _quote_identifier(parent)
        key_q = _quote_identifier(child_key)
        parent_key_q = _quote_identifier(parent_key)
        join_sql = f"c.{key_q} = p.{parent_key_q}"
        if owner:
            owner_q = _quote_identifier(owner)
            join_sql += f" AND c.{owner_q} = p.{owner_q}"
        where_sql = f"p.{parent_key_q} IS NULL"
        if child_filter:
            where_sql += f" AND ({child_filter})"
        for row in conn.execute(
            f"SELECT c.* FROM {child_q} AS c LEFT JOIN {parent_q} AS p "
            f"ON {join_sql} WHERE {where_sql}"
        ):
            add(child, row, f"missing_parent:{parent}")

    if "users" in existing_tables:
        users_q = _quote_identifier("users")
        for table in _USER_SCOPED_TABLES:
            if table not in existing_tables:
                continue
            table_q = _quote_identifier(table)
            for row in conn.execute(
                f"SELECT child.* FROM {table_q} AS child LEFT JOIN {users_q} AS owner "
                "ON child.user_id = owner.id WHERE child.user_id IS NOT NULL "
                "AND child.user_id <> '' AND owner.id IS NULL"
            ):
                add(table, row, "missing_user:users")
    return rows


def quarantine_orphans(
    conn: sqlite3.Connection,
    *,
    apply: bool = False,
) -> dict[str, Any]:
    """Preview or atomically quarantine concrete orphan rows.

    ``apply=False`` never changes business data.  With ``apply=True`` every
    affected row is copied as JSON (including binary values) before deletion;
    any failure rolls back both the copy and deletion.
    """
    candidates = collect_orphan_rows(conn)
    result: dict[str, Any] = {
        "candidates": len(candidates),
        "by_table": {},
        "applied": bool(apply),
    }
    for item in candidates:
        table = item["table"]
        result["by_table"][table] = result["by_table"].get(table, 0) + 1
    if not apply or not candidates:
        return result

    if conn.in_transaction:
        conn.rollback()
    ensure_quarantine_table(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for item in candidates:
            conn.execute(
                "INSERT OR IGNORE INTO integrity_quarantine "
                "(source_table, source_key, reason, payload) VALUES (?, ?, ?, ?)",
                (
                    item["table"], item["source_key"], item["reason"],
                    json.dumps(item["payload"], ensure_ascii=False, sort_keys=True),
                ),
            )
        # Delete each physical row once even when it has multiple findings.
        seen: set[tuple[str, str]] = set()
        for item in candidates:
            identity = (item["table"], item["source_key"])
            if identity in seen:
                continue
            seen.add(identity)
            table = item["table"]
            columns = _row_key_columns(conn, table)
            predicates: list[str] = []
            values: list[Any] = []
            for column, value in zip(columns, item["_delete_values"]):
                if value is None:
                    predicates.append(f"{_quote_identifier(column)} IS NULL")
                else:
                    predicates.append(f"{_quote_identifier(column)} = ?")
                    values.append(value)
            where = " AND ".join(predicates)
            deleted = conn.execute(
                f"DELETE FROM {_quote_identifier(table)} WHERE {where}", values
            ).rowcount
            if deleted != 1:
                raise RuntimeError(
                    f"orphan quarantine expected one row for {table}:{item['source_key']}"
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return result


def assert_owned_child_rows(
    conn: sqlite3.Connection,
    *,
    table: str,
    key_column: str,
    key_value: str,
    user_id: str,
) -> None:
    """Fail closed when a child key is owned by a different user.

    A globally opaque session id should make this impossible.  If it happens,
    deleting only the requested user's rows would leave an orphan after the
    parent is removed, while deleting all rows could destroy another tenant's
    data.  Aborting is the only safe default.
    """
    table_q = _quote_identifier(table)
    key_q = _quote_identifier(key_column)
    conflict = conn.execute(
        f"SELECT 1 FROM {table_q} "
        "WHERE " + key_q + " = ? AND (user_id IS NULL OR user_id <> ?) LIMIT 1",
        (key_value, user_id),
    ).fetchone()
    if conflict:
        raise RuntimeError(
            f"ownership conflict: {table}.{key_column}={key_value!r} "
            "belongs to another user"
        )


def format_findings(findings: list[dict[str, Any]]) -> str:
    """Render a compact, log-safe integrity summary."""
    if not findings:
        return "referential integrity: ok"
    parts = [
        f"{item['kind']} {item['child']}->{item['parent']}="
        f"{item['count']}"
        for item in findings
    ]
    return "referential integrity: " + ", ".join(parts)
