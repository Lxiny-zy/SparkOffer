"""助手对话历史持久化 (SQLite)."""

from backend.storage.database import get_db, write_tx


def save_message(user_id: str, role: str, content: str):
    """Save a complete chat message. Retention is an explicit user action."""
    from backend.utils.request_context import get_run_id
    turn_id = get_run_id()
    is_turn = turn_id.startswith("assistant-")
    with write_tx(get_db(), immediate=is_turn) as conn:
        if is_turn:
            if not conn.execute("SELECT 1 FROM assistant_turns WHERE turn_id=? AND user_id=? AND status='running'", (turn_id,user_id)).fetchone():
                raise LookupError("助手记录已清除，迟到回复不能保存")
        conn.execute("INSERT INTO assistant_chats (user_id, role, content) VALUES (?, ?, ?)", (user_id,role,content))

def load_history(user_id: str, limit: int | None = 50) -> list[dict]:
    """Load the most recent N messages for a user, oldest first."""
    conn = get_db()
    rows = conn.execute(
        "SELECT role, content, created_at FROM assistant_chats "
        "WHERE user_id = ? ORDER BY id DESC" + (" LIMIT ?" if limit is not None else ""),
        (user_id, limit) if limit is not None else (user_id,),
    ).fetchall()
    # Reverse to chronological order
    return [{"role": r["role"], "content": r["content"], "created_at": r["created_at"]} for r in reversed(rows)]


def clear_history(user_id: str):
    """Delete all chat history for a user and fence pending action receipts."""
    from backend.storage.assistant_actions import clear_pending
    from backend.storage.assistant_turns import clear
    with write_tx(get_db(), immediate=True) as conn:
        clear(conn, user_id)
        clear_pending(conn, user_id)
        conn.execute("DELETE FROM assistant_chats WHERE user_id = ?", (user_id,))
