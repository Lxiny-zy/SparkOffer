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
    import backend.graphs.job_prep as job_prep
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
    import backend.graphs.job_prep as job_prep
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
    import backend.eval.judges.llm_judge as llm_judge
    llm = _RecordingLLM()
    with patch.object(llm_judge, "_select_distinct_channels", lambda max_n=3: []), \
         patch("backend.llm_provider.get_langchain_llm", lambda *a, **k: llm):
        try:
            asyncio.run(llm_judge.LLMJudge().evaluate(_PERSONA, _QUESTIONS))
        except _Captured:
            pass
    return _join(llm.calls[0])


def _judge_multi_channel() -> str:
    import backend.eval.judges.llm_judge as llm_judge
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
    import backend.eval.strategies.topic_only as topic_only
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
    import backend.assistant as assistant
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
    "graphs.review.messages": _review_messages,
    # jd_prep_analyst / jd_question_generator / jd_evaluator
    "job_prep.JOB_PREP_PREVIEW_PROMPT": _const("backend.prompts.job_prep", "JOB_PREP_PREVIEW_PROMPT"),
    "job_prep.JOB_PREP_QUESTION_GEN_PROMPT": _const("backend.prompts.job_prep", "JOB_PREP_QUESTION_GEN_PROMPT"),
    "job_prep.JOB_PREP_EVAL_PROMPT": _const("backend.prompts.job_prep", "JOB_PREP_EVAL_PROMPT"),
    "graphs.job_prep.preview.messages": lambda: _job_prep_stream("preview"),
    "graphs.job_prep.questions.messages": lambda: _job_prep_stream("questions"),
    "graphs.job_prep.eval.messages": _job_prep_eval,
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
    "knowledge_training.DEPTH_HINTS[basic]": _depth_hint("basic"),
    "knowledge_training.DEPTH_HINTS[understand]": _depth_hint("understand"),
    "knowledge_training.DEPTH_HINTS[interview_expression]": _depth_hint("interview_expression"),
    "knowledge_training.build_knowledge_training_prompt(basic)": _knowledge_training("basic"),
    "knowledge_training.build_knowledge_training_prompt(understand)": _knowledge_training("understand"),
    "knowledge_training.build_knowledge_training_prompt(interview_expression)": _knowledge_training("interview_expression"),
    "knowledge_training.build_knowledge_training_prompt(unknown)": _knowledge_training("no-such-depth"),
    # knowledge_extractor / qa_topic_classifier / qa_knowledge_cleaner
    "knowledge_evolution.KNOWLEDGE_EXTRACT_PROMPT": _const("backend.prompts.knowledge_evolution", "KNOWLEDGE_EXTRACT_PROMPT"),
    "knowledge.QA_TOPIC_CLASSIFY_PROMPT": _const("backend.prompts.knowledge", "QA_TOPIC_CLASSIFY_PROMPT"),
    "knowledge.QA_KNOWLEDGE_CLEAN_PROMPT": _const("backend.prompts.knowledge", "QA_KNOWLEDGE_CLEAN_PROMPT"),
    # core_knowledge_generator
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
}


