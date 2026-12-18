"""JD 定向备面服务."""
import asyncio
from backend.retrieval_identity import jd_identity, retrieval_identity
from backend.artifacts import JobPreview, EvaluationResult, QuestionArtifact, validate_questions
from backend.artifact_validation import validate_or_repair
from pydantic import TypeAdapter
import json
import logging
import re
from collections.abc import AsyncGenerator

from langchain_core.messages import HumanMessage, SystemMessage

from backend.config import settings
from backend.indexer import retrieve_resume_chunks, load_topics, filter_enabled_topics
from backend.graphs.rag_retrieval import retrieve_for_job_prep
from backend.llm_provider import get_langchain_llm
from backend.memory import get_profile_summary
from backend.utils.request_context import set_stage
from backend.utils.sse_helpers import iter_llm_stream, chunk_text
from backend.utils.safe_logging import log_content_failure
from backend.redis_cache import get_cache
from backend.prompts._common import escape_xml_tags
from backend.prompts.job_prep import (
    JOB_PREP_EVAL_SYSTEM,
    JOB_PREP_EVAL_USER,
    JOB_PREP_PREVIEW_SYSTEM,
    JOB_PREP_PREVIEW_USER,
    JOB_PREP_QUESTION_GEN_SYSTEM,
    JOB_PREP_QUESTION_GEN_USER,
)

logger = logging.getLogger("uvicorn")


_JD_KNOWLEDGE_TTL = 600  # preview and generation reuse; evaluation owns a snapshot
# Query budget only. Cache identity uses the FULL JD, never this excerpt.
_JD_QUERY_CHARS = 1500


def _match_topics_in_text(text: str, topics: dict) -> list[str]:
    """Topic keys whose name or key occurs in ``text``.

    Token-aware rather than a raw substring test: a bare ``in`` made "java" match
    inside "javascript", and could never match user-created topics whose key is a
    random hash (e.g. ``cb8f7fc8`` / "大厂题库"), so self-built knowledge bases
    were silently excluded. Returns [] on no match — callers decide whether a
    fallback is safe (it is for read-only retrieval, never for writeback).
    """
    lowered = text.lower()
    # Split on anything that isn't a word char or CJK so "Java/Spring" and
    # "Python、FastAPI" both tokenize; CJK names are matched by substring since
    # Chinese has no whitespace delimiters.
    tokens = set(re.split(r"[^0-9a-z一-鿿+#.]+", lowered)) - {""}

    matched = []
    for key, info in topics.items():
        name = str(info.get("name", key)).strip().lower()
        aliases = {a for a in (name, key.lower()) if a}
        for alias in aliases:
            hit = (
                alias in lowered if re.search(r"[一-鿿]", alias)  # CJK: substring
                else alias in tokens                              # ASCII: whole token
            )
            if hit:
                matched.append(key)
                break
    return matched


def _match_jd_topics(jd_text: str, user_id: str) -> list[str]:
    """Knowledge topics to retrieve from for a JD. Falls back to the first few
    topics on a miss so retrieval still has material to work with — safe here
    because this context is read-only (writeback uses a stricter matcher)."""
    topics = filter_enabled_topics(load_topics(user_id))
    if not topics:
        return []
    return _match_topics_in_text(jd_text, topics) or list(topics.keys())[:3]


def _jd_cache_key(jd_text: str, user_id: str) -> str:
    """Full JD identity plus knowledge/config revision for newly generated work."""
    topics = _match_jd_topics(jd_text, user_id)[:5]
    revision = retrieval_identity(user_id, topics)
    return f"jdknow:v2:{user_id}:{jd_identity(jd_text)}:{revision}"


