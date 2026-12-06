from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from backend.graphs import resume_interview


class _CapturingLLM:
    def __init__(self):
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        return AIMessage(content="请继续介绍这个项目的技术取舍。")


def test_phase_retrieval_is_dynamic_tail_and_does_not_mutate_frozen_prefix(monkeypatch):
    model = _CapturingLLM()
    retrieval_calls = []

    def retrieve(user_id, phase, messages, resume_topic_keys):
        retrieval_calls.append((user_id, phase, resume_topic_keys))
        assert messages[-1].content == "候选人补充了 Java GC 调优项目"
        return "[gc.md > 参数调优]\nMaxTenuringThreshold 的作用"

    monkeypatch.setattr(resume_interview, "_retrieve_phase_knowledge", retrieve)
    monkeypatch.setattr(resume_interview, "get_langchain_llm", lambda: model)
    state = {
        "system_prompt": "immutable-frozen-prefix",
        "messages": [
            AIMessage(content="你最近做过什么技术项目？"),
            HumanMessage(content="候选人补充了 Java GC 调优项目"),
        ],
        "phase": "project_deep_dive",
        "questions_asked": [],
        "phase_question_count": 0,
        "resume_topic_keys": ["java"],
        "phase_knowledge_contexts": {},
    }

    first = resume_interview._make_interviewer_ask("u1")(state)
    first_call = model.calls[0]
    assert first_call[0] == SystemMessage(content="immutable-frozen-prefix")
    assert first_call[-1].name == "interview_phase_update"
    assert "<interview_phase_update>" in first_call[-1].content
    assert "<knowledge>" in first_call[-1].content
    assert "MaxTenuringThreshold" in first_call[-1].content
    assert first["phase_knowledge_contexts"]["project_deep_dive"]

    next_state = {
        **state,
        **first,
        "messages": state["messages"] + first["messages"] + [
            HumanMessage(content="该参数具体如何影响晋升？")
        ],
        "phase_question_count": 1,
    }
    resume_interview._make_interviewer_ask("u1")(next_state)

    assert len(retrieval_calls) == 1
    assert model.calls[1][0].content == "immutable-frozen-prefix"
    assert model.calls[1][-1].name == "interview_phase_update"
    assert "MaxTenuringThreshold" in model.calls[1][-1].content


def test_phase_retrieval_is_not_run_for_intro_or_reverse_qa(monkeypatch):
    monkeypatch.setattr(
        resume_interview,
        "_retrieve_phase_knowledge",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("unexpected RAG")),
    )
    monkeypatch.setattr(
        resume_interview, "get_langchain_llm",
        lambda: _CapturingLLM(),
    )

    for phase in ("self_intro", "reverse_qa"):
        result = resume_interview._make_interviewer_ask("u1")({
            "system_prompt": "stable",
            "messages": [HumanMessage(content="候选人回答")],
            "phase": phase,
            "questions_asked": [],
        })
        assert result["phase_knowledge_contexts"] == {}


def test_failed_or_empty_phase_retrieval_is_attempted_only_once(monkeypatch):
    calls = []

    def retrieve(*_args, **_kwargs):
        calls.append(1)
        return ""

    monkeypatch.setattr(resume_interview, "_retrieve_phase_knowledge", retrieve)
    monkeypatch.setattr(resume_interview, "get_langchain_llm", lambda: _CapturingLLM())
    state = {
        "system_prompt": "stable",
        "messages": [HumanMessage(content="Spring 服务项目")],
        "phase": "technical",
        "questions_asked": [],
    }
    first = resume_interview._make_interviewer_ask("u1")(state)
    second = resume_interview._make_interviewer_ask("u1")({
        **state,
        "phase_knowledge_contexts": first["phase_knowledge_contexts"],
    })

    assert calls == [1]
    assert second["phase_knowledge_contexts"] == {"technical": ""}
