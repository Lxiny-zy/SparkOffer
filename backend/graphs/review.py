"""复盘系统：面试结束后生成复盘报告。"""
import json
import logging
from collections.abc import AsyncGenerator

from langchain_core.messages import SystemMessage, HumanMessage, AIMessage

from backend.llm_provider import get_langchain_llm
from backend.prompts._common import escape_xml_tags
from backend.prompts.reviewer import REVIEW_SYSTEM, REVIEW_USER_TEMPLATE
from backend.models import InterviewMode
from backend.utils.request_context import set_stage
from backend.utils.sse_helpers import chunk_text, iter_llm_stream
from backend.utils.safe_logging import log_content_failure

_logger = logging.getLogger("uvicorn")


def _build_review_messages(
    mode: InterviewMode,
    messages: list,
    scores: list[dict] | None = None,
    weak_points: list[str] | None = None,
    topic: str | None = None,
    eval_history: list[dict] | None = None,
) -> list:
    """Assemble the LLM messages for a review request.

    Shared by the sync (``generate_review``) and streaming (``stream_generate_review``)
    paths so the transcript + extra-context construction lives in one place.
    """
    # Build transcript from messages
    transcript_lines = []
    for msg in messages:
        if isinstance(msg, HumanMessage):
            transcript_lines.append(f"**候选人**: {msg.content}")
        elif isinstance(msg, AIMessage):
            transcript_lines.append(f"**面试官**: {msg.content}")
    transcript = "\n\n".join(transcript_lines)

    # Build extra context
    extra = ""
    if mode == InterviewMode.TOPIC_DRILL:
        if scores:
            score_summary = "\n".join(
                f"- Q: {s.get('question') if s.get('question') is not None else '?'} → "
                f"{s['score'] if s.get('score') is not None else '-'}/10 ({s.get('assessment') or ''})"
                for s in scores
            )
            extra += f"\n## 各题评分记录\n{score_summary}\n"
        if weak_points:
            extra += f"\n## 已识别的薄弱点\n{', '.join(weak_points)}\n"
        if topic:
            extra += f"\n## 训练领域: {topic}\n"

    # Resume mode: use inline eval history if available
    if mode == InterviewMode.RESUME and eval_history:
        eval_lines = []
        for e in eval_history:
            raw_score = e.get("score")
            score = raw_score if raw_score is not None else "-"
            brief = e.get("brief") or ""
            phase = e.get("phase") or ""
            eval_lines.append(f"- [{phase}] {score}/10 — {brief}")
        scored = [e["score"] for e in eval_history if isinstance(e.get("score"), (int, float))]
        avg = round(sum(scored) / len(scored), 1) if scored else None
        extra += "\n## 面试过程评分记录\n" + "\n".join(eval_lines) + "\n"
        if avg is not None:
            extra += f"\n平均分: {avg}/10\n"

    user_prompt = REVIEW_USER_TEMPLATE.format(
        mode=mode.value,
        transcript=escape_xml_tags(transcript, ("transcript",)),
        extra_context=escape_xml_tags(extra, ("transcript",)),
    )

    return [
        SystemMessage(content=REVIEW_SYSTEM),
        HumanMessage(content=user_prompt),
    ]


def generate_review(
    mode: InterviewMode,
    messages: list,
    scores: list[dict] | None = None,
    weak_points: list[str] | None = None,
    topic: str | None = None,
    eval_history: list[dict] | None = None,
) -> str:
    """Generate a structured review report from interview transcript."""
    set_stage("review:generate")
    try:
        lc_messages = _build_review_messages(
            mode, messages, scores, weak_points, topic, eval_history,
        )
        llm = get_langchain_llm()
        response = llm.invoke(lc_messages)
        return chunk_text(response)
    finally:
        set_stage("")


async def stream_generate_review(
    mode: InterviewMode,
    messages: list,
    scores: list[dict] | None = None,
    weak_points: list[str] | None = None,
    topic: str | None = None,
    eval_history: list[dict] | None = None,
) -> AsyncGenerator[str, None]:
    """Stream SSE heartbeats while generating review, yield final review text."""
    try:
        set_stage("review:generate")
        lc_messages = _build_review_messages(
            mode, messages, scores, weak_points, topic, eval_history,
        )

        llm = get_langchain_llm()

        review_text = ""
        chars_since_heartbeat = 0
        stream_error = False
        try:
            async for kind, delta in iter_llm_stream(llm, lc_messages):
                if kind == "idle":
                    yield f"data: {json.dumps({'type': 'ping'})}\n\n"
                elif kind == "reasoning":
                    # Thinking phase — keep the SSE stream alive (a reasoning model would
                    # otherwise sit byte-silent here until the proxy times out the connection).
                    yield f"data: {json.dumps({'type': 'eval_progress', 'message': '正在生成复盘报告...（思考中）'}, ensure_ascii=False)}\n\n"
                elif kind == "token":
                    review_text += delta
                    chars_since_heartbeat += len(delta)
                    if chars_since_heartbeat >= 200:
                        chars_since_heartbeat = 0
                        yield f"data: {json.dumps({'type': 'eval_progress', 'message': '正在生成复盘报告...'}, ensure_ascii=False)}\n\n"
        except Exception as e:
            log_content_failure(_logger, "Review streaming failed", exc=e)
            stream_error = True
            if not review_text:
                review_text = "复盘报告生成失败，请重试。"

        # Mid-stream drop with partial text → flag it so the front end can mark it incomplete.
        partial = stream_error and bool(review_text) and review_text != "复盘报告生成失败，请重试。"
        yield f"data: {json.dumps({'type': 'review_result', 'data': review_text, 'partial': partial}, ensure_ascii=False)}\n\n"
    finally:
        set_stage("")