def save_jd_rag_metrics(
    session_id: str, user_id: str, collected: list[dict],
) -> None:
    """Persist collected JD retrieval health so the RAG dashboard covers this path.

    Mirrors the drill's question_gen write (drill_pipeline). The topic column
    holds the joined matched topics — a JD session has no single one.

    **Must be called after the session row exists.** ``save_rag_metrics`` fences
    every write on ``EXISTS (SELECT 1 FROM sessions …)`` to keep orphan telemetry
    out of the table, and the JD flow deliberately creates that row only once
    question generation has succeeded. Retrieval therefore happens *before* the
    parent exists, so the metrics are collected during the stream (see
    ``_get_knowledge_for_jd``'s ``metrics_out``) and flushed here afterwards —
    writing them inline would silently drop every JD row.
    """
    from backend.storage.rag_metrics_store import save_rag_metrics

    for payload in collected:
        metrics = payload.get("metrics") or {}
        from_cache = bool(payload.get("from_cache") or metrics.get("from_cache"))
        try:
            saved = save_rag_metrics(
                session_id, user_id,
                ",".join(payload.get("topics") or []) or "jd_prep", "question_gen",
                relevance=metrics.get("relevance"),
                coverage=metrics.get("coverage"),
                diversity=metrics.get("diversity"),
                chunk_count=payload.get("chunk_count"),
                detail={
                    "chunk_details": metrics.get("chunk_details", []),
                    "from_cache": from_cache,
                    "dense_chunks": int(
                        payload.get("dense_chunks")
                        if payload.get("dense_chunks") is not None
                        else (metrics.get("dense_chunks") or 0)
                    ),
                    "sparse_chunks": int(
                        payload.get("sparse_chunks")
                        if payload.get("sparse_chunks") is not None
                        else (metrics.get("sparse_chunks") or 0)
                    ),
                    "sparse_only_chunks": int(
                        payload.get("sparse_only_chunks")
                        if payload.get("sparse_only_chunks") is not None
                        else (metrics.get("sparse_only_chunks") or 0)
                    ),
                    "sparse_status": payload.get("sparse_status") or metrics.get("sparse_status") or "off",
                    "sparse_failures": list(
                        payload.get("sparse_failures")
                        if payload.get("sparse_failures") is not None
                        else (metrics.get("sparse_failures") or [])
                    ),
                },
            )
        except Exception as exc:
            log_content_failure(
                logger, "Failed to persist JD RAG metrics", exc=exc,
                level=logging.WARNING, session_id=session_id,
            )
            continue
        if not saved:
            # A refused write means the parent row is missing — i.e. this was
            # called too early. Loud, because the symptom is otherwise invisible:
            # the dashboard just never shows the JD path.
            logger.warning(
                "JD RAG metrics rejected for session=%s: no matching sessions row",
                session_id,
            )


# Markers for the requirement-bearing part of a JD. A JD conventionally opens with
# company boilerplate (成立于 / 融资 / 团队氛围 / 福利) and closes with 岗位职责 +
# 任职要求, so a PREFIX slice is close to the least informative slice available.
_JD_SIGNAL_MARKERS = (
    "要求", "技能", "职责", "熟悉", "精通", "掌握", "经验", "了解",
    "负责", "加分", "优先", "岗位", "任职",
)


def _jd_signal_excerpt(jd_text: str, budget: int) -> str:
    """Up to ``budget`` chars of the JD's requirement-bearing text.

    Prefers lines carrying a requirement marker; falls back to the TAIL rather
    than the head, because that is where the tech stack lives when the JD arrives
    as one unstructured blob.
    """
    if budget <= 0:
        return ""
    lines = [line.strip() for line in jd_text.splitlines() if line.strip()]
    picked: list[str] = []
    used = 0
    for line in lines:
        if not any(marker in line for marker in _JD_SIGNAL_MARKERS):
            continue
        if used + len(line) + 1 > budget:
            break
        picked.append(line)
        used += len(line) + 1
    if picked:
        return " ".join(picked)
    return jd_text.strip()[-budget:]


