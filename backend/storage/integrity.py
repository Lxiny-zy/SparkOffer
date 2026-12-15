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
    ("learning_activity", "session_id", "sessions", "session_id", None, None),
    ("learning_reflections", "session_id", "sessions", "session_id", None, None),
    ("training_tasks", "plan_id", "training_plans", "id", "user_id", None),
    (
        "training_tasks", "session_id", "sessions", "session_id",
        "user_id", "c.session_id IS NOT NULL AND c.session_id <> ''",
    ),
    ("qa_messages", "session_id", "qa_sessions", "id", "user_id", None),
    ("qa_ingest_requests", "session_id", "qa_sessions", "id", "user_id", None),
    ("assistant_steps", "turn_id", "assistant_turns", "turn_id", None, None),
    ("ai_run_events", "run_id", "ai_runs", "run_id", None, None),
    (
        "profile_history_archive", "batch_id",
        "profile_history_archive_batches", "batch_id", "user_id", None,
    ),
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
    "pending_memory_sync",
    "resume_card_indexes",
    "profile_history_archive",
    "profile_history_archive_batches",
)

_PRIMARY_KEY_FALLBACKS = {
    "sessions": ("session_id",),
    "live_sessions": ("session_id",),
    "assistant_actions": ("action_id",),
    "assistant_turns": ("turn_id",),
    "assistant_steps": ("turn_id", "step_id"),
    "ai_runs": ("run_id",),
    "ai_run_events": ("run_id", "seq"),
    "job_targets": ("id",),
    "training_plans": ("id",),
    "training_tasks": ("id",),
    "learning_activity": ("session_id", "phase", "bucket"),
    "learning_reflections": ("session_id",),
    "qa_sessions": ("id",),
    "qa_messages": ("id",),
    "qa_ingest_requests": ("user_id", "session_id", "idempotency_key"),
    "pending_index_rebuilds": ("user_id", "topic"),
    "pending_memory_sync": ("user_id", "session_id"),
    "resume_card_indexes": ("user_id",),
    "profile_history_archive": ("id",),
    "profile_history_archive_batches": ("user_id", "batch_id"),
}


def _table_delete_ranks() -> dict[str, int]:
    """Return topological deletion ranks where every child sorts before its parent."""
    children_of: dict[str, set[str]] = {}
    for child, _ck, parent, _pk, _owner, _filt in _RELATION_CHECKS:
        if child != parent:
            children_of.setdefault(parent, set()).add(child)

    ranks: dict[str, int] = {}

    def rank(table: str, visiting: set[str]) -> int:
        if table in ranks:
            return ranks[table]
        if table in visiting:
            return 0
        visiting.add(table)
        children = children_of.get(table, set())
        value = 0 if not children else 1 + max(rank(c, visiting) for c in children)
        visiting.remove(table)
        ranks[table] = value
        return value

    for parent in list(children_of):
        rank(parent, set())
    return ranks


