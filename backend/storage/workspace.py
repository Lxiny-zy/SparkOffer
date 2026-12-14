"""Durable job targets and daily tasks, with session-backed completion."""
from __future__ import annotations

import json
import time
import uuid

from backend.storage.database import get_db, reset_stale_transaction, write_tx


class WorkspaceConflict(ValueError):
    pass


def ensure_tables():
    conn = reset_stale_transaction(get_db())
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS job_targets (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            data TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'archived')),
            is_current INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_job_targets_user ON job_targets(user_id, status);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_job_targets_current
            ON job_targets(user_id) WHERE is_current = 1;
        CREATE TABLE IF NOT EXISTS training_plans (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            day TEXT NOT NULL,
            scope TEXT NOT NULL,
            minutes INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, day, scope)
        );
        CREATE TABLE IF NOT EXISTS training_tasks (
            id TEXT PRIMARY KEY,
            plan_id TEXT NOT NULL REFERENCES training_plans(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            data TEXT NOT NULL,
            skipped INTEGER NOT NULL DEFAULT 0,
            session_id TEXT REFERENCES sessions(session_id) ON DELETE SET NULL,
            claim_token TEXT,
            claim_until REAL,
            UNIQUE(plan_id, position)
        );
        CREATE INDEX IF NOT EXISTS idx_training_tasks_user ON training_tasks(user_id, plan_id);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_training_tasks_session
            ON training_tasks(session_id) WHERE session_id IS NOT NULL;
    """)


def _target(row):
    return {**json.loads(row["data"]), **{key: row[key] for key in (
        "id", "version", "status", "is_current", "created_at", "updated_at",
    )}}


def get_target(user_id: str, target_id: str):
    row = get_db().execute(
        "SELECT * FROM job_targets WHERE id = ? AND user_id = ?", (target_id, user_id),
    ).fetchone()
    return _target(row) if row else None


def list_targets(user_id: str):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM job_targets WHERE user_id = ? ORDER BY is_current DESC, updated_at DESC, id",
        (user_id,),
    ).fetchall()
    counts = {row["target_id"]: dict(row) for row in conn.execute(
        "SELECT json_extract(meta, '$.job_target_id') AS target_id, COUNT(*) AS sessions, "
        "SUM(CASE WHEN COALESCE(review, '') != '' THEN 1 ELSE 0 END) AS completed "
        "FROM sessions WHERE user_id = ? GROUP BY target_id", (user_id,),
    )}
    items = []
    for row in rows:
        target = _target(row)
        target.pop("jd_text", None)
        target.pop("preview", None)
        target["sessions"] = counts.get(row["id"], {}).get("sessions", 0)
        target["completed"] = counts.get(row["id"], {}).get("completed", 0)
        items.append(target)
    return items


def save_target(user_id: str, data: dict, target_id: str | None = None, version: int | None = None):
    encoded = json.dumps(data, ensure_ascii=False)
    with write_tx(get_db(), immediate=True) as conn:
        if target_id:
            row = conn.execute(
                "SELECT * FROM job_targets WHERE id = ? AND user_id = ? AND version = ? AND status = 'active'",
                (target_id, user_id, version),
            ).fetchone()
            if not row:
                raise WorkspaceConflict("岗位已被修改或归档，请刷新后重试。")
            if json.loads(row["data"]) == data:
                return _target(row)
            cursor = conn.execute(
                "UPDATE job_targets SET data = ?, version = version + 1, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND user_id = ? AND version = ? AND status = 'active'",
                (encoded, target_id, user_id, version),
            )
            if not cursor.rowcount:
                raise WorkspaceConflict("岗位已被修改或归档，请刷新后重试。")
        else:
            if conn.execute("SELECT COUNT(*) FROM job_targets WHERE user_id = ?", (user_id,)).fetchone()[0] >= 100:
                raise WorkspaceConflict("最多可保存 100 个目标岗位。")
            target_id = uuid.uuid4().hex
            conn.execute("UPDATE job_targets SET is_current = 0 WHERE user_id = ?", (user_id,))
            conn.execute(
                "INSERT INTO job_targets(id, user_id, data, is_current) VALUES (?, ?, ?, 1)",
                (target_id, user_id, encoded),
            )
        result = get_target(user_id, target_id)
    return result


def set_current_target(user_id: str, target_id: str | None):
    with write_tx(get_db(), immediate=True) as conn:
        if target_id and not conn.execute(
            "SELECT 1 FROM job_targets WHERE id = ? AND user_id = ? AND status = 'active'",
            (target_id, user_id),
        ).fetchone():
            raise WorkspaceConflict("目标岗位不可用。")
        conn.execute("UPDATE job_targets SET is_current = 0 WHERE user_id = ?", (user_id,))
        if target_id:
            conn.execute("UPDATE job_targets SET is_current = 1 WHERE id = ? AND user_id = ?", (target_id, user_id))


def archive_target(user_id: str, target_id: str, archived: bool):
    with write_tx(get_db()) as conn:
        cursor = conn.execute(
            "UPDATE job_targets SET status = ?, is_current = 0, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ?", ("archived" if archived else "active", target_id, user_id),
        )
    return cursor.rowcount > 0


def target_meta(target: dict | None):
    if not target:
        return {}
    return {
        "job_target_id": target["id"], "job_target_version": target["version"],
        "job_target_snapshot": {key: target.get(key) for key in (
            "company", "position", "jd_text", "interview_date", "use_resume",
        )},
    }


def plan_scope(target: dict | None):
    return f"{target['id']}:{target['version']}" if target else "general"


def get_plan(user_id: str, day: str, scope: str):
    row = get_db().execute(
        "SELECT * FROM training_plans WHERE user_id = ? AND day = ? AND scope = ?",
        (user_id, day, scope),
    ).fetchone()
    if not row:
        return None
    return {"id": row["id"], "day": row["day"], "minutes": row["minutes"],
            "tasks": list_tasks(user_id, row["id"])}


def create_plan(user_id: str, day: str, scope: str, minutes: int, candidates: list[dict]):
    with write_tx(get_db(), immediate=True) as conn:
        row = conn.execute(
            "SELECT id FROM training_plans WHERE user_id = ? AND day = ? AND scope = ?",
            (user_id, day, scope),
        ).fetchone()
        if not row:
            plan_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO training_plans(id, user_id, day, scope, minutes) VALUES (?, ?, ?, ?, ?)",
                (plan_id, user_id, day, scope, minutes),
            )
            for position, candidate in enumerate(candidates):
                conn.execute(
                    "INSERT INTO training_tasks(id, plan_id, user_id, position, data) VALUES (?, ?, ?, ?, ?)",
                    (uuid.uuid4().hex, plan_id, user_id, position, json.dumps(candidate, ensure_ascii=False)),
                )
    return get_plan(user_id, day, scope)


_TASK_QUERY = """
    SELECT t.*, s.review, s.overall, s.meta AS session_meta FROM training_tasks t
    LEFT JOIN sessions s ON s.session_id = t.session_id AND s.user_id = t.user_id
"""


def _task(row, *, private=False):
    data = json.loads(row["data"])
    status = "planned"
    if row["session_id"]:
        status = "completed" if row["review"] else "in_progress"
    elif row["claim_token"] and (row["claim_until"] or 0) > time.time():
        status = "generating"
    elif row["skipped"]:
        status = "skipped"
    if not private:
        data.pop("target", None)
    overall = json.loads(row["overall"] or "{}")
    return {**data, "id": row["id"], "session_id": row["session_id"], "status": status,
            "avg_score": overall.get("avg_score") if status == "completed" else None}


def list_tasks(user_id: str, plan_id: str):
    rows = get_db().execute(
        _TASK_QUERY + " WHERE t.user_id = ? AND t.plan_id = ? ORDER BY t.position", (user_id, plan_id),
    ).fetchall()
    return [_task(row) for row in rows]


def get_task(user_id: str, task_id: str, *, private=False):
    row = get_db().execute(_TASK_QUERY + " WHERE t.id = ? AND t.user_id = ?", (task_id, user_id)).fetchone()
    return _task(row, private=private) if row else None


def skip_task(user_id: str, task_id: str, skipped: bool):
    with write_tx(get_db()) as conn:
        cursor = conn.execute(
            "UPDATE training_tasks SET skipped = ? WHERE id = ? AND user_id = ? "
            "AND session_id IS NULL AND (claim_until IS NULL OR claim_until <= ?)",
            (int(skipped), task_id, user_id, time.time()),
        )
        if not cursor.rowcount:
            raise WorkspaceConflict("任务已开始或正在生成，请刷新后重试。")
    return get_task(user_id, task_id)


def claim_task(user_id: str, task_id: str):
    token = uuid.uuid4().hex
    with write_tx(get_db()) as conn:
        cursor = conn.execute(
            "UPDATE training_tasks SET claim_token = ?, claim_until = ? "
            "WHERE id = ? AND user_id = ? AND skipped = 0 AND session_id IS NULL "
            "AND (claim_until IS NULL OR claim_until <= ?)",
            (token, time.time() + 1200, task_id, user_id, time.time()),
        )
        if not cursor.rowcount:
            raise WorkspaceConflict("任务已开始或正在生成，请刷新后继续。")
    return token


def release_task(user_id: str, task_id: str, token: str):
    with write_tx(get_db()) as conn:
        conn.execute(
            "UPDATE training_tasks SET claim_token = NULL, claim_until = NULL "
            "WHERE id = ? AND user_id = ? AND claim_token = ?", (task_id, user_id, token),
        )


def link_task_session(conn, user_id: str, task_id: str, token: str, session_id: str):
    """Participates in create_session's transaction; stale generators cannot commit."""
    cursor = conn.execute(
        "UPDATE training_tasks SET session_id = ?, claim_token = NULL, claim_until = NULL "
        "WHERE id = ? AND user_id = ? AND claim_token = ? AND session_id IS NULL AND claim_until > ?",
        (session_id, task_id, user_id, token, time.time()),
    )
    if not cursor.rowcount:
        raise WorkspaceConflict("任务状态已改变，本次生成未保存。请刷新任务。")


def recent_sessions(user_id: str, target_id: str | None = None):
    where = "user_id = ? AND mode IN ('topic_drill', 'jd_prep', 'resume')"
    params = [user_id]
    if target_id:
        where += " AND json_extract(meta, '$.job_target_id') = ?"
        params.append(target_id)
    rows = get_db().execute(
        "SELECT session_id, mode, topic, meta, questions, overall, review, updated_at FROM sessions WHERE "
        + where + " ORDER BY updated_at DESC, session_id DESC LIMIT 30", params,
    ).fetchall()
    result = []
    for row in rows:
        meta = json.loads(row["meta"] or "{}")
        if meta.get("initialization_status") == "pending":
            continue
        progress = meta.get("progress") or {}
        result.append({
            "session_id": row["session_id"], "mode": row["mode"], "topic": row["topic"],
            "position": meta.get("position"), "company": meta.get("company"),
            "status": "completed" if row["review"] else "in_progress",
            "avg_score": json.loads(row["overall"] or "{}").get("avg_score"),
            "answered": len([answer for answer in (progress.get("partial_answers") or {}).values() if str(answer).strip()]),
            "total": len(json.loads(row["questions"] or "[]")), "updated_at": row["updated_at"],
            "job_target_version": meta.get("job_target_version"),
        })
    return result
