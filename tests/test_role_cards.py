"""Role-card registry integrity + byte-identity guard for editable prompts.

The hashes below were recorded BEFORE any prompt was migrated onto
``backend/prompts/roles.py``. Migrating a module to "identity + task body"
must keep every hash green without touching ``EXPECTED_SHA256``: keep the
public constant / builder names importable from their current modules and
keep inline call sites producing the same messages (the ``*.messages``
entries run the real call site with fakes and hash what would be sent).
A red hash means the prompt bytes changed — fix the composition, not the hash.
"""
import asyncio
import functools
import hashlib
from unittest.mock import patch

import pytest

from backend.prompts.roles import ROLE_CARDS, RoleCard, get_role, list_roles


class _Captured(Exception):
    """Raised by fakes once the outgoing messages are recorded."""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _join(messages) -> str:
    """Serialize a message list (LangChain objects or role dicts) losslessly."""
    parts = []
    for message in messages:
        if isinstance(message, dict):
            role, content = message["role"], message["content"]
        else:
            role, content = message.type, message.content
        parts.append(f"{role}\x01{content}")
    return "\x00".join(parts)


class _RecordingLLM:
    """Stands in for every chat model; records each message list it is given."""

    def __init__(self, *args, **kwargs):
        self.calls = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages, *args, **kwargs):
        self.calls.append(list(messages))
        raise _Captured


def _const(module: str, name: str):
    def produce() -> str:
        import importlib
        return getattr(importlib.import_module(module), name)
    return produce


def _depth_hint(depth: str):
    def produce() -> str:
        from backend.prompts.knowledge_training import DEPTH_HINTS
        return DEPTH_HINTS[depth]
    return produce


def _knowledge_training(depth: str):
    def produce() -> str:
        from backend.prompts.knowledge_training import build_knowledge_training_prompt
        return build_knowledge_training_prompt(
            "Java 后端", depth, '[{"index": 1, "filename": "jvm.md", "header_path": "JVM > GC", "text": "G1"}]', 6,
        )
    return produce


def _resume_card_prompt(depth: str):
    def produce() -> str:
        from backend.prompts.resume_card_index import build_resume_card_prompt
        return build_resume_card_prompt(depth, "[]", 4, "后端工程师")
    return produce


def _kt_system_by_depth(depth: str):
    def produce() -> str:
        from backend.prompts.knowledge_training import KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH
        return KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH[depth]
    return produce


def _resume_card_system_by_depth(depth: str):
    def produce() -> str:
        from backend.prompts.resume_card_index import RESUME_CARD_SYSTEM_BY_DEPTH
        return RESUME_CARD_SYSTEM_BY_DEPTH[depth]
    return produce


def _kt_llm_messages(depth: str):
    def produce() -> str:
        from backend import knowledge_training as kt
        sec = kt.KnowledgeSection(filename="jvm.md", header_path="JVM > GC", content="G1 回收器")
        return _join(kt.build_llm_messages("Java 后端", depth, [sec], 6))
    return produce


def _resume_card_messages(depth: str):
    def produce() -> str:
        from backend import knowledge_training as kt
        from backend import resume_card_index as rci
        sec = kt.KnowledgeSection(filename="jvm.md", header_path="JVM > GC", content="G1 回收器", topic="java")
        pick = rci.PointPick(
            anchor={"id": "a1", "title": "订单服务", "kind": "project", "evidence": "GC 调优"},
            point={"id": "p1", "name": "G1 回收", "priority": "high", "why": "核心考点"},
            bindings=[],
        )
        return _join(rci.build_card_messages(
            {"candidate_summary": "后端工程师"}, depth, [sec], {rci.section_key(sec): pick}, 4, {"java": "Java 后端"},
        ))
    return produce


# ── Inline call sites: run the real code with fakes, capture outgoing messages ──

def _review_messages() -> str:
    from langchain_core.messages import AIMessage, HumanMessage

    from backend.graphs.review import _build_review_messages
    from backend.models import InterviewMode
    mode = next(iter(InterviewMode))
    messages = [AIMessage(content="请做自我介绍。"), HumanMessage(content="我做 Agent 后端。")]
    return _join(_build_review_messages(
        mode, messages, scores=[{"score": 7}], weak_points=["RAG 评测"], topic="agent",
        eval_history=[{"score": 7, "brief": "思路清楚", "phase": "technical"}],
    ))


def _job_prep_stream(kind: str) -> str:
    from backend.graphs import job_prep
    recorded = []

    async def fake_stream_llm_sse(messages, **kwargs):
        recorded.append(list(messages))
        raise _Captured
        yield  # pragma: no cover - makes this an async generator

    async def fake_knowledge(jd_text, user_id, **kwargs):
        return "KNOWLEDGE"

    jd = "负责 Agent 平台后端，熟悉 Python 与 RAG。"
    preview = {"company": "示例公司", "position": "Agent 工程师", "focus": ["RAG"]}

    async def run():
        if kind == "preview":
            gen = job_prep.stream_generate_job_prep_preview(jd, "u1", company="示例公司", position="Agent 工程师")
        else:
            gen = job_prep.stream_generate_job_prep_questions(jd, dict(preview), "u1")
        try:
            async for _ in gen:
                pass
        except _Captured:
            pass

    with patch.object(job_prep, "_get_resume_context", lambda user_id, use: ("RESUME", True)), \
         patch.object(job_prep, "_get_knowledge_for_jd", fake_knowledge), \
         patch.object(job_prep, "get_profile_summary", lambda user_id: "PROFILE"), \
         patch("backend.utils.sse_helpers.stream_llm_sse", fake_stream_llm_sse):
        asyncio.run(run())
    return _join(recorded[0])


def _job_prep_eval() -> str:
    from backend.graphs import job_prep
    from backend.retrieval_identity import jd_identity
    recorded = []

    async def fake_iter_llm_stream(llm, messages):
        recorded.append(list(messages))
        return
        yield  # pragma: no cover

    jd = "负责 Agent 平台后端，熟悉 Python 与 RAG。"
    preview = {
        "company": "示例公司", "position": "Agent 工程师", "jd_text": jd, "jd_identity": jd_identity(jd),
        "_knowledge_snapshot": {"version": 1, "jd_identity": jd_identity(jd), "context": "KNOWLEDGE"},
    }
    questions = [{"id": 1, "question": "RAG 如何评测？", "category": "技术深挖", "difficulty": 3, "focus_area": "RAG"}]
    answers = [{"question_id": 1, "answer": "用 hit@k 和 faithfulness。"}]

    async def run():
        async for _ in job_prep.stream_evaluate_job_prep_answers(questions, answers, preview, "u1"):
            pass

    with patch.object(job_prep, "get_langchain_llm", lambda *a, **k: _RecordingLLM()), \
         patch.object(job_prep, "iter_llm_stream", fake_iter_llm_stream):
        asyncio.run(run())
    return _join(recorded[0])


