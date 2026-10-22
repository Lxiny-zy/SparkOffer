"""Agent boundaries: terminal truth, budgets, validation and cancellation."""
import asyncio
import json

import pytest
from langchain_core.messages import AIMessageChunk

from backend import assistant, context_assembler as ca
from backend.assistant_runtime import execute_checked, tool_error


@pytest.fixture
def isolated_assistant(monkeypatch):
    saved = []
    monkeypatch.setattr(assistant, "SYSTEM_PROMPT", "Use the tools honestly.")
    monkeypatch.setattr(assistant, "get_profile_summary", lambda _: "")
    monkeypatch.setattr("backend.storage.assistant_chats.load_history", lambda *a, **k: [])
    monkeypatch.setattr(assistant, "save_message", lambda *a: saved.append(a))
    monkeypatch.setattr(assistant, "_extract_and_update_preferences", lambda *a: None)
    monkeypatch.setattr(assistant, "resolve_input_budget", lambda: 16000)
    monkeypatch.setattr(ca, "count_tokens", len)
    return saved


class Model:
    def __init__(self, rounds):
        self.rounds = rounds
        self.inputs = []

    def bind_tools(self, tools):
        return self

    async def astream(self, messages):
        self.inputs.append(messages)
        yield self.rounds[len(self.inputs) - 1]


def calls(n=1, *, name="check_profile", args=None):
    return AIMessageChunk(content="", tool_call_chunks=[
        {"name": name, "args": json.dumps(args or {}), "id": f"call-{i}", "index": i}
        for i in range(n)
    ])


def collect():
    async def run():
        return [json.loads(e[6:]) async for e in assistant.stream_assistant_chat("help", "u1")]
    return asyncio.run(run())


def test_three_failed_rounds_get_a_summary_but_never_success(monkeypatch, isolated_assistant):
    model = Model([calls(), calls(), calls(), AIMessageChunk(content="查询暂不可用。")])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    async def fail(*a): return tool_error("unavailable", "failed")
    monkeypatch.setattr(assistant, "_execute_tool", fail)
    events = collect()
    assert len(model.inputs) == 4
    assert events[-1]["terminal"] == "error"
    assert events[-1]["status"] == "failed"
    assert all("操作完成" not in e.get("content", "") for e in events)
    assert "未成功" in isolated_assistant[-1][2]


def test_successful_retry_clears_that_failure(monkeypatch, isolated_assistant):
    model = Model([calls(), calls(), AIMessageChunk(content="已查到画像。")])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    results = iter([tool_error("unavailable", "failed"), {"data": "profile"}])
    async def execute(*a): return next(results)
    monkeypatch.setattr(assistant, "_execute_tool", execute)
    assert collect()[-1]["status"] == "completed"


def test_failed_turn_preserves_its_error_through_sse_normalization(monkeypatch, isolated_assistant):
    from backend.utils.sse_helpers import _normalized_sse_stream
    model = Model([calls(), AIMessageChunk(content="本轮查询未成功，请稍后重试。")])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    async def fail(*a): return tool_error("unavailable", "failed")
    monkeypatch.setattr(assistant, "_execute_tool", fail)
    async def run():
        return [json.loads(e[6:]) async for e in _normalized_sse_stream(assistant.stream_assistant_chat("help", "u1"))]
    events = asyncio.run(run())
    assert events[-2]["message"] == "本轮查询未成功，请稍后重试。"
    assert events[-1]["status"] == "failed"


def test_excessive_fanout_executes_nothing(monkeypatch, isolated_assistant):
    model = Model([calls(5)])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    async def forbidden(*a): pytest.fail("over-budget tools must not execute")
    monkeypatch.setattr(assistant, "_execute_tool", forbidden)
    assert collect()[-1]["status"] == "budget_exhausted"


def test_final_summary_cannot_restart_the_tool_loop(monkeypatch, isolated_assistant):
    model = Model([calls(), calls(), calls(), calls()])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    executed = []
    async def execute(*a):
        executed.append(a)
        return {"data": "ok"}
    monkeypatch.setattr(assistant, "_execute_tool", execute)
    assert collect()[-1]["status"] == "budget_exhausted"
    assert len(executed) == 3


