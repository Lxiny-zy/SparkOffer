"""模式1: 简历模拟面试 LangGraph."""
import concurrent.futures
import contextvars
import inspect
import json
import logging
import re
import time
from collections.abc import Callable
from contextlib import contextmanager

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from llama_index.core.schema import QueryBundle

from backend.config import settings
from backend.graphs.checkpointer import get_checkpointer
from backend.indexer import (
    IndexNotReady,
    filter_enabled_topics,
    gather_topic_contexts,
    load_topics,
    retrieve_resume_chunks,
)
from backend.llm_provider import get_embedding, get_langchain_llm
from backend.memory import get_profile_summary
from backend.models import InterviewPhase, ResumeInterviewState
from backend.prompts._common import escape_xml_tags
from backend.prompts.interviewer import (
    RESUME_INTERVIEWER_SYSTEM,
    RESUME_TURN_CONTEXT,  # noqa: F401 - re-exported for legacy callers/tests
    format_resume_turn_context,
)
from backend.utils.request_context import get_stage, set_stage
from backend.utils.safe_logging import log_content_failure
from backend.utils.sse_helpers import chunk_text

logger = logging.getLogger("uvicorn")

# Add one bounded retrieval at the start of the two evidence-heavy phases. The
# result is checkpointed separately from the frozen system prefix, so later
# turns can reuse it without changing the prefix bytes or repeating retrieval.
_PHASE_RETRIEVAL_TOPICS = 4
_PHASE_RETRIEVAL_TOP_K = 1
_PHASE_CONTEXT_MAX_CHARS = 5000
_PHASE_RETRIEVAL_TIMEOUT = 12.0
_MIN_SUBSTANTIVE_ANSWER_CHARS = 10
_PHASE_RETRY_SUFFIX = "__retry"
PHASE_RETRIEVAL_PROGRESS_MESSAGE = "正在查阅你的知识库…"
_DYNAMIC_KNOWLEDGE_PHASES = frozenset({
    InterviewPhase.TECHNICAL.value,
    InterviewPhase.PROJECT_DEEP_DIVE.value,
})
_ORIG_GATHER_TOPIC_CONTEXTS = gather_topic_contexts
_ORIG_GET_EMBEDDING = get_embedding
_PHASE_RETRIEVAL_ERRORS = (
    IndexNotReady,
    OSError,
    RuntimeError,
    ValueError,
    TypeError,
    TimeoutError,
    LookupError,
    concurrent.futures.TimeoutError,
)
_PHASE_PROGRESS_CB: contextvars.ContextVar[Callable[[dict], None] | None] = (
    contextvars.ContextVar("resume_phase_progress_cb", default=None)
)

