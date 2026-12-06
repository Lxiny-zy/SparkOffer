"""Persist action intent separately from its client-observed execution result."""
import json
import uuid

from backend.storage.database import get_db


def create_action(user_id: str, mode: str, topic: str | None) -> str:
    from backend.utils.request_context import get_run_id
    run_id = get_run_id()
    turn_id = run_id if run_id.startswith("assistant-") else ""
    action_id = uuid.uuid5(uuid.NAMESPACE_URL, f"assistant:{user_id}:{turn_id}").hex if turn_id else uuid.uuid4().hex
    conn = get_db()
    with conn:
        if turn_id:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM assistant_turns WHERE turn_id=? AND user_id=? AND status='running'",(turn_id,user_id)).fetchone():
                raise LookupError("助手执行已结束或清除")
        existing=conn.execute("SELECT mode,topic FROM assistant_actions WHERE action_id=? AND user_id=?",(action_id,user_id)).fetchone()
        if existing and (existing["mode"]!=mode or existing["topic"]!=topic):
            raise ValueError("本轮已有不同训练动作")
        conn.execute("INSERT OR IGNORE INTO assistant_actions(action_id, user_id, mode, topic) VALUES (?, ?, ?, ?)",(action_id,user_id,mode,topic))
    return action_id


def clear_pending(conn, user_id: str) -> None:
    """Cancel unfinished pending actions when chat history is cleared."""
    conn.execute(
        "UPDATE assistant_actions SET status='cleared', completed_at=CURRENT_TIMESTAMP "
        "WHERE user_id=? AND status='pending'",
        (user_id,),
    )


def record_result(action_id: str, user_id: str, succeeded: bool, session_id: str | None) -> dict:
    """Verify owner/mode/topic/readiness and commit a receipt exactly once.

    This confirms an existing session; it does not make client-side session
    creation exactly-once. Replayed identical receipts are harmless, conflicting
    receipts fail instead of overwriting history.
    """
    conn = get_db()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM assistant_actions WHERE action_id=? AND user_id=?",
            (action_id, user_id),
        ).fetchone()
        if row is None:
            raise LookupError("Action not found")
        if row["status"] in {"cleared", "cancelled"}:
            return {
                "status": row["status"],
                "session_id": row["session_id"],
                "message": "对话历史已清空，不再写入执行回执。",
                "reused": True,
            }
        status = "succeeded" if succeeded else "failed"
        session_id = session_id if succeeded else None
        run = conn.execute("SELECT session_id,status FROM ai_runs WHERE user_id=? AND request_key=?", (user_id, f"action:{action_id}")).fetchone()
        if run is not None and not succeeded:
            # Observer disconnection is not execution failure while the worker is
            # still queued or running. Once the run reaches a terminal failure or
            # interruption state, record the failure receipt instead of leaving
            # the action pending forever.
            if run["status"] == "succeeded":
                succeeded, status, session_id = True, "succeeded", run["session_id"]
            elif run["status"] in {"queued", "running"}:
                return {"status": "pending", "session_id": run["session_id"], "message": "训练结果尚未确认，请在工作台查看准备记录。", "reused": False}
        if row["status"] != "pending":
            if row["status"] != status or row["session_id"] != session_id:
                raise ValueError("Action already has a different result")
            return {"status": status, "session_id": session_id, "reused": True}
        if succeeded:
            if run is not None and (run["status"] != "succeeded" or run["session_id"] != session_id):
                raise ValueError("Session is not the completed result of this action")
            session = conn.execute(
                "SELECT * FROM sessions WHERE session_id=? AND user_id=? "
                "AND julianday(created_at) >= julianday(?)",
                (session_id, user_id, row["created_at"]),
            ).fetchone()
            if session is None or session["mode"] != row["mode"] or session["topic"] != row["topic"]:
                raise ValueError("Session does not match the action")
            if row["mode"] == "resume":
                meta = json.loads(session["meta"] or "{}")
                if meta.get("initialization_status") != "ready":
                    raise ValueError("Session is not ready")
            elif not json.loads(session["questions"] or "[]"):
                raise ValueError("Session has no questions")
        conn.execute(
            "UPDATE assistant_actions SET status=?, session_id=?, completed_at=CURRENT_TIMESTAMP WHERE action_id=?",
            (status, session_id, action_id),
        )
        if succeeded:
            message = f"训练已创建，会话 ID：{session_id}。"
        elif run is not None and run["status"] in {"failed", "interrupted"}:
            message = "训练准备未能完成，可在工作台查看准备记录并重试。"
        else:
            message = "浏览器报告训练启动失败或连接中断，创建结果尚未确认，请先检查训练历史。"
        conn.execute(
            "INSERT INTO assistant_chats(user_id, role, content) VALUES (?, 'assistant', ?)",
            (user_id, message),
        )
    return {"status": status, "session_id": session_id, "message": message, "reused": False}
