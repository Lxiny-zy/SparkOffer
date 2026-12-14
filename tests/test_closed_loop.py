import asyncio
import json
from pathlib import Path

import pytest

from backend import assessment, memory, memory_evidence, practice
from backend.storage import database, assistant_turns, ai_runs
from backend.storage.sessions import create_session, save_review, save_drill_answers


@pytest.fixture
def store(tmp_path, monkeypatch):
    old = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "loop.db")
    database._local.conn = None
    database.init_all_tables()
    monkeypatch.setattr(memory, "_profile_path", lambda user: tmp_path / f"{user}.json")
    yield database.get_db()
    database._local.conn.close()
    database._local.conn = old


def artifact(answer="a useful answer", reference="reference"):
    value = {
        "scores": [
            {
                "question_id": 1,
                "score": 4,
                "assessment": "解释了基本思路，还可以补充并发处理。",
                "weak_point": "idempotency",
                "faithfulness_score": 5,
            }
        ],
        "overall": {"avg_score": 10},
    }
    questions = [
        {"id": 1, "question": "How to handle concurrent duplicates?", "difficulty": 3}
    ]
    return value, questions, [{"question_id": 1, "answer": answer}], {"1": reference}


def test_score_feedback_needs_no_citations_or_fixed_criteria():
    from backend.artifacts import EvaluationResult

    value, questions, answers, refs = artifact()
    # Optional descriptive fields do not become new failure/repair triggers.
    value["scores"][0]["criteria"] = "free-form commentary"
    value["scores"][0]["answer_quotes"] = ["a paraphrase, not an exact quotation"]
    result = assessment.finalize_assessment(
        EvaluationResult.model_validate(value).model_dump(), questions, answers, refs
    )
    assert result["overall"]["avg_score"] == 4
    assert result["scores"][0]["assessment"] == value["scores"][0]["assessment"]
    assert "rubric_version" not in result["overall"]


def test_optional_quote_mismatch_does_not_trigger_another_model_call(monkeypatch):
    from backend.graphs import topic_drill

    class Model:
        async def ainvoke(self, messages):
            pytest.fail("Descriptive fields must not trigger a repair call")

    value, questions, answers, _ = artifact()
    value["scores"][0]["answer_quotes"] = ["paraphrased explanation"]
    value["scores"][0]["criteria"] = "free-form feedback"
    monkeypatch.setattr(topic_drill, "_get_topic_display", lambda _: {"agent": "Agent"})
    monkeypatch.setattr(topic_drill, "get_langchain_llm", Model)

    async def retrieve(*args, **kwargs):
        return []

    async def stream(model, messages):
        assert "answer_quotes" not in messages[-1].content
        assert "reference_ids" not in messages[-1].content
        yield "token", json.dumps(value)

    monkeypatch.setattr(topic_drill, "safe_retrieve_topic_context", retrieve)
    monkeypatch.setattr(topic_drill, "iter_llm_stream", stream)

    async def run():
        return [json.loads(frame[6:]) async for frame in topic_drill.stream_evaluate_drill_answers("agent", questions, answers, "u")]

    result = asyncio.run(run())[-1]["data"]
    assert result["scores"][0]["score"] == 4
    assert result["scores"][0]["faithfulness_score"] is None
    assert not result["artifact_validation"]["repaired"]


def test_unknown_and_skipped_are_not_zero_and_missing_reference_stays_unknown():
    value, questions, answers, refs = artifact(reference="")
    result = assessment.finalize_assessment(value, questions, answers, refs)
    assert result["scores"][0]["faithfulness_score"] is None
    from backend.rag_metrics import extract_generation_metrics

    metrics = extract_generation_metrics(
        [{"faithfulness_score": None, "answer_relevance_score": 8}]
    )
    assert (
        metrics.faithfulness is None
        and metrics.answer_correctness is None
        and metrics.answer_relevance == 0.8
    )
    questions += [{"id": 2, "difficulty": 3}, {"id": 3, "difficulty": 3}]
    scores, summary = assessment.reconcile_scores(
        [
            {"question_id": 1, "score": 4},
            {"question_id": 2, "score": 8},
            {"question_id": 3, "score": 10},
            {"question_id": 99, "score": 10},
        ],
        {},
        questions,
        [
            {"question_id": 1, "answer": "a"},
            {"question_id": 2, "answer": "b"},
            {"question_id": 3, "answer": " "},
        ],
    )
    assert summary["avg_score"] == 6 and scores[-1]["score"] is None