_DELETE_RANKS = _table_delete_ranks()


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

    def add(table: str, row: sqlite3.Row, reason: str) -> bool:
        raw_payload = _row_payload(conn, table, row)
        key_columns = _row_key_columns(conn, table)
        source_key = _row_key(conn, table, row)
        rows.append({
            "table": table,
            "source_key": source_key,
            "reason": reason,
            "payload": _json_safe(raw_payload),
            "_raw_payload": raw_payload,
            "_delete_values": [raw_payload.get(column) for column in key_columns],
        })
        return True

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

    # Collect dependent child rows of quarantined parents beforehand so they are
    # archived in integrity_quarantine and deleted strictly before their parent
    # when PRAGMA foreign_keys = ON or RESTRICT triggers are active.
    known_identities: set[tuple[str, str]] = {
        (item["table"], item["source_key"]) for item in rows
    }
    changed = True
    while changed:
        changed = False
        rows_by_table: dict[str, list[dict[str, Any]]] = {}
        for item in rows:
            rows_by_table.setdefault(item["table"], []).append(item)

        for child, child_key, parent, parent_key, owner, _child_filter in _RELATION_CHECKS:
            if child not in existing_tables or parent not in existing_tables:
                continue
            parent_items = rows_by_table.get(parent)
            if not parent_items:
                continue
            child_q = _quote_identifier(child)
            key_q = _quote_identifier(child_key)
            # Match by composite (parent_key, owner) only for composite-PK parents
            # like profile_history_archive_batches; SQLite RESTRICT triggers and
            # ON DELETE CASCADE/SET NULL foreign keys match on the referenced key.
            use_owner = parent == "profile_history_archive_batches" and owner is not None
            if use_owner:
                owner_q = _quote_identifier(owner)
                parent_pairs = {
                    (item["_raw_payload"].get(parent_key), item["_raw_payload"].get(owner))
                    for item in parent_items
                    if item["_raw_payload"].get(parent_key) is not None
                    and item["_raw_payload"].get(owner) is not None
                }
                for key_val, owner_val in sorted(parent_pairs, key=lambda p: (str(p[0]), str(p[1]))):
                    for child_row in conn.execute(
                        f"SELECT * FROM {child_q} WHERE {key_q} = ? AND {owner_q} = ?",
                        (key_val, owner_val),
                    ):
                        identity = (child, _row_key(conn, child, child_row))
                        if identity in known_identities:
                            continue
                        known_identities.add(identity)
                        add(child, child_row, f"cascaded_parent:{parent}")
                        changed = True
            else:
                parent_vals = {
                    item["_raw_payload"].get(parent_key)
                    for item in parent_items
                    if item["_raw_payload"].get(parent_key) is not None
                }
                for key_val in sorted(parent_vals, key=str):
                    for child_row in conn.execute(
                        f"SELECT * FROM {child_q} WHERE {key_q} = ?",
                        (key_val,),
                    ):
                        identity = (child, _row_key(conn, child, child_row))
                        if identity in known_identities:
                            continue
                        known_identities.add(identity)
                        add(child, child_row, f"cascaded_parent:{parent}")
                        changed = True

    for item in rows:
        item.pop("_raw_payload", None)
    return rows


def quarantine_orphans(
    conn: sqlite3.Connection,
    *,
    apply: bool = False,
) -> dict[str, Any]:
    """Preview or atomically quarantine concrete orphan rows.

    ``apply=False`` never changes business data.  With ``apply=True`` every
    affected row (including dependent child rows of quarantined parents) is
    copied as JSON (including binary values) before deletion in strict
    topological child-before-parent order; any failure rolls back both the
    copy and deletion.
    """
    if not apply:
        candidates = collect_orphan_rows(conn)
        result: dict[str, Any] = {
            "candidates": len(candidates),
            "by_table": {},
            "applied": False,
        }
        for item in candidates:
            table = item["table"]
            result["by_table"][table] = result["by_table"].get(table, 0) + 1
        return result

    if conn.in_transaction:
        conn.rollback()
    ensure_quarantine_table(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        candidates = collect_orphan_rows(conn)
        result = {
            "candidates": len(candidates),
            "by_table": {},
            "applied": True,
        }
        for item in candidates:
            table = item["table"]
            result["by_table"][table] = result["by_table"].get(table, 0) + 1
        if not candidates:
            conn.rollback()
            return result
        for item in candidates:
            conn.execute(
                "INSERT OR IGNORE INTO integrity_quarantine "
                "(source_table, source_key, reason, payload) VALUES (?, ?, ?, ?)",
                (
                    item["table"], item["source_key"], item["reason"],
                    json.dumps(item["payload"], ensure_ascii=False, sort_keys=True),
                ),
            )
        # Delete each physical row once even when it has multiple findings,
        # strictly in topological child-before-parent order.
        unique_items: dict[tuple[str, str], dict[str, Any]] = {}
        for item in candidates:
            identity = (item["table"], item["source_key"])
            if identity not in unique_items:
                unique_items[identity] = item
        ordered_items = sorted(
            unique_items.values(),
            key=lambda item: (
                _DELETE_RANKS.get(item["table"], 1),
                item["table"],
                item["source_key"],
            ),
        )
        for item in ordered_items:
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