def _jd_rerank_query(topics: list[str], jd_text: str) -> str:
    """Distilled query for the rerank stage.

    The dense fan-out searches with ``jd_text[:_JD_QUERY_CHARS]`` (1500 chars), but
    the reranker caps queries at ``MAX_QUERY_CHARS`` (512) and truncates — so
    handing it the raw prefix made the FINAL ranking authority judge on the first
    third of the JD, i.e. the company blurb rather than the tech-stack
    requirements. (Simply shortening the prefix does not help: the problem is
    *which* part, not how much.)

    Leads with the matched topics, which are already the JD's extracted signal
    (``_match_jd_topics`` matched them against the topic catalog), then spends the
    remaining budget on the requirement-bearing text. The cap is imported rather
    than copied so the two constants cannot drift apart again.
    """
    from backend.reranker import MAX_QUERY_CHARS

    head = " ".join(t for t in topics if t).strip()
    if not head:
        return _jd_signal_excerpt(jd_text, MAX_QUERY_CHARS)
    budget = MAX_QUERY_CHARS - len(head) - 1
    if budget <= 0:
        return head[:MAX_QUERY_CHARS]
    body = _jd_signal_excerpt(jd_text, budget)
    return f"{head} {body}".strip() if body else head


async def _get_knowledge_for_jd(
    jd_text: str,
    user_id: str,
    *,
    metrics_out: list[dict] | None = None,
    retrieval_out: list[dict] | None = None,
) -> str:
    """Retrieve knowledge base context for a JD via the shared RAG pipeline.

    Cached by user, full JD and knowledge/retrieval revision. New evaluations
    use the generation snapshot; legacy sessions retrieve their own excerpt.

    Retrieval itself now goes through ``retrieve_for_job_prep`` — the same
    fan-out → RRF fusion → semantic dedup → rerank path the topic drill uses.
    The previous version issued one fixed query per topic and concatenated the
    raw results, with no fusion, no dedup and no reranking.

    ``metrics_out`` (question-gen only) collects the retrieval-health metrics for
    the caller to persist once the session row exists — see
    :func:`save_jd_rag_metrics` for why this cannot be written inline.
    """
    try:
        matched = _match_jd_topics(jd_text, user_id)
        if not matched:
            return ""

        cache = get_cache()
        ck = await asyncio.to_thread(_jd_cache_key, jd_text, user_id)
        cached = await asyncio.to_thread(cache.get_json, ck)
        if cached is not None:
            # Entries hold {"context", "metrics"}; a bare string is a pre-upgrade
            # entry still inside its 10-minute TTL.
            if isinstance(cached, str):
                return cached
            context = cached.get("context", "")
            sparse_meta = {
                "dense_chunks": int(cached.get("dense_chunks") or 0),
                "sparse_chunks": int(cached.get("sparse_chunks") or 0),
                "sparse_only_chunks": int(cached.get("sparse_only_chunks") or 0),
                "sparse_status": cached.get("sparse_status") or "off",
                "sparse_failures": list(cached.get("sparse_failures") or []),
                "dense_index_not_ready": False,
                "from_cache": True,
            }
            if retrieval_out is not None:
                retrieval_out.append(sparse_meta)
            # The preview step warms this cache, so question-gen (the step that
            # carries metrics_out) normally short-circuits here — collect the
            # retrieval metrics from the cached run so the JD path still lands
            # on the RAG dashboard.
            if metrics_out is not None and cached.get("metrics"):
                metrics_out.append({
                    "topics": cached.get("topics") or matched[:5],
                    "metrics": {**cached["metrics"], **sparse_meta, "from_cache": True},
                    "chunk_count": cached.get("chunk_count"),
                    **sparse_meta,
                })
            return context

        # Query with the JD itself. The old code passed a fixed
        # "核心知识点 面试常见问题" string for every topic, so the JD only chose
        # WHICH index to hit and never influenced WHAT was retrieved — every JD
        # got the same generic chunks back.
        query = jd_text.strip()[:_JD_QUERY_CHARS]
        distilled_query = _jd_rerank_query(matched[:5], jd_text)
        chunks, stats = await retrieve_for_job_prep(
            matched[:5], user_id, [query], query, per_query_top_k=3, final_top_n=12,
            rerank_query=distilled_query,
            sparse_queries=[distilled_query] if distilled_query else None,
        )
        logger.info(
            "JD RAG: topics=%s fanout=%d dense=%d sparse=%d sparse_only=%d sparse_status=%s "
            "fused=%d final=%d reranker=%s",
            matched[:5], stats.queries, stats.dense_chunks, stats.sparse_chunks,
            stats.sparse_only_chunks, stats.sparse_status, stats.fused_chunks,
            stats.final_chunks, stats.reranker_status,
        )
        sparse_meta = {
            "dense_chunks": stats.dense_chunks,
            "sparse_chunks": stats.sparse_chunks,
            "sparse_only_chunks": stats.sparse_only_chunks,
            "sparse_status": stats.sparse_status,
            "sparse_failures": list(stats.sparse_failures),
            "dense_index_not_ready": bool(
                stats.dense_index_not_ready
                or any(code in {"index_not_ready", "index_busy"} for code in stats.failure_codes)
            ),
            "from_cache": False,
        }
        if retrieval_out is not None:
            retrieval_out.append(sparse_meta)
        if metrics_out is not None and stats.rag_metrics:
            metrics_out.append({
                "topics": matched[:5],
                "metrics": {**stats.rag_metrics, **sparse_meta, "from_cache": False},
                "chunk_count": stats.final_chunks,
                **sparse_meta,
            })
        if chunks:
            result = "\n\n---\n\n".join(chunks)
        else:
            result = ""
        payload = {
            "context": result,
            "metrics": stats.rag_metrics,
            "chunk_count": stats.final_chunks,
            "topics": matched[:5],
            "dense_chunks": stats.dense_chunks,
            "sparse_chunks": stats.sparse_chunks,
            "sparse_only_chunks": stats.sparse_only_chunks,
            "sparse_status": stats.sparse_status,
            "sparse_failures": list(stats.sparse_failures),
        }
        dense_degraded = bool(stats.failed_queries or stats.failure_codes or stats.dense_index_not_ready)
        sparse_degraded = stats.sparse_status == "degraded"
        reranker_degraded = stats.reranker_status == "degraded"
        dedup_degraded = bool(getattr(stats, "dedup_embedding_failures", 0) > 0)
        if (
            chunks
            and not dense_degraded
            and not sparse_degraded
            and not reranker_degraded
            and not dedup_degraded
            and ck == await asyncio.to_thread(_jd_cache_key, jd_text, user_id)
        ):
            await asyncio.to_thread(cache.set_json, ck, payload, _JD_KNOWLEDGE_TTL)
        return result
    except Exception as e:
        log_content_failure(logger, "Knowledge retrieval for JD prep failed", exc=e, level=logging.WARNING)
        return ""