def _artifact_repair() -> str:
    from backend.artifact_validation import validate_or_repair
    llm = _RecordingLLM()

    def validate(value):
        raise ValueError("bad")

    async def run():
        try:
            await validate_or_repair("{not json", validate, {"type": "object"}, llm=llm, timeout=5)
        except _Captured:
            pass

    asyncio.run(run())
    return _join(llm.calls[0])


_PERSONA = {"target_role": "Agent 工程师", "topic_mastery": {"agent": {"score": 60}},
            "weak_points": [{"point": "RAG 评测"}], "communication": {"style": "简洁"},
            "preferences": {"preferred_difficulty": 3}}
_QUESTIONS = [{"id": 1, "question": "RAG 如何评测？", "difficulty": 3}]


def _judge_single_channel() -> str:
    from backend.eval.judges import llm_judge
    llm = _RecordingLLM()
    with patch.object(llm_judge, "_select_distinct_channels", lambda max_n=3: []), \
         patch("backend.llm_provider.get_langchain_llm", lambda *a, **k: llm):
        try:
            asyncio.run(llm_judge.LLMJudge().evaluate(_PERSONA, _QUESTIONS))
        except _Captured:
            pass
    return _join(llm.calls[0])


def _judge_multi_channel() -> str:
    from backend.eval.judges import llm_judge
    instances = []

    class FakeModel(_RecordingLLM):
        def __init__(self, *args, **kwargs):
            super().__init__()
            instances.append(self)

    with patch.object(llm_judge, "_select_distinct_channels", lambda max_n=3: [{"id": "a", "model": "m"}]), \
         patch("backend.llm_provider.ResilientChatModel", FakeModel):
        asyncio.run(llm_judge.LLMJudge().evaluate(_PERSONA, _QUESTIONS))
    return _join(instances[0].calls[0])


def _topic_only() -> str:
    from backend.eval.strategies import topic_only
    llm = _RecordingLLM()
    with patch.object(topic_only, "get_langchain_llm", lambda *a, **k: llm):
        try:
            asyncio.run(topic_only.TopicOnlyStrategy().generate_questions(_PERSONA, "agent", 10))
        except _Captured:
            pass
    return _join(llm.calls[0])


def _core_knowledge() -> str:
    import backend.routers.knowledge as knowledge_router
    recorded = []

    async def fake_stream_llm_sse(messages, **kwargs):
        recorded.append(list(messages))
        yield ("error", "stop")

    async def run():
        response = await knowledge_router.generate_core_knowledge("agent", user_id="u1")
        async for _ in response.body_iterator:
            pass

    with patch.object(knowledge_router, "load_topics", lambda user_id: {"agent": {"name": "AI Agent 工程", "dir": "agent"}}), \
         patch("backend.utils.sse_helpers.stream_llm_sse", fake_stream_llm_sse):
        asyncio.run(run())
    return _join(recorded[0])


def _assistant_dynamic_system() -> str:
    from backend import assistant
    recorded = []

    def fake_pack(messages, tools, budget):
        recorded.append(list(messages))
        raise _Captured

    async def run():
        try:
            async for _ in assistant._stream_assistant_chat_unlocked("你好", "u1"):
                pass
        except _Captured:
            pass

    with patch.object(assistant, "get_langchain_llm", lambda *a, **k: _RecordingLLM()), \
         patch.object(assistant, "get_profile_summary", lambda user_id: "PROFILE"), \
         patch.object(assistant, "save_message", lambda *a, **k: None), \
         patch.object(assistant, "pack_tool_messages", fake_pack), \
         patch("backend.storage.assistant_chats.load_history", lambda *a, **k: []):
        asyncio.run(run())
    return _join(recorded[0])