def test_practice_survives_feedback_changes_and_compares_different_difficulties(store):
    from backend.models import StartInterviewRequest

    value, questions, answers, refs = artifact()
    result = assessment.finalize_assessment(value, questions, answers, refs)
    create_session("baseline", "topic_drill", "agent", questions, user_id="u")
    save_drill_answers("baseline", answers, user_id="u")
    save_review(
        "baseline", "review", result["scores"], [], result["overall"], user_id="u"
    )
    with memory.profile_transaction("u") as profile:
        profile["weak_points"] = [
            {
                "point": "idempotency",
                "topic": "agent",
                "evidence": [
                    {"session_id": "baseline", "questions": [{"question_id": 1}]}
                ],
            }
        ]
    point = memory.get_profile("u")["weak_points"][0]
    StartInterviewRequest(mode="topic_drill", topic="agent", weak_point_id=point["id"])
    target = practice.resolve_target("u", point["id"], "agent")
    with pytest.raises(LookupError):
        practice.resolve_target("other", point["id"], "agent")
    with memory.profile_transaction("u") as profile:
        profile["weak_points"][0].update(
            point="updated focus", improved=True, review_status="disputed"
        )
    assert (
        practice.resolve_target("u", point["id"], "agent")["point"] == "updated focus"
    )
    create_session(
        "repeat",
        "topic_drill",
        "agent",
        [{**q, "difficulty": 5} for q in questions],
        {"practice_target": target},
        user_id="u",
    )
    save_drill_answers(
        "repeat", [{"question_id": 1, "answer": "new answer"}], user_id="u"
    )
    improved = [
        {**row, "score": 8, "assessment": "new feedback"} for row in result["scores"]
    ]
    save_review("repeat", "review", improved, [], {"avg_score": 8}, user_id="u")
    compared = practice.comparison("repeat", "u")
    assert compared["before"][0]["answer"] == answers[0]["answer"]
    assert compared["after"][0]["question"]["difficulty"] == 5
    assert compared["after"][0]["score"]["assessment"] == "new feedback"
    save_review("baseline", "edited", improved, [], {"avg_score": 8}, user_id="u")
    assert practice.comparison("repeat", "u")["before"][0]["score"]["score"] == 8
    from backend.storage.sessions import delete_session

    delete_session("baseline", user_id="u")
    compared = practice.comparison("repeat", "u")
    assert (
        compared["before"] == []
        and compared["after"]
        and not compared["baseline_available"]
    )
    with pytest.raises(LookupError):
        practice.comparison("repeat", "other")


def test_summary_list_has_one_query_and_no_artifact_payload(store):
    for i in range(20):
        create_session(
            f"s{i}",
            "topic_drill",
            "agent",
            [{"id": 1, "question": "x" * 10000}],
            user_id="u",
        )
        store.execute(
            "INSERT INTO ai_runs(run_id,user_id,request_key,kind,payload,payload_hash,status,session_id,result) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                f"r{i}",
                "u",
                str(i),
                "interview",
                "{}",
                "hash",
                "succeeded",
                f"s{i}",
                json.dumps({"questions": ["x" * 10000]}),
            ),
        )
        store.commit()
    queries = []
    store.set_trace_callback(queries.append)
    items = ai_runs.list_summaries("u")
    store.set_trace_callback(None)
    assert len(items) == 20 and len([q for q in queries if q != "SELECT 1"]) == 1
    assert len(json.dumps(items)) < 12000
    assert "questions" not in json.dumps(items)


