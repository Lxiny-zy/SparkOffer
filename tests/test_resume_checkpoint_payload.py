"""Measure actual SqliteSaver blobs while keeping resume model inputs intact."""
from contextlib import closing
import sqlite3

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver
import pytest

from backend.graphs import resume_interview as resume


RESUME = "resume-evidence\n" * 500 + "RESUME-TAIL"
KNOWLEDGE = "knowledge-evidence\n" * 500 + "KB-TAIL"
PROFILE = "profile-observation\n" * 50 + "PROFILE-TAIL"


def _run_case(path, shape, monkeypatch):
    """Simulate prior init shape, close file, continue with today's graph."""
    from backend.routers.interview import _regenerate_resume_graph_reply, _resume_inline_scores

    config = {"configurable": {"thread_id": "fixture"}}
    calls = []
    class Fake:
        def invoke(self, messages):
            calls.append([(m.type, m.content) for m in messages])
            return AIMessage(content=('opening' if len(calls) == 1 else
                                      f'question {len(calls)}<!--EVAL:{{"score":7,"brief":"observation"}}-->'))

    monkeypatch.setattr(resume, "retrieve_resume_chunks", lambda *a, **kw: [RESUME])
    monkeypatch.setattr(resume, "_retrieve_all_topic_knowledge", lambda *a: KNOWLEDGE)
    monkeypatch.setattr(resume, "get_profile_summary", lambda *a: PROFILE)
    monkeypatch.setattr(resume, "get_langchain_llm", Fake)

    with closing(sqlite3.connect(path, check_same_thread=False)) as conn:
        saver = SqliteSaver(conn)
        with monkeypatch.context() as initial:
            initial.setattr(resume, "get_checkpointer", lambda: saver)
            if shape != "current":
                real_factory = resume._make_init_interview
                def original_factory(user):
                    node = real_factory(user)
                    def init(state):
                        result = node(state)
                        result.update(resume_context=RESUME, knowledge_context=KNOWLEDGE)
                        if shape == "pre-prefix":
                            del result["system_prompt"]
                        return result
                    return init
                initial.setattr(resume, "_make_init_interview", original_factory)
            graph = resume.compile_resume_interview("fixture-user")
            graph.invoke({}, config)

    with closing(sqlite3.connect(path, check_same_thread=False)) as conn:
        saver = SqliteSaver(conn)
        monkeypatch.setattr(resume, "get_checkpointer", lambda: saver)
        graph = resume.compile_resume_interview("fixture-user")
        if shape != "pre-prefix":
            def no_refetch(*args):
                pytest.fail("a restored frozen prefix must not fetch a changed profile")
            monkeypatch.setattr(resume, "get_profile_summary", no_refetch)
        for turn in range(3):
            graph.update_state(config, {"messages": [HumanMessage(content=f"my answer {turn}", id=f"user-{turn}")]})
            graph.invoke(None, config)
        values, _ = _regenerate_resume_graph_reply({"graph": graph, "config": config}, "my answer 2")
        assert [s["answer"] for s in _resume_inline_scores(values["eval_history"], values["messages"])] == [f"my answer {i}" for i in range(3)]
        assert [m.content for m in values["messages"] if m.type == "human"] == [f"my answer {i}" for i in range(3)]

        snapshots = [t.checkpoint["channel_values"] for t in saver.list(config)]
        if shape == "current":
            assert all("resume_context" not in s and "knowledge_context" not in s for s in snapshots)
        else:
            assert any(s.get("resume_context") == RESUME and s.get("knowledge_context") == KNOWLEDGE for s in snapshots)
        total, count = conn.execute("SELECT SUM(length(checkpoint)), COUNT(*) FROM checkpoints").fetchone()
        populated = sum("phase" in s for s in snapshots)

    frozen = resume.RESUME_INTERVIEWER_SYSTEM.format(resume_context=RESUME, knowledge_context=KNOWLEDGE, user_profile=PROFILE)
    assert len(calls) == 5  # opening, three subsequent replies, one actual regeneration
    assert all(call[0] == ("system", frozen) for call in calls)
    return calls, total, count, populated


def test_sqlite_checkpoint_reduces_copies_without_changing_any_model_message(tmp_path, monkeypatch):
    with monkeypatch.context() as before:
        old, old_bytes, count, populated = _run_case(tmp_path / "old.db", "previous", before)
    new, new_bytes, new_count, _ = _run_case(tmp_path / "new.db", "current", monkeypatch)
    assert old == new and new_count == count
    assert old_bytes - new_bytes >= populated * (len(RESUME.encode()) + len(KNOWLEDGE.encode()))
    print(f"Checkpoint BLOBs ({count} rows, {populated} populated), old: {old_bytes:,} B; new: {new_bytes:,} B; saved: {old_bytes-new_bytes:,} B")


def test_real_pre_prefix_checkpoint_can_resume_and_regenerate(tmp_path, monkeypatch):
    _run_case(tmp_path / "legacy.db", "pre-prefix", monkeypatch)
