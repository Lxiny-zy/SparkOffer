"""Conservative, bounded compaction of one published resume checkpoint thread.

Session ownership, age and leases belong to the caller in the application DB.
All graph reads here use the explicitly supplied SQLite file, never a global
saver or a model. An unsupported layout/state is left for human inspection.
"""
from collections import Counter
from contextlib import closing, nullcontext
from pathlib import Path
import logging
import sqlite3

logger = logging.getLogger("uvicorn")
_META_LIMIT = 2048
_WRITES_LIMIT = 8192
_IO_BUDGET = 8 * 1024 * 1024
_SCOPE = "thread_id=? AND checkpoint_ns=''"
_COLUMNS = {
    "checkpoints": ("thread_id checkpoint_ns checkpoint_id parent_checkpoint_id type checkpoint metadata", 3),
    "writes": ("thread_id checkpoint_ns checkpoint_id task_id idx task_path channel type value", 5),
}


class _Unsafe(Exception):
    pass


def _check_schema(c):
    entries = c.execute("SELECT type, name FROM sqlite_schema WHERE type IN ('table','view','trigger') "
                        "AND name NOT GLOB 'sqlite_*' LIMIT 3").fetchall()
    if set(entries) != {("table", name) for name in _COLUMNS}:
        raise _Unsafe
    for table, (cols, pk_len) in _COLUMNS.items():
        info = c.execute(f"PRAGMA table_xinfo({table})").fetchall()
        keys = [name for pos, name in sorted((r[5], r[1]) for r in info if r[5])]
        if {r[1] for r in info} != set(cols.split()) or keys != cols.split()[:pk_len]:
            raise _Unsafe
        for _, name, typ, notnull, _, _, hidden in info:
            expected = "BLOB" if name in {"checkpoint", "metadata", "value"} else "INTEGER" if name == "idx" else "TEXT"
            required = name in {*keys, "task_path", "channel"}
            if hidden or typ.upper() != expected or bool(notnull) != required:
                raise _Unsafe
        if c.execute(f"PRAGMA foreign_key_list({table})").fetchone():
            raise _Unsafe


def _keep(c, tid, expected, completed, parents, sizes, writes):
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
    from langgraph.checkpoint.sqlite import SqliteSaver
    from backend.graphs.resume_interview import compile_resume_interview
    from backend.graphs.resume_reconciliation import visible

    # We have checked the exact v3.1.3 table layout. Do not call saver.setup():
    # it performs DDL even when only retrieving an existing snapshot.
    saver = SqliteSaver(c, serde=JsonPlusSerializer(allowed_msgpack_modules=()))
    saver.is_setup = True
    saver._has_task_path = True
    graph = compile_resume_interview("retention-read-only", checkpointer=saver)
    ids = list(parents)  # SQL: newest first, just like SqliteSaver.list(limit=100)
    head = ids[0]
    if writes[head] or sizes[head] > _IO_BUDGET:
        raise _Unsafe

    def state(cid):
        config = {"configurable": {"thread_id": tid, "checkpoint_ns": "", "checkpoint_id": cid}}
        saved = saver.get_tuple(config)
        if (not saved or saved.checkpoint.get("v") != 4 or saved.checkpoint.get("id") != cid
                or saved.metadata.get("parents") != {}):
            raise _Unsafe
        # Exactly the LangGraph implementation used by get_state_history;
        # do not re-read the same (potentially large) checkpoint and writes.
        return graph._prepare_state_snapshot(saved.config, saved)

    latest = state(head)
    vals = latest.values
    if (not isinstance(vals.get("system_prompt"), str) or not vals["system_prompt"].strip()
            or not isinstance(vals.get("questions_asked"), list) or not isinstance(vals.get("eval_history"), list)
            or vals.get("phase") not in {"greeting", "self_intro", "technical", "project_deep_dive", "reverse_qa", "end"}
            or tuple(latest.next or ()) not in ((), ("wait",)) or latest.interrupts
            or visible(vals.get("messages")) != expected or expected[-1][0] != "assistant"):
        raise _Unsafe
    keep = {head}
    if not completed:
        # Reconciliation follows actual parent pointers (NOT an ID-sorted slice).
        cid = head
        for _ in range(24):
            cid = parents[cid]
            if cid is None:
                break
            keep.add(cid)
        # Regeneration uses the first matching pre-ask in a *different*,
        # ID-sorted view. Prove that match in a small prefix, or retain the
        # complete original 100-row window, including siblings. Never invoke.
        messages = vals["messages"]
        if len(expected) > 1:
            hit = None
            budget = _IO_BUDGET - sizes[head]
            if len(messages) >= 2 and isinstance(messages[-2], HumanMessage) and isinstance(messages[-1], AIMessage) and messages[-1].id:
                for cid in ids[1:9]:
                    budget -= sizes[cid]
                    if budget < 0:
                        break
                    snap = state(cid)
                    ms = snap.values.get("messages") or []
                    if ("ask" in snap.next and ms and isinstance(ms[-1], HumanMessage)
                            and (not messages[-2].id or ms[-1].id == messages[-2].id)
                            and visible(ms) == expected[:-1]):
                        hit = cid
                        break
            if hit:
                keep.add(hit)
            else:
                keep.update(ids[:100])
    # Keep the immediate boundary parent and all writes of every protected row.
    keep.update(p for p in [parents[cid] for cid in keep] if p is not None)
    return keep


