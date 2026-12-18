"""Knowledge training routes.

Two card-generation modes share persistence and SM-2 review:
- scattered (散落): ``POST /cards`` samples one user-selected topic;
- aggregated (聚合): ``/resume-index`` builds a resume-anchored index over all
  topics, and ``POST /resume-cards`` generates cards from it.
"""

import asyncio
import logging
import weakref

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.auth import get_current_user
from backend.config import settings
from backend.indexer import load_topics, is_topic_enabled, filter_enabled_topics
from backend.knowledge_training import (
    SUPPORTED_DEPTHS,
    SUPPORTED_MODES,
    build_llm_messages,
    normalize_training_cards,
    resolve_card_source_excerpt,
    sample_topic_sections,
    strip_leading_think,
    topic_availability,
)
from backend.prompts.knowledge_training import build_card_followup_prompt
from backend import resume_card_index as rci
from backend import resume_index_jobs
from backend.storage import resume_card_index as index_store
from backend.storage.knowledge_cards import (
    CARD_ORIGINS,
    FAMILIARITY_SCORE,
    append_card_followup,
    covered_section_keys,
    covered_section_keys_all,
    delete_all_cards,
    delete_card,
    delete_card_followup,
    delete_topic_cards,
    get_card,
    get_due_cards,
    list_cards,
    record_review,
    resume_point_stats,
    topic_due_counts,
    topic_saved_counts,
    upsert_cards,
)
from backend.utils.request_context import set_stage
from backend.utils.sse_helpers import sse_event, stream_llm_sse, streaming_response

router = APIRouter(prefix="/api/knowledge-training", tags=["knowledge-training"])
logger = logging.getLogger("uvicorn")
_followup_locks: weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock] = weakref.WeakValueDictionary()


def _get_followup_lock(user_id: str, card_id: str) -> asyncio.Lock:
    key = (user_id, card_id)
    lock = _followup_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _followup_locks[key] = lock
    return lock


class KnowledgeTrainingCardsRequest(BaseModel):
    topic: str
    count: int = Field(default=5, ge=1, le=10)
    mode: str = "random"
    depth: str = "understand"
    seed: str | None = None


class ResumeCardsRequest(BaseModel):
    count: int = Field(default=5, ge=1, le=10)
    depth: str = "understand"
    anchor_id: str | None = Field(default=None, max_length=40)
    point_id: str | None = Field(default=None, max_length=40)
    seed: str | None = Field(default=None, max_length=200)


class ReviewRequest(BaseModel):
    card_id: str
    familiarity: str


class CardFollowupRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=600)


@router.get("/availability")
async def get_availability(user_id: str = Depends(get_current_user)):
    avail = await asyncio.to_thread(topic_availability, user_id)
    due = await asyncio.to_thread(topic_due_counts, user_id)
    saved = await asyncio.to_thread(topic_saved_counts, user_id)
    for key, info in avail.get("topics", {}).items():
        info["due_count"] = due.get(key, 0)
        info["saved_count"] = saved.get(key, 0)
    return avail


def _check_origin(origin: str | None) -> None:
    if origin is not None and origin not in CARD_ORIGINS:
        raise HTTPException(400, "未知卡片来源")


def _enabled_topics_filter(user_id: str) -> set[str] | None:
    topics_map = load_topics(user_id)
    if topics_map or settings.user_topics_path(user_id).exists():
        return set(filter_enabled_topics(topics_map))
    return None


@router.get("/cards/saved")
async def get_saved_cards(
    topic: str | None = None,
    familiarity: str | None = None,
    depth: str | None = None,
    origin: str | None = None,
    user_id: str = Depends(get_current_user),
):
    _check_origin(origin)
    if depth is not None and depth not in SUPPORTED_DEPTHS:
        raise HTTPException(400, "未知训练深度")
    return await asyncio.to_thread(
        list_cards, user_id=user_id, topic=topic, familiarity=familiarity,
        depth=depth, origin=origin, limit=500,
    )


