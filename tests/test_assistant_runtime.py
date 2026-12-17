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


@pytest.mark.parametrize(
    "tool_call_chunks",
    [
        [{"name": "check_profile", "args": "{}", "id": None, "index": 0}],
        [
            {"name": "check_profile", "args": "{}", "id": "same", "index": 0},
            {"name": "check_profile", "args": "{}", "id": "same", "index": 1},
        ],
    ],
)
def test_malformed_provider_tool_ids_fail_cleanly(
    monkeypatch, isolated_assistant, tool_call_chunks
):
    model = Model([AIMessageChunk(content="", tool_call_chunks=tool_call_chunks)])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    async def forbidden(*_args):
        pytest.fail("malformed provider calls must not execute")
    monkeypatch.setattr(assistant, "_execute_tool", forbidden)

    events = collect()

    assert events[-1]["status"] == "failed"
    assert any("无效的工具调用" in event.get("content", "") for event in events)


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


def test_oversized_tool_result_is_explicit_failure_without_silent_truncation(monkeypatch, isolated_assistant):
    model = Model([calls(), AIMessageChunk(content="Summary")])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    async def large_result(*a): return {"data": "x" * 30000}
    monkeypatch.setattr(assistant, "_execute_tool", large_result)
    events = collect()
    assert events[-1]["status"] == "budget_exhausted"
    assert len(model.inputs) == 1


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
    monkeypatch.setattr(assistant.settings, "ai_task_timeout_seconds", 0.15)
    finished = []
    async def blocked(*a):
        try: await asyncio.Event().wait()
        finally: finished.append(True)
    monkeypatch.setattr(assistant, "_execute_tool", blocked)
    assert collect()[-1]["status"] == "timed_out"
    assert finished == [True]


def test_tool_context_stays_complete_until_actual_capacity(monkeypatch):
    monkeypatch.setattr(ca, "count_tokens", len)
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "old" * 1000},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t", "function": {"name": "f", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t", "content": "y" * 2000},
    ]
    packed, report = ca.pack_tool_messages(messages, [], 16000)
    assert packed == messages and report["dropped"] == report["trimmed_tool_results"] == 0
    with pytest.raises(ca.ContextBudgetExceeded):
        ca.pack_tool_messages(messages, [], 100)


def test_output_reserve_never_creates_a_fictitious_input_budget(monkeypatch):
    monkeypatch.setattr("backend.channel_manager.get_all_channels", lambda section: [{"context_window": 5000, "max_output_tokens": 4000}])
    assert ca.resolve_input_budget(reserve_output=2500) == 500
    with pytest.raises(ca.ContextBudgetExceeded):
        ca.resolve_input_budget(reserve_output=4000)


def test_assistant_model_history_uses_bounded_window(monkeypatch, isolated_assistant):
    seen = []

    def load_history(user_id, *, limit):
        seen.append((user_id, limit))
        return []

    model = Model([AIMessageChunk(content="done")])
    monkeypatch.setattr("backend.storage.assistant_chats.load_history", load_history)
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    assert collect()[-1]["status"] == "completed"
    assert seen == [("u1", assistant.ASSISTANT_HISTORY_LIMIT)]
