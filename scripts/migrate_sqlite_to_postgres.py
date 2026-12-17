"""Migrate the legacy SQLite database into the PostgreSQL target schema.

The source is opened read-only and is never changed. Rows that cannot satisfy
the target ownership foreign keys are preserved in ``migration_quarantine``
instead of being dropped or forced into a different tenant.

Examples:
    python scripts/migrate_sqlite_to_postgres.py --source data/interviews.db --dry-run
    python scripts/migrate_sqlite_to_postgres.py --source data/interviews.db \
        --dsn postgresql://user:password@127.0.0.1:5432/sparkoffer
"""
from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SCHEMA_PATH = REPO_ROOT / "deploy" / "postgres" / "001_initial_schema.sql"

# Import order matters for the target foreign keys.
TABLE_ORDER = (
    "users",
    "sessions",
    "qa_sessions",
    "assistant_turns",
    "ai_runs",
    "training_plans",
    "profile_history_archive_batches",
    "favorites",
    "algorithm_cards",
    "live_sessions",
    "assistant_actions",
    "assistant_chats",
    "assistant_steps",
    "ai_run_events",
    "job_targets",
    "training_tasks",
    "learning_activity",
    "learning_reflections",
    "memory_vectors",
    "question_embeddings",
    "qa_messages",
    "qa_ingest_requests",
    "rag_metrics",
    "rag_eval_runs",
    "rag_eval_start_requests",
    "knowledge_cards",
    "resume_card_indexes",
    "profile_history_archive",
    "audit_logs",
    "llm_usage",
    "llm_attempts",
    "index_build_logs",
    "auth_rate_limit_events",
    "auth_rate_limit_state",
    "user_id_qdrant_cleanup",
    "pending_index_rebuilds",
    "pending_memory_sync",
    "checkpoint_orphan_watch",
    "checkpoint_compaction_cursor",
)

# SQLite-local quarantine archive is intentionally not migrated into active
# PostgreSQL business tables.
_IGNORED_SOURCE_TABLES = frozenset({"integrity_quarantine"})

JSON_COLUMNS = {
    "sessions": {"meta", "questions", "transcript", "scores", "weak_points", "overall", "reference_answers"},
    "favorites": {"tags"},
    "algorithm_cards": {"tags", "conversation_history"},
    "live_sessions": {"data"},
    "assistant_turns": {"context_loads"},
    "assistant_steps": {"arguments", "result"},
    "ai_runs": {"payload", "result", "snapshot"},
    "ai_run_events": {"data"},
    "job_targets": {"data"},
    "training_tasks": {"data"},
    "memory_vectors": {"metadata"},
    "qa_messages": {"images"},
    "qa_ingest_requests": {"response_json"},
    "rag_metrics": {"detail_json"},
    "rag_eval_runs": {"detail_json", "manifest_json"},
    "rag_eval_start_requests": {"response_json"},
    "knowledge_cards": {"tags", "source_refs", "sr_state", "follow_ups"},
    "profile_history_archive": {"payload"},
    "audit_logs": {"detail"},
    "pending_memory_sync": {"payload_json"},
}

JSON_DEFAULTS = {
    ("sessions", "meta"): {},
    ("sessions", "questions"): [],
    ("sessions", "transcript"): [],
    ("sessions", "scores"): [],
    ("sessions", "weak_points"): [],
    ("sessions", "overall"): {},
    ("sessions", "reference_answers"): {},
    ("favorites", "tags"): [],
    ("algorithm_cards", "tags"): [],
    ("algorithm_cards", "conversation_history"): [],
    ("live_sessions", "data"): {},
    ("assistant_turns", "context_loads"): {},
    ("assistant_steps", "arguments"): {},
    ("ai_runs", "payload"): {},
    ("ai_runs", "snapshot"): {},
    ("ai_run_events", "data"): {},
    ("job_targets", "data"): {},
    ("training_tasks", "data"): {},
    ("memory_vectors", "metadata"): {},
    ("qa_messages", "images"): [],
    ("qa_ingest_requests", "response_json"): {},
    ("rag_metrics", "detail_json"): {},
    ("rag_eval_runs", "detail_json"): {},
    ("rag_eval_runs", "manifest_json"): {},
    ("rag_eval_start_requests", "response_json"): {},
    ("knowledge_cards", "tags"): [],
    ("knowledge_cards", "source_refs"): [],
    ("knowledge_cards", "sr_state"): {},
    ("knowledge_cards", "follow_ups"): [],
    ("profile_history_archive", "payload"): {},
    ("audit_logs", "detail"): {},
    ("pending_memory_sync", "payload_json"): {},
}

IDENTITY_COLUMNS = {
    "assistant_chats": "id",
    "memory_vectors": "id",
    "qa_messages": "id",
    "rag_metrics": "id",
    "rag_eval_runs": "id",
    "profile_history_archive": "id",
    "audit_logs": "id",
    "llm_usage": "id",
    "index_build_logs": "id",
}

DATE_COLUMNS = {
    "knowledge_cards": {"next_review"},
}

