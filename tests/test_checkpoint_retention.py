"""Compaction only touches real, supported SQLite checkpoint state in temp files."""
from contextlib import contextmanager
import sqlite3

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from backend.graphs import resume_interview
from backend.graphs.resume_reconciliation import visible
from backend.storage.checkpoint_retention import compact_resume_checkpoints


@pytest.fixture
def thread(tmp_path, monkeypatch):
    path = tmp_path / "only-fixture.db"
    conn = sqlite3.connect(path, check_same_thread=False)
    saver = SqliteSaver(conn)
    monkeypatch.setattr(resume_interview, "retrieve_resume_chunks", lambda *a, **k: ["fixture resume"])
    monkeypatch.setattr(resume_interview, "_retrieve_all_topic_knowledge", lambda *_: "")
    monkeypatch.setattr(resume_interview, "get_profile_summary", lambda *_: "")
    class Model:
        def invoke(self, _): return AIMessage(content="fixture question")
    monkeypatch.setattr(resume_interview, "get_langchain_llm", Model)
    try:
        graph = resume_interview.compile_resume_interview("fixture", checkpointer=saver)
        cfg = {"configurable": {"thread_id": "tid"}}
        graph.invoke({}, cfg)
        graph.update_state(cfg, {"messages": [HumanMessage(content="first response")]})
        graph.invoke(None, cfg)
        graph.invoke({}, {"configurable": {"thread_id": "other"}})
        head = graph.get_state(cfg)
        transcript = [{"role": role, "content": text} for role, text in visible(head.values["messages"])]
        yield conn, path, transcript, head.config["configurable"]["checkpoint_id"]
    finally:
        conn.close()


def dump(conn, tid):
    return tuple(conn.execute(f"SELECT * FROM {t} WHERE thread_id=? ORDER BY rowid", (tid,)).fetchall()
                 for t in ("checkpoints", "writes"))


def test_completed_cut_is_bounded_no_dangling_links_and_does_not_touch_other_thread(thread):
    conn, path, transcript, head = thread
    previous = dump(conn, "tid")
    other = dump(conn, "other")
    head_parent = conn.execute("SELECT parent_checkpoint_id FROM checkpoints WHERE thread_id='tid' AND checkpoint_id=?", (head,)).fetchone()[0]
    while True:
        cp, writes = compact_resume_checkpoints(path, "tid", completed=True, transcript=transcript, max_delete=1)
        now = dump(conn, "tid")
        assert cp == len(previous[0]) - len(now[0]) and writes == len(previous[1]) - len(now[1])
        ids = {r[2] for r in now[0]}
        assert {head, head_parent} <= ids and all(r[3] is None or r[3] in ids for r in now[0])
        assert all(r[2] in ids for r in now[1]) and dump(conn, "other") == other
        if not cp:
            assert ids == {head, head_parent}
            break
        assert cp == 1
        previous = now


@pytest.mark.parametrize("case", ["denied", "another-checkpoint-write", "locked"])
def test_publish_guard_and_second_transaction_prevent_stale_deletes(thread, case):
    conn, path, transcript, _ = thread
    before = dump(conn, "tid")
    entered = []

    @contextmanager
    def guard():
        entered.append(True)
        if case == "another-checkpoint-write":
            with conn:  # data_version changes but the thread being pruned does not
                conn.execute("UPDATE checkpoints SET metadata=? WHERE thread_id='other'", (b'{"changed":true}',))
        elif case == "locked":
            conn.execute("BEGIN IMMEDIATE")
        try:
            yield case != "denied"
        finally:
            conn.rollback()

    assert compact_resume_checkpoints(path, "tid", completed=True, transcript=transcript, publish_guard=guard) == (0, 0)
    assert entered == [True] and dump(conn, "tid") == before


def test_failed_second_delete_rolls_back_before_application_guard_exits(thread, monkeypatch):
    from backend.storage import checkpoint_retention as retention

    conn, path, transcript, _ = thread
    before = dump(conn, "tid")
    real_connect = sqlite3.connect
    attempted = []

    def guarded_connection(*a, **kw):
        db = real_connect(*a, **kw)
        def authorize(code, table, *_):
            if code == sqlite3.SQLITE_DELETE:
                attempted.append(table)
                if table == "checkpoints":
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        db.set_authorizer(authorize)
        return db

    @contextmanager
    def guard():
        try:
            yield True
        finally:
            # Acquire the writer lock immediately; rollback wasn't deferred to
            # the later connection.close() outside the application fence.
            conn.execute("PRAGMA busy_timeout=0")
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()

    monkeypatch.setattr(retention.sqlite3, "connect", guarded_connection)
    assert compact_resume_checkpoints(path, "tid", completed=True, transcript=transcript, publish_guard=guard) == (0, 0)
    assert attempted == ["writes", "checkpoints"] and dump(conn, "tid") == before


@pytest.mark.parametrize("reason", ["new-layout", "namespace", "missing-parent", "pending", "old-encoding", "different-transcript"])
def test_unknown_or_divergent_state_is_not_pruned(thread, reason):
    conn, path, transcript, head = thread
    with conn:
        if reason == "new-layout":
            conn.execute("CREATE TABLE checkpoint_blobs(thread_id TEXT, data BLOB)")
        elif reason == "namespace":
            conn.execute("INSERT INTO checkpoints(thread_id,checkpoint_ns,checkpoint_id) VALUES ('tid','nested','fork')")
        elif reason == "missing-parent":
            conn.execute("UPDATE checkpoints SET parent_checkpoint_id='unknown' WHERE checkpoint_id=?", (head,))
        elif reason == "pending":
            conn.execute("INSERT INTO writes(thread_id,checkpoint_ns,checkpoint_id,task_id,idx,channel,type,value) "
                         "VALUES ('tid','',?,'in-progress',0,'messages','null',X'')", (head,))
        elif reason == "old-encoding":
            row = conn.execute("SELECT rowid FROM checkpoints WHERE thread_id='tid' ORDER BY checkpoint_id LIMIT 1").fetchone()[0]
            with conn.blobopen("checkpoints", "checkpoint", row) as blob:
                blob.seek(3); blob.write(b"\x03")  # old non-head checkpoint version
        elif reason == "different-transcript":
            transcript = [{"role": "assistant", "content": "different"}]
    before = dump(conn, "tid")
    assert compact_resume_checkpoints(path, "tid", completed=True, transcript=transcript) == (0, 0)
    assert dump(conn, "tid") == before