@router.get("/due")
async def get_due(
    topic: str | None = None,
    origin: str | None = None,
    user_id: str = Depends(get_current_user),
):
    _check_origin(origin)
    if topic is None:
        def _load_enabled_due():
            enabled_keys = _enabled_topics_filter(user_id)
            return get_due_cards(
                user_id=user_id, topic=None, topics=enabled_keys,
                origin=origin, limit=100,
            )

        cards = await asyncio.to_thread(_load_enabled_due)
    else:
        cards = await asyncio.to_thread(
            get_due_cards, user_id=user_id, topic=topic, origin=origin, limit=100,
        )
    return {"cards": cards, "total": len(cards)}


@router.post("/review")
async def submit_review(body: ReviewRequest, user_id: str = Depends(get_current_user)):
    if body.familiarity not in FAMILIARITY_SCORE:
        raise HTTPException(400, "未知熟悉度等级")
    card = await asyncio.to_thread(
        record_review, user_id=user_id, card_id=body.card_id, familiarity=body.familiarity
    )
    if card is None:
        raise HTTPException(404, "卡片不存在")
    return {"card": card}


@router.delete("/cards/{card_id}")
async def remove_card(card_id: str, user_id: str = Depends(get_current_user)):
    deleted = await asyncio.to_thread(delete_card, user_id=user_id, card_id=card_id)
    if not deleted:
        raise HTTPException(404, "卡片不存在")
    return {"deleted": True, "card_id": card_id}


@router.delete("/cards")
async def clear_cards(
    topic: str | None = None,
    origin: str | None = None,
    scope: str | None = None,
    user_id: str = Depends(get_current_user),
):
    """Explicit bulk deletion of saved cards (requires explicit topic, origin, or scope=all)."""
    _check_origin(origin)
    if scope == "all":
        count = await asyncio.to_thread(delete_all_cards, user_id=user_id)
        return {"deleted": count}
    if origin == "resume":
        count = await asyncio.to_thread(delete_all_cards, user_id=user_id, origin="resume")
        return {"deleted": count}
    if topic:
        count = await asyncio.to_thread(delete_topic_cards, user_id=user_id, topic=topic)
        return {"deleted": count}
    raise HTTPException(400, "请明确指定要清空的模块（topic）、来源（origin）或 scope=all")


@router.post("/cards/{card_id}/followup")
async def followup_card(
    card_id: str,
    body: CardFollowupRequest,
    user_id: str = Depends(get_current_user),
):
    question = body.question.strip()
    if not question:
        raise HTTPException(400, "请输入追问内容")
    existing = await asyncio.to_thread(get_card, user_id=user_id, card_id=card_id)
    if existing is None:
        raise HTTPException(404, "卡片不存在")

    async def _gen():
        set_stage("knowledge:followup")
        try:
            async with _get_followup_lock(user_id, card_id):
                card = await asyncio.to_thread(get_card, user_id=user_id, card_id=card_id)
                if card is None:
                    yield sse_event({"type": "error", "message": "卡片不存在或已被删除"})
                    yield sse_event({"type": "done", "terminal": "error"})
                    return
                excerpt = await asyncio.to_thread(resolve_card_source_excerpt, user_id, card)
                messages = build_card_followup_prompt(
                    title=card.get("title", ""),
                    depth=card.get("depth") or "understand",
                    question=card.get("question", ""),
                    knowledge=card.get("knowledge", ""),
                    example=card.get("example", ""),
                    answer=card.get("answer", ""),
                    mnemonic=card.get("mnemonic", ""),
                    source_excerpt=excerpt,
                    history=card.get("follow_ups") or [],
                    user_question=question,
                )
                raw = ""
                async for kind, value in stream_llm_sse(
                    messages, progress_prefix="助教思考中", stream_content=True,
                ):
                    if kind == "sse":
                        yield value
                    elif kind == "error":
                        return
                    else:
                        raw = value

                cleaned = strip_leading_think(raw).strip()
                if not cleaned:
                    yield sse_event({"type": "error", "message": "追问回复为空，请稍后重试。"})
                    yield sse_event({"type": "done", "terminal": "error"})
                    return

                saved = await asyncio.to_thread(
                    append_card_followup,
                    user_id=user_id,
                    card_id=card_id,
                    question=question,
                    answer=cleaned,
                )
                if saved is None:
                    yield sse_event({"type": "error", "message": "卡片已被删除，未能保存追问笔记"})
                    yield sse_event({"type": "done", "terminal": "error"})
                    return
                entry, updated_card = saved
                yield sse_event({"type": "complete", "data": {"followup": entry, "card": updated_card}})
                yield sse_event({"type": "done"})
        finally:
            set_stage("")

    return streaming_response(_gen())


