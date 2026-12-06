"""Shared in-memory session stores + persistence helpers.

Centralises the four in-memory dicts and the save/get/del helpers
so that every router can import them without circular deps.

Includes TTL-based eviction to prevent unbounded memory growth.
"""
import time
import threading
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage

from backend.storage.database import get_db
from backend.storage.live_sessions import (
    save_live_session, load_live_session, delete_live_session,
)

_FOREIGN_ENTRY = object()


class TTLDict:
    """Dictionary with per-entry TTL eviction.

    Entries are evicted lazily on access and periodically via cleanup().
    Default TTL: 2 hours.
    """

    def __init__(self, default_ttl: float = 7200.0, max_size: int = 200):
        self._data: dict[str, tuple[float, dict]] = {}  # key -> (expire_time, value)
        self._default_ttl = default_ttl
        self._max_size = max_size
        self._lock = threading.Lock()

    def __setitem__(self, key: str, value: dict):
        with self._lock:
            self._data[key] = (time.time() + self._default_ttl, value)
            # Evict least-recently-used if over max size. Access refreshes the
            # expiry (see __getitem__), so the min-by-expiry entry is the LRU one.
            if len(self._data) > self._max_size:
                self._evict_expired()
                if len(self._data) > self._max_size:
                    lru_key = min(self._data, key=lambda k: self._data[k][0])
                    del self._data[lru_key]

    def __getitem__(self, key: str) -> dict:
        with self._lock:
            if key not in self._data:
                raise KeyError(key)
            expire, value = self._data[key]
            if time.time() > expire:
                del self._data[key]
                raise KeyError(key)
            # Refresh TTL on access: live sessions expire on 2h of INACTIVITY,
            # not 2h after creation — an active interview should stay warm.
            self._data[key] = (time.time() + self._default_ttl, value)
            return value

    def __contains__(self, key: str) -> bool:
        with self._lock:
            if key not in self._data:
                return False
            expire, _ = self._data[key]
            if time.time() > expire:
                del self._data[key]
                return False
            return True

    def get(self, key: str, default=None):
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return default
            expire, value = entry
            if time.time() > expire:
                del self._data[key]
                return default
            self._data[key] = (time.time() + self._default_ttl, value)
            return value

    def get_for_user(self, key: str, user_id: str, default=None):
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return default
            expire, value = entry
            if time.time() > expire:
                del self._data[key]
                return default
            owner = value.get("user_id") if isinstance(value, dict) else None
            if owner is not None and owner != user_id:
                return _FOREIGN_ENTRY
            self._data[key] = (time.time() + self._default_ttl, value)
            return value

    def pop_for_user(self, key: str, user_id: str, *, allow_unowned: bool = True, default=None):
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return default
            expire, value = entry
            if time.time() > expire:
                del self._data[key]
                return default
            owner = value.get("user_id") if isinstance(value, dict) else None
            if owner is not None and owner != user_id:
                return default
            if owner is None and not allow_unowned:
                return default
            del self._data[key]
            return value

    def pop(self, key: str, default=None):
        with self._lock:
            entry = self._data.pop(key, None)
            if entry is None:
                return default
            _, value = entry
            return value

    def _evict_expired(self):
        """Remove all expired entries (must be called with lock held)."""
        now = time.time()
        expired = [k for k, (exp, _) in self._data.items() if now > exp]
        for k in expired:
            del self._data[k]

    def cleanup(self):
        """Public cleanup method for periodic eviction."""
        with self._lock:
            self._evict_expired()


# Session stores with TTL (2 hours for active sessions)
graphs: TTLDict = TTLDict(default_ttl=7200.0, max_size=100)
drill_sessions: TTLDict = TTLDict(default_ttl=7200.0, max_size=200)
job_prep_sessions: TTLDict = TTLDict(default_ttl=7200.0, max_size=200)
algorithm_sessions: TTLDict = TTLDict(default_ttl=7200.0, max_size=200)

# RAG-eval background-job progress (transient; polled by the dashboard). Not
# persisted to SQLite — the durable result lands in the rag_eval_runs table.
rag_eval_jobs: TTLDict = TTLDict(default_ttl=7200.0, max_size=200)

_MSG_TYPE_MAP = {"human": HumanMessage, "ai": AIMessage, "system": SystemMessage}


def _has_foreign_db_owner(session_id: str, user_id: str) -> bool:
    try:
        row = get_db().execute(
            "SELECT user_id FROM live_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
    except Exception:
        return False
    return bool(row is not None and row["user_id"] and row["user_id"] != user_id)


def save_live(store: dict, session_id: str, session_type: str, user_id: str, data: dict):
    if isinstance(data, dict) and data.get("user_id") is None:
        data = {**data, "user_id": user_id}
    persist_data = dict(data)
    if session_type == "algorithm" and "messages" in persist_data:
        persist_data["messages"] = [
            {"type": getattr(m, "type", "unknown"), "content": m.content}
            for m in persist_data["messages"]
        ]
    save_live_session(session_id, session_type, user_id, persist_data)
    store[session_id] = data


def get_live(store: dict, session_id: str, session_type: str, user_id: str):
    if hasattr(store, "get_for_user"):
        cached = store.get_for_user(session_id, user_id)
        if cached is _FOREIGN_ENTRY:
            return None
        if cached is not None:
            return cached
    else:
        cached = store.get(session_id)
        if cached is not None:
            if isinstance(cached, dict) and cached.get("user_id") not in (None, user_id):
                return None
            return cached
    # Scope the persistent fallback to this store's type: the live_sessions table
    # is shared across modes, so a type-blind read would return another mode's row
    # (e.g. a resume row surfacing in the drill branch -> KeyError on 'questions').
    data = load_live_session(session_id, user_id, session_type)
    if data is None:
        return None
    if session_type == "algorithm" and "messages" in data:
        data["messages"] = [
            _MSG_TYPE_MAP.get(m["type"], HumanMessage)(content=m["content"])
            for m in data["messages"]
        ]
    if isinstance(data, dict) and data.get("user_id") is None:
        data["user_id"] = user_id
    store[session_id] = data
    return data


def del_live(store: dict, session_id: str, user_id: str):
    deleted_db = delete_live_session(session_id, user_id)
    allow_unowned = deleted_db or not _has_foreign_db_owner(session_id, user_id)
    if hasattr(store, "pop_for_user"):
        store.pop_for_user(session_id, user_id, allow_unowned=allow_unowned)
        return
    cached = store.get(session_id)
    if isinstance(cached, dict):
        owner = cached.get("user_id")
        if owner is not None and owner != user_id:
            return
        if owner is None and not allow_unowned:
            return
    store.pop(session_id, None)