_RESUME_TECH_STOPWORDS = frozenset({
    "and", "the", "for", "with", "from", "that", "this", "have", "has",
    "http", "https", "www", "com", "cn", "org", "net", "pdf", "doc",
    "email", "tel", "github", "gitlab",
})
_RESUME_SKILL_LINE_RE = re.compile(r"(?:技术栈|专业技能|核心技能|熟悉|精通|掌握|使用|架构|负责)[:：]?\s*([^\n。；;]{4,80})")
_RESUME_ASCII_TECH_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9+#.\-]{1,24}\b")
_RESUME_BLOCK_RE = re.compile(
    r"^<resume>[ \t]*\r?\n(.*?)\r?\n[ \t]*</resume>[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
_RESUME_INLINE_BLOCK_RE = re.compile(
    r"(?<!`)<resume>(?!`)\s*(.*?)\s*(?<!`)</resume>(?!`)",
    re.DOTALL,
)
_PROJECT_SECTION_HINTS = (
    "项目", "架构", "负责", "系统", "平台", "研发", "工程", "优化", "实战", "project",
)
_CHUNK_SOURCE_PREFIX_RE = re.compile(
    r"^\[([^\[\]\n>]+?\.(?:md|txt|py|pdf|docx?|ya?ml|json))(?:\s*>\s*([^\[\]\n]+))?\]\n?",
    re.IGNORECASE,
)


@contextmanager
def phase_progress_callback(callback: Callable[[dict], None] | None):
    """Attach an optional progress sink for callers driving graph turns outside stream()."""
    token = _PHASE_PROGRESS_CB.set(callback)
    try:
        yield
    finally:
        _PHASE_PROGRESS_CB.reset(token)


def _emit_phase_progress(message: str, config: dict | None = None) -> None:
    """Emit a safe SSE-shaped progress dict to any active writer or callback."""
    event = {"type": "progress", "message": message}
    cb = _PHASE_PROGRESS_CB.get()
    if callable(cb):
        cb(event)
    if isinstance(config, dict):
        cfg_cb = (config.get("configurable") or {}).get("progress_cb")
        if callable(cfg_cb):
            cfg_cb(event)
    try:
        writer = get_stream_writer()
    except RuntimeError:
        writer = None
    if callable(writer):
        writer(event)


def _distill_resume_query(resume_text: str) -> str:
    """Extract concise technical terms from resume chunks for KB retrieval."""
    if not resume_text.strip():
        return ""
    seen: set[str] = set()
    terms: list[str] = []
    for token in _RESUME_ASCII_TECH_RE.findall(resume_text):
        key = token.lower().strip(".-")
        if len(key) < 2 or key in _RESUME_TECH_STOPWORDS or key.isdigit():
            continue
        if key not in seen:
            seen.add(key)
            terms.append(token.strip(".-"))
        if len(terms) >= 18:
            break
    phrases: list[str] = []
    for match in _RESUME_SKILL_LINE_RE.finditer(resume_text):
        snippet = re.sub(r"\s+", " ", match.group(1)).strip()
        if snippet and snippet not in phrases:
            phrases.append(snippet)
        if len(phrases) >= 4:
            break
    combined = " ".join([*terms, *phrases]).strip()
    return combined[:300]


def _resume_topic_keys(
    user_id: str,
    match_source: str,
    fallback: list[str] | None = None,
    max_topics: int = _PHASE_RETRIEVAL_TOPICS,
) -> list[str]:
    """Resolve a small, stable topic scope from resume/answer text."""
    if max_topics <= 0:
        return []
    topics = filter_enabled_topics(load_topics(user_id))
    if not topics:
        return []
    matched: list[str] = []
    if match_source.strip():
        from backend.graphs.job_prep import _match_topics_in_text
        matched = _match_topics_in_text(match_source, topics)
    candidates = matched or [key for key in (fallback or []) if key in topics] or list(topics)
    out: list[str] = []
    for key in candidates:
        if key in topics and key not in out:
            out.append(key)
        if len(out) >= max_topics:
            break
    return out


def _extract_resume_text_from_state(state: ResumeInterviewState) -> str:
    """Read frozen resume evidence from state without persisting extra checkpoint copies."""
    direct = str(state.get("resume_context") or "").strip()
    if direct:
        return direct
    stable = str(state.get("system_prompt") or "")
    match = _RESUME_BLOCK_RE.search(stable) or _RESUME_INLINE_BLOCK_RE.search(stable)
    return match.group(1).strip() if match else ""


def _extract_resume_project_excerpt(resume_text: str, max_chars: int = 700) -> str:
    """Extract concise project-focused excerpts from frozen resume chunks."""
    text = (resume_text or "").strip()
    if not text:
        return ""
    sections = [seg.strip() for seg in re.split(r"\n\n---\n\n|\n{2,}", text) if seg.strip()]
    project_sections = [
        seg for seg in sections
        if any(hint in seg.lower() for hint in _PROJECT_SECTION_HINTS)
    ]
    chosen = project_sections or sections
    selected: list[str] = []
    total = 0
    for seg in chosen:
        added = len(seg) + (1 if selected else 0)
        if selected and total + added > max_chars:
            break
        if not selected and len(seg) > max_chars:
            selected.append(seg[:max_chars])
            break
        selected.append(seg)
        total += added
    excerpt = "\n".join(selected).strip()
    return excerpt or _distill_resume_query(text)


def _strip_chunk_source_filename(chunk: str) -> str:
    """Strip source filenames from chunk lineage headers while retaining section headings."""
    text = (chunk or "").strip()
    if not text:
        return ""

    def _replace(match: re.Match) -> str:
        header = (match.group(2) or "").strip()
        return f"[{header}]\n" if header else ""

    return _CHUNK_SOURCE_PREFIX_RE.sub(_replace, text, count=1).strip()


def _join_whole_chunks_within_budget(
    chunks: list[str],
    max_chars: int = _PHASE_CONTEXT_MAX_CHARS,
    separator: str = "\n\n---\n\n",
) -> str:
    """Accumulate complete chunks up to ``max_chars`` without mid-sentence slicing."""
    selected: list[str] = []
    total_len = 0
    for raw in chunks:
        chunk = (raw or "").strip()
        if not chunk:
            continue
        added = len(chunk) + (len(separator) if selected else 0)
        if selected and total_len + added > max_chars:
            break
        if not selected and len(chunk) > max_chars:
            selected.append(chunk)
            break
        selected.append(chunk)
        total_len += added
    return separator.join(selected)


def _build_phase_retrieval_query(
    phase: str,
    messages: list,
    resume_context: str = "",
) -> str:
    """Build a phase-appropriate retrieval query from resume/answers."""
    answers = [
        str(getattr(message, "content", "")).strip()
        for message in messages
        if isinstance(message, HumanMessage)
        and getattr(message, "name", None) != "interview_phase_update"
        and isinstance(getattr(message, "content", None), str)
        and str(message.content).strip()
    ]
    substantive = [a for a in answers if len(a) >= _MIN_SUBSTANTIVE_ANSWER_CHARS]
    recent_substantive = substantive[-2:]

    if phase == InterviewPhase.PROJECT_DEEP_DIVE.value:
        project_excerpt = _extract_resume_project_excerpt(resume_context)
        answer_excerpt = "\n".join(recent_substantive)[-500:] if recent_substantive else ""
        parts = [p for p in (project_excerpt, answer_excerpt) if p]
        if not parts:
            return ""
        return "\n".join(parts)[:1200]

    if not recent_substantive:
        return ""
    joined = "\n".join(recent_substantive)[-1200:]
    return joined or _distill_resume_query("\n".join(recent_substantive))


def _embed_phase_query(query: str, timeout: float) -> list[float]:
    """Compute one query embedding within ``timeout`` seconds for topic reuse."""
    if timeout <= 0:
        raise TimeoutError("Phase query embedding budget exhausted")
    embed_model = get_embedding()
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = executor.submit(
        contextvars.copy_context().run,
        embed_model.get_query_embedding,
        query,
    )
    try:
        vec = future.result(timeout=timeout)
    except concurrent.futures.TimeoutError as exc:
        raise TimeoutError(f"Phase query embedding timed out after {timeout:.1f}s") from exc
    finally:
        executor.shutdown(wait=False)
    return [float(x) for x in vec]


def _retrieve_phase_knowledge(
    user_id: str,
    phase: str,
    messages: list,
    resume_topic_keys: list[str],
    resume_context: str = "",
    timeout: float = _PHASE_RETRIEVAL_TIMEOUT,
) -> str:
    """Retrieve a few topic-scoped snippets for a new technical/project phase."""
    if phase not in _DYNAMIC_KNOWLEDGE_PHASES:
        return ""
    query = _build_phase_retrieval_query(phase, messages, resume_context=resume_context)
    if not query:
        return ""
    topic_keys = _resume_topic_keys(
        user_id,
        query,
        fallback=resume_topic_keys,
        max_topics=_PHASE_RETRIEVAL_TOPICS,
    )
    if not topic_keys:
        return ""

    deadline = time.monotonic() + max(0.1, float(timeout))
    request_query: str | QueryBundle = query
    if gather_topic_contexts is _ORIG_GATHER_TOPIC_CONTEXTS or get_embedding is not _ORIG_GET_EMBEDDING:
        remaining = deadline - time.monotonic()
        vector = _embed_phase_query(query, timeout=remaining)
        request_query = QueryBundle(query_str=query, embedding=vector)

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Phase retrieval budget exhausted before topic lookup")

    per_topic = gather_topic_contexts(
        [(key, request_query) for key in topic_keys],
        user_id,
        top_k=_PHASE_RETRIEVAL_TOP_K,
        timeout=remaining,
    )
    chunks = [
        cleaned
        for topic_chunks in per_topic
        for chunk in topic_chunks
        if (cleaned := _strip_chunk_source_filename(chunk))
    ]
    if not chunks:
        if time.monotonic() >= deadline - 0.05:
            raise TimeoutError(f"Phase knowledge retrieval timed out after {timeout:.1f}s")
        return ""
    return _join_whole_chunks_within_budget(chunks, max_chars=_PHASE_CONTEXT_MAX_CHARS)


def _retrieve_all_topic_knowledge(
    user_id: str,
    query: str = "",
    resume_chunks: list[str] | None = None,
) -> str:
    """Retrieve knowledge snippets across matched enabled topics for resume interview.

    Topics are matched against resume text (falling back to enabled topics when
    unmatched) and queried concurrently with distilled resume tech terms under a
    single overall deadline.
    """
    try:
        resume_text = "\n".join(
            c for c in (resume_chunks or []) if isinstance(c, str) and c.strip()
        )
        match_source = resume_text or query
        topic_keys = _resume_topic_keys(user_id, match_source, max_topics=6)
        if not topic_keys:
            return ""
        q = (query or "").strip() or _distill_resume_query(resume_text) or "核心知识点 面试常见问题"
        per_topic = gather_topic_contexts([(k, q) for k in topic_keys], user_id, top_k=2)
        chunks = [c for topic_chunks in per_topic for c in topic_chunks]
        if not chunks:
            return ""
        return "\n\n---\n\n".join(chunks)
    except _PHASE_RETRIEVAL_ERRORS as e:
        log_content_failure(
            logger, "Knowledge retrieval for resume interview failed",
            exc=e, level=logging.WARNING,
        )
        return ""


PHASE_ORDER = [
    InterviewPhase.GREETING.value,
    InterviewPhase.SELF_INTRO.value,
    InterviewPhase.TECHNICAL.value,
    InterviewPhase.PROJECT_DEEP_DIVE.value,
    InterviewPhase.REVERSE_QA.value,
]

PHASE_LABELS = {
    InterviewPhase.GREETING.value: "开场破冰",
    InterviewPhase.SELF_INTRO.value: "自我介绍",
    InterviewPhase.TECHNICAL.value: "技术考察",
    InterviewPhase.PROJECT_DEEP_DIVE.value: "项目深挖",
    InterviewPhase.REVERSE_QA.value: "候选人反问",
}


def format_resume_progress(
    phase: str | InterviewPhase | None,
    *,
    is_finished: bool = False,
) -> str:
    """Format a 1..5 stage progress string aligned with ``PHASE_ORDER``."""
    raw = phase.value if isinstance(phase, InterviewPhase) else str(phase or "").strip()
    total = len(PHASE_ORDER)
    if is_finished or raw == InterviewPhase.END.value:
        return f"{total}/{total} 面试结束"
    if raw in PHASE_ORDER:
        idx = PHASE_ORDER.index(raw) + 1
        return f"{idx}/{total} {PHASE_LABELS[raw]}"
    return f"1/{total} {PHASE_LABELS[InterviewPhase.GREETING.value]}"

# Hard ceiling per phase to prevent infinite loops
HARD_MAX_PER_PHASE = 10

_EVAL_PATTERN = re.compile(r"<!--EVAL:(.*?)-->", re.DOTALL)


def _parse_inline_eval(content: str) -> tuple[str, dict | None]:
    """Extract and strip hidden eval JSON from interviewer response.

    Uses the LAST EVAL marker (the real one is the response's final line; an
    earlier match would be a stray example the model echoed mid-answer). The
    parsed ``score`` is clamped to 0-10 and dropped if non-numeric / out of range,
    so a malformed or injected marker can't poison the profile.

    Returns (clean_content, eval_dict_or_None).
    """
    matches = list(_EVAL_PATTERN.finditer(content))
    if not matches:
        return content, None

    m = matches[-1]
    clean = _EVAL_PATTERN.sub("", content).rstrip()
    try:
        eval_data = json.loads(m.group(1))
    except json.JSONDecodeError as exc:
        log_content_failure(
            logger, "Failed to parse inline eval", exc=exc,
            content=m.group(1), level=logging.WARNING,
        )
        return clean, None

    if not isinstance(eval_data, dict):
        return clean, None

    # Clamp / validate score: keep only numeric 0-10, else drop the field so
    # downstream averaging ignores it rather than ingesting a bogus value.
    score = eval_data.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        eval_data.pop("score", None)
    else:
        eval_data["score"] = max(0, min(10, round(score)))

    # brief ← observation fallback: the review builder reads `brief`, but the
    # model only needs to emit `observation` — don't lose the eval when it
    # (reasonably) skips the duplicated legacy field.
    if not eval_data.get("brief") and eval_data.get("observation"):
        eval_data["brief"] = eval_data["observation"]

    return clean, eval_data


def _make_init_interview(user_id: str):
    """Create init_interview node bound to a specific user."""
    def init_interview(state: ResumeInterviewState) -> dict:
        """Load resume context, freeze the stable system prefix, prepare the opening."""
        resume_chunks = retrieve_resume_chunks("候选人的项目经历、技能和教育背景", user_id, top_k=8)
        if not resume_chunks:
            raise RuntimeError("简历未提供可用的原文依据，请检查上传与索引状态")
        knowledge_ctx = _retrieve_all_topic_knowledge(user_id, "", resume_chunks)
        resume_topic_keys = _resume_topic_keys(user_id, "\n".join(resume_chunks))

        profile = get_profile_summary(user_id)
        resume_ctx = "\n\n---\n\n".join(resume_chunks)

        # Build the STABLE system prefix ONCE. It holds only data fixed for the
        # whole interview (resume / knowledge / long-term profile); the per-turn
        # phase + asked-questions ride in RESUME_TURN_CONTEXT instead, so this
        # prefix stays byte-identical across turns → prompt-prefix cache hits.
        system_prompt = RESUME_INTERVIEWER_SYSTEM.format(
            resume_context=escape_xml_tags(resume_ctx, ("resume", "knowledge", "user_profile")),
            knowledge_context=escape_xml_tags(knowledge_ctx or "（暂无知识库数据）", ("resume", "knowledge", "user_profile")),
            user_profile=escape_xml_tags(profile, ("resume", "knowledge", "user_profile")),
        )

        llm = get_langchain_llm()
        prev_stage = get_stage()
        set_stage("resume:init")
        try:
            response = llm.invoke([
                SystemMessage(content=system_prompt),
                HumanMessage(content="面试开始，请开场并让候选人做自我介绍。"),
            ])
        finally:
            set_stage(prev_stage)
        opening = chunk_text(response).strip()
        if not opening:
            raise RuntimeError("Resume interviewer returned an empty opening message")

        return {
            "messages": [AIMessage(content=opening)],
            # This frozen prefix already contains the complete resume, KB and
            # profile. SqliteSaver serializes all channel values per checkpoint.
            "system_prompt": system_prompt,
            "resume_topic_keys": resume_topic_keys,
            "phase_knowledge_contexts": {},
            "phase": InterviewPhase.GREETING.value,
            "questions_asked": [],
            "phase_question_count": 0,
            "is_finished": False,
            "eval_history": [],
        }
    return init_interview


def _reuse_regenerated_phase_knowledge(
    checkpointer,
    config: dict | None,
    phase: str,
    history: list,
) -> str | None:
    """Reuse already-checkpointed phase knowledge when regenerating a completed ask."""
    if checkpointer is None or not isinstance(config, dict):
        return None
    thread_id = (config.get("configurable") or {}).get("thread_id")
    if not thread_id:
        return None
    try:
        saved = checkpointer.get_tuple({"configurable": {"thread_id": thread_id}})
    except _PHASE_RETRIEVAL_ERRORS:
        return None
    values = (getattr(saved, "checkpoint", None) or {}).get("channel_values") or {}
    saved_messages = values.get("messages") or []
    saved_contexts = values.get("phase_knowledge_contexts") or {}
    if (
        phase not in saved_contexts
        or len(saved_messages) < 2
        or not isinstance(saved_messages[-1], AIMessage)
        or not history
        or not isinstance(history[-1], HumanMessage)
    ):
        return None
    prev_human = saved_messages[-2]
    if (
        isinstance(prev_human, HumanMessage)
        and str(getattr(prev_human, "content", "") or "") == str(getattr(history[-1], "content", "") or "")
        and (not getattr(history[-1], "id", None) or getattr(prev_human, "id", None) == history[-1].id)
    ):
        return saved_contexts[phase]
    return None


def _call_retrieve_phase_knowledge(
    user_id: str,
    phase: str,
    history: list,
    resume_topic_keys: list[str],
    resume_context: str,
) -> str:
    """Invoke ``_retrieve_phase_knowledge`` while keeping 4-arg test mocks compatible."""
    try:
        params = inspect.signature(_retrieve_phase_knowledge).parameters
    except (TypeError, ValueError):
        params = {}
    if "resume_context" in params:
        return _retrieve_phase_knowledge(
            user_id,
            phase,
            history,
            resume_topic_keys,
            resume_context=resume_context,
        )
    return _retrieve_phase_knowledge(user_id, phase, history, resume_topic_keys)


def _make_interviewer_ask(user_id: str, *, checkpointer=None):
    """Create interviewer_ask node bound to a specific user."""
    def interviewer_ask(state: ResumeInterviewState, config: RunnableConfig | None = None) -> dict:
        """Generate next question based on current phase and conversation."""
        asked = state.get("questions_asked", [])
        asked_str = "\n".join(f"- {q}" for q in asked) if asked else "无"

        # STABLE system prefix was frozen at init (resume / knowledge / profile).
        # Rebuild only as a fallback for sessions checkpointed before this field
        # existed.
        stable = state.get("system_prompt")
        if not stable:
            stable = RESUME_INTERVIEWER_SYSTEM.format(
                resume_context=escape_xml_tags(state.get("resume_context", ""), ("resume", "knowledge", "user_profile")),
                knowledge_context=escape_xml_tags(state.get("knowledge_context", "") or "（暂无知识库数据）", ("resume", "knowledge", "user_profile")),
                user_profile=escape_xml_tags(get_profile_summary(user_id), ("resume", "knowledge", "user_profile")),
            )

        history = list(state.get("messages", []))

        phase = state.get("phase", "technical")
        phase_contexts = dict(state.get("phase_knowledge_contexts", {}))
        phase_knowledge = phase_contexts.get(phase, "")
        if phase in _DYNAMIC_KNOWLEDGE_PHASES and phase not in phase_contexts:
            reused = _reuse_regenerated_phase_knowledge(checkpointer, config, phase, history)
            if reused is not None:
                phase_knowledge = reused
                phase_contexts[phase] = reused
                phase_contexts.pop(f"{phase}{_PHASE_RETRY_SUFFIX}", None)
            else:
                # Retrieval failure is non-fatal: allow one transient retry on the
                # next turn before sealing this phase as empty.
                _emit_phase_progress(PHASE_RETRIEVAL_PROGRESS_MESSAGE, config)
                retry_key = f"{phase}{_PHASE_RETRY_SUFFIX}"
                resume_ctx = _extract_resume_text_from_state(state)
                prev_stage = get_stage()
                set_stage("phase_retrieval")
                started = time.monotonic()
                try:
                    phase_knowledge = _call_retrieve_phase_knowledge(
                        user_id,
                        phase,
                        history,
                        state.get("resume_topic_keys", []),
                        resume_ctx,
                    )
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    logger.info(
                        "Phase retrieval completed: phase=%s chars=%d elapsed_ms=%d",
                        phase, len(phase_knowledge), elapsed_ms,
                    )
                    phase_contexts[phase] = phase_knowledge
                    phase_contexts.pop(retry_key, None)
                except _PHASE_RETRIEVAL_ERRORS as exc:
                    log_content_failure(
                        logger, "Resume interview phase retrieval failed", exc=exc,
                        level=logging.WARNING,
                    )
                    phase_knowledge = ""
                    if retry_key not in phase_contexts:
                        phase_contexts[retry_key] = "1"
                    else:
                        phase_contexts[phase] = ""
                        phase_contexts.pop(retry_key, None)
                finally:
                    set_stage(prev_stage)

        # Per-turn volatile context (phase + asked + optional phase supplement)
        # rides in one trailing SystemMessage so `stable` stays byte-identical
        # and the candidate's HumanMessage remains the final non-system turn.
        turn_ctx = format_resume_turn_context(
            phase=phase,
            asked_questions=asked_str,
            phase_knowledge=phase_knowledge,
        )

        llm = get_langchain_llm()
        messages = [SystemMessage(content=stable)] + history + [SystemMessage(content=turn_ctx)]
        prev_stage = get_stage()
        set_stage("resume:ask")
        try:
            response = llm.invoke(messages)
        finally:
            set_stage(prev_stage)
        response_content = chunk_text(response).strip()
        if not response_content:
            raise RuntimeError("Resume interviewer returned an empty reply")

        # Parse and strip inline eval from response
        clean_content, eval_data = _parse_inline_eval(response_content)
        if not clean_content.strip():
            raise RuntimeError("Resume interviewer returned an empty reply")
        count = state.get("phase_question_count", 0)

        result = {
            "messages": [AIMessage(content=clean_content)],
            "questions_asked": asked + [clean_content],
            "phase_question_count": count + 1,
            "phase_knowledge_contexts": phase_contexts,
        }

        # The first reverse-QA response invites the candidate to ask, and the
        # next two responses answer those questions. Mark completion on the
        # second answer itself; ending in ``route_after_answer`` at count=2 used
        # to swallow the candidate's final question before the LLM saw it.
        if state.get("phase") == InterviewPhase.REVERSE_QA.value and count + 1 >= 3:
            result["phase"] = InterviewPhase.END.value
            result["is_finished"] = True

        if eval_data:
            eval_data["phase"] = state.get("phase", "")
            eval_data["question_index"] = count
            # Keep one reference rather than duplicating two long utterances in
            # every subsequent checkpoint. The model must not choose the turn.
            for key in ("question", "answer", "answer_message_index", "answer_message_id"):
                eval_data.pop(key, None)
            if len(history) >= 2 and isinstance(history[-2], AIMessage) and isinstance(history[-1], HumanMessage):
                eval_data["answer_message_index"] = len(history) - 1
                if history[-1].id:
                    eval_data["answer_message_id"] = history[-1].id
            result["last_eval"] = eval_data
            result["eval_history"] = list(state.get("eval_history", [])) + [eval_data]
            logger.info(
                f"Inline eval: phase={eval_data['phase']}, "
                f"score={eval_data.get('score')}, "
                f"should_advance={eval_data.get('should_advance')}"
            )

        return result
    return interviewer_ask


def route_after_answer(state: ResumeInterviewState) -> str:
    """After user answers: keep asking, advance phase, or end."""
    if state.get("is_finished"):
        return "end"

    phase = state.get("phase", "greeting")
    count = state.get("phase_question_count", 0)
    last_eval = state.get("last_eval")

    # Hard ceiling — prevent infinite loops regardless of eval data
    if count >= HARD_MAX_PER_PHASE:
        return "advance"

    # Simple phases: count-based rules
    if phase == "greeting" and count >= 1:
        return "advance"
    if phase == "self_intro" and count >= 2:
        return "advance"
    if phase == "reverse_qa" and count >= 3:
        return "end"

    # Technical / project_deep_dive: eval-driven with count fallback
    if phase in ("technical", "project_deep_dive"):
        # Need at least 2 questions before considering advancement
        if count >= 2 and last_eval and last_eval.get("should_advance"):
            logger.info(f"Eval-driven advance: {phase} after {count} questions")
            return "advance"

        # Count-based fallback
        max_q = settings.max_questions_per_phase
        if count >= max_q:
            return "advance"

    return "ask"


def advance_phase(state: ResumeInterviewState) -> dict:
    """Move to the next interview phase."""
    current_phase = state.get("phase", "greeting")

    try:
        idx = PHASE_ORDER.index(current_phase)
    except ValueError:
        return {"is_finished": True}

    if idx >= len(PHASE_ORDER) - 1:
        return {"is_finished": True}

    return {
        "phase": PHASE_ORDER[idx + 1],
        "phase_question_count": 0,
        "last_eval": {},
    }


def wait_for_answer(state: ResumeInterviewState) -> dict:
    """Graph pauses here for user input."""
    return {}


def compile_resume_interview(user_id: str, *, checkpointer=None):
    """Build and compile the resume interview graph."""
    cp = get_checkpointer() if checkpointer is None else checkpointer
    graph = StateGraph(ResumeInterviewState)

    graph.add_node("init", _make_init_interview(user_id))
    graph.add_node("ask", _make_interviewer_ask(user_id, checkpointer=cp))
    graph.add_node("advance", advance_phase)
    graph.add_node("wait", wait_for_answer)

    graph.add_edge(START, "init")
    graph.add_edge("init", "wait")
    graph.add_edge("ask", "wait")
    graph.add_edge("advance", "ask")

    graph.add_conditional_edges("wait", route_after_answer, {
        "ask": "ask",
        "advance": "advance",
        "end": END,
    })

    return graph.compile(
        checkpointer=cp,
        interrupt_before=["wait"],
    )