def _has_resume(user_id: str) -> bool:
    resume_dir = settings.user_resume_path(user_id)
    return resume_dir.exists() and any(
        f.suffix.lower() == ".pdf" for f in resume_dir.iterdir() if f.is_file()
    )


def _get_resume_context(user_id: str, use_resume: bool) -> tuple[str, bool]:
    if not use_resume or not _has_resume(user_id):
        return "未启用简历联动", False

    try:
        resume_context = retrieve_resume_chunks(
            "候选人的项目经历、技术栈、AI/后端/工程化相关实践，以及最适合拿来面这个岗位的经历",
            user_id,
            top_k=6,
        )
    except Exception as exc:
        log_content_failure(logger, "Failed to load resume context for JD prep", exc=exc, level=logging.WARNING)
        return "简历检索失败，本次按无简历联动处理", False

    # An empty retrieval means the resume produced no usable text (scan-only PDF,
    # index not built, embedding failure). Reporting resume_used=True here is what
    # made the UI claim "简历联动已启用" while the prompt carried nothing, so the
    # model invented experience. Fail honestly instead.
    if not resume_context:
        logger.warning("Resume index returned no chunks for user=%s", user_id)
        return "简历内容为空或未能解析（可能是扫描件 PDF），本次按无简历联动处理", False

    return "\n\n---\n\n".join(resume_context), True


_ALLOWED_HARD_REQUIREMENT_STATUSES = frozenset({"met", "unmet", "unconfirmed"})


def _sanitize_job_label(val: object, *, default: str = "") -> str:
    """Collapse CR/LF and bound untrusted company/position labels to a single line."""
    if val is None or isinstance(val, bool):
        cleaned = ""
    else:
        cleaned = re.sub(r"[\r\n]+", " ", str(val)).strip()[:120]
    return cleaned or default


