"""Owned assistant execution records. Clearing history fences late writes."""

from datetime import datetime, timedelta, timezone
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
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,finished_at TEXT,
      context_loads TEXT NOT NULL DEFAULT '{}');
    CREATE INDEX IF NOT EXISTS idx_assistant_turns_owner ON assistant_turns(user_id,created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_assistant_turns_created ON assistant_turns(created_at);
    CREATE TABLE IF NOT EXISTS assistant_steps (
      turn_id TEXT NOT NULL,step_id TEXT NOT NULL,tool TEXT NOT NULL,effect TEXT NOT NULL,
      arguments TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'running',result TEXT,
      started REAL NOT NULL,duration_ms REAL,retry_of TEXT,
      PRIMARY KEY(turn_id,step_id));
    """)
    cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(assistant_turns)").fetchall()
    }
    if "context_loads" not in cols:
        with write_tx(conn):
            conn.execute(
                "ALTER TABLE assistant_turns ADD COLUMN context_loads TEXT NOT NULL DEFAULT '{}'"
            )
    else:
        with write_tx(conn):
            conn.execute(
                "UPDATE assistant_turns SET context_loads='{}' WHERE context_loads IS NULL"
            )


def _parse_context_loads(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            pass
    return {}


def record_context_loads(turn_id: str, user_id: str, summary: dict) -> None:
    """Persist metadata-only context load statistics for a turn."""
    payload = json.dumps(
        summary if isinstance(summary, dict) else {},
        ensure_ascii=False,
    )
    with write_tx(get_db()) as conn:
        conn.execute(
            "UPDATE assistant_turns SET context_loads=? WHERE turn_id=? AND user_id=?",
            (payload, turn_id, user_id),
        )


def summarize_context_loads(days: int = 7) -> dict:
    """Aggregate pure-metadata context load stats across recent assistant turns."""
    window_days = max(1, int(days))
    cutoff = f"-{window_days} days"
    cutoff_utc = (
        datetime.now(timezone.utc) - timedelta(days=window_days + 1)
    ).strftime("%Y-%m-%d %H:%M:%S")
    rows = get_db().execute(
        """SELECT context_loads FROM assistant_turns
           WHERE created_at >= ? AND julianday(created_at) >= julianday('now', ?)""",
        (cutoff_utc, cutoff),
    ).fetchall()

    turns_total = len(rows)
    turns_with_loads = 0
    budget_exceeded_turns = 0
    total_loads = 0
    total_characters = 0
    by_kind: dict[str, dict[str, int]] = {}
    by_skill: dict[str, dict[str, int]] = {}

    for row in rows:
        parsed = _parse_context_loads(row["context_loads"])
        if not parsed:
            continue

        if parsed.get("budget_exceeded"):
            budget_exceeded_turns += 1

        turn_loads = 0
        turn_chars = 0

        raw_by_kind = parsed.get("by_kind")
        if isinstance(raw_by_kind, dict) and raw_by_kind:
            for kind, stats in raw_by_kind.items():
                if not isinstance(kind, str) or not isinstance(stats, dict):
                    continue
                k_loads = max(0, int(stats.get("loads") or 0))
                k_chars = max(0, int(stats.get("characters") or 0))
                bucket = by_kind.setdefault(kind, {"loads": 0, "characters": 0})
                bucket["loads"] += k_loads
                bucket["characters"] += k_chars
                turn_loads += k_loads
                turn_chars += k_chars

        raw_by_name = parsed.get("by_name")
        if isinstance(raw_by_name, dict) and raw_by_name:
            for skill_name, stats in raw_by_name.items():
                if not isinstance(skill_name, str) or not isinstance(stats, dict):
                    continue
                s_loads = max(0, int(stats.get("loads") or 0))
                s_chars = max(0, int(stats.get("characters") or 0))
                bucket = by_skill.setdefault(skill_name, {"loads": 0, "characters": 0})
                bucket["loads"] += s_loads
                bucket["characters"] += s_chars
        else:
            raw_loads = parsed.get("loads")
            if isinstance(raw_loads, list):
                for item in raw_loads:
                    if not isinstance(item, dict):
                        continue
                    item_chars = max(0, int(item.get("characters") or 0))
                    item_kind = item.get("kind")
                    item_name = item.get("name")
                    if not raw_by_kind and isinstance(item_kind, str) and item_kind:
                        kb = by_kind.setdefault(item_kind, {"loads": 0, "characters": 0})
                        kb["loads"] += 1
                        kb["characters"] += item_chars
                        turn_loads += 1
                        turn_chars += item_chars
                    if isinstance(item_name, str) and item_name:
                        sb = by_skill.setdefault(item_name, {"loads": 0, "characters": 0})
                        sb["loads"] += 1
                        sb["characters"] += item_chars

        if "total_loads" in parsed and isinstance(parsed["total_loads"], (int, float)):
            turn_loads = max(0, int(parsed["total_loads"]))
        if "total_characters" in parsed and isinstance(parsed["total_characters"], (int, float)):
            turn_chars = max(0, int(parsed["total_characters"]))

        if turn_loads > 0 or turn_chars > 0:
            turns_with_loads += 1
        total_loads += turn_loads
        total_characters += turn_chars

    return {
        "window_days": window_days,
        "turns_total": turns_total,
        "turns_with_loads": turns_with_loads,
        "budget_exceeded_turns": budget_exceeded_turns,
        "total_loads": total_loads,
        "total_characters": total_characters,
        "by_kind": by_kind,
        "by_skill": by_skill,
    }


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
        out["context_loads"] = _parse_context_loads(out.get("context_loads"))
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
    out = []
    for r in get_db().execute(
        "SELECT * FROM assistant_turns WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT 10",
        (user_id,),
    ):
        item = dict(r)
        item["context_loads"] = _parse_context_loads(item.get("context_loads"))
        out.append(item)
    return out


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