@router.delete("/cards/{card_id}/followup/{followup_id}")
async def remove_card_followup(
    card_id: str,
    followup_id: str,
    user_id: str = Depends(get_current_user),
):
    updated_card, deleted = await asyncio.to_thread(
        delete_card_followup, user_id=user_id, card_id=card_id, followup_id=followup_id,
    )
    if updated_card is None:
        raise HTTPException(404, "卡片不存在")
    if not deleted:
        raise HTTPException(404, "追问笔记不存在")
    return {"card": updated_card}


@router.post("/cards")
async def generate_cards(
    body: KnowledgeTrainingCardsRequest,
    user_id: str = Depends(get_current_user),
):
    async def _gen():
        set_stage("knowledge:cards")
        try:
            if body.mode not in SUPPORTED_MODES:
                yield sse_event({"type": "error", "message": "当前版本仅支持随机知识点和高频考点模式"})
                return
            if body.depth not in SUPPORTED_DEPTHS:
                yield sse_event({"type": "error", "message": "未知训练深度"})
                return

            topics = load_topics(user_id)
            if body.topic not in topics:
                yield sse_event({"type": "error", "message": "模块不存在"})
                return
            if not is_topic_enabled(topics[body.topic]):
                yield sse_event({"type": "error", "message": "该知识领域当前未启用训练，请先在知识库中开启"})
                return

            yield sse_event({"type": "progress", "message": "正在抽取知识片段..."})
            try:
                # Steer sampling away from sections already turned into cards, so a new
                # round covers fresh knowledge rather than re-carding the same areas.
                covered = await asyncio.to_thread(
                    covered_section_keys, user_id, body.topic, depth=body.depth,
                )
                candidate_count = min(20, int(body.count * 1.5) + 3)
                sections, effective_seed = await asyncio.to_thread(
                    sample_topic_sections,
                    user_id,
                    body.topic,
                    candidate_count,
                    body.mode,
                    body.seed,
                    covered,
                )
            except Exception as exc:
                logger.error(
                    "Knowledge training section sampling failed (%s)", type(exc).__name__,
                )
                yield sse_event({"type": "error", "message": "知识片段暂时不可用，请稍后重试"})
                return

            if not sections:
                yield sse_event({
                    "type": "error",
                    "message": "该模块还没有可训练的知识片段，请先在知识库上传文件或生成基础知识。",
                })
                return

            topic_name = topics[body.topic].get("name", body.topic)
            messages = build_llm_messages(topic_name, body.depth, sections, body.count)
            raw = ""
            async for kind, value in stream_llm_sse(messages, progress_prefix="正在生成训练卡片"):
                if kind == "sse":
                    yield value
                elif kind == "error":
                    return
                else:
                    raw = value

            cards = normalize_training_cards(
                raw, topic=body.topic, sections=sections, depth=body.depth,
            )[:body.count]
            if not cards:
                yield sse_event({"type": "error", "message": "训练卡片解析失败，请稍后重试。"})
                return

            # Persist (exact dedup via PK) and return the stored rows so the client gets
            # each card's current familiarity / spaced-repetition state.
            stored = await asyncio.to_thread(upsert_cards, user_id, body.topic, body.depth, cards)
            if not stored:
                stored = cards

            for card in stored:
                yield sse_event({"type": "card", "data": card})

            result = {"cards": stored, "total": len(stored), "seed": effective_seed}
            yield sse_event({"type": "complete", "data": result})
            yield sse_event({"type": "done", "total": len(stored)})
        finally:
            set_stage("")

    return streaming_response(_gen())


# ── aggregated mode: resume-anchored index ─────────────────────────────────