TIMESTAMP_COLUMNS = {
    "users": {"created_at"},
    "sessions": {"created_at", "updated_at"},
    "favorites": {"created_at"},
    "algorithm_cards": {"created_at", "updated_at"},
    "live_sessions": {"created_at", "updated_at"},
    "assistant_actions": {"created_at", "completed_at"},
    "assistant_chats": {"created_at"},
    "assistant_turns": {"created_at", "finished_at"},
    "ai_runs": {"created_at", "updated_at"},
    "ai_run_events": {"created_at"},
    "job_targets": {"created_at", "updated_at"},
    "training_plans": {"created_at"},
    "learning_reflections": {"updated_at"},
    "memory_vectors": {"created_at"},
    "question_embeddings": {"created_at"},
    "qa_sessions": {"created_at", "updated_at"},
    "qa_messages": {"created_at"},
    "qa_ingest_requests": {"created_at", "updated_at"},
    "rag_metrics": {"created_at"},
    "rag_eval_runs": {"created_at"},
    "rag_eval_start_requests": {"lease_expires_at", "created_at", "updated_at"},
    "knowledge_cards": {"last_reviewed_at", "created_at", "updated_at"},
    "resume_card_indexes": {"build_started_at", "built_at", "updated_at"},
    "profile_history_archive_batches": {"created_at"},
    "profile_history_archive": {"created_at"},
    "audit_logs": {"created_at"},
    "llm_usage": {"created_at"},
    "llm_attempts": {"created_at", "finished_at"},
    "index_build_logs": {"created_at"},
    "user_id_qdrant_cleanup": {"created_at", "updated_at"},
}

BYTES_COLUMNS = {
    "memory_vectors": {"embedding"},
    "question_embeddings": {"embedding"},
}

REQUIRED_USER_TABLES = {
    "sessions", "favorites", "algorithm_cards", "live_sessions",
    "assistant_actions", "assistant_chats", "assistant_turns", "ai_runs",
    "job_targets", "training_plans", "training_tasks",
    "qa_sessions", "qa_messages", "qa_ingest_requests",
    "rag_metrics", "rag_eval_runs", "rag_eval_start_requests",
    "knowledge_cards", "pending_index_rebuilds", "pending_memory_sync", "resume_card_indexes",
    "profile_history_archive_batches", "profile_history_archive",
}

# Constraints that are enforced by ``deploy/postgres/001_initial_schema.sql``.
# Keep these as data rather than relying on a live PostgreSQL connection: the
# dry-run command must be able to prove that the same rows accepted by the
# formal import satisfy the target contract.  Missing legacy columns are
# intentionally ignored (the target default will fill them); an explicitly
# stored NULL is never silently replaced by a default.
TARGET_NOT_NULL = {
    "users": {"id", "email", "password", "name", "created_at", "token_version", "is_synthetic"},
    "sessions": {
        "session_id", "mode", "meta", "questions", "transcript", "scores",
        "weak_points", "overall", "user_id", "created_at", "updated_at",
        "reference_answers",
    },
    "favorites": {"id", "user_id", "question", "user_answer", "reference_answer", "assessment", "topic", "difficulty", "tags", "note", "created_at"},
    "algorithm_cards": {"id", "user_id", "title", "problem_text", "difficulty", "tags", "solution", "conversation_history", "source_url", "language", "note", "created_at", "updated_at"},
    "live_sessions": {"session_id", "session_type", "user_id", "data", "created_at", "updated_at"},
    "assistant_actions": {"action_id", "user_id", "mode", "status", "created_at"},
    "assistant_chats": {"id", "user_id", "role", "content", "created_at"},
    "assistant_turns": {"turn_id", "user_id", "status", "created_at", "context_loads"},
    "assistant_steps": {"turn_id", "step_id", "tool", "effect", "arguments", "status", "started"},
    "ai_runs": {"run_id", "user_id", "request_key", "kind", "payload", "payload_hash", "status", "created_at", "updated_at", "event_seq", "attempt", "attempt_start", "snapshot"},
    "ai_run_events": {"run_id", "seq", "data", "created_at"},
    "job_targets": {"id", "user_id", "data", "version", "status", "is_current", "created_at", "updated_at"},
    "training_plans": {"id", "user_id", "day", "scope", "minutes", "created_at"},
    "training_tasks": {"id", "plan_id", "user_id", "position", "data", "skipped"},
    "learning_activity": {"session_id", "phase", "bucket", "active_ms"},
    "learning_reflections": {"session_id", "note", "acknowledged", "updated_at"},
    "memory_vectors": {"id", "chunk_type", "content", "metadata", "embedding", "created_at"},
    "question_embeddings": {"question_hash", "embedding", "created_at"},
    "qa_sessions": {"id", "user_id", "title", "created_at", "updated_at", "summary_msg_count", "message_version"},
    "qa_messages": {"id", "session_id", "user_id", "role", "content", "created_at"},
    "qa_ingest_requests": {"user_id", "session_id", "idempotency_key", "content_hash", "idempotency_marker", "claim_token", "status", "created_at", "updated_at"},
    "rag_metrics": {"id", "session_id", "user_id", "topic", "stage", "detail_json", "created_at"},
    "rag_eval_runs": {"id", "job_id", "user_id", "topic", "scope", "n_questions", "k", "judge_mode", "status", "error", "detail_json", "created_at", "eval_kind", "retrieval_mode", "dataset_id", "dataset_version", "dataset_hash", "corpus_hash", "manifest_json"},
    "rag_eval_start_requests": {"user_id", "idempotency_key", "request_hash", "job_id", "response_json", "claim_token", "lease_expires_at", "created_at", "updated_at"},
    "knowledge_cards": {"id", "user_id", "topic", "title", "knowledge", "example", "question", "answer", "mnemonic", "tags", "source_refs", "source_file", "source_header", "depth", "familiarity", "sr_state", "review_count", "created_at", "updated_at", "resume_point_id", "resume_link"},
    "resume_card_indexes": {"user_id", "build_status", "build_error", "payload", "resume_sha256", "resume_filename", "kb_signature", "updated_at"},
    "profile_history_archive_batches": {"user_id", "batch_id", "status", "created_at"},
    "profile_history_archive": {"id", "user_id", "weak_point_id", "field", "logical_key", "version_key", "payload", "batch_id", "created_at"},
    "audit_logs": {"id", "event", "detail", "created_at", "is_synthetic"},
    "llm_usage": {"id", "created_at"},
    "llm_attempts": {"attempt_id", "call_id", "run_id", "status", "created_at"},
    "index_build_logs": {"id", "scope", "topic", "status", "chunks", "batches", "batch_size", "workers", "elapsed_ms", "retries", "rate_limited_429", "channel", "error", "created_at"},
    "auth_rate_limit_events": {"bucket_hash", "event_id", "created_at", "expires_at"},
    "auth_rate_limit_state": {"singleton_id", "active_events"},
    "user_id_qdrant_cleanup": {"old_user_id", "new_user_id", "memory_collection", "created_at", "updated_at"},
    "pending_index_rebuilds": {"user_id", "topic", "reason", "status", "attempts", "last_error", "created_at", "updated_at", "generation", "force_invalidate"},
    "pending_memory_sync": {"user_id", "session_id", "operation_id", "topic", "payload_json", "payload_hash", "status", "attempts", "last_error", "created_at", "updated_at"},
    "checkpoint_orphan_watch": {"thread_id", "first_seen_at"},
    "checkpoint_compaction_cursor": {"id", "after_id"},
}

