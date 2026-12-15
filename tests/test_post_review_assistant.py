"""Regression tests for Wave 4 assistant remediation items (H-11..H-14, M-01, M-02, L-01)."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk
from pydantic import ValidationError

from backend import assistant
from backend import context_assembler as ca
from backend.ai_runtime import (
    TurnBudget,
    TurnBudgetExceeded,
    get_active_turn_budget,
    turn_budget_scope,
)
from backend.assistant_policy import PolicyContext
from backend.assistant_runtime import (
    MAX_TOOL_ROUNDS,
    MAX_TOOLS_PER_ROUND,
    TOOL_CONCURRENCY,
    build_tool_validators,
    execute_checked,
    tool_error,
)
from backend.assistant_skills_loader import (
    DEFAULT_SKILLS_ROOT,
    clear_skill_cache,
    read_coach_guide,
    validate_skills_catalog,
)
from backend.auth import get_current_user
from backend.routers import assistant as assistant_router
from backend.storage import assistant_turns, database
from backend.utils.request_context import get_run_id, set_run_id
from backend.utils.sse_helpers import _normalized_sse_stream


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "post_review_assistant.db")
    database._local.conn = None
    database.init_all_tables()
    yield database.get_db()
    if getattr(database._local, "conn", None) is not None:
        database._local.conn.close()
    database._local.conn = old_conn


@pytest.fixture
def isolated_assistant(isolated_db, monkeypatch):
    saved = []
    monkeypatch.setattr(assistant, "SYSTEM_PROMPT", "Use tools honestly.")
    monkeypatch.setattr(assistant, "get_profile_summary", lambda _: "")
    monkeypatch.setattr("backend.storage.assistant_chats.load_history", lambda *a, **k: [])
    monkeypatch.setattr(assistant, "save_message", lambda *a: saved.append(a))
    monkeypatch.setattr(assistant, "_extract_and_update_preferences", lambda *a: None)
    monkeypatch.setattr(assistant, "resolve_input_budget", lambda: 32000)
    monkeypatch.setattr(ca, "count_tokens", len)
    return saved


class _FakeModel:
    def __init__(self, rounds):
        self.rounds = rounds
        self.inputs = []
        self.bound_tools = []
        self.budgets_seen = []

    def bind_tools(self, tools):
        self.bound_tools.append(tools)
        return self

    async def astream(self, messages):
        self.inputs.append(messages)
        self.budgets_seen.append(get_active_turn_budget())
        yield self.rounds[len(self.inputs) - 1]


def _calls(*items):
    return AIMessageChunk(
        content="",
        tool_call_chunks=[
            {
                "name": name,
                "args": json.dumps(args, ensure_ascii=False),
                "id": f"call-{idx}",
                "index": idx,
            }
            for idx, (name, args) in enumerate(items)
        ],
    )


# ── H-11: Deterministic generator closure & captured turn_id ──


def test_client_disconnect_deterministically_closes_inner_stream_and_releases_lock(
    monkeypatch, isolated_assistant,
):
    inner_closed = asyncio.Event()
    first_chunk_sent = asyncio.Event()

    class HangingModel:
        def bind_tools(self, tools):
            return self

        async def astream(self, messages):
            try:
                first_chunk_sent.set()
                yield AIMessageChunk(content="partial-")
                await asyncio.Event().wait()
            finally:
                inner_closed.set()

    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: HangingModel())

    async def scenario():
        stream = assistant.stream_assistant_chat("hi", "u-h11")
        events = []
        async for ev in stream:
            events.append(json.loads(ev[6:]))
            if events[-1].get("type") == "token":
                await stream.aclose()
                break
        assert inner_closed.is_set()
        assert not assistant._get_assistant_turn_lock("u-h11").locked()
        return events

    events = asyncio.run(scenario())
    turn_id = next(e["turn_id"] for e in events if e.get("type") == "turn")
    detail = assistant_turns.detail(turn_id, "u-h11")
    assert detail is not None
    assert detail["status"] == "interrupted"


def test_unlocked_stream_captures_turn_id_even_if_run_id_is_reset(
    monkeypatch, isolated_assistant,
):
    turn_id = assistant_turns.create("u-cap")
    prev_run = get_run_id()
    set_run_id("other-run-id")
    try:
        model = _FakeModel([
            _calls(("read_coach_guide", {"skill": "study-plan"})),
            AIMessageChunk(content="done"),
        ])
        monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

        async def run():
            events = []
            async for ev in assistant._stream_assistant_chat_unlocked(
                "制定计划", "u-cap", turn_id=turn_id,
            ):
                # Mutate contextvar run_id mid-stream to verify capture at entry.
                set_run_id("mutated-mid-stream")
                events.append(json.loads(ev[6:]))
            return events

        events = asyncio.run(run())
        assert events[-1]["status"] == "completed"
        detail = assistant_turns.detail(turn_id, "u-cap")
        assert detail is not None
        assert detail["context_loads"]["total_loads"] == 1
        assert detail["context_loads"]["by_name"]["study-plan"]["loads"] == 1
    finally:
        set_run_id(prev_run)


# ── H-12: search_history includes session_id ──


def test_search_history_includes_session_id(monkeypatch):
    monkeypatch.setattr(
        assistant,
        "list_sessions",
        lambda **kwargs: {
            "items": [{
                "session_id": "sess-xyz-99",
                "created_at": "2026-12-10T08:00:00Z",
                "mode": "resume",
                "topic": None,
                "avg_score": 7.5,
            }],
            "total": 1,
        },
    )
    res = asyncio.run(assistant._execute_tool("search_history", {}, "u1"))
    assert "session_id=sess-xyz-99" in res["data"]


# ── H-13: Coach Skill SOP alignment ──


def test_coach_skills_sops_align_with_round_and_fanout_limits():
    assert MAX_TOOL_ROUNDS == 3
    assert MAX_TOOLS_PER_ROUND == 4
    clear_skill_cache()
    assert validate_skills_catalog() == []

    for name in ("study-plan", "weak-point-diagnosis", "jd-evidence-match", "resume-claim-grill"):
        path = DEFAULT_SKILLS_ROOT / name / "SKILL.md"
        raw = path.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf")
        assert b"\r" not in raw
        text = raw.decode("utf-8")
        assert len(text.splitlines()) <= 30
        assert len(text) < 1800
        assert "3" in text and "4" in text


# ── H-14: Symmetric PolicyContext, TurnPurpose router wiring, and TurnBudget ──


def test_policy_context_blocks_action_after_navigate_sequentially_and_concurrently():
    ctx_seq = PolicyContext()
    executed = []

    async def fake_execute(name, args, user_id):
        executed.append((name, args))
        await asyncio.sleep(0.01)
        if name == "navigate":
            return {"action": "navigate", "path": args["path"]}
        if name == "start_interview":
            return {
                "action": "start_interview",
                "mode": args["mode"],
                "action_id": "act-1",
                "state": "awaiting_client",
            }
        return {"data": "ok"}

    async def scenario():
        sem = asyncio.Semaphore(TOOL_CONCURRENCY)
        nav = await execute_checked(
            {"name": "navigate", "args": {"path": "/profile"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx_seq,
        )
        act_after = await execute_checked(
            {"name": "start_interview", "args": {"mode": "resume"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx_seq,
        )
        dup_nav = await execute_checked(
            {"name": "navigate", "args": {"path": "/history"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx_seq,
        )
        read_after = await execute_checked(
            {"name": "check_profile", "args": {}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx_seq,
        )

        # Concurrently racing navigate and start_interview allows only one non-read.
        ctx_conc = PolicyContext()
        c_nav, c_act = await asyncio.gather(
            execute_checked(
                {"name": "navigate", "args": {"path": "/profile"}},
                "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
                policy_ctx=ctx_conc,
            ),
            execute_checked(
                {"name": "start_interview", "args": {"mode": "resume"}},
                "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
                policy_ctx=ctx_conc,
            ),
        )
        return nav, act_after, dup_nav, read_after, c_nav, c_act

    nav, act_after, dup_nav, read_after, c_nav, c_act = asyncio.run(scenario())

    assert nav["ok"] is True and nav["applied"] is True
    assert act_after["ok"] is False and act_after["applied"] is False
    assert act_after["error"] == "WAITING_FOR_USER"
    assert act_after["retryable"] is False
    assert dup_nav["error"] == "DUPLICATE_NAVIGATION"
    assert read_after["ok"] is True

    outcomes = [c_nav, c_act]
    assert sum(o["ok"] for o in outcomes) == 1
    denied = next(o for o in outcomes if not o["ok"])
    assert denied["error"] == "WAITING_FOR_USER"
    assert denied["applied"] is False


def test_policy_context_action_handoff_purpose_enforces_single_handoff_fence():
    ctx = PolicyContext(purpose="action_handoff")

    async def fake_execute(name, args, user_id):
        if name == "navigate":
            return {"action": "navigate", "path": args["path"]}
        return {"data": "ok"}

    async def scenario():
        sem = asyncio.Semaphore(TOOL_CONCURRENCY)
        r_read = await execute_checked(
            {"name": "check_profile", "args": {}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        r_nav = await execute_checked(
            {"name": "navigate", "args": {"path": "/training"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        r_act = await execute_checked(
            {"name": "start_interview", "args": {"mode": "resume"}},
            "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
            policy_ctx=ctx,
        )
        return r_read, r_nav, r_act

    r_read, r_nav, r_act = asyncio.run(scenario())
    assert r_read["ok"] is True
    assert r_nav["ok"] is True
    assert r_act["ok"] is False
    assert r_act["error"] == "WAITING_FOR_USER"


def test_router_passes_turn_purpose_and_validates_values(monkeypatch):
    seen = []

    async def fake_stream(message, user_id, *, turn_purpose="general"):
        seen.append((message, user_id, turn_purpose))
        yield 'data: {"type": "done", "terminal": "success", "status": "completed"}\n\n'

    monkeypatch.setattr(assistant, "stream_assistant_chat", fake_stream)
    app = FastAPI()
    app.include_router(assistant_router.router)
    app.dependency_overrides[get_current_user] = lambda: "u-router"
    client = TestClient(app)

    res_default = client.post("/api/assistant/chat", json={"message": "hi"})
    assert res_default.status_code == 200
    res_review = client.post(
        "/api/assistant/chat",
        json={"message": "review", "turn_purpose": "review_only"},
    )
    assert res_review.status_code == 200
    res_handoff = client.post(
        "/api/assistant/chat",
        json={"message": "go", "turn_purpose": "action_handoff"},
    )
    assert res_handoff.status_code == 200
    res_bad = client.post(
        "/api/assistant/chat",
        json={"message": "bad", "turn_purpose": "admin_override"},
    )
    assert res_bad.status_code == 422

    assert seen == [
        ("hi", "u-router", "general"),
        ("review", "u-router", "review_only"),
        ("go", "u-router", "action_handoff"),
    ]


def test_stream_assistant_chat_wires_turn_budget_and_handles_exceeded_or_cancelled(
    monkeypatch, isolated_assistant,
):
    model = _FakeModel([AIMessageChunk(content="ok")])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    async def run_normal():
        return [json.loads(e[6:]) async for e in assistant.stream_assistant_chat("hi", "u-tb")]

    events = asyncio.run(run_normal())
    assert events[-1]["status"] == "completed"
    budget = model.budgets_seen[0]
    assert budget is not None
    assert budget.max_model_calls == MAX_TOOL_ROUNDS + 1
    assert budget.max_tool_calls == MAX_TOOL_ROUNDS * MAX_TOOLS_PER_ROUND
    assert budget.is_cancelled() is True  # cancel_event.set() called in finally

    class BudgetExceededModel:
        def __init__(self, code):
            self.code = code

        def bind_tools(self, tools):
            return self

        async def astream(self, messages):
            raise TurnBudgetExceeded(self.code, f"hit {self.code}")
            yield  # pragma: no cover

    for code, expected_status in (
        ("MODEL_CALL_BUDGET_EXCEEDED", "budget_exhausted"),
        ("TURN_CANCELLED", "interrupted"),
    ):
        monkeypatch.setattr(assistant, "get_langchain_llm", lambda c=code: BudgetExceededModel(c))

        async def run_exc():
            return [
                json.loads(e[6:])
                async for e in _normalized_sse_stream(
                    assistant.stream_assistant_chat("hi", "u-tb-exc")
                )
            ]

        exc_events = asyncio.run(run_exc())
        assert exc_events[-2]["type"] == "error"
        assert f"hit {code}" in exc_events[-2]["message"]
        assert exc_events[-1]["type"] == "done"
        assert exc_events[-1]["terminal"] == "error"
        assert exc_events[-1]["status"] == expected_status
        turn_id = next(e["turn_id"] for e in exc_events if e.get("type") == "turn")
        assert assistant_turns.detail(turn_id, "u-tb-exc")["status"] == expected_status


def test_execute_checked_enforces_turn_budget_and_releases_policy_reservation():
    ctx = PolicyContext()
    executed = []

    async def fake_execute(name, args, user_id):
        executed.append(name)
        if name == "navigate":
            return {"action": "navigate", "path": args["path"]}
        return {"data": "ok"}

    cancel_ev = threading.Event()
    budget = TurnBudget(max_tool_calls=1, cancel_event=cancel_ev)

    async def scenario():
        sem = asyncio.Semaphore(TOOL_CONCURRENCY)
        with turn_budget_scope(budget):
            first = await execute_checked(
                {"name": "check_profile", "args": {}},
                "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
                policy_ctx=ctx,
            )
            second = await execute_checked(
                {"name": "navigate", "args": {"path": "/profile"}},
                "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
                policy_ctx=ctx,
            )
            assert ctx._reserved_navigate is False
            assert ctx.navigated is False

            cancel_ev.set()
            with pytest.raises(TurnBudgetExceeded) as cancelled_exc:
                await execute_checked(
                    {"name": "navigate", "args": {"path": "/profile"}},
                    "u1", assistant.TOOL_VALIDATORS, fake_execute, sem,
                    policy_ctx=ctx,
                )
            assert ctx._reserved_navigate is False
            return first, second, cancelled_exc.value.code

    first, second, code = asyncio.run(scenario())
    assert first["ok"] is True
    assert second["ok"] is False
    assert second["error"] == "TOOL_CALL_BUDGET_EXCEEDED"
    assert code == "TURN_CANCELLED"
    assert executed == ["check_profile"]


# ── M-01, M-02, L-01 ──


def test_round3_start_interview_handoff_never_flips_exhausted_even_if_summary_calls_tools(
    monkeypatch, isolated_assistant,
):
    model = _FakeModel([
        _calls(("check_profile", {})),
        _calls(("list_topics", {})),
        _calls(("start_interview", {"mode": "resume"})),
        # Round 4 (index == MAX_TOOL_ROUNDS == 3): summary_only=True, model still emits a tool call
        _calls(("check_profile", {})),
    ])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    async def fake_execute(name, args, user_id):
        if name == "start_interview":
            return {
                "action": "start_interview",
                "mode": "resume",
                "topic": None,
                "action_id": "act-r3",
                "state": "awaiting_client",
                "data": "已向浏览器发送启动请求。",
            }
        return {"data": "ok"}

    monkeypatch.setattr(assistant, "_execute_tool", fake_execute)
    assert "工具调用额度已用完" not in assistant.ASSISTANT_HANDOFF_SUMMARY_PROMPT

    async def collect():
        return [json.loads(e[6:]) async for e in assistant.stream_assistant_chat("开始简历面试", "u-r3")]

    events = asyncio.run(collect())
    assert any(
        m.get("role") == "system" and m.get("content") == assistant.ASSISTANT_HANDOFF_SUMMARY_PROMPT
        for m in model.inputs[3]
    )
    assert events[-1]["type"] == "done"
    assert events[-1]["terminal"] == "success"
    assert events[-1]["status"] == "awaiting_action"


def test_self_correctable_arg_error_cleared_when_same_tool_succeeds_later(
    monkeypatch, isolated_assistant,
):
    model = _FakeModel([
        _calls(("read_coach_guide", {"skill": "study-plan", "offset": "-5"})),
        _calls(("read_coach_guide", {"skill": "study-plan", "offset": "0"})),
        AIMessageChunk(content="已按指南生成计划。"),
    ])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    async def collect():
        return [json.loads(e[6:]) async for e in assistant.stream_assistant_chat("做个计划", "u-sc")]

    events = asyncio.run(collect())
    assert events[-1]["terminal"] == "success"
    assert events[-1]["status"] == "completed"
    assert all("部分查询未完成" not in e.get("content", "") for e in events)


def test_pending_action_takes_priority_over_unrelated_failure_with_partial_note(
    monkeypatch, isolated_assistant,
):
    model = _FakeModel([
        _calls(("check_profile", {}), ("start_interview", {"mode": "resume"})),
        AIMessageChunk(content="已为你发起简历面试。"),
    ])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    async def fake_execute(name, args, user_id):
        if name == "check_profile":
            return tool_error("unavailable", "画像服务暂不可用")
        return {
            "action": "start_interview",
            "mode": "resume",
            "topic": None,
            "action_id": "act-partial",
            "state": "awaiting_client",
            "data": "已向浏览器发送启动请求。",
        }

    monkeypatch.setattr(assistant, "_execute_tool", fake_execute)

    async def collect():
        return [json.loads(e[6:]) async for e in assistant.stream_assistant_chat("开始面试", "u-pa")]

    events = asyncio.run(collect())
    assert events[-1]["terminal"] == "success"
    assert events[-1]["status"] == "awaiting_action"
    assert any("部分查询未完成" in e.get("content", "") for e in events)


def test_read_coach_guide_description_and_resource_main_doc_aliases():
    tool = next(t for t in assistant.TOOLS if t["function"]["name"] == "read_coach_guide")
    desc = tool["function"]["description"]
    skill_desc = tool["function"]["parameters"]["properties"]["skill"]["description"]
    for name in (
        "study-plan",
        "weak-point-diagnosis",
        "resume-drill-prep",
        "resume-claim-grill",
        "jd-evidence-match",
        "resume-evidence-audit",
        "offer-decision",
    ):
        assert name in desc
        assert name in skill_desc

    g_none = read_coach_guide("study-plan", None)
    g_empty = read_coach_guide("study-plan", "")
    g_skill = read_coach_guide("study-plan", "SKILL.md")
    assert g_empty["resource"] == "SKILL.md"
    assert g_skill["resource"] == "SKILL.md"
    assert g_empty["content"] == g_none["content"] == g_skill["content"]


def test_build_tool_validators_supports_integer_and_normalizes_empty_optional_strings():
    validators = build_tool_validators([
        {
            "type": "function",
            "function": {
                "name": "demo_tool",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "required_text": {"type": "string"},
                        "optional_text": {"type": "string"},
                        "optional_enum": {"type": "string", "enum": ["a", "b"]},
                        "count": {"type": "integer"},
                    },
                    "required": ["required_text"],
                },
            },
        }
    ])
    v = validators["demo_tool"]
    parsed = v.model_validate({
        "required_text": "hello",
        "optional_text": "",
        "optional_enum": "   ",
        "count": 3,
    }).model_dump(exclude_none=True)
    assert parsed == {"required_text": "hello", "count": 3}

    with pytest.raises(ValidationError):
        v.model_validate({"required_text": ""})
    with pytest.raises(ValidationError):
        v.model_validate({"required_text": "hello", "count": True})
    with pytest.raises(ValidationError):
        v.model_validate({"required_text": "hello", "count": "3"})


def test_assistant_turns_ddl_null_backfill_list_recent_and_index_plan(tmp_path, monkeypatch):
    # 1) Fresh DB has NOT NULL DEFAULT '{}' and idx_assistant_turns_created used by query plan.
    fresh_path = tmp_path / "turns_fresh.db"
    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", fresh_path)
    database._local.conn = None
    try:
        database.init_all_tables()
        conn = database.get_db()
        cols = {
            row["name"]: row
            for row in conn.execute("PRAGMA table_info(assistant_turns)").fetchall()
        }
        assert cols["context_loads"]["notnull"] == 1

        plan_rows = conn.execute(
            """EXPLAIN QUERY PLAN
               SELECT context_loads FROM assistant_turns
               WHERE created_at >= '2026-01-01 00:00:00'
                 AND julianday(created_at) >= julianday('now', '-7 days')"""
        ).fetchall()
        plan_text = " | ".join(str(r["detail"]) for r in plan_rows)
        assert "idx_assistant_turns_created" in plan_text
    finally:
        if getattr(database._local, "conn", None) is not None:
            database._local.conn.close()
        database._local.conn = old_conn

    # 2) Existing DB with nullable context_loads and NULL row gets backfilled & parsed in list_recent.
    db_path = tmp_path / "turns_l01.db"
    raw = sqlite3.connect(str(db_path))
    raw.executescript("""
    CREATE TABLE assistant_turns (
      turn_id TEXT PRIMARY KEY,
      user_id TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'running',
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      finished_at TEXT,
      context_loads TEXT DEFAULT '{}'
    );
    INSERT INTO assistant_turns (turn_id, user_id, status, context_loads)
    VALUES ('t-null', 'u1', 'completed', NULL);
    """)
    raw.commit()
    raw.close()

    monkeypatch.setattr(database, "DB_PATH", db_path)
    database._local.conn = None
    try:
        database.init_all_tables()
        conn = database.get_db()

        row = conn.execute(
            "SELECT context_loads FROM assistant_turns WHERE turn_id='t-null'"
        ).fetchone()
        assert row["context_loads"] == "{}"

        recent = assistant_turns.list_recent("u1")
        assert len(recent) == 1
        assert recent[0]["context_loads"] == {}
    finally:
        if getattr(database._local, "conn", None) is not None:
            database._local.conn.close()
        database._local.conn = old_conn
