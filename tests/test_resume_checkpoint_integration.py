"""Real SQLite LangGraph checkpoint integration, with the model mocked only."""
import uuid

from langchain_core.messages import AIMessage, HumanMessage

from backend.graphs import checkpointer, resume_interview


def test_resume_graph_checkpoint_reopens_without_losing_turns(tmp_path, monkeypatch):
    previous = checkpointer._saver
    monkeypatch.setattr(checkpointer, "_saver", None)
    monkeypatch.setattr(checkpointer.settings, "checkpoint_db_path", tmp_path / "checkpoints.db")
    monkeypatch.setattr(resume_interview, "retrieve_resume_chunks", lambda *a, **kw: ["真实原文来自测试简历：Python 服务开发"])
    monkeypatch.setattr(resume_interview, "_retrieve_all_topic_knowledge", lambda *a: "")
    monkeypatch.setattr(resume_interview, "get_profile_summary", lambda *a: "")
    calls = []
    class Model:
        def invoke(self, messages):
            calls.append(messages)
            return AIMessage(content="请介绍你的项目" if len(calls) == 1 else "如何处理接口重试？")
    monkeypatch.setattr(resume_interview, "get_langchain_llm", Model)
    config = {"configurable": {"thread_id": uuid.uuid4().hex}}
    try:
        graph = resume_interview.compile_resume_interview("fixture")
        initial = graph.invoke({}, config)
        assert initial["messages"][-1].content == "请介绍你的项目"
        checkpointer._saver.conn.close()
        checkpointer._saver = None
        reopened = resume_interview.compile_resume_interview("fixture")
        reopened.update_state(config, {"messages": [HumanMessage(content="我实现了任务幂等") ]})
        final = reopened.invoke(None, config)
        assert "我实现了任务幂等" in [message.content for message in final["messages"]]
        assert final["messages"][-1].content == "如何处理接口重试？"
        assert len(calls) == 2
    finally:
        if checkpointer._saver is not None:
            checkpointer._saver.conn.close()
        checkpointer._saver = previous
