"""模式2: 专项强化训练 — 批量出题 + 批量评估（不再使用 LangGraph）."""
import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator

from langchain_core.messages import SystemMessage, HumanMessage

from backend.config import settings
from backend.llm_provider import get_langchain_llm
from backend.indexer import safe_retrieve_topic_context, load_topics
from backend.prompts._common import escape_xml_tags
from backend.prompts.interviewer import DRILL_BATCH_EVAL_SYSTEM, DRILL_BATCH_EVAL_USER
from backend.utils.request_context import set_stage
from backend.utils.sse_helpers import iter_llm_stream
from backend.utils.safe_logging import log_content_failure
from backend.artifacts import EvaluationResult
from backend.artifact_validation import validate_or_repair
from backend.assessment import finalize_assessment

_logger = logging.getLogger("uvicorn")
_LEADING_THINK_RE = re.compile(r"\A(?:\s*<think>[\s\S]*?</think>)+\s*", re.IGNORECASE)

def _get_topic_display(user_id: str) -> dict[str, str]:
    """Dynamic {key: display_name} from topics.json."""
    return {k: v["name"] for k, v in load_topics(user_id).items()}


def _parse_json_response(content: str) -> dict | list:
    """Extract JSON from an LLM response, tolerating reasoning models.

    Handles, in order: a ```json fence, a ``<think>...</think>`` preamble that some
    reasoning gateways stream *inline* in the content (instead of a separate
    reasoning field), and trailing prose after the JSON value (via ``raw_decode``).
    Raises ``json.JSONDecodeError`` when nothing parseable is found (incl. empty).
    """
    content = (content or "").strip()
    if not content:
        raise json.JSONDecodeError("Empty content", "", 0)

    # Strip an inline reasoning block. Closed <think>…</think> first; then an
    # unclosed leading <think> with no terminator (budget ran out mid-thought) —
    # keep from the first JSON bracket so a truncated-but-present JSON still parses.
    content = _LEADING_THINK_RE.sub("", content).strip()
    if content.lower().startswith("<think>"):
        brace = next((i for i, c in enumerate(content) if c in "{["), -1)
        content = content[brace:] if brace >= 0 else ""
        content = content.strip()

    # Try direct parse first
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass

    # Extract from markdown code block
    m = re.search(r"```(?:json)?\s*\n?([\s\S]*?)\n?```", content)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            pass

    # Find the first { or [ and decode just the JSON value, tolerating any trailing
    # prose. Try each bracket (a '{' can appear inside leaked reasoning text first).
    decoder = json.JSONDecoder()
    for i, c in enumerate(content):
        if c in "{[":
            try:
                obj, _end = decoder.raw_decode(content[i:])
                return obj
            except json.JSONDecodeError:
                continue

    raise json.JSONDecodeError("No valid JSON found", content, 0)


def _load_high_freq(topic: str, user_id: str) -> str:
    """Load high-frequency question bank for a topic."""
    filepath = settings.user_high_freq_path(user_id) / f"{topic}.md"
    if filepath.exists():
        return filepath.read_text(encoding="utf-8").strip()
    return ""


def _stamp_drill_point_topics(items: object, topic: str) -> list[dict]:
    """Deterministically bind every drill weak/strong point entry to the active drill topic."""
    if not isinstance(items, list):
        return []
    stamped: list[dict] = []
    for item in items:
        if isinstance(item, dict):
            raw_point = item.get("point")
            if isinstance(raw_point, str) and raw_point.strip():
                stamped.append({**item, "point": raw_point.strip(), "topic": topic})
        elif isinstance(item, str) and item.strip():
            stamped.append({"point": item.strip(), "topic": topic})
    return stamped


