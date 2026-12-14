"""Client activity estimates and explicit reflection, isolated from model scores."""
import json
import time

from backend.storage.database import get_db, reset_stale_transaction, write_tx


def ensure_tables():
    reset_stale_transaction(get_db()).executescript("""
        CREATE TABLE IF NOT EXISTS learning_activity (
            session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
            phase TEXT NOT NULL, bucket INTEGER NOT NULL, active_ms INTEGER NOT NULL,
            PRIMARY KEY(session_id, phase, bucket)
        );
        CREATE TABLE IF NOT EXISTS learning_reflections (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id) ON DELETE CASCADE,
            note TEXT NOT NULL DEFAULT '', acknowledged INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
    """)


def _owned(conn, session_id, user_id):
    if not conn.execute("SELECT 1 FROM sessions WHERE session_id=? AND user_id=?", (session_id, user_id)).fetchone():
        raise LookupError("训练记录不存在")


def record_activity(session_id, user_id, phase, bucket, active_ms):
    if phase not in {"training", "review"} or not 0 <= active_ms <= 15000 or not int(time.time() // 15) - 8 <= bucket <= int(time.time() // 15) + 1:
        raise ValueError("活动采样已过期或超出范围")
    with write_tx(get_db(), immediate=True) as conn:
        _owned(conn, session_id, user_id)
        # Tabs and retries of the same time bucket cannot multiply its duration.
        conn.execute("""INSERT INTO learning_activity VALUES(?,?,?,?)
            ON CONFLICT(session_id,phase,bucket) DO UPDATE SET active_ms=MAX(active_ms,excluded.active_ms)""",
            (session_id, phase, bucket, active_ms))


def save_reflection(session_id, user_id, note, acknowledged):
    with write_tx(get_db(), immediate=True) as conn:
        _owned(conn, session_id, user_id)
        conn.execute("""INSERT INTO learning_reflections(session_id,note,acknowledged) VALUES(?,?,?)
            ON CONFLICT(session_id) DO UPDATE SET note=excluded.note,acknowledged=excluded.acknowledged,updated_at=CURRENT_TIMESTAMP""",
            (session_id, note.strip(), int(acknowledged)))
    return session_activity(session_id, user_id)


def session_activity(session_id, user_id):
    conn = get_db()
    _owned(conn, session_id, user_id)
    phases = {row["phase"]: row["ms"] for row in conn.execute(
        "SELECT phase,SUM(active_ms) AS ms FROM learning_activity WHERE session_id=? GROUP BY phase", (session_id,))}
    reflection = conn.execute("SELECT note,acknowledged FROM learning_reflections WHERE session_id=?", (session_id,)).fetchone()
    return {"training_active_seconds": phases.get("training", 0) / 1000 if "training" in phases else None,
            "review_active_seconds": phases.get("review", 0) / 1000 if "review" in phases else None,
            "note": reflection["note"] if reflection else "", "acknowledged": bool(reflection and reflection["acknowledged"])}


def summary(user_id):
    conn = get_db()
    completed, topics = 0, {}
    # Count an evaluated answered score, not a placeholder failure or skipped row.
    for row in conn.execute("SELECT mode,topic,review,scores FROM sessions WHERE user_id=?", (user_id,)):
        scores = json.loads(row["scores"] or "[]")
        valid = any(isinstance(s.get("score"), (int, float)) and not s.get("skipped") for s in scores)
        if row["review"] and (row["mode"] == "resume" or valid):
            completed += 1
            if row["topic"] and row["mode"] == "topic_drill":
                topics[row["topic"]] = topics.get(row["topic"], 0) + 1
    activity = conn.execute("""SELECT COUNT(DISTINCT a.session_id) AS observed, SUM(a.active_ms)/1000.0 AS seconds
        FROM learning_activity a JOIN sessions s ON s.session_id=a.session_id WHERE s.user_id=? AND a.phase='training'""", (user_id,)).fetchone()
    reflections = conn.execute("""SELECT COUNT(*) FROM learning_reflections r JOIN sessions s ON s.session_id=r.session_id
        WHERE s.user_id=? AND r.acknowledged=1""", (user_id,)).fetchone()[0]
    return {"completed_sessions": completed, "reflected_sessions": reflections,
            "repractice_sessions": sum(max(0, count - 1) for count in topics.values()),
            "observed_sessions": activity["observed"], "training_active_seconds": activity["seconds"]}