PRODUCERS = {
    # review_mentor
    "reviewer.REVIEW_SYSTEM": _const("backend.prompts.reviewer", "REVIEW_SYSTEM"),
    "reviewer.REVIEW_USER_TEMPLATE": _const("backend.prompts.reviewer", "REVIEW_USER_TEMPLATE"),
    "graphs.review.messages": _review_messages,
    # jd_prep_analyst / jd_question_generator / jd_evaluator
    "job_prep.JOB_PREP_PREVIEW_SYSTEM": _const("backend.prompts.job_prep", "JOB_PREP_PREVIEW_SYSTEM"),
    "job_prep.JOB_PREP_PREVIEW_USER": _const("backend.prompts.job_prep", "JOB_PREP_PREVIEW_USER"),
    "job_prep.JOB_PREP_PREVIEW_PROMPT": _const("backend.prompts.job_prep", "JOB_PREP_PREVIEW_PROMPT"),
    "job_prep.JOB_PREP_QUESTION_GEN_SYSTEM": _const("backend.prompts.job_prep", "JOB_PREP_QUESTION_GEN_SYSTEM"),
    "job_prep.JOB_PREP_QUESTION_GEN_USER": _const("backend.prompts.job_prep", "JOB_PREP_QUESTION_GEN_USER"),
    "job_prep.JOB_PREP_QUESTION_GEN_PROMPT": _const("backend.prompts.job_prep", "JOB_PREP_QUESTION_GEN_PROMPT"),
    "job_prep.JOB_PREP_EVAL_SYSTEM": _const("backend.prompts.job_prep", "JOB_PREP_EVAL_SYSTEM"),
    "job_prep.JOB_PREP_EVAL_USER": _const("backend.prompts.job_prep", "JOB_PREP_EVAL_USER"),
    "job_prep.JOB_PREP_EVAL_PROMPT": _const("backend.prompts.job_prep", "JOB_PREP_EVAL_PROMPT"),
    "graphs.job_prep.preview.messages": lambda: _job_prep_stream("preview"),
    "graphs.job_prep.questions.messages": lambda: _job_prep_stream("questions"),
    "graphs.job_prep.eval.messages": _job_prep_eval,
    # drill_evaluator / reference_answer_writer / hint_coach / topic_retrospective_coach
    "interviewer.RESUME_INTERVIEWER_STATIC_PREFIX": _const("backend.prompts.interviewer", "RESUME_INTERVIEWER_STATIC_PREFIX"),
    "interviewer.DRILL_BATCH_EVAL_SYSTEM": _const("backend.prompts.interviewer", "DRILL_BATCH_EVAL_SYSTEM"),
    "interviewer.DRILL_BATCH_EVAL_USER": _const("backend.prompts.interviewer", "DRILL_BATCH_EVAL_USER"),
    "interviewer.REFERENCE_ANSWER_SYSTEM": _const("backend.prompts.interviewer", "REFERENCE_ANSWER_SYSTEM"),
    "interviewer.REFERENCE_ANSWER_USER": _const("backend.prompts.interviewer", "REFERENCE_ANSWER_USER"),
    "interviewer.HINT_SYSTEM": _const("backend.prompts.interviewer", "HINT_SYSTEM"),
    "interviewer.HINT_USER": _const("backend.prompts.interviewer", "HINT_USER"),
    "interviewer.TOPIC_RETROSPECTIVE_SYSTEM": _const("backend.prompts.interviewer", "TOPIC_RETROSPECTIVE_SYSTEM"),
    "interviewer.TOPIC_RETROSPECTIVE_USER": _const("backend.prompts.interviewer", "TOPIC_RETROSPECTIVE_USER"),
    # assistant_xiaoyu
    "assistant.ASSISTANT_SYSTEM_PROMPT": _const("backend.prompts.assistant", "ASSISTANT_SYSTEM_PROMPT"),
    "assistant.ASSISTANT_SUMMARY_PROMPT": _const("backend.prompts.assistant", "ASSISTANT_SUMMARY_PROMPT"),
    "assistant.dynamic_system.messages": _assistant_dynamic_system,
    # qa_arena_expert / qa_note_summarizer
    "qa_arena.QA_ARENA_SYSTEM": _const("backend.prompts.qa_arena", "QA_ARENA_SYSTEM"),
    "qa_arena.SUMMARY_SYSTEM": _const("backend.prompts.qa_arena", "SUMMARY_SYSTEM"),
    "qa_arena.SUMMARY_USER_TEMPLATE": _const("backend.prompts.qa_arena", "SUMMARY_USER_TEMPLATE"),
    # algorithm_solver / algorithm_tutor
    "algorithm.ALGORITHM_SOLVE_SYSTEM": _const("backend.prompts.algorithm", "ALGORITHM_SOLVE_SYSTEM"),
    "algorithm.ALGORITHM_SOLVE_PROMPT": _const("backend.prompts.algorithm", "ALGORITHM_SOLVE_PROMPT"),
    "algorithm.ALGORITHM_CHAT_SYSTEM": _const("backend.prompts.algorithm", "ALGORITHM_CHAT_SYSTEM"),
    # knowledge_card_generator
    "knowledge_training.KNOWLEDGE_TRAINING_SYSTEM": _const("backend.prompts.knowledge_training", "KNOWLEDGE_TRAINING_SYSTEM"),
    "knowledge_training.KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH[basic]": _kt_system_by_depth("basic"),
    "knowledge_training.KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH[understand]": _kt_system_by_depth("understand"),
    "knowledge_training.KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH[interview_expression]": _kt_system_by_depth("interview_expression"),
    "knowledge_training.DEPTH_HINTS[basic]": _depth_hint("basic"),
    "knowledge_training.DEPTH_HINTS[understand]": _depth_hint("understand"),
    "knowledge_training.DEPTH_HINTS[interview_expression]": _depth_hint("interview_expression"),
    "knowledge_training.build_knowledge_training_prompt(basic)": _knowledge_training("basic"),
    "knowledge_training.build_knowledge_training_prompt(understand)": _knowledge_training("understand"),
    "knowledge_training.build_knowledge_training_prompt(interview_expression)": _knowledge_training("interview_expression"),
    "knowledge_training.build_knowledge_training_prompt(unknown)": _knowledge_training("no-such-depth"),
    "knowledge_training.build_llm_messages(basic)": _kt_llm_messages("basic"),
    "knowledge_training.build_llm_messages(understand)": _kt_llm_messages("understand"),
    "knowledge_training.build_llm_messages(interview_expression)": _kt_llm_messages("interview_expression"),
    # knowledge_card_tutor
    "knowledge_training.KNOWLEDGE_CARD_FOLLOWUP_SYSTEM": _const("backend.prompts.knowledge_training", "KNOWLEDGE_CARD_FOLLOWUP_SYSTEM"),
    # resume_prep_analyst / binding_verifier / gap_knowledge_writer
    "resume_card_index.RESUME_ANALYSIS_SYSTEM": _const("backend.prompts.resume_card_index", "RESUME_ANALYSIS_SYSTEM"),
    "resume_card_index.BINDING_VERIFY_SYSTEM": _const("backend.prompts.resume_card_index", "BINDING_VERIFY_SYSTEM"),
    "resume_card_index.GAP_KNOWLEDGE_SYSTEM": _const("backend.prompts.resume_card_index", "GAP_KNOWLEDGE_SYSTEM"),
    "resume_card_index.RESUME_CARD_GUIDANCE": _const("backend.prompts.resume_card_index", "RESUME_CARD_GUIDANCE"),
    "resume_card_index.RESUME_CARD_SYSTEM_BY_DEPTH[basic]": _resume_card_system_by_depth("basic"),
    "resume_card_index.RESUME_CARD_SYSTEM_BY_DEPTH[understand]": _resume_card_system_by_depth("understand"),
    "resume_card_index.RESUME_CARD_SYSTEM_BY_DEPTH[interview_expression]": _resume_card_system_by_depth("interview_expression"),
    "resume_card_index.build_resume_card_prompt(basic)": _resume_card_prompt("basic"),
    "resume_card_index.build_resume_card_prompt(understand)": _resume_card_prompt("understand"),
    "resume_card_index.build_resume_card_prompt(interview_expression)": _resume_card_prompt("interview_expression"),
    "resume_card_index.build_card_messages(basic)": _resume_card_messages("basic"),
    "resume_card_index.build_card_messages(understand)": _resume_card_messages("understand"),
    "resume_card_index.build_card_messages(interview_expression)": _resume_card_messages("interview_expression"),
    # knowledge_extractor / qa_topic_classifier / qa_knowledge_cleaner
    "knowledge_evolution.KNOWLEDGE_EXTRACT_PROMPT": _const("backend.prompts.knowledge_evolution", "KNOWLEDGE_EXTRACT_PROMPT"),
    "knowledge.QA_TOPIC_CLASSIFY_PROMPT": _const("backend.prompts.knowledge", "QA_TOPIC_CLASSIFY_PROMPT"),
    "knowledge.QA_KNOWLEDGE_CLEAN_PROMPT": _const("backend.prompts.knowledge", "QA_KNOWLEDGE_CLEAN_PROMPT"),
    # core_knowledge_generator
    "core_knowledge.CORE_KNOWLEDGE_SYSTEM": _const("backend.prompts.core_knowledge", "CORE_KNOWLEDGE_SYSTEM"),
    "routers.knowledge.generate_core_knowledge.messages": _core_knowledge,
    # artifact_format_repairer
    "artifacts.ARTIFACT_REPAIR_PROMPT": _const("backend.prompts.artifacts", "ARTIFACT_REPAIR_PROMPT"),
    "artifact_validation.repair.messages": _artifact_repair,
    # rag_golden_synthesizer / rag_eval_judge / rag_candidate_answerer
    "rag_eval.GOLDEN_SYNTH_PROMPT": _const("backend.prompts.rag_eval", "GOLDEN_SYNTH_PROMPT"),
    "rag_eval.CONTEXT_RECALL_PROMPT": _const("backend.prompts.rag_eval", "CONTEXT_RECALL_PROMPT"),
    "rag_eval.CONTEXT_PRECISION_PROMPT": _const("backend.prompts.rag_eval", "CONTEXT_PRECISION_PROMPT"),
    "rag_eval.FAITHFULNESS_PROMPT": _const("backend.prompts.rag_eval", "FAITHFULNESS_PROMPT"),
    "rag_eval.ANSWER_RELEVANCY_PROMPT": _const("backend.prompts.rag_eval", "ANSWER_RELEVANCY_PROMPT"),
    "rag_eval.ANSWER_CORRECTNESS_PROMPT": _const("backend.prompts.rag_eval", "ANSWER_CORRECTNESS_PROMPT"),
    "rag_eval.CANDIDATE_ANSWER_PROMPT": _const("backend.prompts.rag_eval", "CANDIDATE_ANSWER_PROMPT"),
    "_common.JSON_OUTPUT_DISCIPLINE": _const("backend.prompts._common", "JSON_OUTPUT_DISCIPLINE"),
    # question_quality_judge
    "eval.llm_judge._JUDGE_PROMPT": _const("backend.eval.judges.llm_judge", "_JUDGE_PROMPT"),
    "eval.llm_judge.single_channel.messages": _judge_single_channel,
    "eval.llm_judge.multi_channel.messages": _judge_multi_channel,
    # eval_baseline_question_generator
    "eval.topic_only._TOPIC_ONLY_PROMPT": _const("backend.eval.strategies.topic_only", "_TOPIC_ONLY_PROMPT"),
    "eval.topic_only.messages": _topic_only,
    # resume_interviewer dynamic turn context templates
    "interviewer.RESUME_TURN_CONTEXT": _const("backend.prompts.interviewer", "RESUME_TURN_CONTEXT"),
    "interviewer.RESUME_PHASE_KNOWLEDGE_BLOCK": _const("backend.prompts.interviewer", "RESUME_PHASE_KNOWLEDGE_BLOCK"),
    "interviewer.RESUME_TURN_CONTEXT_WITH_KNOWLEDGE": _const(
        "backend.prompts.interviewer", "RESUME_TURN_CONTEXT_WITH_KNOWLEDGE",
    ),
}