def _clean_str_list(items: object) -> list[str]:
    if not items:
        return []
    if isinstance(items, str):
        cleaned = items.strip()
        return [cleaned] if cleaned else []
    if not isinstance(items, (list, tuple)):
        return []
    result: list[str] = []
    for item in items:
        if item is None or isinstance(item, bool):
            continue
        cleaned = item.strip() if isinstance(item, str) else str(item).strip()
        if cleaned:
            result.append(cleaned)
    return result


def _normalize_hard_requirements(items: object) -> list[dict[str, str]]:
    if not items:
        return []
    if isinstance(items, str):
        cleaned = items.strip()
        return [{"requirement": cleaned, "status": "unconfirmed", "evidence": ""}] if cleaned else []
    if isinstance(items, dict):
        raw_items = [items]
    elif isinstance(items, (list, tuple)):
        raw_items = list(items)
    else:
        return []

    normalized: list[dict[str, str]] = []
    for item in raw_items:
        if isinstance(item, str):
            req = item.strip()
            if req:
                normalized.append({"requirement": req, "status": "unconfirmed", "evidence": ""})
            continue
        if not isinstance(item, dict):
            continue
        raw_req = (
            item.get("requirement")
            or item.get("name")
            or item.get("item")
            or item.get("text")
        )
        req = str(raw_req).strip() if raw_req is not None else ""
        if not req:
            continue
        raw_status = item.get("status")
        status = str(raw_status).strip().lower() if raw_status is not None else ""
        if status not in _ALLOWED_HARD_REQUIREMENT_STATUSES:
            status = "unconfirmed"
        raw_evidence = item.get("evidence")
        evidence = str(raw_evidence).strip() if raw_evidence is not None else ""
        normalized.append({
            "requirement": req,
            "status": status,
            "evidence": evidence,
        })
    return normalized


def _normalize_preview(
    data: dict,
    *,
    company: str | None,
    position: str | None,
    jd_text: str,
    resume_used: bool,
) -> dict:
    resume_alignment = data.get("resume_alignment")
    if not isinstance(resume_alignment, dict):
        resume_alignment = {}

    expression_gaps = _clean_str_list(resume_alignment.get("expression_gaps"))
    evidence_gaps = _clean_str_list(resume_alignment.get("evidence_gaps"))
    capability_gaps = _clean_str_list(resume_alignment.get("capability_gaps"))
    hard_requirements = _normalize_hard_requirements(resume_alignment.get("hard_requirements"))

    risk_gaps = _clean_str_list(resume_alignment.get("risk_gaps"))
    if not risk_gaps:
        risk_gaps = list(dict.fromkeys(expression_gaps + evidence_gaps + capability_gaps))

    preview = {
        "company": _sanitize_job_label(company) or _sanitize_job_label(data.get("company")),
        "position": _sanitize_job_label(position) or _sanitize_job_label(data.get("position")),
        "role_summary": (data.get("role_summary") or "").strip(),
        "focus_areas": data.get("focus_areas") or [],
        "likely_question_groups": data.get("likely_question_groups") or [],
        "resume_alignment": {
            "resume_used": resume_used,
            "fit_assessment": (resume_alignment.get("fit_assessment") or "").strip(),
            "matching_evidence": _clean_str_list(resume_alignment.get("matching_evidence")),
            "risk_gaps": risk_gaps,
            "expression_gaps": expression_gaps,
            "evidence_gaps": evidence_gaps,
            "capability_gaps": capability_gaps,
            "hard_requirements": hard_requirements,
            "recommended_stories": resume_alignment.get("recommended_stories") or [],
        },
        "prep_priorities": data.get("prep_priorities") or [],
        "question_blueprint": data.get("question_blueprint") or [],
        "jd_excerpt": jd_text.strip()[:1500],
        "jd_text": jd_text.strip(),
        "jd_identity": jd_identity(jd_text),
    }
    return preview



def _format_jd_retrieval_progress(info: dict) -> str:
    dense = int(info.get("dense_chunks") or 0)
    sparse = int(info.get("sparse_chunks") or 0)
    sparse_only = int(info.get("sparse_only_chunks") or 0)
    status = info.get("sparse_status") or "off"
    if info.get("dense_index_not_ready"):
        return "向量索引准备中，本次仅用关键词检索"
    parts = [f"向量 {dense} 条"]
    if status == "applied":
        parts.append(f"关键词 {sparse} 条")
        if sparse_only:
            parts.append(f"仅关键词 +{sparse_only}")
    elif status == "degraded":
        parts.append("关键词检索已降级")
    return f"已检索知识库（{' · '.join(parts)}）"