def test_assistant_clear_fences_late_steps_and_actions(store):
    from backend.storage.assistant_chats import clear_history
    from backend.storage.assistant_actions import create_action
    from backend.utils.request_context import set_run_id

    turn = assistant_turns.create("u")
    assistant_turns.start_step(turn, "u", "step", "check_profile", {})
    assert assistant_turns.detail(turn, "other") is None
    clear_history("u")
    assert not assistant_turns.complete_step(
        turn, "u", "step", {"ok": True, "data": "late"}, 1
    )
    set_run_id(turn)
    try:
        with pytest.raises(LookupError):
            create_action("u", "topic_drill", "agent")
    finally:
        set_run_id("")
    assert assistant_turns.detail(turn, "u") is None
    from backend.storage.assistant_chats import save_message

    set_run_id(turn)
    try:
        with pytest.raises(LookupError):
            save_message("u", "assistant", "late final answer")
    finally:
        set_run_id("")
    assert store.execute("SELECT COUNT(*) FROM assistant_chats").fetchone()[0] == 0


def test_retry_only_reads_current_state_and_cannot_repeat_action(store, monkeypatch):
    from backend.routers.assistant import assistant_step_retry
    from backend import assistant

    turn = assistant_turns.create("u")
    for tool in ("check_profile", "start_interview"):
        assistant_turns.start_step(turn, "u", tool, tool, {})
        assistant_turns.complete_step(turn, "u", tool, {"ok": False}, 1)
    assistant_turns.finish(turn, "u", "failed")
    with pytest.raises(ValueError):
        assistant_turns.retry_arguments(turn, "start_interview", "u")

    async def execute(*args):
        return {"data": "fresh state"}

    monkeypatch.setattr(assistant, "_execute_tool", execute)
    result = asyncio.run(assistant_step_retry(turn, "check_profile", "u"))
    assert (
        result["turn_id"] != turn
        and result["steps"][0]["result"]["data"] == "fresh state"
    )
    assert result["steps"][0]["retry_of"] == f"{turn}/check_profile"


def test_benchmark_fixture_split_and_missing_results_are_honest():
    from backend.eval.assessment_benchmark import validate_fixture, summarize

    fixture = json.loads(
        Path("backend/eval/fixtures/agent_assessment_v1.json").read_text(
            encoding="utf-8"
        )
    )
    cases = validate_fixture(fixture)
    assert (
        len(cases) == 36
        and fixture["annotation_status"] == "authored_examples_pending_human_review"
    )
    development = {c["id"].split("-")[0] for c in cases if c["split"] == "development"}
    holdout = {c["id"].split("-")[0] for c in cases if c["split"] == "holdout"}
    assert not development & holdout
    report = summarize([{"status": "failed", "latency_ms": 10}])
    assert (
        report["valid"] == 0
        and report["mean_interval_error"] is None
        and report["acceptance_wilson95"] is None
    )


def test_stream_parser_handles_nested_escaped_fragmented_json_in_linear_scan():
    from backend.utils.stream_parser import QuestionArrayStream

    data = [
        {"question": '边界 } \\ " [', "nested": {"items": [1, {"text": "value"}]}},
        {"question": "second"},
    ]
    text = "```json\n" + json.dumps(data, ensure_ascii=False) + "\n```"
    for width in (1, 3, 17, 500):
        parser = QuestionArrayStream()
        rows = []
        for i in range(0, len(text), width):
            rows.extend(parser.feed(text[i : i + width]))
        assert rows == data and parser.scanned == len(text)
    parser = QuestionArrayStream()
    assert parser.feed('[{"question":"partial') == []


def test_fast_tool_completes_before_slow_sibling_and_persists_order(store, monkeypatch):
    from backend import assistant
    from langchain_core.messages import AIMessageChunk

    class Model:
        def __init__(self):
            self.calls = 0

        def bind_tools(self, tools):
            return self

        async def astream(self, messages):
            self.calls += 1
            if self.calls == 1:
                yield AIMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {
                            "name": "check_profile",
                            "args": "{}",
                            "id": "slow",
                            "index": 0,
                        },
                        {"name": "list_topics", "args": "{}", "id": "fast", "index": 1},
                    ],
                )
            else:
                yield AIMessageChunk(content="result")

    model = Model()
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)
    monkeypatch.setattr(assistant, "get_profile_summary", lambda _: "")
    monkeypatch.setattr(assistant, "_extract_and_update_preferences", lambda *a: None)

    async def scenario():
        release = asyncio.Event()

        async def execute(name, args, user):
            if name == "check_profile":
                await release.wait()
            return {"data": name}

        monkeypatch.setattr(assistant, "_execute_tool", execute)
        frames = []
        async for frame in assistant.stream_assistant_chat("help", "u"):
            event = json.loads(frame[6:])
            frames.append(event)
            if (
                event.get("type") == "tool_status"
                and event.get("status") == "completed"
                and event["tool"] == "list_topics"
            ):
                assert not release.is_set()
                release.set()
        return frames

    frames = asyncio.run(scenario())
    completed = [
        e for e in frames if e["type"] == "tool_status" and e["status"] == "completed"
    ]
    assert [e["tool"] for e in completed] == ["list_topics", "check_profile"]
    turn = assistant_turns.detail(frames[0]["turn_id"], "u")
    assert turn["status"] == "completed" and len(turn["steps"]) == 2