EXPECTED_SHA256 = {
    "reviewer.REVIEW_SYSTEM": "b51ff8c13dcb50e99f07ede7d6d14113c2284c7f2b349352be1fd4fd4f7d8f34",
    "reviewer.REVIEW_USER_TEMPLATE": "7a2f2604d4710309288ca1f277e7bd28cc62c55597cbdefa9f68bfe98cad09be",
    "graphs.review.messages": "aa7060aadd4f34c8cec96eb2dd56eba9a0020a92e1326bf5c81dcb28bb6284a8",
    "job_prep.JOB_PREP_PREVIEW_SYSTEM": "99ca08130a2bccb19222f54287ae843f32ea54ec56a21bd0259e0407e84345ab",
    "job_prep.JOB_PREP_PREVIEW_USER": "c0422c3bee96a789f363a50622b8b1e0809f6dba80cc63c89c72fdd0a5b8de6c",
    "job_prep.JOB_PREP_PREVIEW_PROMPT": "856667bd4bb3f7afa15c75e0f14b91f12ec6c90006813fae794906ca61a08a85",
    "job_prep.JOB_PREP_QUESTION_GEN_SYSTEM": "7ba05cf9e7281d851f3ac2619c0d5c9f97b8114883769fb0884798ef9fd6fd84",
    "job_prep.JOB_PREP_QUESTION_GEN_USER": "293a82591ac505b1a06a311ea86aa0e6c116102602421a89691c9b01e5dee4c6",
    "job_prep.JOB_PREP_QUESTION_GEN_PROMPT": "88b0059167d23938ccc34d09b09b080beee9dd754c5359f2a269735c9236656a",
    "job_prep.JOB_PREP_EVAL_SYSTEM": "29e2034f6a5bfa9dcc067669e26c16bc8cbe769beb67be9383e30654a2441e6a",
    "job_prep.JOB_PREP_EVAL_USER": "b8f717ae9fe8a60d855b2843cf2e77b085a6e0610b27982467295c20476e1dbe",
    "job_prep.JOB_PREP_EVAL_PROMPT": "9a11e5752fbd08bc67ad2ed5d84a875392749badef7e0c6dc4c4516cbc1a1934",
    "graphs.job_prep.preview.messages": "4dbb044254c18f236724375108379aefad52b1a6f7a487a573b98bdfbd5adb15",
    "graphs.job_prep.questions.messages": "36025b6d6dde074b13a21a6e8a1ca84fd302609954335fb5e73b5bca2310f7d5",
    "graphs.job_prep.eval.messages": "8400324214eee91b96111977cdec3213ea85979561fa045f8bb2e7272f3f5425",
    "interviewer.RESUME_INTERVIEWER_STATIC_PREFIX": "f30a4a8893f3d46eeb766f7e2783acbb966576f34677792d852cc93f0b34607d",
    "interviewer.DRILL_BATCH_EVAL_SYSTEM": "2b8212e4ff2a8785745c71977ba017d5656ec2521b21a669d48b5b5caf36483a",
    "interviewer.DRILL_BATCH_EVAL_USER": "ee21ffe4ba78b8b05350cb4ef5b927fb546905cb766b2664ff5dded51f05c0eb",
    "interviewer.REFERENCE_ANSWER_SYSTEM": "9761e8e744c72822f1ceef91de9e8d0be76ed646a38b6c6ded5343b87ebd69a9",
    "interviewer.REFERENCE_ANSWER_USER": "a02a6d7a44ab529c0b56601f30d02cb72eb0b558979f887fd9e6fe2252a17231",
    "interviewer.HINT_SYSTEM": "d5cc25429fde6b48fb44d0496789cd08e795b32ea639253c868e1cbf312300b8",
    "interviewer.HINT_USER": "a02a6d7a44ab529c0b56601f30d02cb72eb0b558979f887fd9e6fe2252a17231",
    "interviewer.TOPIC_RETROSPECTIVE_SYSTEM": "88013a467f8d4ed33c9d8a3414775fd1eefbc898aa758f7f1c9323f54e424436",
    "interviewer.TOPIC_RETROSPECTIVE_USER": "fe3b52692d8e772dfb450e961923666b41562d3670ac142be78abb1800867658",
    "assistant.ASSISTANT_SYSTEM_PROMPT": "45391baa7e6a59b80a6cb768d96a038ece2290f262493f2a2526ba9ea35949ca",
    "assistant.ASSISTANT_SUMMARY_PROMPT": "d16b535b2be6e2cb92935c061b045e2b66174036b23a9ff1442465bd01ac3bf7",
    "assistant.dynamic_system.messages": "b820da2ca884371d94e4ce1f3be38acf8334aef9b9821931ce7d3d37db21e335",
    "qa_arena.QA_ARENA_SYSTEM": "5f80aa1d229192b7c0ac299b49fdb8e284b2381b200037b06f64a5f317c7375f",
    "qa_arena.SUMMARY_SYSTEM": "6acb1e7b8b683deae844eef8c96e608e5aa67acc633b00eb94501af195dda4e4",
    "qa_arena.SUMMARY_USER_TEMPLATE": "52dfa18c33939dd53614aaed0684d5831f5a6dcf49fae51cefe9fbc38d5c42f1",
    "algorithm.ALGORITHM_SOLVE_SYSTEM": "db6d881372dffee11da61603737370db88699973f4a4ebd6b9699c5f86117d42",
    "algorithm.ALGORITHM_SOLVE_PROMPT": "3f46ccbd8d7205b014f5fd7743418432169932391c44499cf923732227b1216d",
    "algorithm.ALGORITHM_CHAT_SYSTEM": "a9918c6a964de8b881a61e1a94ba3a9afdb3e501f7f38a0670aeedeae19fe8ab",
    "knowledge_training.KNOWLEDGE_TRAINING_SYSTEM": "4cb71dc3ef0529d4a0ebbc89ddef21f08463cd18b4459b7b6673c19b5e8ff63e",
    "knowledge_training.KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH[basic]": "c2fdbc2020bbedaf57c2c25de689be0ea38c1213a4a40d1f7106a1dc3cb743c8",
    "knowledge_training.KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH[understand]": "a44c5919e532b75e75294bed804e5f76327285ac39a2f4adc8d4f43f44cfc58a",
    "knowledge_training.KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH[interview_expression]": "12890747c7afed5079fdb24efac4a38d9d0cc217022ff64545153f6ca8f6a5d0",
    "knowledge_training.DEPTH_HINTS[basic]": "bd186d92919891cfaee5879fcf9dbc919858a6cae947b5d9b7ea8962327ae304",
    "knowledge_training.DEPTH_HINTS[understand]": "733162607d07dc1eeaea90ee3f6018c9269c213300a0502d03da8584ce34d7a1",
    "knowledge_training.DEPTH_HINTS[interview_expression]": "d7f87b07c66417db11c92a0a55e62b9b847b1a61e2e4a2cbba8a6d2a68a708ab",
    "knowledge_training.build_knowledge_training_prompt(basic)": "69c6a7b57404fbe9084a3b730f621a5e05caaaba8a0b088cc454bec2b0f4dad7",
    "knowledge_training.build_knowledge_training_prompt(understand)": "d20d3e889cc026b83257bcad27bde51e8f9fe907d3e3fa6307d9c895ec9b643c",
    "knowledge_training.build_knowledge_training_prompt(interview_expression)": "cca829a01c4dfd6175056c602a75b928b3a1258dd4f32e21fa987de378d1b3e0",
    "knowledge_training.build_knowledge_training_prompt(unknown)": "d20d3e889cc026b83257bcad27bde51e8f9fe907d3e3fa6307d9c895ec9b643c",
    "knowledge_training.build_llm_messages(basic)": "098c00389e505803925de3daddb4ad513b08a7531c966a4df23e12ff39e6923e",
    "knowledge_training.build_llm_messages(understand)": "77e649380e55f6e99995cbd31c097c3c0eec2dad06b59dab60c8205466f39c0e",
    "knowledge_training.build_llm_messages(interview_expression)": "43684f7c7598e91706b6aa17c715ddc157630bb84f6fac8d920dc8d7f8047cc4",
    "knowledge_training.KNOWLEDGE_CARD_FOLLOWUP_SYSTEM": "c1a64ea731a9ae76845b0a46a2e94936be775252c18ccbd8147e1974e433fcb5",
    "resume_card_index.RESUME_ANALYSIS_SYSTEM": "0e02c1d1f23d7b1f7c6961e1c78ae48dfe8905733c01f808e32344f9697440a5",
    "resume_card_index.BINDING_VERIFY_SYSTEM": "8b7cb9a88730a54e983e8149a6db84744fa03e4bbaef24ca50ee9a3b33ece303",
    "resume_card_index.GAP_KNOWLEDGE_SYSTEM": "aded57effe273198c11600cd566842e6f18877847e2c8e8cdf2bc3d00e01c6a2",
    "resume_card_index.RESUME_CARD_GUIDANCE": "fb13eee04a8b31b937d3de3231d99e2929d5ad4bb0f6c070de170c16dc1205b6",
    "resume_card_index.RESUME_CARD_SYSTEM_BY_DEPTH[basic]": "2483a9a17a9f460f4821dd0a6f3271f99405adfdece80677aa209a13796b332c",
    "resume_card_index.RESUME_CARD_SYSTEM_BY_DEPTH[understand]": "55d7b712b963c871497e89f6c6d73956551c377124911ecbd7c7c880dc73a00d",
    "resume_card_index.RESUME_CARD_SYSTEM_BY_DEPTH[interview_expression]": "f3dc38f40729f80a216f2971312a20a4539d89b0156dcbb85b507e8c7548b36f",
    "resume_card_index.build_resume_card_prompt(basic)": "5797dd9b559643d223262a6627e7e0ebe9d7b45c309e66500573a954f8a1763e",
    "resume_card_index.build_resume_card_prompt(understand)": "3f8467001b7729d45a1c4fa32cbb15941dffb4ae58075b02b5508ad38683803c",
    "resume_card_index.build_resume_card_prompt(interview_expression)": "9ad2d31aea74931fed5e140799e1410a6ec6e59b3fd3cdc1e686d7bac140e40a",
    "resume_card_index.build_card_messages(basic)": "9aa90c73e3f026b119ef35cb8cdffa0eeea2e86294e2ae23ff6062a6282fbe45",
    "resume_card_index.build_card_messages(understand)": "f9fd82b329f3960e02b90bac6a8ee451b177c267ea53de05f76b769372240c3e",
    "resume_card_index.build_card_messages(interview_expression)": "ad89314668aaf79ac2092c59eafe54faf5713fdf41661be0cb1c270e795c4ed3",
    "knowledge_evolution.KNOWLEDGE_EXTRACT_PROMPT": "312a5fe7ad0363c9ad1c07289d9a3847c1c78eb9a156bb516c16c8535b130ff8",
    "knowledge.QA_TOPIC_CLASSIFY_PROMPT": "2ab4f5c0fe154f70f666ee337f1dea020bd47e1d3c7bfaf16d15b3168e75bc48",
    "knowledge.QA_KNOWLEDGE_CLEAN_PROMPT": "d4064f3523f67fb2ab86ce85ea7714a945ed03d846eaf952b6a5adc671dba918",
    "core_knowledge.CORE_KNOWLEDGE_SYSTEM": "07bb19b6a66ea253c072b2f323e7a3e161bea3f9ce5ba1bcf92fc1183ba33b20",
    "routers.knowledge.generate_core_knowledge.messages": "0b6b8167bb5bb9c7030e7c9fd759906286d5097151d40cae26849ea2f0ea1ef6",
    "artifacts.ARTIFACT_REPAIR_PROMPT": "dc4106bbf63a4ba323160ebc136d7d380eeb3bbbeb61d6a2228699c871562f01",
    "artifact_validation.repair.messages": "d47d0106c19840da5470a329e81f02ff927e49adcc94c37a9d7778665d49d45f",
    "rag_eval.GOLDEN_SYNTH_PROMPT": "01f24852054f9e796c54ffd0ebd01492b4b536b5f6e035a67ac40c09d9792395",
    "rag_eval.CONTEXT_RECALL_PROMPT": "7bcc591d47991849076df83975779e49df22e9029752e2d082880a487c0e74c3",
    "rag_eval.CONTEXT_PRECISION_PROMPT": "5da42fe2c3366cf53b0f214a61544829e557e420798a18a4a918bbbf18253ad0",
    "rag_eval.FAITHFULNESS_PROMPT": "50abd08e99282b95511a52a08895e7b651828746adc2179a5db41628c564d662",
    "rag_eval.ANSWER_RELEVANCY_PROMPT": "0c773f4302c38fb2bc67d6bf6691d0eba14715805712d64c577ab48aa0606ba9",
    "rag_eval.ANSWER_CORRECTNESS_PROMPT": "fd768349a2e3ef1daa9c1f941b0756721536126e5f139399ca27418ba70733a6",
    "rag_eval.CANDIDATE_ANSWER_PROMPT": "8b39470a5877261069b8ce132f7b45c27ba3dd436a08bc744ee682627d7ae490",
    "_common.JSON_OUTPUT_DISCIPLINE": "cdc3deaad93b0c1752672c53763ff662dcfa7726b4ca309e3cfb9e85ddb0af03",
    "eval.llm_judge._JUDGE_PROMPT": "b26b316785da9e73c30589d914642cf3b2ba67a493106e8e9d42382f8e3eb3c2",
    "eval.llm_judge.single_channel.messages": "d62c6536565ba1771f91454f1144257f2e33596f4e1809873c8f7e4023e9ff05",
    "eval.llm_judge.multi_channel.messages": "d62c6536565ba1771f91454f1144257f2e33596f4e1809873c8f7e4023e9ff05",
    "eval.topic_only._TOPIC_ONLY_PROMPT": "36a7347dabb626c943fd50883fea550702f0b6bf84a9d1b50769ea0a7b12b295",
    "eval.topic_only.messages": "561b12c6e54c554664210ae3b874cf4b976827fa39e3ee0ef93d3526eeb615c5",
    "interviewer.RESUME_TURN_CONTEXT": "aaa118340aff787a4485f8c038830859e6a4bbb60867353d7461e3652fc5c770",
    "interviewer.RESUME_PHASE_KNOWLEDGE_BLOCK": "53bbf87bd9617020a2190f03c7c9d01f5bd5651eeb775202fa321b6896d6c727",
    "interviewer.RESUME_TURN_CONTEXT_WITH_KNOWLEDGE": "3829c58ed5d2e529157b837125a098aecbae8d9866abff498627d2faf71210bf",
}