def _resume_index_state(user_id: str) -> dict:
    """Index + build status + staleness, as one synchronous snapshot."""
    row = resume_index_jobs.reconcile_status(user_id, index_store.get_index_row(user_id))
    fingerprint = rci.resume_fingerprint(user_id)
    index = row["index"] if row else None
    stale = {"resume_changed": False, "knowledge_changed": False}
    if index:
        stale["resume_changed"] = fingerprint is None or fingerprint[1] != row["resume_sha256"]
        stale["knowledge_changed"] = rci.knowledge_signature(user_id) != row["kb_signature"]
        index = rci.prune_inactive_bindings(user_id, index)
    current = resume_index_jobs.current_job(user_id)
    if current is not None:
        status = index_store.BUILD_RUNNING
    else:
        status = row["build_status"] if row else index_store.BUILD_IDLE
    enabled_keys = _enabled_topics_filter(user_id)
    return {
        "resume": {"filename": fingerprint[0]} if fingerprint else None,
        "build": {
            "status": status,
            "kind": current.kind if current is not None else None,
            "error": (row or {}).get("build_error") or "",
            "started_at": (row or {}).get("build_started_at"),
        },
        "built_at": (row or {}).get("built_at"),
        "stale": stale,
        "index": rci.decorate_index(index, resume_point_stats(user_id, topics=enabled_keys)),
    }


@router.get("/resume-index")
async def get_resume_index(user_id: str = Depends(get_current_user)):
    return await asyncio.to_thread(_resume_index_state, user_id)


@router.post("/resume-index/build")
async def build_resume_index(user_id: str = Depends(get_current_user)):
    """Start (or attach to) the user's index build and stream its progress.

    The build is detached: disconnecting stops this stream, not the build.
    Calling again while a build runs re-attaches and replays its progress.
    """
    running = resume_index_jobs.current_job(user_id)
    if running is not None and running.kind != "build":
        raise HTTPException(409, "知识库缺口正在补写中，请等待补写完成后再重建索引")
    if running is None:
        if await asyncio.to_thread(rci.find_resume_pdf, user_id) is None:
            raise HTTPException(400, "还没有上传简历，请先上传 PDF 简历")
    try:
        job = await resume_index_jobs.start_build(user_id)
    except resume_index_jobs.ResumeIndexConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return streaming_response(_follow_job(job, "已开始构建简历知识索引…"))


def _follow_job(job, first_message: str):
    async def _gen():
        yield sse_event({"type": "progress", "message": first_message})
        async for event in job.follow():
            yield sse_event(event)
            if event.get("type") in {"complete", "error"}:
                break
        yield sse_event({"type": "done"})

    return _gen()


class SupplementRequest(BaseModel):
    point_ids: list[str] | None = Field(default=None, max_length=rci.MAX_POINTS)


@router.post("/resume-index/supplement")
async def supplement_resume_gaps(
    body: SupplementRequest | None = None,
    user_id: str = Depends(get_current_user),
):
    """AI-write notes for knowledge-base gaps into the 简历补充知识 topic and bind them.

    Same detached-job semantics and SSE shape as ``/resume-index/build``; if
    a supplement job is already running for the user this attaches to it instead.
    """
    point_ids = body.point_ids if body else None
    running = resume_index_jobs.current_job(user_id)
    if running is not None and running.kind != "supplement":
        raise HTTPException(409, "简历知识索引正在构建中，请等待构建完成后再补写缺口")
    if running is None:
        row = await asyncio.to_thread(index_store.get_index_row, user_id)
        row = await asyncio.to_thread(resume_index_jobs.reconcile_status, user_id, row)
        if not row or not row["index"]:
            raise HTTPException(400, "还没有简历知识索引，请先构建索引")
        live_keys = await asyncio.to_thread(rci.live_section_keys, user_id, row["index"])
        if not rci.select_gap_points(row["index"], point_ids, live_keys=live_keys):
            raise HTTPException(400, "没有需要补写的知识库缺口")
    try:
        job = await resume_index_jobs.start_supplement(user_id, point_ids)
    except resume_index_jobs.ResumeIndexConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return streaming_response(_follow_job(job, "已开始补写知识库缺口…"))