def test_targeted_sr_uses_stable_id_and_counts_one_session_once(store):
    from backend.spaced_repetition import update_weak_point_sr

    with memory.profile_transaction("u") as profile:
        profile["weak_points"] = [
            {"point": "original gap", "topic": "agent", "mastery": 20}
        ]
    point = memory.get_profile("u")["weak_points"][0]
    # Description changed, identity remains; no keyword match is required.
    for _ in range(5):
        update_weak_point_sr(
            "agent",
            "unrelated wording",
            8,
            "u",
            point_id=point["id"],
            operation_id="session-sync:new:sr:target",
        )
    updated = memory.get_profile("u")["weak_points"][0]
    assert (
        updated["attempts"] == 1
        and updated["sr"]["consecutive_high"] == 1
        and not updated.get("improved")
    )
    memory_evidence.review_point(
        "u", point["id"], disputed=True, note="wrong", expected_point=point["point"]
    )
    assert not update_weak_point_sr(
        "agent",
        "gap",
        8,
        "u",
        point_id=point["id"],
        operation_id="session-sync:next:sr:target",
    )


def test_target_generation_bypasses_seed_pool_and_keeps_target_prompt(
    store, monkeypatch
):
    from backend.graphs import drill_pipeline

    pipeline = drill_pipeline.DrillPipeline(
        "agent",
        "u",
        question_count=5,
        session_meta={
            "practice_target": {
                "weak_point_id": "id",
                "point": "concurrent idempotency",
                "difficulty": 3,
            }
        },
    )
    pipeline.ctx = {
        "topic_name": "Agent",
        "all_weak": ["concurrent idempotency"],
        "due_points": [],
        "plan": None,
        "drill_ctx": {
            "mastery_score": 40,
            "mastery_info": "baseline",
            "recent_questions": [],
        },
        "knowledge_ctx": "full evidence",
    }
    monkeypatch.setattr(
        drill_pipeline,
        "has_pool",
        lambda *args: pytest.fail("target practice must not draft unrelated seeds"),
    )
    monkeypatch.setattr(
        drill_pipeline, "get_profile_summary_for_drill", lambda *args: ""
    )
    monkeypatch.setattr(drill_pipeline, "_load_high_freq", lambda *args: "")

    async def capture(messages, seeds, count):
        assert (
            "concurrent idempotency" in messages[-1].content
            and "practice_target" in messages[-1].content
        )
        assert not seeds and count == 5
        yield "captured"

    monkeypatch.setattr(pipeline, "_stream_questions", capture)

    async def run():
        return [frame async for frame in pipeline._stage_generate()]

    assert asyncio.run(run())[-1] == "captured"