@functools.cache
def _produced(name: str) -> str:
    return PRODUCERS[name]()


# ── Registry integrity ──

def test_role_ids_are_unique_and_keyed_by_id():
    ids = [card.id for card in list_roles()]
    assert len(ids) == len(set(ids))
    assert all(key == card.id for key, card in ROLE_CARDS.items())


@pytest.mark.parametrize("card", list_roles(), ids=lambda card: card.id)
def test_role_card_fields_are_filled(card):
    assert isinstance(card, RoleCard)
    assert card.id.strip() and card.name.strip() and card.identity.strip()
    assert isinstance(card.features, tuple) and card.features
    assert all(isinstance(feature, str) and feature.strip() for feature in card.features)


def test_get_role_and_list_roles():
    assert get_role("review_mentor") is ROLE_CARDS["review_mentor"]
    assert list_roles() == list(ROLE_CARDS.values())
    with pytest.raises(KeyError):
        get_role("no_such_role")


def test_role_cards_are_frozen():
    with pytest.raises(AttributeError):
        get_role("review_mentor").identity = "changed"


# ── Byte identity of editable prompts ──

def test_every_producer_has_a_recorded_hash():
    assert set(PRODUCERS) == set(EXPECTED_SHA256)


@pytest.mark.parametrize("name", sorted(EXPECTED_SHA256))
def test_prompt_bytes_unchanged(name):
    assert _sha(_produced(name)) == EXPECTED_SHA256[name], f"{name} prompt bytes changed"


