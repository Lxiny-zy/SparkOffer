"""Owned assistant execution records. Clearing history fences late writes."""

import json
import time
import uuid
from backend.storage.database import get_db, reset_stale_transaction, write_tx


def effect(tool):
    return (
        "action"
        if tool == "start_interview"
        else "navigation"
        if tool == "navigate"
        else "read"
    )


def ensure_tables():
    conn = reset_stale_transaction(get_db())
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS assistant_turns (
      turn_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'running',
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,finished_at TEXT);
    CREATE INDEX IF NOT EXISTS idx_assistant_turns_owner ON assistant_turns(user_id,created_at DESC);
    CREATE TABLE IF NOT EXISTS assistant_steps (
      turn_id TEXT NOT NULL,step_id TEXT NOT NULL,tool TEXT NOT NULL,effect TEXT NOT NULL,
      arguments TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'running',result TEXT,
      started REAL NOT NULL,duration_ms REAL,retry_of TEXT,
      PRIMARY KEY(turn_id,step_id));
    """)


def create(user_id):
    turn_id = "assistant-" + uuid.uuid4().hex
    with write_tx(get_db()) as conn:
        conn.execute(
            "INSERT INTO assistant_turns(turn_id,user_id) VALUES(?,?)",
            (turn_id, user_id),
        )
    return turn_id


def finish(turn_id, user_id, status):
    with write_tx(get_db()) as conn:
        conn.execute(
            "UPDATE assistant_turns SET status=?,finished_at=CURRENT_TIMESTAMP WHERE turn_id=? AND user_id=? AND status='running'",
            (status, turn_id, user_id),
        )
        conn.execute(
            "UPDATE assistant_steps SET status='interrupted' WHERE turn_id=? AND status='running' AND EXISTS(SELECT 1 FROM assistant_turns WHERE turn_id=? AND user_id=? AND status!='running')",
            (turn_id, turn_id, user_id),
        )


def start_step(turn_id, user_id, step_id, tool, args, retry_of=None):
    with write_tx(get_db()) as conn:
        cur = conn.execute(
            """INSERT INTO assistant_steps(turn_id,step_id,tool,effect,arguments,started,retry_of)
          SELECT ?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM assistant_turns WHERE turn_id=? AND user_id=? AND status='running')""",
            (
                turn_id,
                step_id,
                tool,
                effect(tool),
                json.dumps(args, ensure_ascii=False),
                time.time(),
                retry_of,
                turn_id,
                user_id,
            ),
        )
        if not cur.rowcount:
            raise LookupError("执行记录已清除或结束")


def complete_step(turn_id, user_id, step_id, result, duration_ms):
    with write_tx(get_db()) as conn:
        cur = conn.execute(
            """UPDATE assistant_steps SET status=?,result=?,duration_ms=? WHERE turn_id=? AND step_id=? AND status='running'
          AND EXISTS(SELECT 1 FROM assistant_turns WHERE turn_id=? AND user_id=? AND status='running')""",
            (
                "completed" if result.get("ok") else "failed",
                json.dumps(result, ensure_ascii=False),
                duration_ms,
                turn_id,
                step_id,
                turn_id,
                user_id,
            ),
        )
    return bool(cur.rowcount)


def detail(turn_id, user_id):
    conn = reset_stale_transaction(get_db())
    with conn:
        conn.execute("BEGIN")
        row = conn.execute(
            "SELECT * FROM assistant_turns WHERE turn_id=? AND user_id=?",
            (turn_id, user_id),
        ).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["steps"] = []
        for item in conn.execute(
            "SELECT * FROM assistant_steps WHERE turn_id=? ORDER BY started,step_id",
            (turn_id,),
        ):
            step = dict(item)
            # Show parameter names only; free text may contain private input.
            arguments = json.loads(step.pop("arguments"))
            step["argument_fields"] = (
                sorted(arguments) if isinstance(arguments, dict) else []
            )
            step["result"] = json.loads(step["result"]) if step["result"] else None
            out["steps"].append(step)
        out["attempts"] = [
            dict(item)
            for item in conn.execute(
                """SELECT attempt_id,call_id,stage,status,queue_ms,first_output_ms,latency_ms,attempt_number,created_at
           FROM llm_attempts WHERE run_id=? AND user_id=? ORDER BY created_at,rowid LIMIT 50""",
                (turn_id, user_id),
            )
        ]
        return out


def list_recent(user_id):
    return [
        dict(r)
        for r in get_db().execute(
            "SELECT * FROM assistant_turns WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT 10",
            (user_id,),
        )
    ]


def retry_arguments(turn_id, step_id, user_id):
    row = (
        get_db()
        .execute(
            """SELECT s.* FROM assistant_steps s JOIN assistant_turns t ON t.turn_id=s.turn_id
       WHERE s.turn_id=? AND s.step_id=? AND t.user_id=? AND t.status!='running'""",
            (turn_id, step_id, user_id),
        )
        .fetchone()
    )
    if row is None:
        raise LookupError("执行记录不存在或仍在运行")
    if row["effect"] != "read" or row["status"] not in ("failed", "interrupted"):
        raise ValueError("仅失败的只读查询可以重新执行；业务动作请查看训练准备记录")
    return row["tool"], json.loads(row["arguments"])


def recover():
    with write_tx(get_db()) as conn:
        conn.execute(
            "UPDATE assistant_steps SET status='interrupted' WHERE status='running'"
        )
        conn.execute(
            "UPDATE assistant_turns SET status='interrupted',finished_at=CURRENT_TIMESTAMP WHERE status='running'"
        )


def clear(conn, user_id):
    conn.execute(
        "DELETE FROM assistant_steps WHERE turn_id IN (SELECT turn_id FROM assistant_turns WHERE user_id=?)",
        (user_id,),
    )
    conn.execute("DELETE FROM assistant_turns WHERE user_id=?", (user_id,))


def redact_session(conn, session_id, user_id):
    """Clear copied detail results and pending writes when their source is deleted."""
    conn.execute(
        """UPDATE assistant_steps SET result=NULL,arguments='{}',status='deleted'
      WHERE turn_id IN (SELECT turn_id FROM assistant_turns WHERE user_id=?)
      AND (json_extract(arguments,'$.session_id')=? OR json_extract(result,'$.session_id')=?
        OR json_extract(result,'$.action_id') IN (SELECT action_id FROM assistant_actions WHERE user_id=? AND session_id=?))""",
        (user_id, session_id, session_id, user_id, session_id),
    )