def test_targeted_generation_commits_snapshot_then_drives_exact_sr_update(
    store, monkeypatch
):
    from backend.graphs import drill_pipeline, difficulty_anchors
    from backend.graphs.validators.base import ValidationResult
    from backend.routers import interview

    with memory.profile_transaction("u") as profile:
        profile["weak_points"] = [
            {"point": "idempotency", "topic": "agent", "mastery": 20}
        ]
    point = memory.get_profile("u")["weak_points"][0]
    target = practice.resolve_target("u", point["id"], "agent")
    pipeline = drill_pipeline.DrillPipeline(
        "agent", "u", question_count=5, session_meta={"practice_target": target}
    )
    pipeline.ctx = {"all_weak": ["idempotency"], "drill_ctx": {}, "plan": None}
    pipeline.questions = [
        {"id": i, "question": f"Explain idempotency case {i}", "difficulty": 3}
        for i in range(1, 6)
    ]

    class Validator:
        name = "pass"

        def validate(self, *a):
            return ValidationResult(ok=True, summary="ok")

    monkeypatch.setattr(drill_pipeline, "DEFAULT_VALIDATORS", [Validator()])
    monkeypatch.setattr(difficulty_anchors, "calibrate_difficulties", lambda *a: (0, 5))
    monkeypatch.setattr(drill_pipeline, "save_live", lambda *a, **kw: None)

    async def generate():
        return [json.loads(frame[6:]) async for frame in pipeline._stage_finalize()]

    with memory.profile_transaction("u") as profile:
        profile["weak_points"][0]["point"] = "updated focus during generation"
    events = asyncio.run(generate())
    assert any(e["type"] == "complete" for e in events)
    from backend.storage.sessions import get_session

    saved = get_session(pipeline.session_id, user_id="u")
    assert all("practice_target_verified" not in q for q in saved["questions"])
    assert saved["meta"]["practice_target"]["weak_point_id"] == point["id"]

    # Remaining synchronization infrastructure is covered by existing fencing
    # tests; exercise the new targeted SR branch using the persisted session.
    monkeypatch.setattr(
        interview,
        "session_sync_steps",
        lambda *a, **kw: {"profile", "knowledge_extract:agent", "high_freq:agent"},
    )

    async def noop(*a, **kw):
        return True

    monkeypatch.setattr(interview, "_mark_sync_step", noop)
    monkeypatch.setattr(interview, "_skip_deleted_topic_steps", noop)
    monkeypatch.setattr(interview, "mark_session_synced", lambda *a, **kw: True)
    monkeypatch.setattr(interview, "_confirm_profile_operations", noop)
    scores = [
        {"question_id": q["id"], "score": 8, "difficulty": 3, "weak_point": None}
        for q in saved["questions"]
    ]
    asyncio.run(
        interview._apply_drill_side_effects(
            pipeline.session_id,
            "agent",
            saved["questions"],
            [],
            scores,
            {},
            "u",
            "claim",
        )
    )
    updated = memory.get_profile("u")["weak_points"][0]
    assert updated["attempts"] == 1 and updated["sr"]["consecutive_high"] == 1
    assert len(updated["evidence"][-1]["questions"]) == 5
    assert updated["evidence"][-1]["match_method"] == "stable_id"


