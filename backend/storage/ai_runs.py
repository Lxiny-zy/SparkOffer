"""Durable training execution identity and bounded event history."""
import hashlib
import json
import logging
import time
import uuid

from backend.storage.database import get_db, reset_stale_transaction, write_tx


class RunConflict(ValueError):
    pass

logger = logging.getLogger("uvicorn")
EVENT_LIMIT = 500


def _reduce_snapshot(snapshot, event):
    """Public business state only; never collect model reasoning/token deltas."""
    kind = event.get("type")
    if kind in {"question", "question_update"} and isinstance(event.get("data"), dict):
        incoming = event["data"]
        questions = snapshot.setdefault("questions", [])
        for index, question in enumerate(questions):
            if str(question.get("id")) == str(incoming.get("id")):
                questions[index] = {**question, **incoming}
                break
        else:
            if len(questions) < 15:
                questions.append(incoming)
    elif kind == "pipeline_stage":
        stages = snapshot.setdefault("stages", {})
        key = str(event.get("stage", ""))
        if key in stages or len(stages) < 32:
            stages[key] = {**stages.get(key, {}), **event}
    elif kind == "quality":
        snapshot["quality"] = event.get("data")
    return snapshot


def _session_result(session, extra=None):
    """Freeze the committed artifact, overriding any stale stream preview."""
    meta = json.loads(session["meta"] or "{}")
    result = {**(extra or {}), "session_id": session["session_id"],
              "mode": session["mode"], "topic": session["topic"],
              "questions": json.loads(session["questions"] or "[]"),
              "meta": meta, "quality": meta.get("question_quality")}
    artifact = {key: result[key] for key in ("mode", "topic", "questions", "quality")}
    artifact["schema"] = "training-preparation-v1"
    encoded = json.dumps(artifact, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    result["artifact_digest"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    result["artifact_schema"] = artifact["schema"]
    return result


def _is_pending_resume_session(mode: object, raw_meta: object) -> bool:
    if mode != "resume":
        return False
    if isinstance(raw_meta, dict):
        meta = raw_meta
    else:
        try:
            meta = json.loads(raw_meta or "{}")
        except (TypeError, ValueError):
            return False
    return isinstance(meta, dict) and meta.get("initialization_status") == "pending"


def _public_run(conn, row):
    out = dict(row)
    out["result"] = json.loads(out["result"]) if out["result"] else None
    for key in ("payload", "payload_hash", "claim_token", "claim_until", "request_key", "snapshot", "attempt_start"):
        out.pop(key, None)
    if out["session_id"]:
        sess = conn.execute(
            "SELECT mode, meta FROM sessions WHERE session_id=? AND user_id=?",
            (out["session_id"], out["user_id"]),
        ).fetchone()
        if sess is None:
            out.update(status="deleted", session_id=None, result=None, error="该训练记录已删除")
        elif _is_pending_resume_session(sess["mode"], sess["meta"]):
            out["session_id"] = None
            out["result"] = None
    return out


def ensure_tables():
    conn = reset_stale_transaction(get_db())
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS ai_runs (
            run_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_key TEXT NOT NULL,
            kind TEXT NOT NULL, payload TEXT NOT NULL, payload_hash TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', claim_token TEXT, claim_until REAL,
            session_id TEXT, result TEXT, error TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, request_key)
        );
        CREATE TABLE IF NOT EXISTS ai_run_events (
            run_id TEXT NOT NULL, seq INTEGER NOT NULL, data TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(run_id, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_ai_runs_user ON ai_runs(user_id, created_at DESC);
    """)
    with write_tx(conn, immediate=True):
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ai_runs)")}
        for name, definition in {"event_seq": "INTEGER NOT NULL DEFAULT 0",
                                 "attempt": "INTEGER NOT NULL DEFAULT 1",
                                 "attempt_start": "INTEGER NOT NULL DEFAULT 0",
                                 "snapshot": "TEXT NOT NULL DEFAULT '{}'"}.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE ai_runs ADD COLUMN {name} {definition}")
        if {"status", "user_id", "claim_until"} <= columns:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ai_runs_active "
                "ON ai_runs(status, user_id, claim_until) "
                "WHERE status IN ('queued', 'running')"
            )
        if {"user_id", "session_id"} <= columns:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ai_runs_user_session "
                "ON ai_runs(user_id, session_id) "
                "WHERE session_id IS NOT NULL"
            )
        if "snapshot" not in columns:
            # Existing event logs remain readable after upgrading the schema.
            for run in conn.execute("SELECT run_id FROM ai_runs").fetchall():
                snapshot, seq = {}, 0
                for event in conn.execute("SELECT seq,data FROM ai_run_events WHERE run_id=? ORDER BY seq", (run["run_id"],)):
                    snapshot = _reduce_snapshot(snapshot, json.loads(event["data"]))
                    seq = event["seq"]
                conn.execute("UPDATE ai_runs SET event_seq=?,snapshot=? WHERE run_id=?", (seq, json.dumps(snapshot, ensure_ascii=False), run["run_id"]))


def _is_worker_active(run_id: str) -> bool:
    from backend import training_runs
    return training_runs.is_active(run_id)


def _reconcile_row_in_tx(conn, row, *, error_message: str) -> bool:
    """Reconcile a running/orphaned row inside an active write transaction.

    Returns True if reconciled to ``succeeded``, False if marked ``interrupted``.
    """
    session = (
        conn.execute(
            "SELECT * FROM sessions WHERE session_id=? AND user_id=?",
            (row["session_id"], row["user_id"]),
        ).fetchone()
        if row["session_id"]
        else None
    )
    meta = json.loads(session["meta"] or "{}") if session else {}
    ready = session is not None and (
        session["mode"] != "resume" or meta.get("initialization_status") == "ready"
    )
    if ready:
        result = _session_result(session)
        conn.execute(
            "UPDATE ai_runs SET status='succeeded',result=?,error=NULL,claim_token=NULL,claim_until=NULL,updated_at=CURRENT_TIMESTAMP WHERE run_id=?",
            (json.dumps(result, ensure_ascii=False), row["run_id"]),
        )
        return True
    if session is not None:
        from backend.storage.sessions import discard_unready_resume
        discard_unready_resume(conn, row["session_id"], row["user_id"])
    conn.execute(
        "UPDATE ai_runs SET status='interrupted',error=?,claim_token=NULL,claim_until=NULL,updated_at=CURRENT_TIMESTAMP WHERE run_id=?",
        (error_message, row["run_id"]),
    )
    if row["kind"] == "workspace":
        task_id = json.loads(row["payload"])["task_id"]
        conn.execute(
            "UPDATE training_tasks SET claim_token=NULL,claim_until=NULL WHERE id=? AND user_id=? AND session_id IS NULL",
            (task_id, row["user_id"]),
        )
    return False


def _reconcile_pending_action_receipts(conn, run_ids: list[str] | None = None) -> None:
    if run_ids is not None and not run_ids:
        return
    from backend.storage.assistant_actions import record_result
    sql = (
        "SELECT r.* FROM ai_runs r "
        "JOIN assistant_actions a ON r.request_key='action:'||a.action_id AND r.user_id=a.user_id "
        "WHERE r.status='succeeded' AND a.status='pending'"
    )
    params: list = []
    if run_ids:
        placeholders = ",".join("?" for _ in run_ids)
        sql += f" AND r.run_id IN ({placeholders})"
        params.extend(run_ids)
    for row in conn.execute(sql, params).fetchall():
        try:
            record_result(row["request_key"][7:], row["user_id"], True, row["session_id"])
        except (LookupError, ValueError):
            logger.warning("Cannot reconcile action receipt for run %s", row["run_id"])


def reconcile_expired(*, run_id: str | None = None, user_id: str | None = None) -> int:
    """Lazily reconcile expired ``running`` rows that have no active in-process worker."""
    conn = get_db()
    now = time.time()
    sql = "SELECT run_id FROM ai_runs WHERE status='running' AND COALESCE(claim_until, 0)<=?"
    params: list = [now]
    if run_id is not None:
        sql += " AND run_id=?"
        params.append(run_id)
    if user_id is not None:
        sql += " AND user_id=?"
        params.append(user_id)
    candidates = [
        r["run_id"] for r in conn.execute(sql, params).fetchall()
        if not _is_worker_active(r["run_id"])
    ]
    if not candidates:
        return 0
    reconciled_succeeded: list[str] = []
    count = 0
    with write_tx(conn, immediate=True):
        check_now = time.time()
        for cid in candidates:
            if _is_worker_active(cid):
                continue
            row = conn.execute(
                "SELECT * FROM ai_runs WHERE run_id=? AND status='running' AND COALESCE(claim_until, 0)<=?",
                (cid, check_now),
            ).fetchone()
            if row is None:
                continue
            if _reconcile_row_in_tx(
                conn, row, error_message="训练准备已超时中断，请查看训练记录后重新发起。",
            ):
                reconciled_succeeded.append(cid)
            count += 1
    _reconcile_pending_action_receipts(conn, reconciled_succeeded)
    return count


def _check_queue_capacity_in_tx(conn, user_id: str, *, retry_message: bool = False) -> None:
    queued = conn.execute(
        "SELECT COUNT(*) FROM ai_runs WHERE user_id=? AND status IN ('queued','running')",
        (user_id,),
    ).fetchone()[0]
    if queued >= 3:
        raise RunConflict(
            "已有三项训练正在准备，请稍后重试"
            if retry_message
            else "已有三项训练正在准备，请先等待已有任务完成"
        )
    if conn.execute("SELECT COUNT(*) FROM ai_runs WHERE status IN ('queued','running')").fetchone()[0] >= 32:
        raise RunConflict("训练准备队列已满，请稍后重试")


def _reset_for_new_attempt_in_tx(conn, run_id: str) -> None:
    conn.execute(
        "UPDATE ai_runs SET status='queued',session_id=NULL,result=NULL,error=NULL,"
        "claim_token=NULL,claim_until=NULL,attempt=attempt+1,attempt_start=event_seq+1,"
        "event_seq=event_seq+1,snapshot='{}',updated_at=CURRENT_TIMESTAMP WHERE run_id=?",
        (run_id,),
    )
    conn.execute("DELETE FROM ai_run_events WHERE run_id=?", (run_id,))


def get_run(run_id, user_id, *, private=False, reconcile=False):
    if reconcile:
        reconcile_expired(run_id=run_id, user_id=user_id)
    row = get_db().execute("SELECT * FROM ai_runs WHERE run_id=? AND user_id=?", (run_id, user_id)).fetchone()
    if row is None:
        return None
    if private:
        out = dict(row)
        out["result"] = json.loads(out["result"]) if out["result"] else None
        out["payload"] = json.loads(out["payload"])
        return out
    return _public_run(get_db(), row)


def list_summaries(user_id):
    sql = """SELECT r.run_id,r.kind,r.status,r.session_id,r.error,r.created_at,r.attempt,r.claim_until,
        s.session_id AS existing_session,s.mode AS session_mode,s.topic,
        s.review IS NOT NULL AND s.review!='' AS reviewed,
        COALESCE(json_extract(COALESCE(NULLIF(s.meta,''),'{}'),'$.initialization_status'),'') AS init_status,
        json_extract(s.meta,'$.question_quality') AS quality
        FROM ai_runs r LEFT JOIN sessions s ON s.session_id=r.session_id AND s.user_id=r.user_id
        WHERE r.user_id=? ORDER BY r.created_at DESC,r.rowid DESC LIMIT 20"""
    conn = get_db()
    rows = conn.execute(sql, (user_id,)).fetchall()
    now = time.time()
    if any(
        r["status"] == "running" and (r["claim_until"] or 0) <= now and not _is_worker_active(r["run_id"])
        for r in rows
    ):
        if reconcile_expired(user_id=user_id):
            rows = conn.execute(sql, (user_id,)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item.pop("claim_until", None)
        existing = item.pop("existing_session")
        session_mode = item.pop("session_mode", None)
        init_status = item.pop("init_status", "")
        quality = item.pop("quality")
        pending_resume = bool(existing and session_mode == "resume" and init_status == "pending")
        if item["session_id"] and not existing:
            item.update(status="deleted", session_id=None)
        elif pending_resume:
            item["session_id"] = None
            item["reviewed"] = 0
        item["result"] = (
            {"session_id": item["session_id"], "quality": json.loads(quality) if quality else None}
            if (existing and not pending_resume)
            else None
        )
        result.append(item)
    return result


def create_run(user_id, request_key, kind, payload):
    reconcile_expired(user_id=user_id)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    with write_tx(get_db(), immediate=True) as conn:
        row = conn.execute("SELECT * FROM ai_runs WHERE user_id=? AND request_key=?", (user_id, request_key)).fetchone()
        if row:
            if row["kind"] != kind or row["payload_hash"] != digest:
                raise RunConflict("同一操作标识对应的参数已改变，请刷新后重新操作")
            run_id = row["run_id"]
            if row["status"] in {"failed", "interrupted"}:
                has_session = bool(
                    row["session_id"]
                    and conn.execute(
                        "SELECT 1 FROM sessions WHERE session_id=? AND user_id=?",
                        (row["session_id"], user_id),
                    ).fetchone()
                )
                if not has_session:
                    _check_queue_capacity_in_tx(conn, user_id, retry_message=True)
                    _reset_for_new_attempt_in_tx(conn, run_id)
        else:
            # Bound durable admission, not just model-call concurrency.
            _check_queue_capacity_in_tx(conn, user_id, retry_message=False)
            run_id = uuid.uuid4().hex
            conn.execute("INSERT INTO ai_runs(run_id,user_id,request_key,kind,payload,payload_hash) VALUES(?,?,?,?,?,?)", (run_id, user_id, request_key, kind, encoded, digest))
    return get_run(run_id, user_id)


def claim(run_id, user_id, duration):
    token = uuid.uuid4().hex
    with write_tx(get_db()) as conn:
        cursor = conn.execute("UPDATE ai_runs SET status='running',claim_token=?,claim_until=?,updated_at=CURRENT_TIMESTAMP WHERE run_id=? AND user_id=? AND status='queued'", (token, time.time() + duration, run_id, user_id))
    return token if cursor.rowcount else None


def link_session(conn, run_id, user_id, token, session_id):
    cursor = conn.execute("UPDATE ai_runs SET session_id=?,updated_at=CURRENT_TIMESTAMP WHERE run_id=? AND user_id=? AND status='running' AND claim_token=? AND claim_until>? AND session_id IS NULL", (session_id, run_id, user_id, token, time.time()))
    if not cursor.rowcount:
        raise RunConflict("任务已被更新，本次生成不能保存")


def append_event(run_id, user_id, token, event):
    if event.get("type") not in {"question", "question_update", "pipeline_stage", "quality", "progress"}:
        return
    with write_tx(get_db(), immediate=True) as conn:
        row = conn.execute("SELECT event_seq,snapshot FROM ai_runs WHERE run_id=? AND user_id=? AND claim_token=? AND status='running' AND claim_until>?", (run_id, user_id, token, time.time())).fetchone()
        if not row:
            raise RunConflict("任务已过期")
        seq = row["event_seq"] + 1
        snapshot = _reduce_snapshot(json.loads(row["snapshot"]), event)
        conn.execute("INSERT INTO ai_run_events(run_id,seq,data) VALUES(?,?,?)", (run_id, seq, json.dumps(event, ensure_ascii=False)))
        conn.execute("UPDATE ai_runs SET event_seq=?,snapshot=? WHERE run_id=?", (seq, json.dumps(snapshot, ensure_ascii=False), run_id))
        conn.execute("DELETE FROM ai_run_events WHERE run_id=? AND seq<=?", (run_id, seq - EVENT_LIMIT))


def events(run_id, user_id, after=0):
    replay = read_replay(run_id, user_id, after)
    return replay["events"] if replay else []


def read_replay(run_id, user_id, after=0):
    """Read terminal state, cursor and events from one SQLite read snapshot.

    A retry or evicted cursor requires replacing the preview with the snapshot.
    The cursor is monotonic for the whole run, including explicit retries.
    """
    reconcile_expired(run_id=run_id, user_id=user_id)
    conn = reset_stale_transaction(get_db())
    with conn:
        conn.execute("BEGIN")
        row = conn.execute("SELECT * FROM ai_runs WHERE run_id=? AND user_id=?", (run_id, user_id)).fetchone()
        if row is None:
            return None
        run = _public_run(conn, row)
        snapshot = json.loads(row["snapshot"])
        rows = conn.execute("SELECT seq,data FROM ai_run_events WHERE run_id=? ORDER BY seq", (run_id,)).fetchall()
        reset = after < row["attempt_start"] or after > row["event_seq"] or bool(rows and after < rows[0]["seq"] - 1)
        history = [{**json.loads(event["data"]), "run_id": run_id, "event_seq": event["seq"]}
                   for event in rows if event["seq"] > after]
        if run["status"] == "deleted":
            snapshot, history = {}, []
        elif run["status"] == "succeeded" and run["result"]:
            # Frozen at commit: later answering/editing does not rewrite replay.
            result = run["result"]
            snapshot.update(questions=result.get("questions", snapshot.get("questions", [])), quality=result.get("quality"))
        return {"run": run, "cursor": row["event_seq"], "attempt": row["attempt"],
                "reset": reset, "snapshot": snapshot, "events": history}


def finish(run_id, user_id, token, result=None, error=None):
    with write_tx(get_db(), immediate=True) as conn:
        recovered_commit = False
        if result:
            owned = conn.execute(
                "SELECT session_id FROM ai_runs WHERE run_id=? AND user_id=? AND claim_token=? AND status='running' AND claim_until>?",
                (run_id, user_id, token, time.time()),
            ).fetchone()
            if owned is None:
                return False
            session_id = result.get("session_id")
            session = conn.execute("SELECT * FROM sessions WHERE session_id=? AND user_id=?", (session_id, user_id)).fetchone()
            if owned["session_id"] != session_id or session is None or (session["mode"] == "resume" and json.loads(session["meta"] or "{}").get("initialization_status") != "ready"):
                raise RunConflict("任务结果未关联可用的训练会话")
            result = _session_result(session, result)
        else:
            owned = conn.execute(
                "SELECT * FROM ai_runs WHERE run_id=? AND user_id=? AND claim_token=? AND status='running'",
                (run_id, user_id, token),
            ).fetchone()
            if owned is None:
                return False
            # A stream/observer can fail after create_session has already
            # committed its artifact. Publish that durable artifact as success
            # immediately instead of leaving the run failed until the next
            # process restart. An unready resume initializer is deliberately
            # left failed with its session_id intact: its synchronous worker may
            # still be running, so only startup recovery may discard it safely.
            session = (
                conn.execute(
                    "SELECT * FROM sessions WHERE session_id=? AND user_id=?",
                    (owned["session_id"], user_id),
                ).fetchone()
                if owned["session_id"]
                else None
            )
            ready = session is not None and (
                session["mode"] != "resume"
                or json.loads(session["meta"] or "{}").get("initialization_status") == "ready"
            )
            if ready:
                result = _session_result(session)
                session_id = owned["session_id"]
                recovered_commit = True
            else:
                session_id = None  # preserve the claimed id via COALESCE below
        cursor = conn.execute(
            "UPDATE ai_runs SET status=?,result=?,error=?,session_id=COALESCE(session_id,?),claim_token=NULL,claim_until=NULL,updated_at=CURRENT_TIMESTAMP WHERE run_id=? AND user_id=? AND claim_token=? AND status='running'",
            ("succeeded" if result else "failed", json.dumps(result, ensure_ascii=False) if result else None, None if recovered_commit else error, session_id if result else None, run_id, user_id, token),
        )
    return bool(cursor.rowcount)


def recover():
    """Single-worker startup: preserve committed results, don't replay side effects."""
    conn = get_db()
    rows = conn.execute("SELECT * FROM ai_runs WHERE status='running' OR (status IN ('failed','interrupted') AND session_id IS NOT NULL)").fetchall()
    with write_tx(conn):
        for row in rows:
            _reconcile_row_in_tx(
                conn, row, error_message="服务重启中断了本次准备，请查看训练记录后重新发起。",
            )
    # Reconcile a restart between session/run completion and action receipt.
    _reconcile_pending_action_receipts(conn)
    return [dict(row) for row in conn.execute("SELECT run_id,user_id FROM ai_runs WHERE status='queued'").fetchall()]


def retry(run_id, user_id):
    reconcile_expired(user_id=user_id)
    with write_tx(get_db(), immediate=True) as conn:
        row = conn.execute("SELECT * FROM ai_runs WHERE run_id=? AND user_id=?", (run_id, user_id)).fetchone()
        if not row:
            raise LookupError("训练任务不存在")
        if row["status"] not in {"failed", "interrupted"}:
            raise RunConflict("该任务尚未失败或已经完成，请查看现有状态")
        if row["session_id"] and conn.execute("SELECT 1 FROM sessions WHERE session_id=? AND user_id=?", (row["session_id"], user_id)).fetchone():
            # A timed-out synchronous initializer may still hold its execution
            # slot. Only startup reconciliation knows the old worker is gone.
            raise RunConflict("本次任务已有训练记录，请先查看该记录，不重复创建")
        _check_queue_capacity_in_tx(conn, user_id, retry_message=True)
        _reset_for_new_attempt_in_tx(conn, run_id)
    return get_run(run_id, user_id)
