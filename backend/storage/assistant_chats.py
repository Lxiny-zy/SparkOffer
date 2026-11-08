"""助手对话历史持久化 (SQLite)."""

from backend.storage.database import get_db


def save_message(user_id: str, role: str, content: str):
    """Save a complete chat message. Retention is an explicit user action."""
    conn = get_db()
    conn.execute(
        "INSERT INTO assistant_chats (user_id, role, content) VALUES (?, ?, ?)",
        (user_id, role, content),
    )
    # Commit the insert immediately so a later trim failure (e.g. a lock timeout)
    # can never roll back / discard the message we just saved.
    conn.commit()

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
    """Delete all chat history for a user."""
    conn = get_db()
    conn.execute("DELETE FROM assistant_chats WHERE user_id = ?", (user_id,))
    conn.commit()