def test_ordinary_drill_positive_null_uses_only_frozen_attested_slots(store, monkeypatch):
    from backend.graphs import drill_pipeline, difficulty_anchors
    from backend.graphs.validators.base import ValidationResult
    from backend.prompts.strategies import allocate_slots
    from backend.routers import interview
    from backend.storage.sessions import get_session

    with memory.profile_transaction("u") as p:
        p["weak_points"] = [{"point": "唯一目标", "topic": "agent", "mastery": 20}]
    point = memory.get_profile("u")["weak_points"][0]
    plan = allocate_slots([point], set(), seed=8, total_slots=5)
    class Good:
        name = "check"
        def validate(self, *args):
            return ValidationResult(ok=True, summary="ok")
    monkeypatch.setattr(drill_pipeline, "DEFAULT_VALIDATORS", [Good()])
    monkeypatch.setattr(drill_pipeline, "has_pool", lambda _topic: False)
    monkeypatch.setattr(drill_pipeline, "_load_high_freq", lambda *_: "")
    monkeypatch.setattr(drill_pipeline, "get_profile_summary_for_drill", lambda *a: "")
    monkeypatch.setattr(difficulty_anchors, "calibrate_difficulties", lambda *a: (0, 5))
    monkeypatch.setattr(drill_pipeline, "save_live", lambda *a, **kw: None)
    monkeypatch.setattr(interview, "session_sync_steps", lambda *a, **kw: {"profile", "knowledge_extract:agent", "high_freq:agent"})

    async def noop(*a, **kw): return True
    for name in ("_mark_sync_step", "_skip_deleted_topic_steps", "_confirm_profile_operations"):
        monkeypatch.setattr(interview, name, noop)
    monkeypatch.setattr(interview, "mark_session_synced", lambda *a, **kw: True)

    async def exercise(pass_number, no_attestation=False):
        pipeline = drill_pipeline.DrillPipeline("agent", "u", question_count=5)
        pipeline.ctx = {"topic_name": "agent", "drill_ctx": {"mastery_info": "", "recent_questions": []},
                        "due_points": [], "all_weak": [point["point"]], "plan": plan}
        # Exercise the real streaming parser + finalization; mock only model
        # tokens and optional validators. Even free questions mention the same
        # words; their correct answers must NOT count as targeted evidence.
        async def tokens(_llm, messages):
            assert "sr_slot" in messages[-1].content
            yield "token", json.dumps([{"id": i, "question": f"唯一目标 {i}", "difficulty": 3,
                                        "sr_slot": (None if no_attestation else i)} for i in range(1, 6)])
        monkeypatch.setattr(drill_pipeline, "get_langchain_llm", lambda: object())
        monkeypatch.setattr(drill_pipeline, "iter_llm_stream", tokens)
        _ = [item async for item in pipeline._stage_generate()]
        _ = [item async for item in pipeline._stage_finalize()]
        session = get_session(pipeline.session_id, user_id="u")
        expected = [] if no_attestation else [str(i) for i, slot in enumerate(plan.slots, 1) if slot.weak_point_id]
        assert list(session["meta"].get("sr_question_targets", {})) == expected
        high_scores = [{"question_id": q["id"], "score": 8, "weak_point": None, "difficulty": 3}
                       for q in session["questions"]]
        for _retry in (False, True):
            await interview._apply_drill_side_effects(pipeline.session_id, "agent", session["questions"], [], high_scores, {}, "u", "claim")
        wp = memory.get_profile("u")["weak_points"][0]
        assert wp.get("attempts", 0) == pass_number
        if expected:
            assert wp["sr"]["consecutive_high"] == pass_number
            assert [str(q["question_id"]) for q in wp["evidence"][-1]["questions"]] == expected
            assert wp["evidence"][-1]["match_method"] == "stable_id"
        assert bool(wp.get("improved")) == (pass_number == 3)

    asyncio.run(exercise(0, no_attestation=True))
    for n in (1, 2, 3):
        asyncio.run(exercise(n))


def test_turn_api_owner_boundary_and_read_retry_authorization(store):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.auth import get_current_user
    from backend.routers.assistant import router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: "u"
    turn = assistant_turns.create("u")
    assistant_turns.start_step(
        turn,
        "u",
        "action",
        "start_interview",
        {"mode": "topic_drill", "topic": "agent"},
    )
    assistant_turns.complete_step(turn, "u", "action", {"ok": False}, 1)
    assistant_turns.finish(turn, "u", "failed")
    with TestClient(app) as client:
        assert client.get(f"/api/assistant/turns/{turn}").status_code == 200
        assert (
            client.post(f"/api/assistant/turns/{turn}/steps/action/retry").status_code
            == 409
        )
        app.dependency_overrides[get_current_user] = lambda: "other"
        assert client.get(f"/api/assistant/turns/{turn}").status_code == 404
        assert (
            client.post(f"/api/assistant/turns/{turn}/steps/action/retry").status_code
            == 404
        )


def test_deleted_session_clears_saved_tool_result_and_fences_pending_copy(store):
    from backend.storage.sessions import delete_session

    create_session("source", "topic_drill", "agent", [{"id": 1}], user_id="u")
    turn = assistant_turns.create("u")
    assistant_turns.start_step(
        turn, "u", "done", "get_session_detail", {"session_id": "source"}
    )
    assistant_turns.complete_step(
        turn, "u", "done", {"ok": True, "data": "private answer"}, 1
    )
    assistant_turns.start_step(
        turn, "u", "pending", "get_session_transcript", {"session_id": "source"}
    )
    assert delete_session("source", user_id="u")
    assert not assistant_turns.complete_step(
        turn, "u", "pending", {"ok": True, "data": "late copy"}, 1
    )
    detail = assistant_turns.detail(turn, "u")
    assert all(
        step["status"] == "deleted" and step["result"] is None
        for step in detail["steps"]
    )