TARGET_UNIQUE_KEYS = {
    "users": (("id",), ("email",)),
    "sessions": (("session_id",), ("session_id", "user_id")),
    "favorites": (("id",),),
    "algorithm_cards": (("id",),),
    "live_sessions": (("session_id",),),
    "assistant_actions": (("action_id",),),
    "assistant_chats": (("id",),),
    "assistant_turns": (("turn_id",),),
    "assistant_steps": (("turn_id", "step_id"),),
    "ai_runs": (("run_id",), ("user_id", "request_key")),
    "ai_run_events": (("run_id", "seq"),),
    "job_targets": (("id",),),
    "training_plans": (("id",), ("user_id", "day", "scope"), ("id", "user_id")),
    "training_tasks": (("id",), ("plan_id", "position"), ("session_id",)),
    "learning_activity": (("session_id", "phase", "bucket"),),
    "learning_reflections": (("session_id",),),
    "memory_vectors": (("id",),),
    "question_embeddings": (("question_hash",),),
    "qa_sessions": (("id",), ("id", "user_id")),
    "qa_ingest_requests": (("user_id", "session_id", "idempotency_key"), ("user_id", "idempotency_marker")),
    "rag_metrics": (("id",), ("user_id", "session_id", "stage")),
    "rag_eval_runs": (("id",), ("user_id", "job_id")),
    "rag_eval_start_requests": (("user_id", "idempotency_key"),),
    "knowledge_cards": (("user_id", "id"),),
    "resume_card_indexes": (("user_id",),),
    "profile_history_archive_batches": (("user_id", "batch_id"),),
    "profile_history_archive": (("id",), ("user_id", "weak_point_id", "field", "logical_key", "version_key", "batch_id")),
    "audit_logs": (("id",),),
    "llm_usage": (("id",),),
    "llm_attempts": (("attempt_id",),),
    "index_build_logs": (("id",),),
    "auth_rate_limit_events": (("bucket_hash", "event_id"),),
    "auth_rate_limit_state": (("singleton_id",),),
    "user_id_qdrant_cleanup": (("old_user_id",),),
    "pending_index_rebuilds": (("user_id", "topic"),),
    "pending_memory_sync": (("user_id", "session_id"),),
    "checkpoint_orphan_watch": (("thread_id",),),
    "checkpoint_compaction_cursor": (("id",),),
}

TARGET_CHECKS = {
    "job_targets": {"status": {"active", "archived"}},
    "qa_ingest_requests": {"status": {"pending", "complete"}},
    "pending_index_rebuilds": {"status": {"pending", "failed"}},
    "pending_memory_sync": {"status": {"pending", "failed"}},
    "resume_card_indexes": {"build_status": {"idle", "building", "succeeded", "failed"}},
    "profile_history_archive_batches": {"status": {"staged", "published"}},
    "profile_history_archive": {
        "field": {
            "evidence", "user_reviews", "lifecycle_history",
            "disputed_point_observations",
        },
    },
}