_EDITABLE_ROLE_IDS = (
    "review_mentor", "jd_prep_analyst", "jd_question_generator", "jd_evaluator",
    "drill_evaluator", "reference_answer_writer", "hint_coach", "topic_retrospective_coach",
    "assistant_xiaoyu", "qa_arena_expert", "qa_note_summarizer", "algorithm_solver",
    "algorithm_tutor", "knowledge_card_generator", "knowledge_card_tutor", "resume_prep_analyst",
    "binding_verifier", "gap_knowledge_writer", "knowledge_extractor",
    "qa_topic_classifier", "qa_knowledge_cleaner", "core_knowledge_generator",
    "artifact_format_repairer", "rag_golden_synthesizer", "rag_eval_judge",
    "rag_candidate_answerer", "question_quality_judge", "eval_baseline_question_generator",
)

_LOCKED_ROLE_MIRRORS: dict[str, tuple[str, str]] = {
    "resume_interviewer": ("backend.prompts.interviewer", "RESUME_INTERVIEWER_SYSTEM"),
    "drill_question_generator": ("backend.prompts.interviewer", "DRILL_QUESTION_GEN_PROMPT"),
    "drill_cold_start_interviewer": ("backend.prompts.interviewer", "COLD_START_DRILL_PROMPT"),
    "drill_question_repairer": ("backend.prompts.interviewer", "DRILL_REPAIR_PROMPT"),
    "profile_update_engine": ("backend.prompts.interviewer", "PROFILE_UPDATE_PROMPT"),
    "interview_insight_extractor": ("backend.prompts.memory", "EXTRACT_PROMPT"),
    "memory_dreamer": ("backend.prompts.memory", "DREAM_MEMORY_PROMPT"),
    "rag_context_precision_judge": ("backend.prompts.rag_eval", "CONTEXT_PRECISION_PROMPT"),
    "rag_faithfulness_judge": ("backend.prompts.rag_eval", "FAITHFULNESS_PROMPT"),
    "rag_answer_relevancy_judge": ("backend.prompts.rag_eval", "ANSWER_RELEVANCY_PROMPT"),
    "rag_answer_correctness_judge": ("backend.prompts.rag_eval", "ANSWER_CORRECTNESS_PROMPT"),
    "controlled_question_generator": ("backend.prompts.evaluation", "CONTROLLED_QUESTION_PROMPT"),
}


