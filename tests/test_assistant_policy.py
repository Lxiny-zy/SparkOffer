"""Tests for deterministic assistant tool policy, handoff fence, and write evidence."""
from __future__ import annotations

import asyncio
import json

import pytest
from langchain_core.messages import AIMessageChunk

from backend import assistant, context_assembler as ca
from backend.assistant_policy import (
    MAX_EVIDENCE_BYTES,
    TOOL_CATEGORIES,
    PolicyContext,
    enforce_tool_policy,
    extract_write_evidence,
    policy_error_payload,
    register_tool_category,
    tool_category,
)
from backend.assistant_runtime import TOOL_CONCURRENCY, execute_checked, tool_error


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


class _FakeModel:
    def __init__(self, rounds):
        self.rounds = rounds
        self.inputs = []
        self.bound_tools = []
        self.calls_with_tools = []

    def bind_tools(self, tools):
        self.bound_tools.append(tools)
        return _BoundProxy(self)

    async def astream(self, messages):
        self.inputs.append(messages)
        self.calls_with_tools.append(False)
        yield self.rounds[len(self.inputs) - 1]


class _BoundProxy:
    def __init__(self, parent: _FakeModel):
        self._parent = parent

    async def astream(self, messages):
        self._parent.inputs.append(messages)
        self._parent.calls_with_tools.append(True)
        yield self._parent.rounds[len(self._parent.inputs) - 1]


def test_all_assistant_tools_are_registered_in_tool_categories():
    tool_names = [t["function"]["name"] for t in assistant.TOOLS]
    assert len(tool_names) == 19
    assert set(tool_names) == set(TOOL_CATEGORIES)

    reads = [n for n in tool_names if TOOL_CATEGORIES[n] == "read"]
    navs = [n for n in tool_names if TOOL_CATEGORIES[n] == "navigate"]
    actions = [n for n in tool_names if TOOL_CATEGORIES[n] == "action"]
    assert len(reads) == 17
    assert "read_coach_guide" in reads
    assert navs == ["navigate"]
    assert actions == ["start_interview"]

    # Unknown tools conservatively default to "action".
    assert tool_category("unregistered_dangerous_tool") == "action"


def test_register_tool_category_and_validation(monkeypatch):
    monkeypatch.setitem(TOOL_CATEGORIES, "__temp_test_tool__", "read")
    register_tool_category("__temp_test_tool__", "navigate")
    assert tool_category("__temp_test_tool__") == "navigate"

    with pytest.raises(ValueError):
        register_tool_category("", "read")
    with pytest.raises(ValueError):
        register_tool_category("custom", "write")  # type: ignore[arg-type]


def test_enforce_policy_none_context_is_backward_compatible():
    decision = enforce_tool_policy(None, "start_interview", {"mode": "resume"})
    assert decision.allowed is True