def test_budget_is_recomputed_for_tool_results(monkeypatch, isolated_assistant):
    model = Model([calls(), AIMessageChunk(content="Summary")])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    async def large_result(*a): return {"data": "x" * 30000}
    monkeypatch.setattr(assistant, "_execute_tool", large_result)
    events = collect()
    budgets = [e for e in events if e["type"] == "context_budget"]
    assert len(budgets) == 2
    assert all(e["used"] <= e["budget"] for e in budgets)
    assert budgets[1]["trimmed_tool_results"] == 1
    tool = next(m for m in model.inputs[1] if m["role"] == "tool")
    assert tool["tool_call_id"] == "call-0"


@pytest.mark.parametrize("name,args", [
    ("unknown", {}), ("check_profile", {"user_id": "victim"}),
    ("query_knowledge_base", {"topic": "python"}),
    ("get_weak_points_detail", {"include_improved": "false"}),
    ("navigate", {"path": "https://example.com"}),
    ("start_interview", {"mode": "topic_drill"}),
])
def test_invalid_tool_arguments_are_rejected_before_execution(name, args):
    async def forbidden(*a): pytest.fail("invalid tool must not execute")
    async def run():
        return await execute_checked({"name": name, "args": args}, "u1", assistant.TOOL_VALIDATORS, forbidden, asyncio.Semaphore(2))
    assert asyncio.run(run())["ok"] is False


def test_only_one_frontend_action_per_turn(monkeypatch, isolated_assistant):
    model = Model([calls(2, name="navigate", args={"path": "/profile"}), AIMessageChunk(content="正在打开。")])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    executed = []
    async def execute(*a):
        executed.append(a)
        return {"action": "navigate", "path": "/profile"}
    monkeypatch.setattr(assistant, "_execute_tool", execute)
    events = collect()
    assert len(executed) == 1
    assert sum(e["type"] == "action" for e in events) == 1


def test_turn_timeout_cancels_tool_children(monkeypatch, isolated_assistant):
    model = Model([calls()])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    monkeypatch.setattr(assistant, "TURN_TIMEOUT_SECONDS", 0.03)
    finished = []
    async def blocked(*a):
        try: await asyncio.Event().wait()
        finally: finished.append(True)
    monkeypatch.setattr(assistant, "_execute_tool", blocked)
    assert collect()[-1]["status"] == "timed_out"
    assert finished == [True]


def test_required_context_cannot_silently_overflow(monkeypatch):
    monkeypatch.setattr(ca, "count_tokens", len)
    with pytest.raises(ca.ContextBudgetExceeded):
        ca.ContextBudget(100).pack([ca.Section("user", "x" * 180, required=True)])
    with pytest.raises(ca.ContextBudgetExceeded):
        ca.pack_messages([{"role": "user", "content": "x" * 180}], 100)


def test_tool_budget_preserves_protocol_and_evicts_whole_old_turn(monkeypatch):
    monkeypatch.setattr(ca, "count_tokens", len)
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "x" * 2000},
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": "current question"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t", "function": {"name": "f", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t", "content": "y" * 2000},
    ]
    packed, report = ca.pack_tool_messages(messages, [], 650)
    assert report["used"] <= 650
    assert report["dropped"] == 2
    assert packed[1]["content"] == "current question"
    assert packed[2]["tool_calls"][0]["id"] == packed[3]["tool_call_id"]
    assert len(messages[-1]["content"]) == 2000


def test_output_reserve_never_creates_a_fictitious_input_budget(monkeypatch):
    monkeypatch.setattr(ca, "_resolve_window", lambda: 5000)
    assert ca.resolve_input_budget(reserve_output=2500) == 500
    with pytest.raises(ca.ContextBudgetExceeded):
        ca.resolve_input_budget(reserve_output=4000)