# Required target columns that do not have a PostgreSQL default.  If a legacy
# snapshot predates one of these columns, omitting it from INSERT would still
# fail at the target; quarantine the row instead of letting the transaction
# abort halfway through the import.
TARGET_REQUIRED_COLUMNS = {
    "users": {"id", "email", "password"},
    "sessions": {"session_id", "mode", "user_id"},
    "favorites": {"id", "user_id", "question"},
    "algorithm_cards": {"id", "user_id", "title", "problem_text"},
    "live_sessions": {"session_id", "session_type", "user_id", "data"},
    "assistant_actions": {"action_id", "user_id", "mode"},
    "assistant_chats": {"user_id", "role", "content"},
    "assistant_turns": {"turn_id", "user_id"},
    "assistant_steps": {"turn_id", "step_id", "tool", "effect", "arguments", "started"},
    "ai_runs": {"run_id", "user_id", "request_key", "kind", "payload", "payload_hash"},
    "ai_run_events": {"run_id", "seq", "data"},
    "job_targets": {"id", "user_id", "data"},
    "training_plans": {"id", "user_id", "day", "scope", "minutes"},
    "training_tasks": {"id", "plan_id", "user_id", "position", "data"},
    "learning_activity": {"session_id", "phase", "bucket", "active_ms"},
    "learning_reflections": {"session_id"},
    "memory_vectors": {"chunk_type", "content", "embedding"},
    "question_embeddings": {"question_hash", "embedding"},
    "qa_sessions": {"id", "user_id"},
    "qa_messages": {"session_id", "user_id", "role", "content"},
    "qa_ingest_requests": {
        "user_id", "session_id", "idempotency_key", "content_hash",
        "idempotency_marker", "claim_token", "status", "created_at", "updated_at",
    },
    "rag_metrics": {"session_id", "user_id", "topic", "stage"},
    "rag_eval_runs": {"job_id", "user_id", "topic", "n_questions", "k", "status"},
    "rag_eval_start_requests": {
        "user_id", "idempotency_key", "request_hash", "job_id", "claim_token",
        "lease_expires_at", "created_at", "updated_at",
    },
    "knowledge_cards": {"id", "user_id", "topic", "title", "knowledge"},
    "resume_card_indexes": {"user_id"},
    "profile_history_archive_batches": {"user_id", "batch_id", "status"},
    "profile_history_archive": {
        "user_id", "weak_point_id", "field", "logical_key",
        "version_key", "payload", "batch_id",
    },
    "audit_logs": {"event"},
    "llm_attempts": {"attempt_id", "call_id", "run_id"},
    "index_build_logs": {"scope", "topic"},
    "auth_rate_limit_events": {"bucket_hash", "event_id", "created_at", "expires_at"},
    "auth_rate_limit_state": {"singleton_id", "active_events"},
    "user_id_qdrant_cleanup": {"old_user_id", "new_user_id", "memory_collection"},
    "pending_index_rebuilds": {"user_id", "topic", "created_at", "updated_at"},
    "pending_memory_sync": {"user_id", "session_id", "payload_json", "created_at", "updated_at"},
    "checkpoint_orphan_watch": {"thread_id", "first_seen_at"},
    "checkpoint_compaction_cursor": {"id", "after_id"},
}


def _load_psycopg():
    try:
        import psycopg
        from psycopg import sql
        from psycopg.types.json import Jsonb
    except ImportError as exc:  # pragma: no cover - depends on migration environment
        raise SystemExit(
            "psycopg is required for PostgreSQL migration; install psycopg[binary]>=3.2"
        ) from exc
    return psycopg, sql, Jsonb


def _source_connection(path: Path) -> sqlite3.Connection:
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }


class MigrationConversionError(ValueError):
    """A source value cannot be represented without changing its meaning."""


def _json_value(table: str, column: str, value: Any) -> Any:
    if value is None or not isinstance(value, str):
        return value
    if not value.strip():
        return JSON_DEFAULTS.get((table, column), {})
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        raise MigrationConversionError(
            f"invalid_json:{table}.{column}"
        ) from None


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    quoted = table.replace('"', '""')
    return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{quoted}")')}


def _unmapped_nonempty_tables(conn: sqlite3.Connection) -> dict[str, int]:
    """Return non-empty SQLite user tables absent from TABLE_ORDER."""
    mapped = set(TABLE_ORDER) | _IGNORED_SOURCE_TABLES
    unmapped: dict[str, int] = {}
    for table in sorted(_table_names(conn)):
        if table in mapped:
            continue
        quoted = table.replace('"', '""')
        count = int(conn.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()[0])
        if count > 0:
            unmapped[table] = count
    return unmapped


def _date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    try:
        return date.fromisoformat(text)
    except ValueError:
        # Also accept ISO timestamps stored in legacy rows by taking their UTC date.
        try:
            return _timestamp(text).date()
        except MigrationConversionError:
            raise MigrationConversionError("invalid_date") from None


