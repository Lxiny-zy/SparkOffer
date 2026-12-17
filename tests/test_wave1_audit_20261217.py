"""Wave 1 backend audit regression tests (B-01..B-07 and F-01)."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
from types import SimpleNamespace

import httpcore
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk

from backend import ai_runtime, assistant, context_assembler as ca, embedding_tasks, indexer, llm_provider, training_runs
from backend.assistant_runtime import TOOL_CONCURRENCY, execute_checked
from backend.auth import get_current_user
from backend.models import EndDrillRequest
from backend.reasoning_probe import probe_reasoning_effort
from backend.routers import (
    assistant as assistant_router,
    diagnostics,
    interview,
    knowledge_training as kt_router,
    profile as profile_router,
)
from backend.storage import (
    ai_runs,
    assistant_chats,
    assistant_turns,
    database,
    knowledge_cards as cards_store,
    rebuild_queue,
    resume_card_index as index_store,
    sessions as sessions_store,
)
from backend.utils import request_context


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "wave1_audit.db")
    database._local.conn = None
    database.init_all_tables()
    monkeypatch.setattr(training_runs, "_tasks", {})
    monkeypatch.setattr(training_runs, "_workers", asyncio.Semaphore(2))
    try:
        yield database.get_db()
    finally:
        if getattr(database._local, "conn", None) is not None:
            database._local.conn.close()
        database._local.conn = old_conn


def _decode_sse(chunks: list[str]) -> list[dict]:
    events: list[dict] = []
    for chunk in chunks:
        for line in chunk.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


class _FakeChatModel:
    def __init__(self, rounds):
        self.rounds = list(rounds)
        self.calls = 0

    def bind_tools(self, _tools):
        return self

    async def astream(self, _messages):
        idx = self.calls
        self.calls += 1
        yield self.rounds[idx]


# ── B-01: Defer user chat persistence until round-0 budget check succeeds ────


def test_b01_oversized_round0_message_not_persisted_and_next_turn_succeeds(
    isolated_db, monkeypatch,
):
    monkeypatch.setattr(assistant, "SYSTEM_PROMPT", "Coach.")
    monkeypatch.setattr(assistant, "get_profile_summary", lambda _uid: "")
    monkeypatch.setattr(assistant, "_build_active_tools", lambda _purpose: [])
    monkeypatch.setattr(assistant, "_extract_and_update_preferences", lambda *_a: None)
    monkeypatch.setattr(assistant, "resolve_input_budget", lambda: 250)
    monkeypatch.setattr(ca, "count_tokens", len)

    model = _FakeChatModel([AIMessageChunk(content="short reply")])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    async def collect_turn(msg: str):
        return _decode_sse([ev async for ev in assistant.stream_assistant_chat(msg, "u-b01")])

    rejected_events = asyncio.run(collect_turn("X" * 400))
    assert any(e.get("type") == "error" for e in rejected_events)
    assert rejected_events[-1]["status"] == "budget_exhausted"
    assert assistant_chats.load_history("u-b01") == []
    assert model.calls == 0

    # Follow-up turn with normal length is not wedged by the rejected message.
    ok_events = asyncio.run(collect_turn("hello"))
    assert ok_events[-1]["status"] == "completed"
    history = assistant_chats.load_history("u-b01")
    assert [(m["role"], m["content"]) for m in history] == [
        ("user", "hello"),
        ("assistant", "short reply"),
    ]


def test_b01_round1_budget_overflow_keeps_valid_round0_user_message_once(
    isolated_db, monkeypatch,
):
    monkeypatch.setattr(assistant, "SYSTEM_PROMPT", "Coach.")
    monkeypatch.setattr(assistant, "get_profile_summary", lambda _uid: "")
    monkeypatch.setattr(assistant, "_extract_and_update_preferences", lambda *_a: None)
    monkeypatch.setattr(assistant, "resolve_input_budget", lambda: 8000)
    monkeypatch.setattr(ca, "count_tokens", len)

    tool_chunk = AIMessageChunk(
        content="",
        tool_call_chunks=[{
            "name": "check_profile",
            "args": "{}",
            "id": "call-1",
            "index": 0,
        }],
    )
    model = _FakeChatModel([tool_chunk, AIMessageChunk(content="never reached")])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    async def huge_tool(_name, _args, _uid):
        return {"data": "Z" * 10000}

    monkeypatch.setattr(assistant, "_execute_tool", huge_tool)

    async def run():
        return _decode_sse([ev async for ev in assistant.stream_assistant_chat("check", "u-b01-r1")])

    events = asyncio.run(run())
    assert events[-1]["status"] == "budget_exhausted"
    history = assistant_chats.load_history("u-b01-r1")
    assert [(m["role"], m["content"]) for m in history] == [("user", "check")]


# ── B-02: Hide pending resume placeholders across ai_runs, sessions, profile ─


def test_b02_pending_resume_placeholder_hidden_while_preserving_retry_fencing(isolated_db):
    run = ai_runs.create_run("u-b02", "req-resume", "interview", {"mode": "resume"})
    run_id = run["run_id"]
    token = ai_runs.claim(run_id, "u-b02", 60)
    marker = training_runs._CLAIM.set((run_id, "u-b02", token))
    try:
        sessions_store.create_session(
            "pending-resume-sid",
            "resume",
            user_id="u-b02",
            meta={"initialization_status": "pending"},
        )
    finally:
        training_runs._CLAIM.reset(marker)

    # While running: public ai_runs endpoints, list_sessions, and profile route hide placeholder.
    pub_running = ai_runs.get_run(run_id, "u-b02")
    assert pub_running["status"] == "running"
    assert pub_running["session_id"] is None
    assert pub_running["result"] is None

    summary_running = ai_runs.list_summaries("u-b02")[0]
    assert summary_running["status"] == "running"
    assert summary_running["session_id"] is None
    assert summary_running["result"] is None

    replay_running = ai_runs.read_replay(run_id, "u-b02")
    assert replay_running["run"]["session_id"] is None
    assert replay_running["run"]["result"] is None

    for st in ("in_progress", "all", "completed"):
        listed = sessions_store.list_sessions(user_id="u-b02", status=st)
        assert listed["total"] == 0
        assert listed["items"] == []

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(profile_router.get_interview_session("pending-resume-sid", user_id="u-b02"))
    assert exc_info.value.status_code == 404

    # Timeout/fail leaves DB session_id intact for fencing, while public view stays hidden.
    assert ai_runs.finish(run_id, "u-b02", token, error="timeout")
    pub_failed = ai_runs.get_run(run_id, "u-b02")
    assert pub_failed["status"] == "failed"
    assert pub_failed["session_id"] is None
    assert pub_failed["result"] is None

    summary_failed = ai_runs.list_summaries("u-b02")[0]
    assert summary_failed["status"] == "failed"
    assert summary_failed["session_id"] is None
    assert summary_failed["result"] is None

    # Raw DB session_id still fences retry until startup recovery discards the placeholder.
    with pytest.raises(ai_runs.RunConflict):
        ai_runs.retry(run_id, "u-b02")

    ai_runs.recover()
    assert ai_runs.retry(run_id, "u-b02")["status"] == "queued"


def test_b02_ready_resume_session_is_visible(isolated_db, monkeypatch):
    run = ai_runs.create_run("u-b02-ok", "req-ok", "interview", {"mode": "resume"})
    run_id = run["run_id"]
    token = ai_runs.claim(run_id, "u-b02-ok", 60)
    marker = training_runs._CLAIM.set((run_id, "u-b02-ok", token))
    try:
        sessions_store.create_session(
            "ready-resume-sid",
            "resume",
            user_id="u-b02-ok",
            meta={"initialization_status": "pending"},
        )
        assert sessions_store.mark_resume_session_initialized("ready-resume-sid", user_id="u-b02-ok")
    finally:
        training_runs._CLAIM.reset(marker)

    assert ai_runs.finish(run_id, "u-b02-ok", token, result={"session_id": "ready-resume-sid"})
    assert ai_runs.get_run(run_id, "u-b02-ok")["session_id"] == "ready-resume-sid"
    assert ai_runs.list_summaries("u-b02-ok")[0]["session_id"] == "ready-resume-sid"
    assert sessions_store.list_sessions(user_id="u-b02-ok", status="in_progress")["total"] == 1
    restored = asyncio.run(profile_router.get_interview_session("ready-resume-sid", user_id="u-b02-ok"))
    assert restored["session_id"] == "ready-resume-sid"


# ── B-03: search_history mode enum validation & alias normalization ──────────


def test_b03_search_history_enum_and_mode_normalization(monkeypatch):
    search_schema = next(
        t["function"]["parameters"]
        for t in assistant.TOOLS
        if t["function"]["name"] == "search_history"
    )
    enum_values = set(search_schema["properties"]["mode"]["enum"])
    assert {"resume", "topic_drill", "jd_prep", "job_prep", "drill"} <= enum_values

    seen_modes: list[str | None] = []

    def fake_list_sessions(**kwargs):
        seen_modes.append(kwargs.get("mode"))
        return {"items": [], "total": 0}

    monkeypatch.setattr(assistant, "list_sessions", fake_list_sessions)

    async def run():
        sem = asyncio.Semaphore(TOOL_CONCURRENCY)
        bad = await execute_checked(
            {"name": "search_history", "args": {"mode": "bogus_mode"}},
            "u1", assistant.TOOL_VALIDATORS, assistant._execute_tool, sem,
        )
        r_job = await execute_checked(
            {"name": "search_history", "args": {"mode": "job_prep"}},
            "u1", assistant.TOOL_VALIDATORS, assistant._execute_tool, sem,
        )
        r_drill = await execute_checked(
            {"name": "search_history", "args": {"mode": "drill"}},
            "u1", assistant.TOOL_VALIDATORS, assistant._execute_tool, sem,
        )
        r_jd = await execute_checked(
            {"name": "search_history", "args": {"mode": "jd_prep"}},
            "u1", assistant.TOOL_VALIDATORS, assistant._execute_tool, sem,
        )
        return bad, r_job, r_drill, r_jd

    bad, r_job, r_drill, r_jd = asyncio.run(run())
    assert bad["ok"] is False and bad["error"] == "invalid_arguments"
    assert r_job["ok"] and r_drill["ok"] and r_jd["ok"]
    assert seen_modes == ["jd_prep", "topic_drill", "jd_prep"]


# ── B-04: get_session_detail resume turns & question_id score matching ───────


def test_b04_get_session_detail_formats_resume_turns_and_matches_question_id(monkeypatch):
    sessions_map = {
        "res-1": {
            "session_id": "res-1",
            "mode": "resume",
            "topic": None,
            "created_at": "2026-12-17T08:00:00Z",
            "overall": {"avg_score": 7.5},
            "questions": [],
            "scores": [
                {
                    "question_id": "turn-1",
                    "question": "请介绍你在高并发检索系统中的架构取舍？",
                    "answer": "采用了 RRF 混合检索。",
                    "score": 8.0,
                    "phase": "project_deep_dive",
                    "assessment": "边界清晰，指标扎实。",
                },
                {
                    "question_id": "turn-2",
                    "question": "Qdrant 内存超限时如何调优？",
                    "answer": "开启 int8 量化与 on_disk。",
                    "score": 7.0,
                    "phase": "technical",
                    "assessment": "回答完整。",
                },
            ],
            "weak_points": [{"point": "故障注入细节"}],
            "review": "整体表现优秀",
        },
        "drill-1": {
            "session_id": "drill-1",
            "mode": "topic_drill",
            "topic": "python",
            "created_at": "2026-12-17T09:00:00Z",
            "overall": {"avg_score": 7.0},
            "questions": [
                {"id": "q-first", "question": "第一道题"},
                {"id": "q-second", "question": "第二道题"},
            ],
            # Intentionally reversed order to verify question_id matching over index.
            "scores": [
                {"question_id": "q-second", "score": 9},
                {"question_id": "q-first", "score": 5},
            ],
            "weak_points": [],
            "review": "",
        },
    }
    monkeypatch.setattr(assistant, "get_session", lambda sid, user_id=None: sessions_map.get(sid))
    monkeypatch.setattr(assistant, "_topic_display_map", lambda *_a, **_kw: {"python": "Python"})

    res_detail = asyncio.run(assistant._execute_tool("get_session_detail", {"session_id": "res-1"}, "u1"))["data"]
    assert "2 轮评估" in res_detail
    assert "1. [project_deep_dive] 请介绍你在高并发检索系统中的架构取舍？ (得分: 8.0) — 评价: 边界清晰，指标扎实。" in res_detail
    assert "2. [technical] Qdrant 内存超限时如何调优？ (得分: 7.0) — 评价: 回答完整。" in res_detail

    drill_detail = asyncio.run(assistant._execute_tool("get_session_detail", {"session_id": "drill-1"}, "u1"))["data"]
    assert "1. 第一道题 (得分: 5)" in drill_detail
    assert "2. 第二道题 (得分: 9)" in drill_detail


# ── B-05: assistant_step_retry run_id, deadline, timeout, and context ledger ─


def test_b05_assistant_step_retry_records_context_loads_and_binds_deadline(
    isolated_db, monkeypatch,
):
    orig_turn = assistant_turns.create("u-b05")
    assistant_turns.start_step(
        orig_turn, "u-b05", "1:c1", "read_coach_guide", {"skill": "study-plan"},
    )
    assistant_turns.complete_step(orig_turn, "u-b05", "1:c1", {"ok": False}, 5)
    assistant_turns.finish(orig_turn, "u-b05", "failed")

    observed: dict[str, object] = {}
    real_exec = assistant._execute_tool

    async def wrapped_exec(name, args, uid):
        observed["run_id"] = request_context.get_run_id()
        observed["deadline_rem"] = ai_runtime.task_remaining()
        return await real_exec(name, args, uid)

    monkeypatch.setattr(assistant, "_execute_tool", wrapped_exec)
    prev_token = request_context.set_run_id("caller-run")
    try:
        retried = asyncio.run(
            assistant_router.assistant_step_retry(orig_turn, "1:c1", user_id="u-b05")
        )
        assert request_context.get_run_id() == "caller-run"
        assert ai_runtime.task_remaining() is None
    finally:
        request_context.reset_run_id(prev_token) if hasattr(request_context, "reset_run_id") else request_context.set_run_id("")

    assert retried["status"] == "completed"
    assert observed["run_id"] == retried["turn_id"]
    assert isinstance(observed["deadline_rem"], float) and observed["deadline_rem"] > 0
    assert retried["context_loads"]["total_characters"] > 0
    assert retried["context_loads"]["by_name"]["study-plan"]["loads"] == 1
    assert retried["context_loads"]["loads"][0]["call_id"] == "retry"


def test_b05_assistant_step_retry_enforces_timeout(isolated_db, monkeypatch):
    orig_turn = assistant_turns.create("u-b05-timeout")
    assistant_turns.start_step(orig_turn, "u-b05-timeout", "1:c1", "check_profile", {})
    assistant_turns.complete_step(orig_turn, "u-b05-timeout", "1:c1", {"ok": False}, 5)
    assistant_turns.finish(orig_turn, "u-b05-timeout", "failed")

    async def slow_exec(_name, _args, _uid):
        await asyncio.sleep(1.0)
        return {"data": "late"}

    monkeypatch.setattr(assistant, "_execute_tool", slow_exec)
    monkeypatch.setattr(assistant.settings, "ai_task_timeout_seconds", 0.05)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            assistant_router.assistant_step_retry(orig_turn, "1:c1", user_id="u-b05-timeout")
        )
    assert exc_info.value.status_code == 504
    assert ai_runtime.task_remaining() is None
    turns = assistant_turns.list_recent("u-b05-timeout")
    newest = next(t for t in turns if t["turn_id"] != orig_turn)
    assert newest["status"] == "timed_out"


# ── B-06: SQL topic filtering prevents disabled-topic starvation & mismatch ──


def test_b06_sql_topics_filter_prevents_due_starvation_and_aligns_resume_index(
    isolated_db, tmp_path, monkeypatch,
):
    uid = "u-b06"
    monkeypatch.setattr(indexer.settings, "base_dir", tmp_path)
    user_kb = tmp_path / "data" / "users" / uid / "knowledge"
    (user_kb / "python").mkdir(parents=True)
    (user_kb / "java").mkdir(parents=True)
    (user_kb / "python" / "README.md").write_text(
        "## Python 协程\n\n" + ("事件循环与协程调度原理详解。" * 12),
        encoding="utf-8",
    )
    (user_kb / "java" / "README.md").write_text(
        "## JVM GC\n\n" + ("G1 垃圾回收器分区与停顿预测模型详解。" * 12),
        encoding="utf-8",
    )
    indexer.save_topics(
        {
            "python": {"name": "Python", "dir": "python", "enabled": True},
            "java": {"name": "Java", "dir": "java", "enabled": False},
        },
        uid,
    )

    java_cards = [
        {
            "id": f"kt-java-{i}",
            "topic": "java",
            "title": f"Java {i}",
            "knowledge": "- k",
            "example": "e",
            "question": "q",
            "answer": "a",
            "tags": [],
            "source_refs": [{"filename": "README.md", "header_path": "JVM GC"}],
            "resume_link": {"anchor_id": "a1", "point_id": "p-java", "point_name": "JVM GC"},
        }
        for i in range(520)
    ]
    py_cards = [
        {
            "id": f"kt-py-{i}",
            "topic": "python",
            "title": f"Python {i}",
            "knowledge": "- k",
            "example": "e",
            "question": "q",
            "answer": "a",
            "tags": [],
            "source_refs": [{"filename": "README.md", "header_path": "Python 协程"}],
            "resume_link": {"anchor_id": "a1", "point_id": "p-py", "point_name": "Python 协程"},
        }
        for i in range(2)
    ]
    cards_store.upsert_cards(uid, "java", "understand", java_cards)
    cards_store.upsert_cards(uid, "python", "understand", py_cards)
    conn = database.get_db()
    conn.execute(
        "UPDATE knowledge_cards SET next_review = '2020-01-01' WHERE user_id = ? AND topic = 'java'",
        (uid,),
    )
    conn.execute(
        "UPDATE knowledge_cards SET next_review = '2021-01-01' WHERE user_id = ? AND topic = 'python'",
        (uid,),
    )
    conn.commit()

    index_store.mark_build_started(uid)
    index_store.save_index(
        uid,
        index={
            "anchors": [{
                "id": "a1",
                "title": "后端项目",
                "points": [
                    {
                        "id": "p-java",
                        "name": "JVM GC",
                        "priority": "high",
                        "binding_method": "verified",
                        "bindings": [{"topic": "java", "filename": "README.md", "header_path": "JVM GC"}],
                    },
                    {
                        "id": "p-py",
                        "name": "Python 协程",
                        "priority": "high",
                        "binding_method": "verified",
                        "bindings": [{"topic": "python", "filename": "README.md", "header_path": "Python 协程"}],
                    },
                ],
            }],
        },
        resume_sha256="sha",
        resume_filename="cv.pdf",
        kb_signature="kb",
    )

    app = FastAPI()
    app.include_router(kt_router.router)
    app.dependency_overrides[get_current_user] = lambda: uid
    client = TestClient(app)

    due_all = client.get("/api/knowledge-training/due").json()
    assert [c["id"] for c in due_all["cards"]] == ["kt-py-0", "kt-py-1"]

    due_resume = client.get("/api/knowledge-training/due?origin=resume").json()
    resume_index = client.get("/api/knowledge-training/resume-index").json()
    assert due_resume["total"] == 2
    assert resume_index["index"]["card_totals"]["due"] == due_resume["total"] == 2


# ── B-07: Diagnostics, rebuild redaction, reasoning usage, probe SSRF ────────


class _CustomGatewayException(Exception):
    """Non-RuntimeError/OSError exception simulating Qdrant/httpx/openai SDK errors."""


def test_b07_diagnostics_shared_seed_catches_custom_exceptions_and_redacts(
    tmp_path, monkeypatch, caplog,
):
    monkeypatch.setattr(diagnostics.settings, "base_dir", tmp_path)
    monkeypatch.setattr(type(diagnostics.settings), "vector_backend_mode", lambda _self: "qdrant")

    class FakeQdrantClient:
        def get_collections(self):
            return SimpleNamespace(collections=[
                SimpleNamespace(name="kb_seed_default_deadbeef"),
                SimpleNamespace(name="kb_seed_default_goodcafe"),
            ])

        def get_collection(self, name: str):
            if "deadbeef" in name:
                raise _CustomGatewayException(
                    "404 Not Found; Authorization: Bearer secret-qdrant-jwt-token sk-secretkey123456789"
                )
            return SimpleNamespace(points_count=42)

    monkeypatch.setattr("backend.indexer._get_qdrant_client", lambda: FakeQdrantClient())

    with caplog.at_level(logging.WARNING, logger="uvicorn"):
        state = diagnostics._shared_seed_state()
        rebuilt: list[str] = []

        def fake_builder(dir_name: str, force: bool = False):
            if dir_name == "java":
                raise _CustomGatewayException(
                    "Upstream failed with Bearer super-secret-bearer and sk-proj-supersecretkey123"
                )
            rebuilt.append(dir_name)

        monkeypatch.setattr(indexer, "build_shared_seed_topic_index", fake_builder, raising=False)
        diagnostics._run_rebuild_shared_seed(["java", "python"], "req-b07")

    by_name = {c["name"]: c["points"] for c in state["collections"]}
    assert by_name == {
        "kb_seed_default_deadbeef": 0,
        "kb_seed_default_goodcafe": 42,
    }
    assert rebuilt == ["python"]

    logged = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (
        "secret-qdrant-jwt-token",
        "sk-secretkey123456789",
        "super-secret-bearer",
        "sk-proj-supersecretkey123",
    ):
        assert secret not in logged


def test_b07_rebuild_queue_and_embedding_task_error_redact_bearer_and_sk(
    isolated_db, monkeypatch,
):
    import backend.channel_manager as channel_manager

    monkeypatch.setattr(channel_manager, "get_all_channels", lambda _sec: [])
    monkeypatch.setattr("backend.ai_config.get_effective", lambda *_a: "")

    raw_err = (
        "Auth failed: Bearer raw-bearer-secret-999, key=sk-proj-1234567890abcdefgh, "
        "proxy=http://puser:ppass@proxy.example:8080"
    )
    redacted_task = embedding_tasks._redact_task_error(RuntimeError(raw_err))
    for leaked in ("raw-bearer-secret-999", "sk-proj-1234567890abcdefgh", "puser", "ppass"):
        assert leaked not in redacted_task

    intent = rebuild_queue.mark_pending("u-b07", "python", reason="upload")
    assert intent is not None
    rebuild_queue.record_failure("u-b07", "python", raw_err, generation=intent.generation)
    rows = rebuild_queue.list_pending()
    assert len(rows) == 1
    for leaked in ("raw-bearer-secret-999", "sk-proj-1234567890abcdefgh", "puser", "ppass"):
        assert leaked not in rows[0]["last_error"]


def test_b07_extract_usage_reads_raw_completion_tokens_details_reasoning():
    resp = SimpleNamespace(
        usage_metadata=None,
        response_metadata={
            "usage": {
                "prompt_tokens": 120,
                "completion_tokens": 80,
                "prompt_tokens_details": {"cached_tokens": 64},
                "completion_tokens_details": {"reasoning_tokens": 35},
            }
        },
    )
    extracted = llm_provider._extract_usage(resp)
    assert extracted == {
        "input_tokens": 120,
        "output_tokens": 80,
        "cache_read_tokens": 64,
        "reasoning_tokens": 35,
    }

    resp_no_reasoning = SimpleNamespace(
        usage_metadata=None,
        response_metadata={"usage": {"prompt_tokens": 10, "completion_tokens": 5}},
    )
    assert llm_provider._extract_usage(resp_no_reasoning)["reasoning_tokens"] is None


def test_b07_reasoning_probe_default_client_normalizes_proxy_and_blocks_dns_rebinding(
    monkeypatch,
):
    dialed: list[tuple[str, int]] = []

    async def fail_if_dialed(self, host, port, **_kwargs):
        dialed.append((host, port))
        raise OSError("unexpected dial")

    monkeypatch.setattr(httpcore.AsyncNetworkBackend, "connect_tcp", fail_if_dialed, raising=False)

    # 1. DNS rebinding TOCTOU: first resolution returns public IP, connect-time returns metadata IP.
    calls = 0

    def rebinding_resolver(host, port, type=0):
        nonlocal calls
        calls += 1
        ip = "93.184.216.34" if calls == 1 else "169.254.169.254"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    res_rebind = asyncio.run(
        probe_reasoning_effort(
            api_base="https://rebind.example/v1",
            api_key="sk-probe-secret-1234567890",
            api_model="o3-mini",
            resolver=rebinding_resolver,
        )
    )
    assert res_rebind["status"] == "failed"
    assert "private or non-public" in res_rebind["detail"]
    assert dialed == []

    # 2. Unencoded '@' in proxy password normalizes cleanly and never leaks in error detail.
    def public_resolver(_host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    res_proxy = asyncio.run(
        probe_reasoning_effort(
            api_base="https://api.example/v1",
            api_key="sk-probe-secret-1234567890",
            api_model="o3-mini",
            proxy="http://proxyuser:p@ss:secret@proxy.example:8080",
            resolver=public_resolver,
        )
    )
    assert res_proxy["status"] == "failed"
    assert "p@ss:secret" not in res_proxy["detail"]
    assert "p%40ss%3Asecret" not in res_proxy["detail"]
    assert "proxyuser" not in res_proxy["detail"]


# ── F-01: /api/interview/end SSE complete payload carries synced_at meta ─────


@pytest.mark.parametrize("mode", ["topic_drill", "jd_prep"])
def test_f01_end_interview_complete_event_includes_synced_at_meta(
    isolated_db, monkeypatch, mode,
):
    sid = f"f01-{mode}"
    questions = [{"id": 1, "question": "Explain MVCC", "difficulty": 3}]
    initial_meta = {"position": "Backend Engineer", "company": "Acme"} if mode == "jd_prep" else {}
    sessions_store.create_session(
        sid, mode, "python", questions=questions, meta=initial_meta, user_id="u-f01",
    )

    async def ok_eval(*_args, **_kwargs):
        yield interview.sse_event({
            "type": "eval_result",
            "data": {
                "scores": [{"question_id": 1, "score": 8.0, "assessment": "Good"}],
                "overall": {"avg_score": 8.0, "summary": "Solid", "new_weak_points": []},
            },
        })

    monkeypatch.setattr(interview, "stream_evaluate_drill_answers", ok_eval)
    monkeypatch.setattr(interview, "stream_evaluate_job_prep_answers", ok_eval)
    monkeypatch.setattr(interview, "load_topics", lambda _uid: {"python": {"name": "Python"}})
    monkeypatch.setattr(interview, "_match_jd_to_topics", lambda *_a: [])
    monkeypatch.setattr(interview, "_update_drill_profile", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(interview, "_update_job_prep_profile", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(
        "backend.knowledge_evolution.extract_and_writeback",
        lambda *_a, **_kw: asyncio.sleep(0, result=True),
    )
    monkeypatch.setattr(
        "backend.knowledge_evolution.collect_high_freq",
        lambda *_a, **_kw: asyncio.sleep(0, result=True),
    )

    async def run():
        resp = await interview.end_interview(
            sid,
            EndDrillRequest(answers=[{"question_id": 1, "answer": "ReadView and undo log chain."}]),
            user_id="u-f01",
        )
        return _decode_sse([chunk async for chunk in resp.body_iterator])

    events = asyncio.run(run())
    complete = next(e for e in events if e.get("type") == "complete")["data"]
    stored = sessions_store.get_session(sid, user_id="u-f01")
    assert stored["meta"].get("synced_at")
    assert complete["meta"]["synced_at"] == stored["meta"]["synced_at"]
    assert "evaluation_claim_token" not in complete["meta"]
    assert "sync_claim_token" not in complete["meta"]
    if mode == "jd_prep":
        assert complete["meta"]["position"] == "Backend Engineer"
        assert complete["meta"]["company"] == "Acme"