async def stream_generate_job_prep_preview(
    jd_text: str,
    user_id: str,
    *,
    company: str | None = None,
    position: str | None = None,
    use_resume: bool = True,
) -> AsyncGenerator[tuple[str, str | dict], None]:
    from backend.utils.sse_helpers import stream_llm_sse, sse_event

    try:
        set_stage("jd_prep:retrieve")
        resume_context, resume_used = await asyncio.to_thread(_get_resume_context, user_id, use_resume)
        retrieval_info: list[dict] = []
        knowledge_ctx = await _get_knowledge_for_jd(jd_text, user_id, retrieval_out=retrieval_info)
        if retrieval_info:
            info = retrieval_info[-1]
            yield ("sse", sse_event({
                "type": "progress",
                "message": _format_jd_retrieval_progress(info),
                **info,
            }))
        user_prompt = JOB_PREP_PREVIEW_USER.format(
            company=_sanitize_job_label(company, default="未提供"),
            position=_sanitize_job_label(position, default="未提供"),
            jd_text=escape_xml_tags(jd_text.strip(), ("jd", "resume", "knowledge", "user_profile")),
            user_profile=escape_xml_tags(get_profile_summary(user_id), ("jd", "resume", "knowledge", "user_profile")),
            resume_context=escape_xml_tags(resume_context, ("jd", "resume", "knowledge", "user_profile")),
            knowledge_context=escape_xml_tags(knowledge_ctx or "（暂无知识库数据）", ("jd", "resume", "knowledge", "user_profile")),
        )

        lc_messages = [
            SystemMessage(content=JOB_PREP_PREVIEW_SYSTEM),
            HumanMessage(content=user_prompt),
        ]

        set_stage("jd_prep:preview")
        raw = ""
        async for kind, value in stream_llm_sse(lc_messages, progress_prefix="正在分析 JD"):
            if kind == "sse":
                yield ("sse", value)
            elif kind == "error":
                return  # error SSE already forwarded
            else:
                raw = value

        if not raw.strip():
            # Reasoning model returned thinking only, no visible JSON (billed but empty).
            logger.error("JD prep preview returned empty content (reasoning budget exhausted?)")
            yield ("sse", sse_event({
                "type": "error",
                "message": "JD 分析失败：模型未返回正文（可能思考预算耗尽），请重试或降低该渠道的 reasoning_effort。",
            }))
            return

        set_stage("jd_prep:validate")
        try:
            artifact = await validate_or_repair(raw, lambda value: JobPreview.model_validate(value).model_dump(),
                                                JobPreview.model_json_schema(), llm=get_langchain_llm(), context=lc_messages)
            parsed = artifact.value
        except Exception as exc:
            log_content_failure(logger, "JD prep preview failed", exc=exc, content=raw)
            yield ("sse", sse_event({"type": "error", "message": "JD 分析失败，LLM 返回格式异常。请重试。"}))
            return

        preview = _normalize_preview(
            parsed, company=company, position=position,
            jd_text=jd_text, resume_used=resume_used,
        )
        preview["artifact_validation"] = {"repaired": artifact.repaired, "schema": "artifacts-v1"}
        yield ("result", preview)
    finally:
        set_stage("")