def _timestamp(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        result = value
    else:
        text = str(value).strip().replace("Z", "+00:00")
        try:
            result = datetime.fromisoformat(text)
        except ValueError:
            # SQLite's CURRENT_TIMESTAMP format has no T or offset.
            try:
                result = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                raise MigrationConversionError("invalid_timestamp") from None
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


def _inet(value: Any) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return str(ipaddress.ip_address(str(value).strip()))
    except ValueError:
        raise MigrationConversionError("invalid_ip") from None


def _boolean(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "t", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "f", "no", "n", "off"}:
        return False
    raise MigrationConversionError("invalid_boolean")


def _json_safe(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"__base64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _row_payload(row: sqlite3.Row) -> dict[str, Any]:
    return {str(key): _json_safe(row[key]) for key in row.keys()}


def _source_key(table: str, row: sqlite3.Row) -> str:
    keys = {
        "users": ("id",), "sessions": ("session_id",), "qa_sessions": ("id",),
        "favorites": ("id",), "algorithm_cards": ("id",), "live_sessions": ("session_id",),
        "assistant_actions": ("action_id",), "assistant_chats": ("id",),
        "assistant_turns": ("turn_id",), "assistant_steps": ("turn_id", "step_id"),
        "ai_runs": ("run_id",), "ai_run_events": ("run_id", "seq"),
        "job_targets": ("id",), "training_plans": ("id",), "training_tasks": ("id",),
        "learning_activity": ("session_id", "phase", "bucket"),
        "learning_reflections": ("session_id",),
        "memory_vectors": ("id",),
        "question_embeddings": ("question_hash",), "qa_messages": ("id",),
        "qa_ingest_requests": ("user_id", "session_id", "idempotency_key"),
        "rag_metrics": ("id",), "rag_eval_runs": ("id",),
        "rag_eval_start_requests": ("user_id", "idempotency_key"),
        "knowledge_cards": ("user_id", "id"), "audit_logs": ("id",),
        "resume_card_indexes": ("user_id",),
        "profile_history_archive_batches": ("user_id", "batch_id"),
        "profile_history_archive": ("id",),
        "llm_usage": ("id",), "llm_attempts": ("attempt_id",),
        "index_build_logs": ("id",),
        "auth_rate_limit_events": ("bucket_hash", "event_id"),
        "auth_rate_limit_state": ("singleton_id",),
        "user_id_qdrant_cleanup": ("old_user_id",),
        "pending_index_rebuilds": ("user_id", "topic"),
        "pending_memory_sync": ("user_id", "session_id"),
        "checkpoint_orphan_watch": ("thread_id",),
        "checkpoint_compaction_cursor": ("id",),
    }.get(table, tuple(row.keys()))
    return "|".join(str(row[key]) for key in keys if key in row.keys())


def _row_value(table: str, column: str, value: Any, Jsonb):
    if column in JSON_COLUMNS.get(table, set()):
        parsed = _json_value(table, column, value)
        return None if parsed is None else Jsonb(parsed)
    if column in BYTES_COLUMNS.get(table, set()) and value is not None:
        return bytes(value)
    if column in DATE_COLUMNS.get(table, set()):
        return _date(value)
    if column in TIMESTAMP_COLUMNS.get(table, set()):
        return _timestamp(value)
    if table == "audit_logs" and column == "ip":
        return _inet(value)
    if column == "is_synthetic":
        return _boolean(value)
    return value


def _source_orphans(conn: sqlite3.Connection) -> dict[str, set[str]]:
    tables = _table_names(conn)
    users = {str(row[0]) for row in conn.execute("SELECT id FROM users")}
    result: dict[str, set[str]] = {}

    def add(table: str, row: sqlite3.Row, reason: str) -> None:
        result.setdefault(table, set()).add(f"{_source_key(table, row)}\0{reason}")

    for table in REQUIRED_USER_TABLES:
        if table not in tables:
            continue
        for row in conn.execute(f'SELECT * FROM "{table.replace(chr(34), chr(34) * 2)}"'):
            if not row["user_id"] or str(row["user_id"]) not in users:
                add(table, row, "unknown_user")

    if "rag_metrics" in tables and "sessions" in tables:
        for row in conn.execute(
            """SELECT r.* FROM rag_metrics r
               WHERE NOT EXISTS (
                 SELECT 1 FROM sessions s
                 WHERE s.session_id = r.session_id AND s.user_id = r.user_id
               )"""
        ):
            add("rag_metrics", row, "missing_session")
    if "live_sessions" in tables and "sessions" in tables:
        # Algorithm solver live sessions never have a parent row in sessions.
        live_cols = _table_columns(conn, "live_sessions")
        algo_filter = (
            " AND COALESCE(l.session_type, '') <> 'algorithm'"
            if "session_type" in live_cols
            else ""
        )
        for row in conn.execute(
            f"""SELECT l.* FROM live_sessions l
               WHERE NOT EXISTS (
                 SELECT 1 FROM sessions s
                 WHERE s.session_id = l.session_id AND s.user_id = l.user_id
               ){algo_filter}"""
        ):
            add("live_sessions", row, "missing_session")
    if "qa_messages" in tables and "qa_sessions" in tables:
        for row in conn.execute(
            """SELECT m.* FROM qa_messages m
               WHERE NOT EXISTS (
                 SELECT 1 FROM qa_sessions s
                 WHERE s.id = m.session_id AND s.user_id = m.user_id
               )"""
        ):
            add("qa_messages", row, "missing_qa_session")
    if "qa_ingest_requests" in tables and "qa_sessions" in tables:
        for row in conn.execute(
            """SELECT r.* FROM qa_ingest_requests r
               WHERE NOT EXISTS (
                 SELECT 1 FROM qa_sessions s
                 WHERE s.id = r.session_id AND s.user_id = r.user_id
               )"""
        ):
            add("qa_ingest_requests", row, "missing_qa_session")
    if "assistant_steps" in tables and "assistant_turns" in tables:
        for row in conn.execute(
            """SELECT s.* FROM assistant_steps s
               WHERE NOT EXISTS (
                 SELECT 1 FROM assistant_turns t WHERE t.turn_id = s.turn_id
               )"""
        ):
            add("assistant_steps", row, "missing_assistant_turn")
    if "ai_run_events" in tables and "ai_runs" in tables:
        for row in conn.execute(
            """SELECT e.* FROM ai_run_events e
               WHERE NOT EXISTS (
                 SELECT 1 FROM ai_runs r WHERE r.run_id = e.run_id
               )"""
        ):
            add("ai_run_events", row, "missing_ai_run")
    if "learning_activity" in tables and "sessions" in tables:
        for row in conn.execute(
            """SELECT a.* FROM learning_activity a
               WHERE NOT EXISTS (
                 SELECT 1 FROM sessions s WHERE s.session_id = a.session_id
               )"""
        ):
            add("learning_activity", row, "missing_session")
    if "learning_reflections" in tables and "sessions" in tables:
        for row in conn.execute(
            """SELECT r.* FROM learning_reflections r
               WHERE NOT EXISTS (
                 SELECT 1 FROM sessions s WHERE s.session_id = r.session_id
               )"""
        ):
            add("learning_reflections", row, "missing_session")
    if "training_tasks" in tables and "training_plans" in tables:
        for row in conn.execute(
            """SELECT t.* FROM training_tasks t
               WHERE NOT EXISTS (
                 SELECT 1 FROM training_plans p
                 WHERE p.id = t.plan_id AND p.user_id = t.user_id
               )"""
        ):
            add("training_tasks", row, "missing_training_plan")
    if "training_tasks" in tables and "sessions" in tables:
        for row in conn.execute(
            """SELECT t.* FROM training_tasks t
               WHERE t.session_id IS NOT NULL AND t.session_id <> ''
                 AND NOT EXISTS (
                   SELECT 1 FROM sessions s WHERE s.session_id = t.session_id
                 )"""
        ):
            add("training_tasks", row, "missing_session")
    if "profile_history_archive" in tables and "profile_history_archive_batches" in tables:
        for row in conn.execute(
            """SELECT a.* FROM profile_history_archive a
               WHERE NOT EXISTS (
                 SELECT 1 FROM profile_history_archive_batches b
                 WHERE b.user_id = a.user_id AND b.batch_id = a.batch_id
               )"""
        ):
            add("profile_history_archive", row, "missing_archive_batch")
    return result


def _source_conversion_orphans(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """Find rows that would be quarantined during value conversion.

    Dry-run must execute the same lossless conversion checks as the real import.
    Otherwise a malformed parent (for example ``sessions.meta``) is only
    discovered after its dependent rows have already been inserted, where the
    target foreign key aborts the whole transaction.
    """
    result: dict[str, set[str]] = {}

    def add(table: str, row: sqlite3.Row, reason: str) -> None:
        result.setdefault(table, set()).add(f"{_source_key(table, row)}\0{reason}")

    # A callable is sufficient for the dry-run path; the real Jsonb wrapper is
    # only needed by psycopg when an actual INSERT is prepared.
    passthrough_jsonb = lambda value: value
    for table in _table_names(conn):
        for row in conn.execute(
            f'SELECT * FROM "{table.replace(chr(34), chr(34) * 2)}"'
        ):
            for column in row.keys():
                try:
                    _row_value(table, column, row[column], passthrough_jsonb)
                except MigrationConversionError as exc:
                    add(table, row, str(exc))
    return result


def _source_target_constraint_orphans(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """Validate target NOT NULL/UNIQUE/CHECK constraints without PostgreSQL.

    The migration target is intentionally empty before import, so uniqueness
    conflicts can be detected entirely within the source snapshot.  Every row
    participating in a conflict is quarantined; this keeps the import
    deterministic and preserves all conflicting payloads for manual repair.
    """
    result: dict[str, set[str]] = {}
    tables = _table_names(conn)
    passthrough_jsonb = lambda value: value

    def add(table: str, row: sqlite3.Row, reason: str) -> None:
        result.setdefault(table, set()).add(f"{_source_key(table, row)}\0{reason}")

    for table in tables:
        rows = conn.execute(
            f'SELECT * FROM "{table.replace(chr(34), chr(34) * 2)}"'
        ).fetchall()
        if not rows:
            continue
        columns = set(rows[0].keys())
        missing_required = TARGET_REQUIRED_COLUMNS.get(table, set()) - columns
        if missing_required:
            reason = "target_missing_column:" + ",".join(sorted(missing_required))
            for row in rows:
                add(table, row, reason)
        # Explicit NULLs violate target NOT NULL.  Missing legacy columns are
        # omitted from INSERT and therefore receive their target defaults.
        for row in rows:
            for column in TARGET_NOT_NULL.get(table, set()) & columns:
                raw = row[column]
                if raw is None:
                    add(table, row, f"target_not_null:{column}")
                    continue
                try:
                    converted = _row_value(table, column, raw, passthrough_jsonb)
                except MigrationConversionError:
                    # The conversion pass records the more specific reason.
                    continue
                if converted is None:
                    add(table, row, f"target_not_null:{column}")
            for column, allowed in TARGET_CHECKS.get(table, {}).items():
                if column not in columns or row[column] is None:
                    continue
                if str(row[column]) not in allowed:
                    add(table, row, f"target_check:{column}")

        # Build comparable values after conversion so e.g. bytea and JSON
        # representations use the same semantics as the actual INSERT.
        for key_columns in TARGET_UNIQUE_KEYS.get(table, ()):
            if not set(key_columns).issubset(columns):
                continue
            buckets: dict[tuple[Any, ...], list[sqlite3.Row]] = {}
            for row in rows:
                values: list[Any] = []
                invalid = False
                for column in key_columns:
                    raw = row[column]
                    if raw is None:
                        invalid = True  # PostgreSQL UNIQUE permits NULLs.
                        break
                    try:
                        converted = _row_value(table, column, raw, passthrough_jsonb)
                    except MigrationConversionError:
                        invalid = True
                        break
                    # Jsonb wrappers are not hashable in real psycopg; source
                    # uniqueness is based on the canonical JSON value instead.
                    if column in JSON_COLUMNS.get(table, set()):
                        converted = json.dumps(converted, ensure_ascii=False, sort_keys=True, default=str)
                    elif isinstance(converted, (bytes, bytearray, memoryview)):
                        converted = bytes(converted)
                    values.append(converted)
                if invalid:
                    continue
                buckets.setdefault(tuple(values), []).append(row)
            for key, duplicate_rows in buckets.items():
                if len(duplicate_rows) > 1:
                    reason = "target_unique:" + ",".join(key_columns)
                    for row in duplicate_rows:
                        add(table, row, reason)
    return result


def _augment_orphans_for_quarantined_parents(
    conn: sqlite3.Connection,
    orphan_map: dict[str, set[str]],
) -> None:
    """Propagate parent conversion quarantine to dependent rows.

    PostgreSQL enforces these ownership edges, while legacy SQLite databases
    often do not. A child whose parent is quarantined must therefore be
    quarantined too; otherwise formal migration reaches an FK violation after
    dry-run reported success.
    """
    tables = _table_names(conn)

    # User-owned rows must first follow a quarantined user (for example a
    # duplicate email or NULL password), before child tables propagate from
    # those newly-quarantined parents.
    quarantined_users: set[str] = set()
    for row in conn.execute('SELECT * FROM "users"') if "users" in tables else ():
        source_key = _source_key("users", row)
        if any(marker.startswith(f"{source_key}\0") for marker in orphan_map.get("users", set())):
            quarantined_users.add(str(row["id"]))
    if quarantined_users:
        for child in REQUIRED_USER_TABLES:
            if child not in tables:
                continue
            for row in conn.execute(
                f'SELECT * FROM "{child.replace(chr(34), chr(34) * 2)}"'
            ):
                if row["user_id"] is not None and str(row["user_id"]) in quarantined_users:
                    orphan_map.setdefault(child, set()).add(
                        f"{_source_key(child, row)}\0missing_users_after_quarantine"
                    )

    edges: tuple[tuple[str, str, str, str, str | None], ...] = (
        ("live_sessions", "session_id", "sessions", "session_id", "user_id"),
        ("rag_metrics", "session_id", "sessions", "session_id", "user_id"),
        ("learning_activity", "session_id", "sessions", "session_id", None),
        ("learning_reflections", "session_id", "sessions", "session_id", None),
        ("training_tasks", "plan_id", "training_plans", "id", "user_id"),
        ("training_tasks", "session_id", "sessions", "session_id", None),
        ("qa_messages", "session_id", "qa_sessions", "id", "user_id"),
        ("qa_ingest_requests", "session_id", "qa_sessions", "id", "user_id"),
        ("assistant_steps", "turn_id", "assistant_turns", "turn_id", None),
        ("ai_run_events", "run_id", "ai_runs", "run_id", None),
        ("profile_history_archive", "batch_id", "profile_history_archive_batches", "batch_id", "user_id"),
    )
    changed = True
    while changed:
        changed = False
        for child, child_key, parent, parent_key, owner in edges:
            if child not in tables or parent not in tables:
                continue
            parent_markers = orphan_map.get(parent, set())
            if not parent_markers:
                continue
            quarantined_parent_keys = set()
            for row in conn.execute(
                f'SELECT * FROM "{parent.replace(chr(34), chr(34) * 2)}"'
            ):
                source_key = _source_key(parent, row)
                if any(marker.startswith(f"{source_key}\0") for marker in parent_markers):
                    if owner is not None:
                        quarantined_parent_keys.add((str(row[parent_key]), str(row[owner])))
                    else:
                        quarantined_parent_keys.add(str(row[parent_key]))
            if not quarantined_parent_keys:
                continue
            for row in conn.execute(
                f'SELECT * FROM "{child.replace(chr(34), chr(34) * 2)}"'
            ):
                if child == "live_sessions" and "session_type" in row.keys():
                    if str(row["session_type"] or "") == "algorithm":
                        continue
                if row[child_key] is None or row[child_key] == "":
                    continue
                edge = (
                    (str(row[child_key]), str(row[owner]))
                    if owner is not None
                    else str(row[child_key])
                )
                if edge in quarantined_parent_keys:
                    marker = f"{_source_key(child, row)}\0missing_{parent}_after_quarantine"
                    bucket = orphan_map.setdefault(child, set())
                    if marker not in bucket:
                        bucket.add(marker)
                        changed = True


def _quarantine_key(table: str, row: sqlite3.Row, reason: str) -> str:
    return f"{_source_key(table, row)}:{reason}"


def _quarantine_row_count(markers: set[str]) -> int:
    """Count affected source rows, not individual reasons per row."""
    return len({marker.split("\0", 1)[0] for marker in markers})


def _target_nonempty(pg_conn, sql) -> list[str]:
    tables = [
        t for t in TABLE_ORDER
        if t not in {"checkpoint_orphan_watch", "checkpoint_compaction_cursor"}
    ]
    nonempty: list[str] = []
    for table in tables:
        ident = sql.Identifier(table)
        if pg_conn.execute(sql.SQL("SELECT EXISTS (SELECT 1 FROM {} LIMIT 1)").format(ident)).fetchone()[0]:
            nonempty.append(table)
    return nonempty


def _target_table_columns(pg_conn, table: str) -> set[str]:
    rows = pg_conn.execute(
        """SELECT column_name
           FROM information_schema.columns
           WHERE table_schema = current_schema() AND table_name = %s""",
        (table,),
    ).fetchall()
    return {str(row[0]) for row in rows}


def _reset_identity_sequences(pg_conn, sql) -> dict[str, int]:
    """Advance identity sequences after explicit legacy-id inserts.

    PostgreSQL does not advance an identity sequence when a caller supplies the
    identity column explicitly. Without this pass, the first post-migration
    insert can reuse id=1 and fail with a primary-key violation.
    """
    reset: dict[str, int] = {}
    for table, column in IDENTITY_COLUMNS.items():
        max_id = pg_conn.execute(
            sql.SQL("SELECT MAX({}) FROM {}").format(
                sql.Identifier(column), sql.Identifier(table),
            )
        ).fetchone()[0]
        if max_id is None:
            continue
        sequence = pg_conn.execute(
            "SELECT pg_get_serial_sequence(%s, %s)", (table, column)
        ).fetchone()[0]
        if not sequence:
            raise RuntimeError(
                f"identity sequence not found for {table}.{column}"
            )
        pg_conn.execute("SELECT setval(%s, %s, true)", (sequence, int(max_id)))
        reset[table] = int(max_id)
    return reset


def run(source: Path, dsn: str | None, dry_run: bool = False) -> dict[str, Any]:
    if not source.exists():
        raise SystemExit(f"source database does not exist: {source}")
    source_conn = _source_connection(source)
    try:
        integrity = str(source_conn.execute("PRAGMA integrity_check").fetchone()[0])
        fk_violations = [tuple(row) for row in source_conn.execute("PRAGMA foreign_key_check")]
        unmapped_tables = _unmapped_nonempty_tables(source_conn)
        orphan_map = _source_orphans(source_conn)
        conversion_orphans = _source_conversion_orphans(source_conn)
        for table, markers in conversion_orphans.items():
            orphan_map.setdefault(table, set()).update(markers)
        constraint_orphans = _source_target_constraint_orphans(source_conn)
        for table, markers in constraint_orphans.items():
            orphan_map.setdefault(table, set()).update(markers)
        _augment_orphans_for_quarantined_parents(source_conn, orphan_map)
        report: dict[str, Any] = {
            "source": str(source),
            "integrity_check": integrity,
            "foreign_key_violations": len(fk_violations),
            "unmapped_nonempty_tables": unmapped_tables,
            "quarantine_by_table": {
                k: _quarantine_row_count(v) for k, v in sorted(orphan_map.items())
            },
            "dry_run": dry_run,
        }
        if integrity != "ok" or fk_violations:
            raise RuntimeError("source SQLite integrity check failed")
        if unmapped_tables:
            summary = ", ".join(f"{t}({c})" for t, c in sorted(unmapped_tables.items()))
            raise RuntimeError(
                f"unmapped non-empty SQLite tables would be skipped during migration: {summary}"
            )
        if dry_run:
            return report
        if not dsn:
            raise SystemExit("--dsn is required unless --dry-run is used")

        psycopg, sql, Jsonb = _load_psycopg()
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        with psycopg.connect(dsn) as pg:
            pg.execute(schema)
            nonempty = _target_nonempty(pg, sql)
            if nonempty:
                raise RuntimeError(
                    "refusing to migrate into a non-empty PostgreSQL target: "
                    + ", ".join(nonempty)
                )
            quarantined_user_keys = {
                marker.split("\0", 1)[0]
                for marker in orphan_map.get("users", set())
            }
            users = {
                str(row[0])
                for row in source_conn.execute("SELECT id FROM users")
                if str(row[0]) not in quarantined_user_keys
            }
            stats = {"migrated": {}, "quarantined": {}}
            for table in TABLE_ORDER:
                if table not in _table_names(source_conn):
                    continue
                rows = source_conn.execute(
                    f'SELECT * FROM "{table.replace(chr(34), chr(34) * 2)}"'
                ).fetchall()
                if not rows:
                    continue
                source_columns = set(rows[0].keys())
                # Source and target use the same column names. Missing columns
                # on older SQLite databases are omitted so PostgreSQL defaults
                # can fill them.
                target_columns = [
                    c for c in source_columns
                    if c in _target_table_columns(pg, table)
                ]
                target_columns = [c for c in target_columns if c not in {"sqlite_sequence"}]
                columns_sql = sql.SQL(", ").join(sql.Identifier(c) for c in target_columns)
                placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in target_columns)
                insert = sql.SQL(
                    "INSERT INTO {} ({}) VALUES ({})"
                ).format(sql.Identifier(table), columns_sql, placeholders)
                migrated = 0
                quarantined = 0
                for row in rows:
                    key = _source_key(table, row)
                    reasons = []
                    marker_prefix = f"{key}\0"
                    for marker in orphan_map.get(table, set()):
                        if marker.startswith(marker_prefix):
                            reasons.append(marker.split("\0", 1)[1])
                    user_id = row["user_id"] if "user_id" in row.keys() else None
                    if table == "audit_logs" and user_id and str(user_id) not in users:
                        # Audit history remains useful even when its user was
                        # removed; the nullable FK intentionally becomes NULL.
                        row_values = dict(row)
                        row_values["user_id"] = None
                    elif table in {"memory_vectors", "question_embeddings"} and user_id and str(user_id) not in users:
                        row_values = dict(row)
                        row_values["user_id"] = None
                    else:
                        row_values = dict(row)
                    if reasons:
                        pg.execute(
                            """INSERT INTO migration_quarantine
                               (source_table, source_key, reason, payload)
                               VALUES (%s, %s, %s, %s)""",
                            (table, key, ";".join(sorted(set(reasons))), Jsonb(_row_payload(row))),
                        )
                        quarantined += 1
                        continue
                    try:
                        values = [
                            _row_value(table, column, row_values.get(column), Jsonb)
                            for column in target_columns
                        ]
                    except MigrationConversionError as exc:
                        pg.execute(
                            """INSERT INTO migration_quarantine
                               (source_table, source_key, reason, payload)
                               VALUES (%s, %s, %s, %s)""",
                            (table, key, str(exc), Jsonb(_row_payload(row))),
                        )
                        quarantined += 1
                        continue
                    cursor = pg.execute(insert, values)
                    if cursor.rowcount != 1:
                        raise RuntimeError(
                            f"migration insert affected {cursor.rowcount} rows "
                            f"for {table}:{key}"
                        )
                    migrated += 1
                stats["migrated"][table] = migrated
                if quarantined:
                    stats["quarantined"][table] = quarantined
            report["stats"] = stats
            report["identity_sequences"] = _reset_identity_sequences(pg, sql)
            pg.commit()
        return report
    finally:
        source_conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--dsn")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    result = run(args.source, args.dsn, args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