@router.post("/resume-cards")
async def generate_resume_cards(
    body: ResumeCardsRequest,
    user_id: str = Depends(get_current_user),
):
    async def _gen():
        set_stage("knowledge:resume_cards")
        try:
            if body.depth not in SUPPORTED_DEPTHS:
                yield sse_event({"type": "error", "message": "未知训练深度"})
                return
            row = await asyncio.to_thread(index_store.get_index_row, user_id)
            row = await asyncio.to_thread(resume_index_jobs.reconcile_status, user_id, row)
            index = row["index"] if row else None
            if not index:
                yield sse_event({"type": "error", "message": "还没有简历知识索引，请先上传简历并构建索引"})
                return

            yield sse_event({"type": "progress", "message": "正在按简历索引挑选知识点..."})
            stats = await asyncio.to_thread(resume_point_stats, user_id)
            covered = await asyncio.to_thread(covered_section_keys_all, user_id, depth=body.depth)
            names = await asyncio.to_thread(rci.topic_names, user_id)
            try:
                # Use one live source snapshot for legacy-key disambiguation,
                # planning and final section resolution. A second disk read here
                # could observe a different set of chunks and invalidate that proof.
                live_sections = await asyncio.to_thread(rci.collect_all_sections, user_id)
            except Exception as exc:
                logger.error("Resume card section loading failed (%s)", type(exc).__name__)
                yield sse_event({"type": "error", "message": "知识片段暂时不可用，请稍后重试"})
                return
            index, _ambiguous_bindings = rci.prepare_index_for_live_sections(index, live_sections)
            covered = rci.normalize_coverage_keys(covered, live_sections)
            live_keys = {rci.section_key(section) for section in live_sections}
            scoped_bindings = any(
                point.get("bindings")
                for anchor, point in rci.iter_points(index)
                if (body.anchor_id is None or anchor.get("id") == body.anchor_id)
                and (body.point_id is None or point.get("id") == body.point_id)
            )
            picks, effective_seed = rci.plan_batch(
                index, count=body.count, point_stats=stats, covered=covered,
                anchor_id=body.anchor_id, point_id=body.point_id, seed=body.seed,
                live_section_keys=live_keys,
            )
            if not picks:
                scope = "所选范围内" if body.anchor_id or body.point_id else "简历"
                if scoped_bindings:
                    yield sse_event({
                        "type": "error",
                        "message": f"{scope}索引绑定的知识库章节已变化或无法唯一识别，请重建简历索引",
                    })
                    return
                yield sse_event({
                    "type": "error",
                    "message": f"{scope}知识点还没有对应的知识库内容，请先补充知识库后重建索引",
                })
                return
            try:
                sections, owner = await asyncio.to_thread(
                    rci.resolve_batch_sections, user_id, picks, live_sections=live_sections,
                )
            except Exception as exc:
                logger.error("Resume card section loading failed (%s)", type(exc).__name__)
                yield sse_event({"type": "error", "message": "知识片段暂时不可用，请稍后重试"})
                return
            if not sections:
                yield sse_event({"type": "error", "message": "索引绑定的知识库章节已变化，请重建简历索引"})
                return

            messages = rci.build_card_messages(index, body.depth, sections, owner, body.count, names)
            raw = ""
            async for kind, value in stream_llm_sse(messages, progress_prefix="正在生成简历关联卡片"):
                if kind == "sse":
                    yield value
                elif kind == "error":
                    return
                else:
                    raw = value

            cards = normalize_training_cards(raw, topic="", sections=sections, depth=body.depth)
            cards = rci.attach_resume_links(cards, owner)[:body.count]
            if not cards:
                yield sse_event({"type": "error", "message": "训练卡片解析失败，请稍后重试。"})
                return

            stored = await asyncio.to_thread(upsert_cards, user_id, "", body.depth, cards)
            if not stored:
                stored = cards
            for card in stored:
                yield sse_event({"type": "card", "data": card})
            result = {
                "cards": stored,
                "total": len(stored),
                "seed": effective_seed,
                "points": [rci.resume_link_for(pick) for pick in picks],
            }
            yield sse_event({"type": "complete", "data": result})
            yield sse_event({"type": "done", "total": len(stored)})
        finally:
            set_stage("")

    return streaming_response(_gen())