async def stream_generate_job_prep_questions(
    jd_text: str,
    preview: dict,
    user_id: str,
    *,
    use_resume: bool = True,
    metrics_out: list[dict] | None = None,
) -> AsyncGenerator[tuple[str, str | list], None]:
    from backend.utils.sse_helpers import stream_llm_sse, sse_event

    try:
        set_stage("jd_prep:retrieve")
        resume_context, _ = await asyncio.to_thread(_get_resume_context, user_id, use_resume)
        retrieval_info: list[dict] = []
        knowledge_ctx = await _get_knowledge_for_jd(
            jd_text, user_id, metrics_out=metrics_out, retrieval_out=retrieval_info,
        )
        if retrieval_info:
            info = retrieval_info[-1]
            yield ("sse", sse_event({
                "type": "progress",
                "message": _format_jd_retrieval_progress(info),
                **info,
            }))
        # Server-owned snapshot: never trust a browser-supplied knowledge snapshot.
        # Persist the exact generation context so evaluation survives cache expiry,
        # edits and restarts without silently judging against new references.
        preview["jd_identity"] = jd_identity(jd_text)
        preview["jd_text"] = jd_text.strip()
        preview["_knowledge_snapshot"] = {"version": 1, "jd_identity": jd_identity(jd_text), "context": knowledge_ctx}

        user_prompt = JOB_PREP_QUESTION_GEN_USER.format(
            preview_json=escape_xml_tags(
                json.dumps({key: value for key, value in preview.items() if not key.startswith("_")}, ensure_ascii=False, indent=2),
                ("preview", "jd", "resume", "knowledge", "user_profile"),
            ),
            company=_sanitize_job_label(preview.get("company"), default="未提供"),
            position=_sanitize_job_label(preview.get("position"), default="未提供"),
            jd_text=escape_xml_tags(jd_text.strip(), ("preview", "jd", "resume", "knowledge", "user_profile")),
            user_profile=escape_xml_tags(get_profile_summary(user_id), ("preview", "jd", "resume", "knowledge", "user_profile")),
            resume_context=escape_xml_tags(resume_context, ("preview", "jd", "resume", "knowledge", "user_profile")),
            knowledge_context=escape_xml_tags(knowledge_ctx or "（暂无知识库数据）", ("preview", "jd", "resume", "knowledge", "user_profile")),
        )

        lc_messages = [
            SystemMessage(content=JOB_PREP_QUESTION_GEN_SYSTEM),
            HumanMessage(content=user_prompt),
        ]

        set_stage("jd_prep:generate")
        raw = ""
        async for kind, value in stream_llm_sse(lc_messages, progress_prefix="正在生成训练题目"):
            if kind == "sse":
                yield ("sse", value)
            elif kind == "error":
                return  # error SSE already forwarded
            else:
                raw = value

        if not raw.strip():
            logger.error("JD prep question generation returned empty content (reasoning budget exhausted?)")
            yield ("sse", sse_event({
                "type": "error",
                "message": "JD 备面出题失败：模型未返回正文（可能思考预算耗尽），请重试或降低该渠道的 reasoning_effort。",
            }))
            return

        set_stage("jd_prep:validate")
        def validate_batch(value):
            if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
                raise ValueError("Questions must be an array of objects")
            return validate_questions([{**item, "id": index + 1} for index, item in enumerate(value)], minimum=4, maximum=8)
        try:
            artifact = await validate_or_repair(raw, validate_batch, TypeAdapter(list[QuestionArtifact]).json_schema(),
                                                llm=get_langchain_llm(), context=lc_messages)
            normalized = artifact.value
            preview["question_artifact_validation"] = {"repaired": artifact.repaired, "schema": "artifacts-v1"}
        except Exception as exc:
            log_content_failure(logger, "JD question artifact validation failed", exc=exc)
            yield ("sse", sse_event({"type": "error", "message": "JD 题组未通过完整性检查，请重试。"}))
            return
        yield ("result", normalized)
    finally:
        set_stage("")