EXPECTED_SHA256 = {
    "reviewer.REVIEW_SYSTEM": "ee14b217c786314602574040de4849c242cb754276fa1e97bcade40c2ed29d35",
    "graphs.review.messages": "91f26a3282720f446e779c706649729123ba3f46f8dc3d0887f8c09e1b2fa3ba",
    "job_prep.JOB_PREP_PREVIEW_PROMPT": "3473ebfcb7b943563ab5a9db2219e832497ac84d8265d72bb0c0b922825b625d",
    "job_prep.JOB_PREP_QUESTION_GEN_PROMPT": "d1becf13f337321057a6c67c6af9bb11c20caeab11b38ba0e4b5fddaaac5b119",
    "job_prep.JOB_PREP_EVAL_PROMPT": "f5d04e6d270da837adcb797247841cf1c229e42d29db993d4226d7597976e66b",
    "graphs.job_prep.preview.messages": "79e0bcf98a62d4988fc5ae5df723d76fe10398cf9358789a6525e462dd27e4bf",
    "graphs.job_prep.questions.messages": "c3f82864c8f6c23f13d6e06962452c406a490d169fe2a20ca44132aab320b291",
    "graphs.job_prep.eval.messages": "6b8e72471a9b50f4da66dd31ed0ed093ad19817b4d62f21963642b015f86df1b",
    "assistant.ASSISTANT_SYSTEM_PROMPT": "ebad7e052cbe23f8e0cc5ea377bf6f82483ae5f7a3468ac749cefaba4195a530",
    "assistant.ASSISTANT_SUMMARY_PROMPT": "d16b535b2be6e2cb92935c061b045e2b66174036b23a9ff1442465bd01ac3bf7",
    "assistant.dynamic_system.messages": "a10fc6505e069f8c1bd0887eb13c9a808ba32b04a7d61525261dcdcbaeb37343",
    "qa_arena.QA_ARENA_SYSTEM": "0beb68d9a9c328f8c6ff237d5f6155bb151281656b5a96701af98c0e16ed6bbe",
    "qa_arena.SUMMARY_SYSTEM": "cfde7f8e5075298d0fb7fed45080dd5b2eb7d310e0d47abc92a538755179a066",
    "qa_arena.SUMMARY_USER_TEMPLATE": "29c62d3e15f71664003438ccdc8fa233e9b5ddab7527c90aab724763859234a4",
    "algorithm.ALGORITHM_SOLVE_SYSTEM": "abf30fa3f5edaa714bad8da13e913e6b5c4e5405381d2a757fe40bdb688295e9",
    "algorithm.ALGORITHM_SOLVE_PROMPT": "69d9f51d464db84ff6efd064446b681360be020bf1b8362fe4f60b5e773b6d2a",
    "algorithm.ALGORITHM_CHAT_SYSTEM": "c26c12fb7c427a60cefab7ba5f127ee070277d98b6541e57653053dcf55c2bc3",
    "knowledge_training.KNOWLEDGE_TRAINING_SYSTEM": "2a4741dba3df67e1ae289348a0ad008cee77f6a577b1462487b115c3ab2fb0f1",
    "knowledge_training.DEPTH_HINTS[basic]": "b4999b18cfc57b1e22ad93465f8db10addf3b5074b832e379c33e232120753b5",
    "knowledge_training.DEPTH_HINTS[understand]": "faa43207b1079ae33f6e501c14549fd1540959d36e721c19ffc2455c10ca13bb",
    "knowledge_training.DEPTH_HINTS[interview_expression]": "2f38d7f7e8a04eb9391d640861202fdb4f24414aff2c99c7e14c7fa919604a87",
    "knowledge_training.build_knowledge_training_prompt(basic)": "a2a47c3a574802e0cf3e0096acf91283fc8101ed57b03eed661b1b2083513c4b",
    "knowledge_training.build_knowledge_training_prompt(understand)": "f03ebcbfe5dbba1053a36867a11daaeb95324a705ca6d908189e167c80c53626",
    "knowledge_training.build_knowledge_training_prompt(interview_expression)": "253d48bd79fe4ca800047951d90b9957141f3ed7ce1c7a46125a49d68beb6cd7",
    "knowledge_training.build_knowledge_training_prompt(unknown)": "f03ebcbfe5dbba1053a36867a11daaeb95324a705ca6d908189e167c80c53626",
    "knowledge_evolution.KNOWLEDGE_EXTRACT_PROMPT": "312a5fe7ad0363c9ad1c07289d9a3847c1c78eb9a156bb516c16c8535b130ff8",
    "knowledge.QA_TOPIC_CLASSIFY_PROMPT": "2ab4f5c0fe154f70f666ee337f1dea020bd47e1d3c7bfaf16d15b3168e75bc48",
    "knowledge.QA_KNOWLEDGE_CLEAN_PROMPT": "d4064f3523f67fb2ab86ce85ea7714a945ed03d846eaf952b6a5adc671dba918",
    "routers.knowledge.generate_core_knowledge.messages": "8d7f9cab78c453067b263e502e5fc980df8fe04fc2d7d8b5160508ecb87468ef",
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
}


@functools.lru_cache(maxsize=None)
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
    "assistant_xiaoyu", "qa_arena_expert", "qa_note_summarizer", "algorithm_solver",
    "algorithm_tutor", "knowledge_card_generator", "knowledge_extractor",
    "qa_topic_classifier", "qa_knowledge_cleaner", "core_knowledge_generator",
    "artifact_format_repairer", "rag_golden_synthesizer", "rag_eval_judge",
    "rag_candidate_answerer", "question_quality_judge", "eval_baseline_question_generator",
)


@pytest.mark.parametrize("role_id", _EDITABLE_ROLE_IDS)
def test_editable_identity_appears_in_a_guarded_prompt(role_id):
    identity = get_role(role_id).identity
    assert any(identity in _produced(name) for name in PRODUCERS)


def test_artifact_repair_system_matches_call_site():
    from backend.prompts.artifacts import ARTIFACT_REPAIR_PROMPT, ARTIFACT_REPAIR_SYSTEM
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
    system = [m for m in llm.calls[0] if m.type == "system"]
    assert [m.content for m in system] == [ARTIFACT_REPAIR_SYSTEM]
    assert ARTIFACT_REPAIR_SYSTEM == get_role("artifact_format_repairer").identity
    assert llm.calls[0][-1].content.startswith(ARTIFACT_REPAIR_PROMPT.split("<schema>")[0])


def test_core_knowledge_builder_matches_original_inline_text():
    from backend.prompts.core_knowledge import CORE_KNOWLEDGE_SYSTEM, build_core_knowledge_prompt

    topic_name = "AI Agent 工程"
    assert CORE_KNOWLEDGE_SYSTEM == "你是一位资深技术面试官，擅长梳理技术领域的核心知识体系。"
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