@pytest.mark.parametrize("role_id", _EDITABLE_ROLE_IDS)
def test_editable_identity_appears_in_a_guarded_prompt(role_id):
    identity = get_role(role_id).identity
    assert any(identity in _produced(name) for name in PRODUCERS)


def test_every_role_card_is_either_editable_or_locked_mirror():
    editable = set(_EDITABLE_ROLE_IDS)
    locked = set(_LOCKED_ROLE_MIRRORS)
    assert editable.isdisjoint(locked)
    assert editable | locked == set(ROLE_CARDS)


@pytest.mark.parametrize("role_id", sorted(_LOCKED_ROLE_MIRRORS))
def test_locked_role_identity_mirrors_inline_prompt(role_id):
    import importlib
    module_name, attr = _LOCKED_ROLE_MIRRORS[role_id]
    prompt_text = getattr(importlib.import_module(module_name), attr)
    assert get_role(role_id).identity in prompt_text


def test_artifact_repair_system_matches_call_site():
    from backend.artifact_validation import validate_or_repair
    from backend.prompts.artifacts import ARTIFACT_REPAIR_PROMPT, ARTIFACT_REPAIR_SYSTEM
    llm = _RecordingLLM()

    def validate(value):
        raise ValueError("bad")

    async def run():
        try:
            await validate_or_repair("{not json", validate, {"type": "object"}, llm=llm, timeout=5)
        except _Captured:
            pass

    asyncio.run(run())
    system = [m for m in llm.calls[0] if m.type == "system"]
    assert [m.content for m in system] == [ARTIFACT_REPAIR_SYSTEM]
    assert ARTIFACT_REPAIR_SYSTEM == get_role("artifact_format_repairer").identity
    assert llm.calls[0][-1].content.startswith(ARTIFACT_REPAIR_PROMPT.split("<schema>")[0])


def test_core_knowledge_builder_matches_original_inline_text():
    from backend.prompts._blocks import VOICE_EDITORIAL_NOTE
    from backend.prompts.core_knowledge import (
        CORE_KNOWLEDGE_SYSTEM,
        build_core_knowledge_prompt,
    )

    topic_name = "AI Agent 工程"
    assert CORE_KNOWLEDGE_SYSTEM.startswith("你是一位资深技术面试官，擅长梳理技术领域的核心知识体系。")
    assert VOICE_EDITORIAL_NOTE in CORE_KNOWLEDGE_SYSTEM
    assert build_core_knowledge_prompt(topic_name) == (
        f"请为「{topic_name}」这个技术领域生成一份核心知识梳理，作为面试出题和评分的参考依据。\n\n"
        "要求：\n"
        "- 用 Markdown 格式\n"
        f"- 以 `# {topic_name}` 作为标题\n"
        "- 列出该领域最核心的 8-12 个知识点，每个用二级标题\n"
        "- 每个知识点下用简洁的要点说明关键概念、原理、常见面试考点\n"
        "- 重点覆盖：核心概念、工作原理、最佳实践、常见陷阱\n"
        "- 保持简洁实用，面向面试准备场景\n"
        "- 直接输出 Markdown 内容，不要包裹在代码块中"
    )


# ── Workgroup C contract guards (5/15 sizing, assistant routes, validators, fencing, formatting) ──