async def stream_evaluate_job_prep_answers(
    questions: list[dict], answers: list[dict], preview: dict, user_id: str,
) -> AsyncGenerator[str, None]:
    """Stream SSE events while evaluating JD prep answers."""
    try:
        set_stage("jd_prep:evaluate")
        answer_map = {
            str(a["question_id"]): str(a.get("answer") or "")
            for a in answers
            if isinstance(a, dict) and a.get("question_id") is not None
        }
        answered_questions = [
            q for q in questions if answer_map.get(str(q["id"]), "").strip()
        ]

        yield f"data: {json.dumps({'type': 'eval_start', 'total': len(answered_questions)}, ensure_ascii=False)}\n\n"

        qa_lines = []
        for q in answered_questions:
            qid = q["id"]
            qa_lines.append(
                f"### Q{qid} | {q.get('category', '未分类')} | 难度 {q.get('difficulty', 3)}/5\n"
                f"**考察点**: {q.get('focus_area', '')}\n"
                f"**题目**: {q['question']}\n"
                f"**回答**: {answer_map[str(qid)]}"
            )

        jd_text = preview.get("jd_text") or preview.get("jd_excerpt", "")
        snapshot = preview.get("_knowledge_snapshot")
        if isinstance(snapshot, dict) and snapshot.get("version") == 1 and snapshot.get("jd_identity") == preview.get("jd_identity"):
            knowledge_ctx = snapshot.get("context", "")
        else:
            # Legacy sessions have only an excerpt and no frozen evidence; retrieve
            # under that excerpt's own identity rather than sharing a full-JD cache.
            knowledge_ctx = await _get_knowledge_for_jd(jd_text, user_id) if jd_text else ""
        from backend.assessment import finalize_assessment
        references = {str(q["id"]): knowledge_ctx for q in questions}
        user_prompt = JOB_PREP_EVAL_USER.format(
            company=_sanitize_job_label(preview.get("company"), default="未提供"),
            position=_sanitize_job_label(preview.get("position"), default="未提供"),
            preview_json=escape_xml_tags(
                json.dumps({key: value for key, value in preview.items() if not key.startswith("_")}, ensure_ascii=False, indent=2),
                ("preview", "qa_pairs", "knowledge"),
            ),
            qa_pairs=escape_xml_tags("\n\n".join(qa_lines) or "候选人未作答", ("preview", "qa_pairs", "knowledge")),
            knowledge_context=escape_xml_tags(knowledge_ctx or "（暂无知识库数据）", ("preview", "qa_pairs", "knowledge")),
        )

        llm = get_langchain_llm()
        lc_messages = [
            SystemMessage(content=JOB_PREP_EVAL_SYSTEM),
            HumanMessage(content=user_prompt),
        ]

        accumulated = ""
        chars_since_heartbeat = 0

        def _fallback_scores():
            return [
                {"question_id": q["id"], "score": None, "assessment": "评估失败"}
                for q in questions
            ]

        def _fallback_overall():
            return {
                "avg_score": None,
                "summary": "评估过程出错。",
                "new_weak_points": [],
                "new_strong_points": [],
                "dimension_scores": {},
            }

        try:
            async for kind, delta in iter_llm_stream(llm, lc_messages):
                if kind == "idle":
                    yield f"data: {json.dumps({'type': 'ping'})}\n\n"
                elif kind == "reasoning":
                    yield f"data: {json.dumps({'type': 'eval_progress', 'message': '正在分析评估中...（思考中）'}, ensure_ascii=False)}\n\n"
                elif kind == "token":
                    accumulated += delta
                    chars_since_heartbeat += len(delta)
                    if chars_since_heartbeat >= 200:
                        chars_since_heartbeat = 0
                        yield f"data: {json.dumps({'type': 'eval_progress', 'message': f'正在分析评估中... ({len(accumulated)} 字)'}, ensure_ascii=False)}\n\n"
        except Exception as e:
            log_content_failure(logger, "JD prep streaming evaluation failed", exc=e)
            yield f"data: {json.dumps({'type': 'eval_result', 'data': {'scores': _fallback_scores(), 'overall': _fallback_overall()}}, ensure_ascii=False)}\n\n"
            return

        set_stage("jd_prep:eval_validate")
        try:
            artifact = await validate_or_repair(accumulated, lambda value: EvaluationResult.model_validate(value).model_dump(),
                                                EvaluationResult.model_json_schema(), llm=llm, context=lc_messages)
            result = finalize_assessment(artifact.value, questions, answers, references)
            result["artifact_validation"] = {"repaired": artifact.repaired, "schema": "artifacts-v1"}
        except Exception as e:
            log_content_failure(logger, "JD prep evaluation parse failed", exc=e, content=accumulated)
            result = {"scores": _fallback_scores(), "overall": _fallback_overall()}

        yield f"data: {json.dumps({'type': 'eval_result', 'data': result}, ensure_ascii=False)}\n\n"
    finally:
        set_stage("")