def _plan(c, tid, expected, completed, limit):
    _check_schema(c)
    for table in _COLUMNS:
        if (c.execute(f"SELECT 1 FROM {table} WHERE thread_id=? AND checkpoint_ns IS NULL LIMIT 1", (tid,)).fetchone()
                or c.execute(f"SELECT 1 FROM {table} WHERE thread_id=? AND checkpoint_ns>'' LIMIT 1", (tid,)).fetchone()):
            raise _Unsafe
    rows = c.execute(f"SELECT checkpoint_id,parent_checkpoint_id,type,length(checkpoint),length(metadata),rowid "
                     f"FROM checkpoints WHERE {_SCOPE} ORDER BY checkpoint_id DESC LIMIT ?", (tid, _META_LIMIT+1)).fetchall()
    if len(rows) < 3 or len(rows) > _META_LIMIT:
        return None
    parents = {cid: parent for cid, parent, *_ in rows}
    sizes = {}
    for cid, p, typ, size, meta, rowid in rows:
        if (not isinstance(cid, str) or not cid or typ != "msgpack" or not size or not meta
                or (p is not None and (p not in parents or p >= cid))):
            raise _Unsafe
        # The pinned graph writes a 7-field MessagePack fixmap starting with
        # the version pair ("v", 4). Refuse mixed/older encodings anywhere in
        # the thread; four-byte incremental reads avoid hydrating old states.
        with c.blobopen("checkpoints", "checkpoint", rowid, readonly=True) as blob:
            if blob.read(4) != b"\x87\xa1v\x04":
                raise _Unsafe
        sizes[cid] = size + meta
    wrows = c.execute(f"SELECT checkpoint_id,channel,length(value) FROM writes WHERE {_SCOPE} LIMIT ?",
                      (tid, _WRITES_LIMIT+1)).fetchall()
    if len(wrows) > _WRITES_LIMIT:
        return None
    writes = Counter()
    for cid, channel, size in wrows:
        if cid not in parents or channel in {"__error__", "__interrupt__", "__resume__"}:
            raise _Unsafe
        sizes[cid] += size or 0
        writes[cid] += 1
    keep = _keep(c, tid, expected, completed, parents, sizes, writes)
    victims = set()
    children = Counter(parents.values())
    edges_left, bytes_left, writes_left = 128, _IO_BUDGET, 1024
    for cid in reversed(parents):
        if cid in keep or sizes[cid] > bytes_left or children[cid] > edges_left or writes[cid] > writes_left:
            continue
        victims.add(cid)
        bytes_left -= sizes[cid]
        edges_left -= children[cid]
        writes_left -= writes[cid]
        if len(victims) == limit:
            break
    if not victims:
        return None
    # A kept snapshot stays byte-for-byte intact. Only sever outgoing history
    # pointers which would otherwise dangle (the required boundary is kept).
    frontier = [(tid, cid) for cid, p in parents.items() if p in victims and cid not in victims]
    return victims, frontier


def compact_resume_checkpoints(path, thread_id, *, completed, transcript, max_delete=64, publish_guard=None):
    """Return actual deleted (checkpoint, write) rows. Busy/unknown/racing => no-op."""
    from backend.graphs.resume_reconciliation import ResumeTranscriptConflict, visible

    if type(completed) is not bool or not thread_id or not isinstance(max_delete, int) or max_delete <= 0:
        return 0, 0
    try:
        expected = visible(transcript)
        if not expected or not Path(path).is_file():
            return 0, 0
        uri = Path(path).resolve().as_uri() + "?mode=rw"  # never create a missing DB
        with closing(sqlite3.connect(uri, uri=True, timeout=0.05, isolation_level=None)) as c:
            c.execute("PRAGMA query_only=ON")
            c.execute("BEGIN")
            version = c.execute("PRAGMA data_version").fetchone()[0]
            plan = _plan(c, thread_id, expected, completed, min(64, max_delete))
            c.rollback()
            if not plan:
                return 0, 0
            victims, frontier = plan
            placeholders = ','.join('?' for _ in victims)
            args = (thread_id, *victims)
            c.execute("PRAGMA query_only=OFF")
            with publish_guard() if publish_guard is not None else nullcontext(True) as allowed:
                if not allowed:
                    return 0, 0
                c.execute("BEGIN IMMEDIATE")
                if c.execute("PRAGMA data_version").fetchone()[0] != version:
                    c.rollback()
                    return 0, 0
                with c:  # rollback a partial cut before exiting the application DB guard
                    c.executemany(f"UPDATE checkpoints SET parent_checkpoint_id=NULL WHERE {_SCOPE} AND checkpoint_id=?", frontier)
                    writes = c.execute(f"DELETE FROM writes WHERE {_SCOPE} AND checkpoint_id IN ({placeholders})", args).rowcount
                    count = c.execute(f"DELETE FROM checkpoints WHERE {_SCOPE} AND checkpoint_id IN ({placeholders})", args).rowcount
                    if count != len(victims):
                        raise _Unsafe
                return count, writes
    except (_Unsafe, ResumeTranscriptConflict):
        logger.debug("Resume checkpoint compaction skipped: unverified state or layout")
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            logger.warning("Resume checkpoint compaction failed (%s)", type(exc).__name__)
    except Exception as exc:
        # Log only the class: unknown saver changes should not silently disable
        # maintenance, but exception text may contain part of a transcript.
        logger.warning("Resume checkpoint compaction failed (%s)", type(exc).__name__)
    return 0, 0