def test_sized_drill_prompt_preserves_10_bytes_and_replaces_all_size_tokens_for_5_and_15():
    from backend.prompts.interviewer import (
        COLD_START_DRILL_PROMPT,
        DRILL_QUESTION_GEN_PROMPT,
        DRILL_REPAIR_PROMPT,
        sized_drill_prompt,
        sized_drill_repair_prompt,
    )

    assert sized_drill_prompt(10) == DRILL_QUESTION_GEN_PROMPT
    assert sized_drill_prompt(10, cold=True) == COLD_START_DRILL_PROMPT
    assert sized_drill_repair_prompt(10) == DRILL_REPAIR_PROMPT

    for count, per_level in ((5, 1), (15, 3)):
        warm = sized_drill_prompt(count)
        assert f"{count} 道题" in warm
        assert f"`id`：1 到 {count} 整数" in warm
        assert f"Slot 1..{count}" in warm
        assert "10" not in warm

        cold = sized_drill_prompt(count, cold=True)
        assert f"出 {count} 道" in cold
        assert f"通过这 {count} 题" in cold
        assert f"{count} 题难度梯度均匀分布：1/5 难度 × {per_level} 题" in cold
        assert f"输出 JSON 数组（{count} 题）" in cold
        assert "10" not in cold

        repair = sized_drill_repair_prompt(count)
        assert f"原 {count} 题" in repair
        assert "10" not in repair


def test_assistant_navigate_enum_and_system_prompt_include_all_core_routes():
    from backend.assistant import TOOLS
    from backend.prompts.assistant import ASSISTANT_SYSTEM_PROMPT

    nav_enum = set(TOOLS[0]["function"]["parameters"]["properties"]["path"]["enum"])
    required = {
        "/", "/workspace", "/training", "/qa-arena",
        "/knowledge-training", "/rag-dashboard", "/settings",
        "/profile", "/history", "/knowledge", "/graph",
        "/favorites", "/algorithm", "/algorithm/collection", "/job-prep",
    }
    assert required.issubset(nav_enum)
    for route in ("/workspace", "/training", "/qa-arena", "/knowledge-training", "/rag-dashboard", "/settings"):
        assert f"`{route}`" in ASSISTANT_SYSTEM_PROMPT
    assert "欢迎主页" in ASSISTANT_SYSTEM_PROMPT


def test_weak_point_validator_deduplicates_and_difficulty_validator_handles_default_difficulty():
    from backend.graphs.validators.base import ValidationContext
    from backend.graphs.validators.difficulty_distribution import (
        DifficultyDistributionValidator,
    )
    from backend.graphs.validators.weak_point_coverage import WeakPointCoverageValidator

    wp_ctx = ValidationContext(topic="python", user_id="u1", weak_points=["GIL"] * 5)
    questions = [
        {"id": 1, "question": "Explain how GIL affects CPU-bound threads"},
        {"id": 2, "question": "How does asyncio schedule coroutines?"},
    ]
    res = WeakPointCoverageValidator().validate(questions, wp_ctx)
    assert res.ok is True

    diff_ctx = ValidationContext(
        topic="python", user_id="u1",
        target_difficulty_distribution={1: 1, 2: 1, 3: 1, 4: 1, 5: 1},
    )
    # Omit explicit "difficulty" so every question defaults to bucket 3.
    uniform_default_qs = [{"id": i, "question": f"Q{i}"} for i in range(1, 6)]
    diff_res = DifficultyDistributionValidator().validate(uniform_default_qs, diff_ctx)
    assert diff_res.ok is False
    assert diff_res.bad_ids == [1, 2, 3]


def test_finalize_marks_degraded_when_validator_fails_with_empty_bad_ids(monkeypatch):
    import json

    from backend.graphs import drill_pipeline
    from backend.graphs.validators import ValidationResult

    class EmptyBadIdsFailValidator:
        name = "custom_fail"

        def validate(self, _questions, _ctx):
            return ValidationResult(ok=False, bad_ids=[], summary="distribution off")

    pipeline = drill_pipeline.DrillPipeline("python", "u1", question_count=5)
    pipeline.questions = [{"id": i, "question": f"Question {i}", "difficulty": 3} for i in range(1, 6)]
    pipeline.ctx = {"all_weak": ["GIL"], "drill_ctx": {}}
    saved = {}
    monkeypatch.setattr(drill_pipeline, "DEFAULT_VALIDATORS", [EmptyBadIdsFailValidator()])
    monkeypatch.setattr("backend.graphs.difficulty_anchors.calibrate_difficulties", lambda *a: (0, 5))
    monkeypatch.setattr(drill_pipeline, "create_session", lambda *a, **k: saved.update(k))
    monkeypatch.setattr(drill_pipeline, "save_live", lambda *a, **k: None)

    async def run():
        return [json.loads(e[6:]) async for e in pipeline._stage_finalize()]

    asyncio.run(run())
    assert saved["meta"]["question_quality"]["status"] == "degraded"


def test_clear_history_fences_pending_action_ghost_receipt(tmp_path, monkeypatch):
    from backend.storage import assistant_actions, assistant_chats, database
    from backend.storage.sessions import create_session

    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "fence.db")
    database._local.conn = None
    database.init_all_tables()
    try:
        action_id = assistant_actions.create_action("u1", "topic_drill", "python")
        create_session("s1", "topic_drill", "python", questions=[{"id": 1}], user_id="u1")
        assistant_chats.clear_history("u1")
        receipt = assistant_actions.record_result(action_id, "u1", True, "s1")
        assert receipt["status"] == "cleared"
        assert assistant_chats.load_history("u1") == []
    finally:
        database.get_db().close()
        database._local.conn = old_conn


def test_null_scores_never_render_as_none_slash_10():
    from backend.formatters import format_drill_review, format_job_prep_review
    from backend.graphs.review import _build_review_messages
    from backend.models import InterviewMode

    drill_md = format_drill_review(
        [{"id": 1, "question": "What is GIL?", "focus_area": "GIL"}],
        [{"question_id": 1, "answer": "A mutex"}],
        [{"question_id": 1, "score": None, "assessment": "评估失败"}],
        {"avg_score": None, "summary": "出错"},
    )
    assert "None/10" not in drill_md
    assert "平均分: -/10" in drill_md
    assert "— -/10" in drill_md

    jp_md = format_job_prep_review(
        [{"id": 1, "question": "What is RAG?", "category": "技术", "focus_area": "RAG"}],
        [{"question_id": 1, "answer": "Retrieval"}],
        [{"question_id": 1, "score": None}],
        {"avg_score": None, "summary": "出错"},
        {"position": "Agent"},
    )
    assert "None/10" not in jp_md
    assert "平均分: -/10" in jp_md

    msgs = _build_review_messages(
        InterviewMode.TOPIC_DRILL, [],
        scores=[{"question": "Q1", "score": None, "assessment": "评估失败"}],
    )
    assert "None/10" not in msgs[0].content
    assert "None/10" not in msgs[-1].content
    assert "-/10" in msgs[-1].content