def test_review_only_blocks_action_and_navigate_but_allows_reads():
    ctx = PolicyContext(purpose="review_only")
    executed = []

    async def fake_execute(name, args, user_id):
        executed.append((name, args, user_id))
        return {"data": "ok"}

    async def scenario():
        sem = asyncio.Semaphore(TOOL_CONCURRENCY)
        r_read = await execute_checked(
            {"name": "check_profile", "args": {}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        r_action = await execute_checked(
            {"name": "start_interview", "args": {"mode": "resume"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        r_nav = await execute_checked(
            {"name": "navigate", "args": {"path": "/profile"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        return r_read, r_action, r_nav

    r_read, r_action, r_nav = asyncio.run(scenario())

    assert r_read["ok"] is True
    assert executed == [("check_profile", {}, "u1")]

    for denied in (r_action, r_nav):
        assert denied["ok"] is False
        assert denied["applied"] is False
        assert denied["error"] == "READ_ONLY_TURN"
        assert denied["retryable"] is False
        assert "只读" in denied["data"]

    assert len(ctx.denials) == 2
    assert [d["code"] for d in ctx.denials] == ["READ_ONLY_TURN", "READ_ONLY_TURN"]
    assert ctx.handoff_active is False
    assert ctx.navigated is False


def test_handoff_active_blocks_second_start_interview_sequentially():
    ctx = PolicyContext()
    executed = []

    async def fake_execute(name, args, user_id):
        executed.append((name, args))
        if name == "start_interview":
            return {
                "action": "start_interview",
                "mode": args["mode"],
                "topic": args.get("topic"),
                "action_id": "act-123",
                "state": "awaiting_client",
                "data": "dispatched",
            }
        return {"data": "profile-data"}

    async def scenario():
        sem = asyncio.Semaphore(TOOL_CONCURRENCY)
        first = await execute_checked(
            {"name": "start_interview", "args": {"mode": "resume"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        second = await execute_checked(
            {"name": "start_interview", "args": {"mode": "topic_drill", "topic": "python"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        nav_after = await execute_checked(
            {"name": "navigate", "args": {"path": "/profile"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        read_after = await execute_checked(
            {"name": "check_profile", "args": {}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        return first, second, nav_after, read_after

    first, second, nav_after, read_after = asyncio.run(scenario())

    assert first["ok"] is True
    assert first["applied"] is True
    assert first["evidence"]["action_id"] == "act-123"
    assert ctx.handoff_active is True
    assert ctx.handoff_tool == "start_interview"

    assert second["ok"] is False
    assert second["applied"] is False
    assert second["error"] == "WAITING_FOR_USER"
    assert second["retryable"] is False
    assert "start_interview" in second["data"]

    assert nav_after["ok"] is False
    assert nav_after["applied"] is False
    assert nav_after["error"] == "WAITING_FOR_USER"

    assert read_after["ok"] is True
    assert len(executed) == 2
    assert executed[0][0] == "start_interview"
    assert executed[1][0] == "check_profile"


def test_concurrent_start_interview_calls_only_allow_one_under_gather():
    ctx = PolicyContext()
    executed = []

    async def scenario():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_execute(name, args, user_id):
            executed.append((name, args))
            entered.set()
            await release.wait()
            return {
                "action": "start_interview",
                "mode": args["mode"],
                "topic": args.get("topic"),
                "action_id": "act-concurrent-1",
                "state": "awaiting_client",
                "data": "dispatched",
            }

        sem = asyncio.Semaphore(TOOL_CONCURRENCY)
        t1 = asyncio.create_task(execute_checked(
            {"name": "start_interview", "args": {"mode": "resume"}},
            "u1", assistant.TOOL_VALIDATORS, slow_execute, sem,
            policy_ctx=ctx,
        ))
        await entered.wait()
        # While t1 is still awaiting inside execute(), t2 must immediately get WAITING_FOR_USER.
        t2 = asyncio.create_task(execute_checked(
            {"name": "start_interview", "args": {"mode": "topic_drill", "topic": "python"}},
            "u1", assistant.TOOL_VALIDATORS, slow_execute, sem,
            policy_ctx=ctx,
        ))
        r2 = await t2
        assert r2["ok"] is False
        assert r2["applied"] is False
        assert r2["error"] == "WAITING_FOR_USER"

        release.set()
        r1 = await t1
        return r1, r2

    r1, r2 = asyncio.run(scenario())

    assert len(executed) == 1
    assert r1["ok"] is True
    assert r1["applied"] is True
    assert r1["evidence"]["action_id"] == "act-concurrent-1"
    assert r2["error"] == "WAITING_FOR_USER"
    assert ctx.handoff_active is True
    assert len(ctx.denials) == 1


@pytest.mark.parametrize("failure_kind", ["tool_error", "exception", "timeout"])
def test_failed_start_interview_releases_reservation_for_retry(monkeypatch, failure_kind):
    ctx = PolicyContext()
    attempts = []

    async def flaky_execute(name, args, user_id):
        attempts.append(args)
        if len(attempts) == 1:
            if failure_kind == "tool_error":
                return tool_error("invalid_topic", "该训练领域不存在")
            if failure_kind == "exception":
                raise RuntimeError("transient db error")
            if failure_kind == "timeout":
                await asyncio.sleep(0.2)
        return {
            "action": "start_interview",
            "mode": args["mode"],
            "topic": args.get("topic"),
            "action_id": "act-retry-ok",
            "state": "awaiting_client",
            "data": "ok",
        }

    if failure_kind == "timeout":
        monkeypatch.setattr("backend.assistant_runtime.TOOL_TIMEOUT_SECONDS", 0.02)

    async def scenario():
        sem = asyncio.Semaphore(TOOL_CONCURRENCY)
        first = await execute_checked(
            {"name": "start_interview", "args": {"mode": "topic_drill", "topic": "bad"}},
            "u1", assistant.TOOL_VALIDATORS, flaky_execute, sem,
            policy_ctx=ctx,
        )
        assert first["ok"] is False
        assert first["applied"] is False
        assert ctx.handoff_active is False

        retry = await execute_checked(
            {"name": "start_interview", "args": {"mode": "topic_drill", "topic": "python"}},
            "u1", assistant.TOOL_VALIDATORS, flaky_execute, sem,
            policy_ctx=ctx,
        )
        return first, retry

    _, retry = asyncio.run(scenario())
    assert len(attempts) == 2
    assert retry["ok"] is True
    assert retry["applied"] is True
    assert retry["evidence"]["action_id"] == "act-retry-ok"
    assert ctx.handoff_active is True


def test_duplicate_navigate_blocked_sequentially_and_concurrently():
    ctx_seq = PolicyContext()
    executed = []

    async def nav_execute(name, args, user_id):
        executed.append(args["path"])
        await asyncio.sleep(0.01)
        return {"action": "navigate", "path": args["path"]}

    async def scenario():
        sem = asyncio.Semaphore(TOOL_CONCURRENCY)
        r1 = await execute_checked(
            {"name": "navigate", "args": {"path": "/profile"}},
            "u1", assistant.TOOL_VALIDATORS, nav_execute, sem,
            policy_ctx=ctx_seq,
        )
        r2 = await execute_checked(
            {"name": "navigate", "args": {"path": "/history"}},
            "u1", assistant.TOOL_VALIDATORS, nav_execute, sem,
            policy_ctx=ctx_seq,
        )

        ctx_conc = PolicyContext()
        c1, c2 = await asyncio.gather(
            execute_checked(
                {"name": "navigate", "args": {"path": "/profile"}},
                "u1", assistant.TOOL_VALIDATORS, nav_execute, sem,
                policy_ctx=ctx_conc,
            ),
            execute_checked(
                {"name": "navigate", "args": {"path": "/history"}},
                "u1", assistant.TOOL_VALIDATORS, nav_execute, sem,
                policy_ctx=ctx_conc,
            ),
        )
        return r1, r2, c1, c2, ctx_conc

    r1, r2, c1, c2, ctx_conc = asyncio.run(scenario())

    assert r1["ok"] is True and r1["applied"] is True
    assert r1["evidence"] == {
        "tool": "navigate",
        "category": "navigate",
        "applied": True,
        "action": "navigate",
        "path": "/profile",
    }
    assert r2["ok"] is False and r2["applied"] is False
    assert r2["error"] == "DUPLICATE_NAVIGATION"
    assert ctx_seq.navigated is True

    outcomes = [c1, c2]
    assert sum(o["ok"] for o in outcomes) == 1
    denied = next(o for o in outcomes if not o["ok"])
    assert denied["error"] == "DUPLICATE_NAVIGATION"
    assert denied["applied"] is False
    assert ctx_conc.navigated is True
    assert len(executed) == 2  # 1 from sequential + 1 from concurrent


def test_extract_write_evidence_factual_and_bounded():
    # Read tool and failed results return None.
    assert extract_write_evidence("check_profile", {}, {"ok": True, "data": "x"}) is None
    assert extract_write_evidence("start_interview", {"mode": "resume"}, {"ok": False}) is None

    # Server IDs are never invented or pulled from args.
    ev = extract_write_evidence(
        "start_interview",
        {"mode": "topic_drill", "topic": "python", "action_id": "spoofed-id", "session_id": "spoofed"},
        {"ok": True, "action": "start_interview", "action_id": "real-act-1", "state": "awaiting_client"},
    )
    assert ev == {
        "tool": "start_interview",
        "category": "action",
        "applied": True,
        "action": "start_interview",
        "action_id": "real-act-1",
        "state": "awaiting_client",
        "mode": "topic_drill",
        "topic": "python",
    }
    assert "session_id" not in ev

    # Oversized UTF-8 payloads are hard-bounded to <= MAX_EVIDENCE_BYTES (1024 bytes).
    huge_topic = "分布式系统设计高并发一致性" * 120
    bounded = extract_write_evidence(
        "start_interview",
        {"mode": "topic_drill", "topic": huge_topic},
        {
            "ok": True,
            "action": "start_interview",
            "action_id": "act-" + "9" * 200,
            "state": "awaiting_client",
            "run_id": "run-" + "a" * 200,
            "session_id": "sess-" + "b" * 200,
        },
    )
    assert bounded is not None
    assert bounded["applied"] is True
    assert bounded["truncated"] is True
    encoded = json.dumps(bounded, ensure_ascii=False).encode("utf-8")
    assert len(encoded) <= MAX_EVIDENCE_BYTES


def test_invalid_arguments_include_field_guidance_without_raw_values():
    async def forbidden(*a):
        pytest.fail("invalid call must not execute")

    async def run(call):
        return await execute_checked(
            call, "u1", assistant.TOOL_VALIDATORS, forbidden, asyncio.Semaphore(2),
        )

    missing = asyncio.run(run({"name": "query_knowledge_base", "args": {"topic": "python"}}))
    assert missing["ok"] is False and missing["applied"] is False
    assert missing["error"] == "invalid_arguments"
    assert "query" in missing["data"]

    extra = asyncio.run(run({"name": "check_profile", "args": {"user_id": "secret-victim-token"}}))
    assert extra["ok"] is False and extra["applied"] is False
    assert "user_id" in extra["data"]
    assert "secret-victim-token" not in extra["data"]

    payload = policy_error_payload(enforce_tool_policy(PolicyContext(purpose="review_only"), "navigate", {}))
    assert payload["ok"] is False
    assert payload["applied"] is False
    assert payload["error"] == "READ_ONLY_TURN"


def test_stream_assistant_chat_blocks_second_start_interview_and_skips_extra_tool_rounds(
    monkeypatch, isolated_assistant,
):
    model = _FakeModel([
        AIMessageChunk(content="", tool_call_chunks=[
            {"name": "start_interview", "args": json.dumps({"mode": "resume"}), "id": "c1", "index": 0},
            {"name": "start_interview", "args": json.dumps({"mode": "topic_drill", "topic": "python"}), "id": "c2", "index": 1},
        ]),
        AIMessageChunk(content="已为你发起简历面试请求，正在打开训练页面。"),
    ])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    executed = []

    async def fake_execute(name, args, user_id):
        executed.append((name, args))
        await asyncio.sleep(0.01)
        return {
            "action": "start_interview",
            "mode": args["mode"],
            "topic": args.get("topic"),
            "action_id": "act-e2e-1",
            "state": "awaiting_client",
            "data": "已向浏览器发送启动请求。",
        }

    monkeypatch.setattr(assistant, "_execute_tool", fake_execute)

    async def collect():
        return [json.loads(e[6:]) async for e in assistant.stream_assistant_chat("开始两场面试", "u1")]

    events = asyncio.run(collect())

    # Only ONE start_interview actually executed.
    assert len(executed) == 1
    action_events = [e for e in events if e.get("type") == "action"]
    assert len(action_events) == 1
    assert action_events[0]["applied"] is True
    assert action_events[0]["evidence"]["action_id"] == "act-e2e-1"

    # Second call reported WAITING_FOR_USER in tool_status.
    failed_statuses = [
        e for e in events
        if e.get("type") == "tool_status" and e.get("status") == "failed"
    ]
    assert len(failed_statuses) == 1
    assert failed_statuses[0]["error"] == "WAITING_FOR_USER"

    # Second LLM call ran with tools unbound (summary_only triggered by handoff_active).
    assert len(model.inputs) == 2
    assert model.calls_with_tools == [True, False]
    assert any(
        m.get("role") == "system" and m.get("content") == assistant.ASSISTANT_HANDOFF_SUMMARY_PROMPT
        for m in model.inputs[1]
    )

    # SSE finishes cleanly awaiting client action, without spurious failure note.
    assert events[-1]["type"] == "done"
    assert events[-1]["terminal"] == "success"
    assert events[-1]["status"] == "awaiting_action"


def test_stream_assistant_chat_review_only_projects_tools_and_blocks_write(
    monkeypatch, isolated_assistant,
):
    model = _FakeModel([
        AIMessageChunk(content="", tool_call_chunks=[
            {"name": "start_interview", "args": json.dumps({"mode": "resume"}), "id": "c1", "index": 0},
            {"name": "check_profile", "args": "{}", "id": "c2", "index": 1},
        ]),
        AIMessageChunk(content="这是你的复盘总结，如需开始训练请告诉我。"),
    ])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    executed = []

    async def fake_execute(name, args, user_id):
        executed.append(name)
        return {"data": "总训练 3 次"}

    monkeypatch.setattr(assistant, "_execute_tool", fake_execute)

    async def collect():
        return [
            json.loads(e[6:])
            async for e in assistant.stream_assistant_chat(
                "帮我复盘", "u1", turn_purpose="review_only",
            )
        ]

    events = asyncio.run(collect())

    # Schema projection only exposed the 17 read-only tools.
    assert len(model.bound_tools) == 1
    bound_names = [t["function"]["name"] for t in model.bound_tools[0]]
    assert len(bound_names) == 17
    assert "read_coach_guide" in bound_names
    assert "start_interview" not in bound_names
    assert "navigate" not in bound_names

    # Even though the model hallucinated start_interview, policy blocked it deterministically.
    assert executed == ["check_profile"]
    assert not any(e.get("type") == "action" for e in events)
    failed_statuses = [
        e for e in events
        if e.get("type") == "tool_status" and e.get("status") == "failed"
    ]
    assert len(failed_statuses) == 1
    assert failed_statuses[0]["error"] == "READ_ONLY_TURN"

    assert events[-1]["type"] == "done"
    assert events[-1]["terminal"] == "success"
    assert events[-1]["status"] == "completed"
