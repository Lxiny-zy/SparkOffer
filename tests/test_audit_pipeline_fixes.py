"""Offline regression tests for the feature-pipeline, SSE, and LLM runtime fixes."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import ValidationError

from backend import assistant, llm_provider, training_runs
from backend.auth import get_current_user
from backend.graphs import drill_pipeline, job_prep, resume_interview
from backend.graphs.validators.base import ValidationResult
from backend.models import (
    AlgorithmChatRequest,
    AlgorithmSolveRequest,
    ChatRequest,
    EndDrillRequest,
    InterviewMode,
    InterviewPhase,
    RetryInterviewReplyRequest,
    StartInterviewRequest,
)
from backend.prompts.strategies import allocate_slots
from backend.routers import algorithm, interview, training_runs as training_runs_router
from backend.storage import ai_runs, assistant_actions, database, llm_attempts
from backend.storage.sessions import append_message, create_session, get_session


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    old_path = database.DB_PATH
    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "pipeline_fixes.db")
    database._local.conn = None
    database.init_all_tables()
    monkeypatch.setattr(training_runs, "_tasks", {})
    monkeypatch.setattr(training_runs, "_workers", asyncio.Semaphore(2))
    try:
        yield database.get_db()
    finally:
        conn = getattr(database._local, "conn", None)
        if conn is not None:
            conn.close()
        database.DB_PATH = old_path
        database._local.conn = old_conn


def _decode_sse(frames: list[str]) -> list[dict]:
    out = []
    for chunk in frames:
        for line in chunk.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:].strip()))
    return out


# ── 1. P-01: First-time batch eval failure must not persist an un-scored review ──


@pytest.mark.parametrize("mode", ["topic_drill", "jd_prep"])
def test_first_time_batch_eval_failure_emits_error_and_preserves_answers_without_review(
    isolated_db, monkeypatch, mode,
):
    sid = f"first-fail-{mode}"
    questions = [{"id": 1, "question": "Explain MVCC", "difficulty": 3}]
    create_session(sid, mode, "python", questions=questions, meta={"position": "Backend"}, user_id="u1")

    async def broken_eval(*_args, **_kwargs):
        yield interview.sse_event({
            "type": "eval_result",
            "data": {
                "scores": [{"question_id": 1, "score": None, "assessment": "评估失败"}],
                "overall": {"avg_score": None, "summary": "评估过程出错。"},
            },
        })

    monkeypatch.setattr(interview, "stream_evaluate_drill_answers", broken_eval)
    monkeypatch.setattr(interview, "stream_evaluate_job_prep_answers", broken_eval)

    async def run():
        resp = await interview.end_interview(
            sid,
            EndDrillRequest(answers=[{"question_id": 1, "answer": "ReadView + undo log"}]),
            user_id="u1",
        )
        return [chunk async for chunk in resp.body_iterator]

    events = _decode_sse(asyncio.run(run()))
    assert not any(e.get("type") == "complete" for e in events)
    assert [e.get("type") for e in events][-2:] == ["error", "done"]
    assert events[-1]["terminal"] == "error"
    assert "作答已保存" in events[-2]["message"]

    stored = get_session(sid, user_id="u1")
    assert not stored.get("review")
    assert stored["transcript"][-1]["content"] == "ReadView + undo log"
    assert not (stored.get("meta") or {}).get("evaluation_claim_token")


@pytest.mark.parametrize("mode", ["topic_drill", "jd_prep"])
def test_first_time_all_skipped_batch_still_completes_cleanly(isolated_db, monkeypatch, mode):
    sid = f"all-skipped-{mode}"
    questions = [{"id": 1, "question": "Explain MVCC", "difficulty": 3}]
    create_session(sid, mode, "python", questions=questions, meta={"position": "Backend"}, user_id="u1")

    async def skipped_eval(*_args, **_kwargs):
        yield interview.sse_event({
            "type": "eval_result",
            "data": {"scores": [], "overall": {"avg_score": None, "summary": "全部跳过"}},
        })

    monkeypatch.setattr(interview, "stream_evaluate_drill_answers", skipped_eval)
    monkeypatch.setattr(interview, "stream_evaluate_job_prep_answers", skipped_eval)
    monkeypatch.setattr(interview, "load_topics", lambda _uid: {"python": {"name": "Python 核心"}})

    async def run():
        resp = await interview.end_interview(
            sid,
            EndDrillRequest(answers=[{"question_id": 1, "answer": "   "}]),
            user_id="u1",
        )
        return [chunk async for chunk in resp.body_iterator]

    events = _decode_sse(asyncio.run(run()))
    assert any(e.get("type") == "complete" for e in events)
    assert events[-1]["terminal"] == "success"
    stored = get_session(sid, user_id="u1")
    assert stored["scores"][0]["skipped"] is True


# ── 2. P-02: First-time resume review failure/partial must not close the session ──


@pytest.mark.parametrize(
    ("report_text", "partial"),
    [
        ("复盘报告生成失败，请重试。", False),
        ("半截报告内容", True),
        ("   ", False),
    ],
)
def test_first_time_resume_review_failure_keeps_session_open(
    isolated_db, monkeypatch, report_text, partial,
):
    sid = "resume-first-fail"
    create_session(sid, "resume", user_id="u1")
    append_message(sid, "assistant", "你好，请先做个自我介绍。", user_id="u1")

    graph = SimpleNamespace(
        get_state=lambda _cfg: SimpleNamespace(
            values={"messages": [AIMessage(content="你好，请先做个自我介绍。")]},
        ),
    )
    monkeypatch.setattr(
        interview,
        "_get_resume_graph",
        lambda *_a: {"mode": InterviewMode.RESUME, "user_id": "u1", "graph": graph, "config": {}},
    )
    monkeypatch.setattr(
        interview,
        "update_profile_after_interview",
        lambda **_kw: pytest.fail("failed resume review must not run profile extraction"),
    )

    async def broken_review(**_kwargs):
        yield interview.sse_event({"type": "review_result", "data": report_text, "partial": partial})

    monkeypatch.setattr(interview, "stream_generate_review", broken_review)

    async def run():
        resp = await interview.end_interview(sid, user_id="u1")
        return [chunk async for chunk in resp.body_iterator]

    events = _decode_sse(asyncio.run(run()))
    assert not any(e.get("type") == "complete" for e in events)
    assert events[-1]["terminal"] == "error"

    stored = get_session(sid, user_id="u1")
    assert not stored.get("review")
    assert "synced_at" not in (stored.get("meta") or {})
    assert not (stored.get("meta") or {}).get("evaluation_claim_token")


# ── 3. P-04: Assistant action receipts resolve cleanly when durable ai_runs fail ──


def test_failed_action_durable_run_records_failure_receipt_idempotently(isolated_db, monkeypatch):
    action_id = assistant_actions.create_action("u1", "topic_drill", "python")
    run = ai_runs.create_run("u1", f"action:{action_id}", "interview", {"mode": "topic_drill", "topic": "python"})

    async def failing_dispatch(_kind, _payload, _uid):
        raise RuntimeError("synthetic worker crash")

    monkeypatch.setattr(training_runs, "dispatch", failing_dispatch)
    asyncio.run(training_runs.execute(run["run_id"], "u1"))

    assert ai_runs.get_run(run["run_id"], "u1")["status"] == "failed"
    row = isolated_db.execute(
        "SELECT status, session_id FROM assistant_actions WHERE action_id=?",
        (action_id,),
    ).fetchone()
    assert row["status"] == "failed" and row["session_id"] is None
    assert isolated_db.execute("SELECT COUNT(*) FROM assistant_chats WHERE user_id='u1'").fetchone()[0] == 1

    # Browser follow-up report is idempotent and does not stay stuck in 'pending'
    repeat = assistant_actions.record_result(action_id, "u1", False, None)
    assert repeat == {"status": "failed", "session_id": None, "reused": True}
    assert isolated_db.execute("SELECT COUNT(*) FROM assistant_chats WHERE user_id='u1'").fetchone()[0] == 1


def test_interrupted_action_run_allows_browser_failure_receipt(isolated_db):
    action_id = assistant_actions.create_action("u1", "resume", None)
    run = ai_runs.create_run("u1", f"action:{action_id}", "interview", {"mode": "resume"})
    ai_runs.claim(run["run_id"], "u1", 60)

    # While running, disconnect report stays pending
    pending = assistant_actions.record_result(action_id, "u1", False, None)
    assert pending["status"] == "pending"

    # Once interrupted on restart, browser failure report terminalizes the action
    ai_runs.recover()
    assert ai_runs.get_run(run["run_id"], "u1")["status"] == "interrupted"
    done = assistant_actions.record_result(action_id, "u1", False, None)
    assert done["status"] == "failed"


# ── 4. P-06: ResilientChatModel.astream same-channel retry before first chunk ──


def test_resilient_astream_retries_transient_error_before_first_chunk(isolated_db, monkeypatch):
    monkeypatch.setattr(llm_provider, "_record_usage_fields", lambda *_a: None)
    monkeypatch.setattr(llm_provider, "_SAME_CHANNEL_BACKOFF_SECONDS", 0)
    strikes = []
    monkeypatch.setattr(llm_provider, "_record_llm_failure", lambda *a: strikes.append(a))

    model = llm_provider.ResilientChatModel()
    channel = {"id": "ch-1", "name": "primary", "max_tokens": 256, "context_window": 16000}
    monkeypatch.setattr(model, "_select_channel", lambda tried: channel if not tried else None)

    calls = 0

    class FlakyStreamLLM:
        def astream(self, _messages, **_kwargs):
            nonlocal calls
            calls += 1
            current = calls

            async def _gen():
                if current == 1:
                    raise httpx.ConnectError("temporary network reset")
                yield SimpleNamespace(content="hello ")
                yield SimpleNamespace(content="world")

            return _gen()

    monkeypatch.setattr(model, "_make_and_bind", lambda _ch: FlakyStreamLLM())

    async def collect():
        return [c.content async for c in model.astream([])]

    chunks = asyncio.run(collect())
    assert chunks == ["hello ", "world"]
    assert calls == 2
    assert strikes == []

    attempts = llm_attempts.recent()
    assert len(attempts) == 2
    assert len({a["call_id"] for a in attempts}) == 1
    assert {a["status"] for a in attempts} == {"failed", "succeeded"}


def test_resilient_astream_never_retries_after_first_chunk_committed(isolated_db, monkeypatch):
    monkeypatch.setattr(llm_provider, "_record_usage_fields", lambda *_a: None)
    monkeypatch.setattr(llm_provider, "_SAME_CHANNEL_BACKOFF_SECONDS", 0)

    model = llm_provider.ResilientChatModel()
    channel = {"id": "ch-1", "name": "primary", "max_tokens": 256, "context_window": 16000}
    monkeypatch.setattr(model, "_select_channel", lambda tried: channel if not tried else None)

    calls = 0

    class MidStreamDropLLM:
        def astream(self, _messages, **_kwargs):
            nonlocal calls
            calls += 1

            async def _gen():
                yield SimpleNamespace(content="partial ")
                raise httpx.RemoteProtocolError("dropped mid-answer")

            return _gen()

    monkeypatch.setattr(model, "_make_and_bind", lambda _ch: MidStreamDropLLM())

    received = []

    async def consume():
        async for chunk in model.astream([]):
            received.append(chunk.content)

    with pytest.raises(httpx.RemoteProtocolError):
        asyncio.run(consume())
    assert calls == 1
    assert received == ["partial "]


# ── 5. P-07 & U-05: Assistant non-blocking KB retrieval + human-readable topic_name ──


def test_assistant_kb_uses_nonblocking_safe_retrieve_and_resolves_topic_names(monkeypatch):
    topics = {
        "cb8f7fc8": {"name": "大厂题库", "enabled": True},
        "deadbeef": {"name": "并发编程", "enabled": False},
    }
    monkeypatch.setattr(assistant, "load_topics", lambda _uid: topics)

    captured_kwargs = {}

    async def fake_safe_retrieve(topic, query, user_id, top_k=5, timeout=60.0, build_if_missing=True):
        captured_kwargs.update(
            topic=topic, query=query, user_id=user_id,
            top_k=top_k, build_if_missing=build_if_missing,
        )
        return ["Redis ZSet 底层由跳表和压缩列表实现。"]

    monkeypatch.setattr(assistant, "safe_retrieve_topic_context", fake_safe_retrieve)

    kb_out = asyncio.run(
        assistant._execute_tool("query_knowledge_base", {"topic": "cb8f7fc8", "query": "ZSet"}, "u1")
    )
    assert captured_kwargs["build_if_missing"] is False
    assert "大厂题库" in kb_out["data"]
    assert "cb8f7fc8" not in kb_out["data"]

    profile_data = {
        "stats": {
            "total_sessions": 3,
            "avg_score": 7.8,
            "score_history": [
                {"date": "2026-12-01", "mode": "topic_drill", "topic": "cb8f7fc8", "avg_score": 7.8},
            ],
        },
        "topic_mastery": {
            "cb8f7fc8": {"score": 78, "level": 4, "notes": "基础扎实"},
            "archived1": {"score": 65, "level": 3},
        },
        "archived_topic_names": {"archived1": "已归档模块"},
        "weak_points": [
            {"id": "wp1", "point": "跳表时间复杂度", "topic": "cb8f7fc8", "times_seen": 2, "improved": True},
        ],
        "strong_points": [{"point": "持久化机制", "topic": "cb8f7fc8"}],
    }
    monkeypatch.setattr(assistant, "get_profile", lambda _uid: profile_data)
    monkeypatch.setattr(assistant, "_load_profile", lambda _uid: profile_data)
    monkeypatch.setattr(
        assistant,
        "list_sessions",
        lambda **_kw: {"items": [{"created_at": "2026-12-05", "mode": "topic_drill", "topic": "cb8f7fc8", "avg_score": 8.0}]},
    )
    monkeypatch.setattr(assistant, "list_distinct_topics", lambda **_kw: ["cb8f7fc8", "archived1", "resume_gaps"])
    monkeypatch.setattr(
        assistant,
        "get_session",
        lambda *_a, **_kw: {"mode": "topic_drill", "topic": "cb8f7fc8", "created_at": "2026-12-05", "transcript": [{"role": "assistant", "content": "Q1"}]},
    )
    monkeypatch.setattr(assistant, "get_due_reviews", lambda *_a, **_kw: [])

    for tool_name, tool_args in (
        ("check_profile", {}),
        ("search_history", {}),
        ("get_session_detail", {"session_id": "s1"}),
        ("get_score_trends", {}),
        ("get_training_stats", {}),
        ("list_trained_topics", {}),
        ("get_full_profile", {}),
        ("get_session_transcript", {"session_id": "s1"}),
    ):
        res = asyncio.run(assistant._execute_tool(tool_name, tool_args, "u1"))
        assert "大厂题库" in res["data"], f"{tool_name} missed topic_name"
        assert "cb8f7fc8" not in res["data"], f"{tool_name} leaked raw hex key"

    trained = asyncio.run(assistant._execute_tool("list_trained_topics", {}, "u1"))["data"]
    assert "已归档模块" in trained and "简历补充知识" in trained

    welcome = assistant.generate_welcome_back("u1")
    assert welcome and "大厂题库" in welcome and "cb8f7fc8" not in welcome


# ── 6. P-07 & P-09: Resume topic matching, progress labels & safe startup errors ──


def test_resume_knowledge_matches_resume_topics_and_distills_query(monkeypatch):
    topics = {
        f"t{i}": {"name": f"无关领域{i}", "enabled": True} for i in range(7)
    }
    topics["cb8f7fc8"] = {"name": "大厂题库", "enabled": True}
    topics["agent"] = {"name": "Agent", "enabled": True}
    monkeypatch.setattr(resume_interview, "load_topics", lambda _uid: topics)

    seen_reqs: list[tuple[str, str]] = []
    monkeypatch.setattr(
        resume_interview,
        "gather_topic_contexts",
        lambda reqs, _uid, top_k=2: seen_reqs.extend(reqs) or [["matched-chunk"] for _ in reqs],
    )

    chunks = [
        "项目经历：基于 LangGraph 与 Redis 构建多路 Agent 面试训练系统",
        "专业技能：熟悉 Python、FastAPI、Qdrant 向量检索，刷过大厂题库",
    ]
    ctx = resume_interview._retrieve_all_topic_knowledge("u1", "", chunks)
    assert "matched-chunk" in ctx
    assert {t for t, _ in seen_reqs} == {"cb8f7fc8", "agent"}
    query_sent = seen_reqs[0][1]
    assert "LangGraph" in query_sent and query_sent != "核心知识点 面试常见问题"


def test_resume_progress_and_safe_startup_error_surfacing(monkeypatch):
    assert resume_interview.format_resume_progress("greeting") == "1/5 开场破冰"
    assert resume_interview.format_resume_progress("self_intro") == "2/5 自我介绍"
    assert resume_interview.format_resume_progress("technical") == "3/5 技术考察"
    assert resume_interview.format_resume_progress("project_deep_dive") == "4/5 项目深挖"
    assert resume_interview.format_resume_progress("reverse_qa") == "5/5 候选人反问"
    assert resume_interview.format_resume_progress("end", is_finished=True) == "5/5 面试结束"

    monkeypatch.setattr("backend.training_runs.current_claim", lambda: ("run-1", "u1", "tok"))
    monkeypatch.setattr(interview, "compile_resume_interview", lambda _uid: object())

    def missing_resume(*_a, **_kw):
        raise RuntimeError("简历未提供可用的原文依据，请检查上传与索引状态")

    monkeypatch.setattr(interview, "_initialize_resume_interview", missing_resume)

    async def start_fail():
        resp = await interview.start_interview(StartInterviewRequest(mode=InterviewMode.RESUME), user_id="u1")
        return [chunk async for chunk in resp.body_iterator]

    fail_events = _decode_sse(asyncio.run(start_fail()))
    error_msgs = [e["message"] for e in fail_events if e.get("type") == "error"]
    assert error_msgs == ["简历未提供可用的原文依据，请检查上传与索引状态"]
    assert fail_events[-1]["terminal"] == "error"

    monkeypatch.setattr(interview, "_initialize_resume_interview", lambda *_a, **_kw: "你好，请先自我介绍。")

    async def start_ok():
        resp = await interview.start_interview(StartInterviewRequest(mode=InterviewMode.RESUME), user_id="u1")
        return [chunk async for chunk in resp.body_iterator]

    ok_events = _decode_sse(asyncio.run(start_ok()))
    complete = next(e["data"] for e in ok_events if e.get("type") == "complete")
    assert complete["phase"] == InterviewPhase.GREETING.value
    assert complete["progress"] == "1/5 开场破冰"

    monkeypatch.setattr(
        interview,
        "_get_resume_graph",
        lambda *_a: {"user_id": "u1", "mode": InterviewMode.RESUME, "graph": object(), "config": {}},
    )

    async def fake_turn(*_a, **_kw):
        return {"phase": "technical", "is_finished": False}, "请讲讲 Redis 持久化机制。"

    monkeypatch.setattr(interview, "_run_resume_turn", fake_turn)
    monkeypatch.setattr(interview, "_run_resume_retry", fake_turn)

    async def chat_and_regen():
        r1 = await interview.chat(ChatRequest(session_id="s-res", message="我的回答"), user_id="u1")
        e1 = _decode_sse([c async for c in r1.body_iterator])
        r2 = await interview.regenerate_resume_reply(
            "s-res", RetryInterviewReplyRequest(message="我的回答", force=False), user_id="u1",
        )
        e2 = _decode_sse([c async for c in r2.body_iterator])
        return e1, e2

    e1, e2 = asyncio.run(chat_and_regen())
    c1 = next(e["data"] for e in e1 if e.get("type") == "complete")
    c2 = next(e["data"] for e in e2 if e.get("type") == "complete")
    assert c1["progress"] == "3/5 技术考察" and c1["phase"] == "technical"
    assert c2["progress"] == "3/5 技术考察" and c2["phase"] == "technical"


# ── 7. D-05, D-09, U-05, P-10.3: JD canonical topic, per-slot SR repair, whitespace eval ──


def test_job_prep_profile_uses_canonical_topic_and_start_validates_weak_point_topic(monkeypatch):
    monkeypatch.setattr(
        interview,
        "load_topics",
        lambda _uid: {"agent": {"name": "AI Agent 工程", "enabled": True}},
    )
    captured_topics: list[str] = []

    async def fake_llm_update_profile(**kwargs):
        captured_topics.append(kwargs["topic"])

    monkeypatch.setattr(interview, "llm_update_profile", fake_llm_update_profile)

    asyncio.run(
        interview._update_job_prep_profile(
            overall={"summary": "不错", "avg_score": 8.0},
            scores=[{"question_id": 1, "score": 8.0}],
            total_questions=1,
            meta={"position": "字节跳动 AI Agent 工程师", "jd_excerpt": "熟悉 Python 与 AI Agent 工程"},
            user_id="u1",
        )
    )
    asyncio.run(
        interview._update_job_prep_profile(
            overall={"summary": "市场岗", "avg_score": 7.0},
            scores=[{"question_id": 1, "score": 7.0}],
            total_questions=1,
            meta={"position": "品牌市场运营", "jd_excerpt": "负责活动策划与投放"},
            user_id="u1",
        )
    )
    assert captured_topics == ["agent", ""]

    with pytest.raises(HTTPException) as empty_exc:
        asyncio.run(
            interview.start_interview(
                StartInterviewRequest(mode=InterviewMode.TOPIC_DRILL, topic="", weak_point_id="wp-1"),
                user_id="u1",
            )
        )
    assert empty_exc.value.status_code == 400
    assert "未关联训练领域" in empty_exc.value.detail

    with pytest.raises(HTTPException) as bad_exc:
        asyncio.run(
            interview.start_interview(
                StartInterviewRequest(mode=InterviewMode.TOPIC_DRILL, topic="字节跳动岗位", weak_point_id="wp-1"),
                user_id="u1",
            )
        )
    assert bad_exc.value.status_code == 400
    assert "不存在" in bad_exc.value.detail


def test_drill_partial_semantic_repair_keeps_untouched_sr_slots_and_attaches_topic_name(
    isolated_db, monkeypatch,
):
    points = [
        {"id": "wp-a", "point": "幂等性设计", "topic": "cb8f7fc8", "mastery": 20},
        {"id": "wp-b", "point": "分布式锁", "topic": "cb8f7fc8", "mastery": 25},
    ]
    plan = allocate_slots(points, {"wp-a", "wp-b"}, seed=42, total_slots=5)

    monkeypatch.setattr(drill_pipeline, "load_topics", lambda _uid: {"cb8f7fc8": {"name": "大厂题库", "enabled": True}})
    monkeypatch.setattr("backend.graphs.difficulty_anchors.calibrate_difficulties", lambda *_a: (0, 5))
    monkeypatch.setattr(drill_pipeline, "save_live", lambda *_a, **_kw: None)

    class PassValidator:
        name = "pass"

        def validate(self, *_a):
            return ValidationResult(ok=True, summary="ok")

    monkeypatch.setattr(drill_pipeline, "DEFAULT_VALIDATORS", [PassValidator()])

    pipeline = drill_pipeline.DrillPipeline("cb8f7fc8", "u1", question_count=5)
    pipeline.ctx = {
        "uses_sr_slots": True,
        "seed_count": 0,
        "format_repaired": False,
        "repair_used": True,
        "semantic_repaired_ids": {2},
        "plan": plan,
        "all_weak": ["幂等性设计", "分布式锁"],
        "drill_ctx": {"recent_questions": []},
    }
    pipeline.questions = [
        {"id": i, "question": f"题目 {i} 详细场景提问是什么？", "difficulty": 3, "sr_slot": i}
        for i in range(1, 6)
    ]

    events = [json.loads(f[6:]) for f in asyncio.run(_collect_async(pipeline._stage_finalize()))]
    complete = next(e["data"] for e in events if e["type"] == "complete")
    assert complete["topic"] == "cb8f7fc8"
    assert complete["topic_name"] == "大厂题库"

    saved = get_session(pipeline.session_id, user_id="u1")
    sr_targets = saved["meta"].get("sr_question_targets", {})
    expected_untouched = {
        str(i)
        for i, slot in enumerate(plan.slots, 1)
        if slot.weak_point_id and i != 2
    }
    assert set(sr_targets.keys()) == expected_untouched
    assert "2" not in sr_targets


async def _collect_async(agen):
    return [item async for item in agen]


def test_job_prep_eval_normalizes_question_id_str_and_skips_whitespace_answers(monkeypatch):
    recorded_prompts: list[str] = []

    async def fake_iter_stream(_llm, messages):
        recorded_prompts.append(messages[-1].content)
        yield (
            "token",
            json.dumps({
                "scores": [{"question_id": 0, "score": 8, "assessment": "清晰"}],
                "overall": {"avg_score": 8, "summary": "良好"},
            }),
        )

    monkeypatch.setattr(job_prep, "get_langchain_llm", lambda *_a, **_kw: object())
    monkeypatch.setattr(job_prep, "iter_llm_stream", fake_iter_stream)

    questions = [
        {"id": 0, "question": "Q0 zero-id question?", "category": "基础", "difficulty": 2, "focus_area": "A"},
        {"id": 1, "question": "Q1 whitespace skipped?", "category": "进阶", "difficulty": 3, "focus_area": "B"},
    ]
    answers = [
        {"question_id": "0", "answer": "Valid answer for Q0"},
        {"question_id": "1", "answer": "   \n\t  "},
    ]
    preview = {
        "company": "Co",
        "position": "Backend",
        "jd_text": "Python",
        "jd_identity": "id1",
        "_knowledge_snapshot": {"version": 1, "jd_identity": "id1", "context": "KB"},
    }

    frames = asyncio.run(_collect_async(job_prep.stream_evaluate_job_prep_answers(questions, answers, preview, "u1")))
    events = _decode_sse(frames)
    assert events[0] == {"type": "eval_start", "total": 1}
    assert "Valid answer for Q0" in recorded_prompts[0]
    assert "Q1 whitespace skipped?" not in recorded_prompts[0]
    eval_res = events[-1]["data"]
    assert eval_res["scores"][0]["score"] == 8
    assert eval_res["scores"][1]["skipped"] is True


# ── 8. P-08 & P-09: Algorithm disconnect/empty-output/caps & training_runs ping ──


def test_algorithm_empty_output_disconnect_safety_and_card_update_caps(monkeypatch):
    with pytest.raises(ValidationError):
        algorithm.AlgorithmCardUpdateRequest(note="x" * 350_001)
    with pytest.raises(ValidationError):
        algorithm.AlgorithmCardUpdateRequest(solution="x" * 450_001)
    valid_req = algorithm.AlgorithmCardUpdateRequest(note="x" * 1000, solution="y" * 1000)
    assert len(valid_req.note) == 1000

    monkeypatch.setattr(algorithm, "new_session_id", lambda: "empty-solve-sid")

    async def empty_llm_sse(*_a, **_kw):
        yield ("sse", interview.sse_event({"type": "progress", "message": "正在解题..."}))
        yield ("result", "   \n  ")

    monkeypatch.setattr(algorithm, "stream_llm_sse", empty_llm_sse)

    async def run_empty_solve():
        resp = algorithm.algorithm_solve(
            AlgorithmSolveRequest(problem_text="Two Sum", language="python"),
            user_id="u1",
        )
        return [c async for c in resp.body_iterator]

    solve_events = _decode_sse(asyncio.run(run_empty_solve()))
    assert [e["type"] for e in solve_events][-2:] == ["error", "done"]
    assert algorithm.algorithm_sessions.get("empty-solve-sid") is None

    # Seed a valid live algorithm session and verify mid-stream disconnect does not leave orphan HumanMessage
    initial_msgs = [
        SystemMessage(content="sys"),
        HumanMessage(content="problem"),
        AIMessage(content="initial solution"),
    ]
    algorithm.save_live(algorithm.algorithm_sessions, "alg-1", "algorithm", "u1", {
        "user_id": "u1",
        "problem_text": "Two Sum",
        "language": "python",
        "source_url": "",
        "messages": list(initial_msgs),
        "solution": "initial solution",
    })

    started = asyncio.Event()

    async def hanging_llm_sse(call_msgs, **_kw):
        assert isinstance(call_msgs[-1], HumanMessage) and call_msgs[-1].content == "复杂度是多少？"
        started.set()
        yield ("sse", interview.sse_event({"type": "content", "delta": "时间复杂度 "}))
        await asyncio.Event().wait()

    monkeypatch.setattr(algorithm, "stream_llm_sse", hanging_llm_sse)

    async def disconnect_mid_chat():
        resp = algorithm.algorithm_chat(
            AlgorithmChatRequest(session_id="alg-1", message="复杂度是多少？"),
            user_id="u1",
        )
        it = resp.body_iterator
        first = await it.__anext__()
        assert "时间复杂度" in first
        await it.aclose()

    asyncio.run(disconnect_mid_chat())
    live = algorithm.get_live(algorithm.algorithm_sessions, "alg-1", "algorithm", "u1")
    assert len(live["messages"]) == 3
    assert isinstance(live["messages"][-1], AIMessage)


def test_training_runs_observe_emits_ping_instead_of_clobbering_stage_progress(isolated_db, monkeypatch):
    run = ai_runs.create_run("u1", "obs-ping", "job_prep", {"jd_text": "Python"})
    token = ai_runs.claim(run["run_id"], "u1", 60)
    ai_runs.append_event(run["run_id"], "u1", token, {"type": "progress", "message": "正在分析 JD..."})

    polls = 0

    async def fake_sleep(_sec):
        nonlocal polls
        polls += 1
        if polls == 2:
            marker = training_runs._CLAIM.set((run["run_id"], "u1", token))
            try:
                create_session("jp-done", "jd_prep", "", questions=[{"id": 1}], user_id="u1")
            finally:
                training_runs._CLAIM.reset(marker)
            ai_runs.finish(run["run_id"], "u1", token, result={"session_id": "jp-done"})

    monkeypatch.setattr("backend.routers.training_runs.asyncio.sleep", fake_sleep)

    frames = asyncio.run(_collect_async(training_runs_router.observe(run["run_id"], "u1")))
    events = _decode_sse(frames)
    progress_msgs = [e["message"] for e in events if e.get("type") == "progress"]
    assert progress_msgs == ["正在分析 JD..."]
    assert any(e.get("type") == "ping" for e in events)