async def stream_evaluate_drill_answers(
    topic: str, questions: list[dict], answers: list[dict], user_id: str,
) -> AsyncGenerator[str, None]:
    """Stream SSE events while evaluating drill answers. Yields SSE lines."""
    set_stage("drill:evaluate")
    try:
        topic_display = _get_topic_display(user_id)
        topic_name = topic_display.get(topic, topic)
        answer_map = {str(a["question_id"]): a.get("answer", "") for a in answers if a.get("question_id") is not None}
        answered_questions = [q for q in questions if answer_map.get(str(q["id"]), "").strip()]

        yield f"data: {json.dumps({'type': 'eval_start', 'total': len(answered_questions)}, ensure_ascii=False)}\n\n"

        # Retrieve references for all answered questions concurrently on the loop
        # Bounded at 2 like rag_retrieval._EMBED_CONCURRENCY: an unbounded gather
        # of up to 10 retrievals trips the embedding API's per-key concurrency
        # throttle, stalling every request to its full timeout and degrading ALL
        # references to [] — the evaluation then silently runs without any.
        if answered_questions:
            _eval_retrieval_sem = asyncio.Semaphore(2)

            async def _bounded_retrieve(q: dict) -> list[str]:
                async with _eval_retrieval_sem:
                    return await safe_retrieve_topic_context(
                        topic, q["question"], user_id, top_k=2, build_if_missing=False,
                    )

            per_q_refs = await asyncio.gather(*[_bounded_retrieve(q) for q in answered_questions])
        else:
            per_q_refs = []

        qa_lines = []
        ref_lines = []
        references = {}
        for q, refs in zip(answered_questions, per_q_refs):
            qid = q["id"]
            answer = answer_map[str(qid)]
            references[str(qid)] = refs
            qa_lines.append(f"### Q{qid} (难度 {q.get('difficulty', '?')}/5)\n**题目**: {q['question']}\n**回答**: {answer}")
            if refs:
                ref_lines.append(f"### Q{qid} 参考\n" + "\n".join(refs))

        user_prompt = DRILL_BATCH_EVAL_USER.format(
            topic_name=topic_name,
            topic_key=topic,
            qa_pairs=escape_xml_tags("\n\n".join(qa_lines), ("qa_pairs", "references")),
            references=escape_xml_tags("\n\n".join(ref_lines), ("qa_pairs", "references")),
        )

        llm = get_langchain_llm()
        lc_messages = [
            SystemMessage(content=DRILL_BATCH_EVAL_SYSTEM),
            HumanMessage(content=user_prompt),
        ]

        accumulated = ""
        chars_since_heartbeat = 0
        try:
            async for kind, delta in iter_llm_stream(llm, lc_messages):
                if kind == "idle":
                    yield f"data: {json.dumps({'type': 'ping'})}\n\n"
                elif kind == "reasoning":
                    # Keep the stream alive during the model's thinking phase.
                    yield f"data: {json.dumps({'type': 'eval_progress', 'message': '正在分析评估中...（思考中）'}, ensure_ascii=False)}\n\n"
                elif kind == "token":
                    accumulated += delta
                    chars_since_heartbeat += len(delta)
                    if chars_since_heartbeat >= 200:
                        chars_since_heartbeat = 0
                        yield f"data: {json.dumps({'type': 'eval_progress', 'message': f'正在分析评估中... ({len(accumulated)} 字)'}, ensure_ascii=False)}\n\n"
        except Exception as e:
            log_content_failure(_logger, "Drill streaming evaluation failed", exc=e)
            yield f"data: {json.dumps({'type': 'eval_result', 'data': {'scores': [{'question_id': q['id'], 'score': None, 'assessment': '评估失败'} for q in questions], 'overall': {'avg_score': None, 'summary': '评估过程出错，请重试。', 'new_weak_points': [], 'new_strong_points': []}}}, ensure_ascii=False)}\n\n"
            return

        try:
            artifact = await validate_or_repair(accumulated, lambda value: EvaluationResult.model_validate(value).model_dump(),
                                                EvaluationResult.model_json_schema(), llm=llm, context=lc_messages)
            finalized = finalize_assessment(artifact.value, questions, answers, references)
            overall = dict(finalized.get("overall") or {})
            overall["new_weak_points"] = _stamp_drill_point_topics(overall.get("new_weak_points"), topic)
            overall["new_strong_points"] = _stamp_drill_point_topics(overall.get("new_strong_points"), topic)
            result = {
                **finalized,
                "overall": overall,
                "artifact_validation": {"repaired": artifact.repaired, "schema": "artifacts-v1"},
            }
        except Exception as e:
            log_content_failure(_logger, "Drill evaluation parse failed", exc=e, content=accumulated)
            # Empty visible content == the model spent its whole budget on reasoning
            # and emitted no answer. Surface the actionable cause instead of a generic
            # parse error (the channel's reasoning_effort is too high / max_tokens too low).
            summary = (
                "评估失败：模型未返回评估正文（可能思考预算耗尽）。请重试，或降低该评估渠道的 reasoning_effort / 提高 max_tokens。"
                if not accumulated.strip()
                else "评估结果解析失败，请重试。"
            )
            result = {
                "scores": [{"question_id": q["id"], "score": None, "assessment": "评估解析失败，请重试"} for q in questions],
                "overall": {"avg_score": None, "summary": summary, "new_weak_points": [], "new_strong_points": []},
            }

        yield f"data: {json.dumps({'type': 'eval_result', 'data': result}, ensure_ascii=False)}\n\n"
    finally:
        set_stage("")
