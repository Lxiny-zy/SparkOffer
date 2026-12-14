"""Drill question-generation pipeline — staged, timed, SSE-streamable.

Goal of this module: turn the single long async generator in
``interview.py:start_interview_stream`` into a sequence of named stages that
each emits ``pipeline_stage`` SSE events with their own duration. The frontend
uses those events to render a live timeline so we can see which stage is the
bottleneck before optimizing it.

Stage map:
    prepare   — load profile / SR / weak_points / topic context
    retrieve  — RAG knowledge-base chunks
    generate  — LLM streaming generation + incremental question emission
    validate  — validate and selectively repair once
    finalize  — persist session, emit ``done``

Final validation runs after difficulty calibration, before persisting the
questions. Degraded results remain usable but carry an explicit quality status.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncGenerator

from langchain_core.messages import HumanMessage, SystemMessage

from backend.graphs.topic_drill import (
    _get_topic_display, _load_high_freq, _parse_json_response,
)
from backend.graphs.rag_retrieval import RetrievalStats, retrieve_for_drill
from backend.graphs.seed_pool import draft_from_seed_pool, has_pool
from backend.graphs.validators import (
    DEFAULT_VALIDATORS, ValidationContext, ValidationResult,
)
from backend.indexer import load_topics, topic_index_exists
from backend.llm_provider import get_langchain_llm
from backend.config import settings
from backend.ai_config import get_retrieval_setting
from backend.live_store import drill_sessions, save_live
from backend.memory import get_profile_summary_for_drill, get_topic_context_for_drill, _load_profile
from backend.prompts._common import escape_xml_tags
from backend.prompts.interviewer import (
    DRILL_REPAIR_PROMPT,
    recent_drill_history_block,
    sized_drill_repair_prompt,
)
from backend.prompts.strategies import allocate_slots, render_strategy_block, difficulty_range_for_plan, SR_SLOT_CONFIRMATION
from backend.redis_cache import get_cache
from backend.spaced_repetition import get_due_reviews, init_sr_for_existing_points
from backend.storage.sessions import create_session, new_session_id
from backend.utils.request_context import set_stage, set_session_id
from backend.utils.sse_helpers import chunk_text, sse_event, iter_llm_stream, stream_awaitable_sse
from backend.utils.stream_parser import QuestionArrayStream
from backend.artifacts import QuestionBatch, validate_questions
from backend.artifact_validation import validate_or_repair
from backend.memory_evidence import active_weak_point

logger = logging.getLogger("uvicorn")


# ── Stage event helpers ──

STAGE_NAMES = ["prepare", "retrieve", "generate", "validate", "finalize"]

PIPELINE_HEARTBEAT_SECONDS = 5.0
VALIDATION_TIMEOUT_SECONDS = 180.0

# Frontend-facing display labels — keep in sync with PipelineTimeline.tsx
STAGE_LABELS = {
    "prepare": "准备上下文",
    "retrieve": "检索知识库",
    "generate": "AI 生成题目",
    "validate": "校验",
    "finalize": "最终验收与保存",
}


def _stage_event(stage: str, status: str, **extra) -> str:
    payload = {
        "type": "pipeline_stage",
        "stage": stage,
        "label": STAGE_LABELS.get(stage, stage),
        "status": status,
        "ts": time.time(),
        **extra,
    }
    return sse_event(payload)


# ── Pipeline ──


class DrillPipeline:
    """Run the drill-question generation flow as a sequence of timed stages.

    Each stage's start/end is reported via ``pipeline_stage`` SSE events with
    ``duration_ms``. Existing event types (``progress`` / ``question`` /
    ``done`` / ``error``) are kept verbatim so the frontend stays backward
    compatible.
    """

    def __init__(self, topic: str, user_id: str, mode: str = "topic_drill", *,
                 task_claim: tuple[str, str] | None = None, session_meta: dict | None = None, question_count: int = 10):
        self.topic = topic
        self.user_id = user_id
        self.mode = mode
        self.task_claim = task_claim
        self.session_meta = session_meta
        if question_count not in {5, 10, 15}:
            raise ValueError("Unsupported training size")
        self.question_count = question_count
        # Mutable state accumulated across stages.
        self.ctx: dict = {}
        self.questions: list[dict] = []
        self.session_id: str = new_session_id()

    async def run(self) -> AsyncGenerator[str, None]:
        set_session_id(self.session_id)
        try:
            for stage in STAGE_NAMES:
                t0 = time.perf_counter()
                # Bind the stage onto the request context so every log line, captured
                # error and LLM cost row emitted inside the stage carries it. The SSE
                # timeline already showed the user WHICH stage was slow; this makes the
                # same question answerable from the server side, which is the half that
                # matters when a stage fails in production.
                #
                # set_stage rather than the stage() context manager: holding a contextvar
                # token across a yield is a fragile shape — if a resumption ever happens
                # in a different context (a different task driving the generator), reset
                # raises "token created in a different Context". StreamingResponse
                # currently iterates within one task, so the CM would work today; a plain
                # set has no token to invalidate and so does not depend on that detail.
                # The loop overwrites it per stage and clears it on exit.
                set_stage(stage)
                yield _stage_event(stage, "start")
                try:
                    handler = getattr(self, f"_stage_{stage}")
                    async for event in handler():
                        yield event
                except asyncio.CancelledError:
                    duration_ms = (time.perf_counter() - t0) * 1000.0
                    logger.warning(
                        "DrillPipeline client disconnected during stage=%s after %.0fms",
                        stage, duration_ms,
                    )
                    raise
                except Exception as exc:
                    duration_ms = (time.perf_counter() - t0) * 1000.0
                    logger.exception(
                        "DrillPipeline stage=%s failed (%s)", stage, type(exc).__name__,
                    )
                    yield _stage_event(
                        stage, "error", duration_ms=duration_ms, detail="stage failed",
                    )
                    yield sse_event({
                        "type": "error",
                        "message": f"{STAGE_LABELS.get(stage, stage)}失败，请稍后重试",
                    })
                    return
                duration_ms = (time.perf_counter() - t0) * 1000.0
                extra = {}
                if stage == "retrieve":
                    extra = self._rag_metrics_payload()
                yield _stage_event(stage, "ok", duration_ms=duration_ms, detail=self._stage_detail(stage), **extra)
        finally:
            # Always clear stage on completion, error return, or client disconnect.
            set_stage("")

    # ── stage_detail: short string summarizing what the stage produced ──

    def _stage_detail(self, stage: str) -> str:
        if stage == "prepare":
            wps = self.ctx.get("all_weak", [])
            due = self.ctx.get("due_points", [])
            plan = self.ctx.get("plan")
            if plan is not None:
                counts = plan.counts
                parts = [f"{k}={v}" for k, v in counts.items()]
                return f"{len(wps)} WP · {len(due)} 到期 · 槽位 {' '.join(parts)}"
            return f"{len(wps)} 个薄弱点 · {len(due)} 个到期复习"
        if stage == "retrieve":
            if self.ctx.get("index_not_ready"):
                return "索引重建中 · 本轮无知识库上下文（后台已排队）"
            n = self.ctx.get("knowledge_chunks", 0)
            queries = self.ctx.get("retrieval_queries", 0)
            if self.ctx.get("knowledge_cache_hit"):
                # Checked before the stats branch on purpose: a cache hit now
                # carries rehydrated stats, but the retrieval counters in them
                # describe the ORIGINAL run, so rendering them as this round's
                # fan-out would be misleading. Say where the numbers came from.
                stats = self.ctx.get("retrieval_stats")
                cached_seg = " · 指标沿用缓存那次检索" if stats is not None else ""
                return f"缓存命中 · {n} 个片段 (跳过 RAG){cached_seg}"
            stats = self.ctx.get("retrieval_stats")
            if stats is not None:
                rerank_seg = {
                    "applied": " · 重排已生效",
                    "degraded": " · 重排已降级",
                    "off": " · 重排 未启用",
                }.get(stats.reranker_status, "")
                sparse_seg = ""
                if stats.sparse_status == "applied":
                    sparse_seg = (
                        f" · 稠密 {stats.dense_chunks} + 关键词 {stats.sparse_chunks}"
                        f" (仅关键词 +{stats.sparse_only_chunks})"
                    )
                elif stats.sparse_status == "degraded":
                    codes = ",".join(stats.sparse_failures) or "degraded"
                    sparse_seg = f" · 关键词检索已降级({codes})"
                elif stats.sparse_status == "empty":
                    sparse_seg = f" · 稠密 {stats.dense_chunks} + 关键词 0"
                notice = ""
                if self.ctx.get("dense_index_not_ready") or stats.dense_index_not_ready:
                    notice = " · 向量索引准备中，本次仅用关键词检索"
                return (
                    f"{queries} 路检索 · {stats.raw_chunks}→{stats.fused_chunks}→{n} 片段 · "
                    f"缓存 {stats.embed_cache_hits}/{stats.embed_cache_hits + stats.embed_cache_misses}"
                    f"{sparse_seg}{rerank_seg}{notice}"
                )
            return f"{queries} 次检索 · {n} 个去重后片段"
        if stage == "generate":
            seed = self.ctx.get("seed_count", 0)
            rep = self.ctx.get("context_report")
            ctx_seg = ""
            if rep:
                ctx_seg = f" · ctx {rep['used']}/{rep['budget']} tok"
                if rep.get("truncated"):
                    ctx_seg += f"（截断 {','.join(rep['truncated'])}）"
            if seed:
                return f"生成 {len(self.questions)} 题（{seed} 种子 + {len(self.questions) - seed} LLM）{ctx_seg}"
            return f"生成 {len(self.questions)} 题{ctx_seg}"
        if stage == "validate":
            summaries = self.ctx.get("validator_summary") or []
            outcome = self.ctx.get("repair_outcome")
            if outcome:
                return f"{outcome} · {' / '.join(summaries)[:80]}"
            return " / ".join(summaries) or "无校验项"
        if stage == "finalize":
            cal = self.ctx.get("difficulty_calibrated")
            quality = self.ctx.get("final_validation", {}).get("status")
            quality_label = {
                "passed": "校验通过", "degraded": "部分校验未通过",
                "not_applicable": "冷启动未启用个性化校验",
            }.get(quality, "")
            if cal:
                return f"{quality_label} · 难度校准 {cal[0]}/{cal[1]}"
            return quality_label or f"session={self.session_id}"
        return ""

    # ── Stage 1: prepare ──

    async def _stage_prepare(self) -> AsyncGenerator[str, None]:
        # Mostly disk + memory reads, EXCEPT get_topic_context_for_drill, which
        # runs a semantic memory search (an embedding API round-trip) under the
        # hood. That sync network call must be offloaded — calling it inline here
        # would block the event loop for the whole round-trip (no SSE heartbeats
        # could flush meanwhile).
        await asyncio.to_thread(init_sr_for_existing_points, self.user_id)
        topic_display = _get_topic_display(self.user_id)
        topic_name = topic_display.get(self.topic, self.topic)

        drill_ctx = await asyncio.to_thread(get_topic_context_for_drill, self.topic, self.user_id)

        due_reviews = get_due_reviews(self.user_id, self.topic)
        due_points = [wp["point"] for wp in due_reviews[:5]]

        all_weak = list(drill_ctx["weak_points"])
        for dp in due_points:
            if dp not in all_weak:
                all_weak.insert(0, dp)
        target = (self.session_meta or {}).get("practice_target")
        if target:
            all_weak = [target["point"]]
            due_points = [target["point"]]

        # Phase 7b: detect cold start so _stage_generate can use a shorter
        # diagnostic prompt and skip personalization injection.
        is_cold_start = (
            not all_weak
            and drill_ctx.get("mastery_score", 0) <= 0
            and not drill_ctx.get("past_insights")
        )

        # Phase 2: build the slot plan from per-WP mastery — but skip it on
        # cold-start. Without weak_points the plan is empty and the validator
        # would flag every question as not covering any WP, triggering pointless
        # repair churn.
        plan = None
        if not is_cold_start:
            profile = _load_profile(self.user_id)
            active_wp_dicts = [
                wp for wp in profile.get("weak_points", [])
                if active_weak_point(wp) and wp.get("topic") == self.topic
            ]
            if target:
                active_wp_dicts = [wp for wp in active_wp_dicts if wp.get("id") == target["weak_point_id"]]
            plan = allocate_slots(active_wp_dicts, due_points=set(due_points), total_slots=self.question_count)

        self.ctx = {
            "topic_name": topic_name,
            "drill_ctx": drill_ctx,
            "due_points": due_points,
            "all_weak": all_weak,
            "plan": plan,
            "is_cold_start": is_cold_start,
        }
        # Keep the legacy "progress" string event so old clients still display
        # something sensible during transition.
        yield sse_event({"type": "progress", "message": "正在准备知识库..."})

    # ── Stage 2: retrieve ──

    async def _stage_retrieve(self) -> AsyncGenerator[str, None]:
        yield sse_event({"type": "progress", "message": "正在检索知识库..."})

        all_weak = self.ctx.get("all_weak", [])
        topic_name = self.ctx["topic_name"]
        fallback_query = self._fallback_query(topic_name)

        # Phase 7a: cache the assembled knowledge_ctx by (topic, weak_points)
        # tuple. Saves the entire RAG hop on repeat training sessions with the
        # same active weak_points (common during a single sitting).
        cache = get_cache()
        cache_key = await asyncio.to_thread(self._knowledge_cache_key, all_weak)
        cached_payload = await asyncio.to_thread(cache.get_json, cache_key)
        if cached_payload and isinstance(cached_payload, dict):
            self.ctx["knowledge_ctx"] = cached_payload.get("knowledge_ctx", "")
            self.ctx["knowledge_chunks"] = cached_payload.get("chunks", 0)
            self.ctx["retrieval_queries"] = cached_payload.get("queries", 0)
            # Rehydrate the retrieval metrics from the cached run. Without this the
            # RAG dashboard only ever sees the FIRST drill per (topic, weak-point
            # set) — and since that set changes only after an evaluation updates
            # the profile, every later drill in a sitting hits this branch, so the
            # dashboard both under-samples and samples only cold-cache runs.
            # These chunks really did feed this session's prompt, so the row is
            # honest; `from_cache` in the detail says where the numbers came from.
            self.ctx["retrieval_stats"] = self._stats_from_cache(cached_payload)
            self.ctx["knowledge_cache_hit"] = True
            return

        try:
            # Hard end-to-end budget for the whole RAG hop (retrieve + dedup +
            # rerank). This sits on the SSE question-gen path, so cap it well
            # below the worst-case sum of per-stage timeouts and degrade to empty
            # context on overrun rather than making the user wait minutes.
            chunks, stats = await asyncio.wait_for(
                retrieve_for_drill(
                    topic=self.topic,
                    user_id=self.user_id,
                    weak_points=all_weak,
                    fallback_query=fallback_query,
                ),
                timeout=get_retrieval_setting("end_to_end_timeout"),
            )
        except asyncio.TimeoutError:
            logger.warning("Phase 3 RAG exceeded its end-to-end budget; continuing with empty context")
            chunks, stats = [], None
        except Exception as exc:
            logger.warning("Phase 3 RAG failed (%s); falling back to empty context", exc)
            chunks, stats = [], None

        # Preserve all retrieved evidence. The provider validates the complete
        # request against the selected model; no per-field truncation here.
        knowledge_ctx = "\n\n---\n\n".join(chunks)
        self.ctx["knowledge_ctx"] = knowledge_ctx
        self.ctx["knowledge_chunks"] = len(chunks)
        self.ctx["retrieval_queries"] = stats.queries if stats else 0
        self.ctx["retrieval_stats"] = stats
        self.ctx["knowledge_cache_hit"] = False
        # Empty result + no built index = the retrieve path hit IndexNotReady and
        # scheduled a background rebuild. Flag it so the timeline shows 「索引重建中」
        # rather than a silent empty retrieval; cleared implicitly once built.
        dense_not_ready = bool(
            stats and (
                stats.dense_index_not_ready
                or any(code in {"index_not_ready", "index_busy"} for code in stats.failure_codes)
            )
        )
        if not chunks and (
            dense_not_ready
            or not await asyncio.to_thread(topic_index_exists, self.topic, self.user_id)
        ):
            self.ctx["index_not_ready"] = True
        elif dense_not_ready:
            self.ctx["dense_index_not_ready"] = True

        # Cache TTL 1h — long enough to span a multi-drill sitting but short
        # enough that knowledge-base edits propagate the same day. Only cache
        # healthy, non-empty results: transient dense/sparse degradations must
        # not poison repeat drills for the next hour.
        dense_degraded = bool(stats and (stats.failed_queries or stats.failure_codes or dense_not_ready))
        sparse_degraded = bool(stats and stats.sparse_status == "degraded")
        reranker_degraded = bool(stats and stats.reranker_status == "degraded")
        dedup_degraded = bool(stats and getattr(stats, "dedup_embedding_failures", 0) > 0)
        if (
            chunks
            and stats is not None
            and not dense_degraded
            and not sparse_degraded
            and not reranker_degraded
            and not dedup_degraded
            and cache_key == await asyncio.to_thread(self._knowledge_cache_key, all_weak)
        ):
            await asyncio.to_thread(cache.set_json, cache_key, {
                "knowledge_ctx": knowledge_ctx,
                "chunks": len(chunks),
                "queries": stats.queries,
                # Carried so a cache hit can still report retrieval health — see
                # the rehydration branch above. Mirrors what the JD path caches.
                "rag_metrics": stats.rag_metrics,
                "reranker_status": stats.reranker_status,
                "dense_chunks": stats.dense_chunks,
                "sparse_chunks": stats.sparse_chunks,
                "sparse_only_chunks": stats.sparse_only_chunks,
                "sparse_status": stats.sparse_status,
                "sparse_failures": list(stats.sparse_failures),
            }, 3600)

    def _stats_from_cache(self, payload: dict) -> RetrievalStats | None:
        """Rebuild the reportable slice of RetrievalStats from a cached payload.

        Only the fields the metrics writer and the timeline actually read are
        restored; per-query diagnostics (failure codes, stage latencies) describe
        a retrieval that did not run this time and are deliberately left empty.
        Returns None for pre-upgrade entries written before ``rag_metrics`` was
        cached, so those simply behave as before rather than logging a fake row.
        """
        metrics = payload.get("rag_metrics")
        if not metrics:
            return None
        chunks = int(payload.get("chunks") or 0)
        return RetrievalStats(
            queries=int(payload.get("queries") or 0),
            raw_chunks=chunks,
            fused_chunks=chunks,
            final_chunks=chunks,
            embed_cache_hits=0,
            embed_cache_misses=0,
            reranker_status=payload.get("reranker_status", "off"),
            rag_metrics={**metrics, "from_cache": True},
            dense_chunks=int(payload.get("dense_chunks") or 0),
            sparse_chunks=int(payload.get("sparse_chunks") or 0),
            sparse_only_chunks=int(payload.get("sparse_only_chunks") or 0),
            sparse_status=payload.get("sparse_status") or "off",
            sparse_failures=list(payload.get("sparse_failures") or []),
        )

    def _knowledge_cache_key(self, weak_points: list[str]) -> str:
        import hashlib
        from backend.retrieval_identity import retrieval_identity
        wps_sig = "|".join(sorted(weak_points[:5]))
        revision = retrieval_identity(self.user_id, [self.topic])
        digest = hashlib.sha256(f"{self.topic}|{self.user_id}|{wps_sig}|{revision}".encode("utf-8")).hexdigest()[:24]
        return f"drill:knowledge_ctx:{digest}"

    def _fallback_query(self, topic_name: str) -> str:
        """Build the exploration-style query when weak_points is sparse.

        Phase 3 still uses the generic phrasing as a fallback. Phase 3's
        offline sub-topic JSON (data/topic_subtopics.json) is read on demand;
        when present, we pick 3 random sub-topics instead of the hard-coded
        phrase to inject more semantic surface area.
        """
        try:
            import json
            from backend.config import settings
            sub_path = settings.base_dir / "data" / "topic_subtopics.json"
            if sub_path.exists():
                data = json.loads(sub_path.read_text(encoding="utf-8"))
                sub_topics = data.get(self.topic) or []
                if sub_topics:
                    return " ".join(sub_topics[:3])
        except Exception:
            pass
        return f"{topic_name} 核心知识点 面试常见问题"

    def _rag_metrics_payload(self) -> dict:
        """Build optional rag_metrics + sparse composition for the SSE pipeline_stage event."""
        stats = self.ctx.get("retrieval_stats")
        dense_not_ready = bool(
            self.ctx.get("dense_index_not_ready")
            or self.ctx.get("index_not_ready")
            or (stats and stats.dense_index_not_ready)
        )
        if stats is None:
            return {"dense_index_not_ready": True} if dense_not_ready else {}
        sparse_fields = {
            "dense_chunks": stats.dense_chunks,
            "sparse_chunks": stats.sparse_chunks,
            "sparse_only_chunks": stats.sparse_only_chunks,
            "sparse_status": stats.sparse_status,
            "sparse_failures": list(stats.sparse_failures),
            "dense_index_not_ready": dense_not_ready,
        }
        payload: dict = dict(sparse_fields)
        if stats.rag_metrics is not None:
            m = stats.rag_metrics
            payload["rag_metrics"] = {
                "relevance": m.get("relevance"),
                "coverage": m.get("coverage"),
                "diversity": m.get("diversity"),
                "chunk_details": m.get("chunk_details", []),
                "from_cache": bool(m.get("from_cache")),
                **sparse_fields,
            }
        return payload

    def _rag_quality_hint(self) -> str:
        """Tell the LLM how much to lean on knowledge_context this round.

        Hints align the model's behavior with the actual retrieval outcome:
        - 0 chunks  → don't pretend a reference exists
        - <3 chunks → use sparingly, don't quote
        - ≥3 chunks → ok to anchor depth but never copy verbatim
        """
        chunks = self.ctx.get("knowledge_chunks", 0)
        if not self.ctx.get("knowledge_ctx") or chunks == 0:
            return (
                "注意：本次知识库未召回任何相关内容。"
                "请凭你的领域常识自主出题，**不要**在题目里引用知识库、"
                "也不要使用「参考资料中提到」这类措辞。"
            )
        if chunks < 3:
            return (
                f"提示：知识库召回稀疏（仅 {chunks} 段），仅供辅助判断深度。"
                "可适当超出召回内容出题，但不要把这几段当作题面来源。"
            )
        return (
            f"知识库已召回 {chunks} 段相关内容，可用于把握技术深度边界。"
            "出题角度仍需独立设计，禁止照搬原文。"
        )

    # ── Stage 3: generate ──

    async def _stage_generate(self) -> AsyncGenerator[str, None]:
        yield sse_event({"type": "progress", "message": "AI 正在生成题目..."})

        # Phase 7b: cold-start uses a dedicated 1.5k-char diagnostic prompt
        # instead of the 5k-char personalized one. The personalized prompt
        # provides little value when every field is "暂无".
        if self.ctx.get("is_cold_start"):
            async for ev in self._generate_cold_start():
                yield ev
            return

        drill_ctx = self.ctx["drill_ctx"]
        all_weak = self.ctx["all_weak"]
        due_points = self.ctx["due_points"]
        topic_name = self.ctx["topic_name"]
        plan = self.ctx.get("plan")

        # Phase 7c: if the topic has a seed pool, draft up to 6 questions
        # from it (matched against active weak_points) and only ask the LLM
        # for the remaining slots. Falls back to all-LLM when no pool exists.
        seed_questions: list[dict] = []
        if not (self.session_meta or {}).get("practice_target") and has_pool(self.topic):
            recent = drill_ctx.get("recent_questions", [])
            seed_questions = draft_from_seed_pool(
                self.topic, all_weak, n=min(6, self.question_count - 2), avoid_recent=recent,
            )
        n_from_llm = max(2, self.question_count - len(seed_questions))
        self.ctx["seed_count"] = len(seed_questions)

        # Phase 7c: emit seed questions up-front so the user sees instant
        # progress while the LLM still has to generate the remainder.
        # Force contiguous integer ids (1..len) — seed-pool rows carry string
        # ids like "py-gil-01", which must not leak to the client/persistence
        # (they break numeric assumptions and the LLM-question id offset below).
        if seed_questions:
            for i, q in enumerate(seed_questions):
                q["id"] = i + 1
                yield sse_event({"type": "question", "data": q})

        past_insights_text = "\n".join(
            f"- {ins}" for ins in drill_ctx.get("past_insights", [])
        ) or "暂无历史数据"
        high_freq = _load_high_freq(self.topic, self.user_id)

        weak_lines: list[str] = []
        for w in all_weak[:10]:
            prefix = "[到期复习] " if w in due_points else ""
            weak_lines.append(f"- {prefix}{w}")

        # Phase 2: use slot-based strategy when we have a plan with concrete
        # slots; otherwise fall back to the legacy 3-band text (cold start,
        # zero weak_points). Phase 7 will replace this fallback with a
        # dedicated cold-start prompt.
        if plan is not None and any(s.weak_point for s in plan.slots):
            question_strategy = render_strategy_block(plan)
            diff_min, diff_max = difficulty_range_for_plan(plan)
            if not seed_questions and not (self.session_meta or {}).get("practice_target"):
                self.ctx["uses_sr_slots"] = True
                question_strategy += SR_SLOT_CONFIRMATION
        else:
            mastery_score = drill_ctx["mastery_score"]
            diff_min, diff_max, question_strategy = self._strategy_for_mastery(mastery_score)

        # Phase 7c: if seed pool already covered some slots, tell the LLM
        # to generate just the remaining questions and avoid repeating the
        # seeds' weak_points or wording.
        if seed_questions:
            seed_hint = (
                f"\n\n**重要**：已经有 {len(seed_questions)} 道种子题被加入了本批，"
                f"你只需要再补 **{n_from_llm}** 道题（整批目标 {self.question_count} 道）。"
                "请避开以下种子题已经覆盖的角度：\n"
                + "\n".join(f"- {q['question'][:80]}" for q in seed_questions)
            )
            question_strategy = question_strategy + seed_hint

        profile_summary = get_profile_summary_for_drill(self.user_id)
        weak_points_text = "\n".join(weak_lines) or "暂无"
        knowledge_text = self.ctx.get("knowledge_ctx", "")

        from backend.prompts.interviewer import sized_drill_prompt
        template = sized_drill_prompt(self.question_count)
        prompt = template.format(
            topic_name=topic_name,
            knowledge_context=escape_xml_tags(knowledge_text, ("knowledge", "historical_memory")),
            rag_quality_hint=self._rag_quality_hint(),
            user_profile=profile_summary,
            mastery_info=drill_ctx["mastery_info"],
            weak_points=weak_points_text,
            high_freq_questions=high_freq or "暂无",
            recent_history=recent_drill_history_block(drill_ctx.get("recent_questions", [])),
            past_insights=escape_xml_tags(past_insights_text or "暂无历史数据", ("knowledge", "historical_memory")),
            question_strategy=question_strategy,
            diff_min=diff_min,
            diff_max=diff_max,
        )
        target = (self.session_meta or {}).get("practice_target")
        if target:
            from backend.prompts.practice import TARGETED_PRACTICE_PROMPT
            prompt += TARGETED_PRACTICE_PROMPT.format(
                target=escape_xml_tags(target["point"], ("practice_target",)),
            )

        async for event in self._stream_questions([
            SystemMessage(content="你是专项训练出题引擎。只返回 JSON 数组，不要其他内容。"),
            HumanMessage(content=prompt),
        ], seed_questions, n_from_llm):
            yield event

    async def _stream_questions(self, messages, seeds, count):
        """Preview only valid rows; reconcile the validated final batch by stable ID."""
        import json
        llm = get_langchain_llm()
        accumulated = ""
        seen = 0
        emitted = {}
        offset = len(seeds)
        parser = QuestionArrayStream()
        objects = []

        def normalize(value):
            if isinstance(value, dict):
                value = next((value[key] for key in ("questions", "data", "items")
                              if isinstance(value.get(key), list)), value)
            if not isinstance(value, list) or any(not isinstance(q, dict) for q in value):
                raise ValueError("Questions must be a list of objects")
            return validate_questions([{**q, "id": offset + i + 1} for i, q in enumerate(value[:count])], maximum=count)

        async for kind, delta in iter_llm_stream(llm, messages):
            if kind in ("idle", "reasoning"):
                yield sse_event({"type": "ping"})
                continue
            accumulated += delta
            objects.extend(parser.feed(delta))
            while seen < min(len(objects), count):
                candidate = {**objects[seen], "id": offset + seen + 1}
                seen += 1
                try:
                    question = validate_questions([candidate])[0]
                except (ValueError, TypeError):
                    continue
                emitted[question["id"]] = question
                yield sse_event({"type": "question", "data": question})

        # Retain the established partial-result policy for a truncated array.
        # Complete objects must still pass the same schema; a short batch is
        # explicitly degraded during finalization, never padded with new facts.
        raw = accumulated
        try:
            _parse_json_response(raw)
        except (ValueError, TypeError):
            if objects:
                raw = json.dumps(objects, ensure_ascii=False)
        artifact = await validate_or_repair(raw, normalize,
            {"type": "array", "maxItems": count, "items": QuestionBatch.model_json_schema()["$defs"]["QuestionArtifact"],
             "description": "保留现有题目顺序与内容，不新增题目。"}, llm=llm)
        self.ctx["format_repaired"] = artifact.repaired
        if artifact.repaired:
            self.ctx["repair_used"] = True
            self.ctx["repair_outcome"] = "format repaired"
        final = artifact.value
        # A correction cannot silently remove a card already shown to the user.
        if not set(emitted).issubset({q["id"] for q in final}):
            raise ValueError("Correction dropped an emitted question")
        self.questions = seeds + final
        for question in final:
            previous = emitted.get(question["id"])
            if previous != question:
                yield sse_event({"type": "question_update" if previous else "question", "data": question})

    @staticmethod
    def _strategy_for_mastery(mastery_score: float) -> tuple[int, int, str]:
        """Same 3-band strategy as the legacy code. Phase 2 replaces this."""
        if mastery_score <= 30:
            return 1, 3, (
                "当前为新手阶段（掌握度 0-30），题目策略：\n"
                "- 70% 基础概念题 + 对比辨析题，30% 简单应用题\n"
                "- 概念题要考理解而非背诵——问「为什么这样设计」而非「请背诵定义」"
            )
        if mastery_score <= 60:
            return 2, 4, (
                "当前有基础（掌握度 30-60），题目策略：\n"
                "- 40% 深度概念题，40% 场景应用题，20% 设计权衡题"
            )
        return 3, 5, (
            "当前已熟练（掌握度 60-100），题目策略：\n"
            "- 20% 概念题（考边界 case 和底层原理），80% 场景设计 + 系统权衡题"
        )

    async def _generate_cold_start(self) -> AsyncGenerator[str, None]:
        """Keep diagnostics for users without mastery evidence, even on a second set."""
        topic_name = self.ctx["topic_name"]
        knowledge_raw = self.ctx.get("knowledge_ctx", "")
        from backend.prompts.interviewer import sized_drill_prompt
        template = sized_drill_prompt(self.question_count, cold=True)
        prompt = template.format(
            topic_name=topic_name,
            knowledge_context=escape_xml_tags(knowledge_raw, ("knowledge_context",)),
            rag_quality_hint=self._rag_quality_hint(),
            recent_history=recent_drill_history_block(self.ctx.get("drill_ctx", {}).get("recent_questions", [])),
        )

        async for event in self._stream_questions([
            SystemMessage(content="你是诊断训练的出题引擎，只返回 JSON 数组。"),
            HumanMessage(content=prompt),
        ], [], self.question_count):
            yield event

    # ── Stage 4: validate ──

    async def _stage_validate(self) -> AsyncGenerator[str, None]:
        """Run structural validators; selectively repair failing questions.

        Repair budget is capped at 1 attempt to bound cost. If the second pass
        still fails, we log warning and let the (possibly imperfect) batch
        through — the eval harness (Phase 6) will catch persistent regressions.
        """
        validated = validate_questions(self.questions, maximum=self.question_count)
        for previous, current in zip(self.questions, validated):
            if previous != current:
                yield sse_event({"type": "question_update", "data": current})
        self.questions = validated

        if self.ctx.get("is_cold_start") and not self.ctx.get("drill_ctx", {}).get("recent_questions"):
            self.ctx["validator_summary"] = ["cold_start=skipped"]
            return

        plan = self.ctx.get("plan")
        raw_wps = (
            [s.weak_point for s in (plan.slots if plan else []) if s.weak_point]
            or self.ctx.get("all_weak", [])
        )
        ctx = ValidationContext(
            topic=self.topic,
            user_id=self.user_id,
            target_difficulty_distribution=(plan.difficulty_distribution() if plan else None),
            weak_points=list(dict.fromkeys(wp for wp in raw_wps if wp)),
            recent_questions=self.ctx.get("drill_ctx", {}).get("recent_questions", []),
        )

        validation = None
        try:
            async for kind, value in stream_awaitable_sse(
                asyncio.to_thread(self._run_validators, ctx),
                heartbeat_interval=PIPELINE_HEARTBEAT_SECONDS,
                timeout=VALIDATION_TIMEOUT_SECONDS,
                # Validators may call synchronous embedding/provider code;
                # cancelling the asyncio wrapper cannot stop its worker thread.
                # Detach it on timeout and observe completion instead of
                # pretending the underlying work was interrupted.
                cancel_on_exit=False,
            ):
                if kind == "sse":
                    yield value
                else:
                    validation = value
        except TimeoutError:
            logger.warning(
                "Question validation exceeded %.0fs; keeping the generated batch",
                VALIDATION_TIMEOUT_SECONDS,
            )
            self.ctx["validator_summary"] = ["validation=timeout-skipped"]
            return

        if validation is None:
            self.ctx["validator_summary"] = ["validation=no-result-skipped"]
            return

        bad_ids, reasons, validator_summaries, _complete = validation

        self.ctx["validator_summary"] = validator_summaries

        if not bad_ids:
            return

        yield sse_event({
            "type": "validate_failed",
            "bad_ids": bad_ids,
            "reasons": list(reasons.values()),
        })

        if self.ctx.get("repair_used"):
            self.ctx.setdefault("semantic_repaired_ids", set()).update(bad_ids)
            self.ctx["repair_outcome"] = "format repaired; semantic repair budget exhausted"
            return
        self.ctx["repair_used"] = True
        self.ctx.setdefault("semantic_repaired_ids", set()).update(bad_ids)
        try:
            repaired = None
            async for kind, value in stream_awaitable_sse(
                self._repair_partial(bad_ids, reasons),
                heartbeat_interval=PIPELINE_HEARTBEAT_SECONDS,
                timeout=settings.ai_task_timeout_seconds,
            ):
                if kind == "sse":
                    yield value
                else:
                    repaired = value
        except TimeoutError as exc:
            logger.warning("Repair pass timed out (%s)", type(exc).__name__)
            if type(exc) is TimeoutError and re.fullmatch(r"operation exceeded [0-9.eE+-]+s", str(exc)):
                self.ctx["repair_outcome"] = f"failed: {exc}"
            else:
                self.ctx["repair_outcome"] = "failed: 局部修复未完成，已保留可用题目"
            return
        except Exception as exc:
            logger.warning("Repair pass failed (%s)", type(exc).__name__)
            self.ctx["repair_outcome"] = "failed: 局部修复未完成，已保留可用题目"
            return

        if repaired is None:
            self.ctx["repair_outcome"] = "failed: no result"
            return

        # Replace the bad questions with the repaired ones, preserving order/IDs.
        # Emit as `question_update` (not `question`) so the frontend replaces
        # in place by id instead of appending a duplicate card.
        repaired_by_id = {q.get("id"): q for q in repaired if q.get("id") in bad_ids}
        for i, q in enumerate(self.questions):
            if q.get("id") in repaired_by_id:
                self.questions[i] = repaired_by_id[q["id"]]
                yield sse_event({"type": "question_update", "data": self.questions[i], "repaired": True})

        self.ctx["repair_outcome"] = f"repaired {len(repaired_by_id)}/{len(bad_ids)}"

    def _run_validators(
        self, ctx: ValidationContext,
    ) -> tuple[list[int], dict[int, str], list[str], bool]:
        """Run sync validators off the event loop; the caller emits heartbeats."""
        bad_ids: list[int] = []
        reasons: dict[int, str] = {}
        summaries: list[str] = []
        # A diagnostic may already have published history but still no mastery
        # or weak-point plan. Check repetition, not personalized slot coverage.
        validators = ([v for v in DEFAULT_VALIDATORS if v.name == "semantic_duplicate"]
                      if self.ctx.get("is_cold_start") else DEFAULT_VALIDATORS)
        complete = bool(validators)
        for validator in validators:
            try:
                result: ValidationResult = validator.validate(self.questions, ctx)
            except Exception as exc:
                logger.warning("Validator %s crashed: %s", validator.name, exc)
                complete = False
                continue
            complete = complete and result.complete
            verdict = "fail" if not result.ok else "ok" if result.complete else "incomplete"
            summaries.append(f"{validator.name}={verdict}({result.summary})")
            if not result.ok:
                for question_id in result.bad_ids:
                    if question_id in bad_ids:
                        continue
                    bad_ids.append(question_id)
                    reasons[question_id] = result.reasons.get(
                        question_id, f"{validator.name} flagged this question",
                    )

        return bad_ids, reasons, summaries, complete

    async def _repair_partial(self, bad_ids: list[int], reasons: dict[int, str]) -> list[dict]:
        """Single LLM call that re-emits ONLY the questions listed in bad_ids."""
        bad_lines = []
        for qid in bad_ids:
            original = next((q for q in self.questions if q.get("id") == qid), None)
            if original:
                bad_lines.append(
                    f"- 题号 #{qid}（原题：{original.get('question', '')} | 原难度 {original.get('difficulty', '?')})\n"
                    f"  反馈：{reasons.get(qid, '需修复')}"
                )

        original_q_text = "\n".join(
            f"#{q.get('id')} [难度 {q.get('difficulty', '?')}/5] {q.get('question', '')}"
            for q in self.questions
        )

        drill_ctx = self.ctx["drill_ctx"]
        weak_lines = "\n".join(f"- {w}" for w in self.ctx.get("all_weak", [])[:8]) or "暂无"

        prompt = sized_drill_repair_prompt(self.question_count).format(
            topic_name=self.ctx["topic_name"],
            original_questions=original_q_text,
            bad_questions="\n".join(bad_lines),
            recent_history=recent_drill_history_block(drill_ctx.get("recent_questions", [])),
            user_profile=get_profile_summary_for_drill(self.user_id),
            mastery_info=drill_ctx["mastery_info"],
            weak_points=weak_lines,
        )
        # Replacing a duplicate must not replace the user's chosen practice
        # objective. Keep the same target while asking for a different task.
        if target := (self.session_meta or {}).get("practice_target"):
            from backend.prompts.practice import TARGETED_PRACTICE_PROMPT
            prompt += TARGETED_PRACTICE_PROMPT.format(
                target=escape_xml_tags(target["point"], ("practice_target",)),
            )

        from langchain_core.messages import HumanMessage as _Hum, SystemMessage as _Sys

        llm = get_langchain_llm()
        response = await llm.ainvoke([
            _Sys(content="你是出题修复引擎。只返回 JSON 数组，长度严格等于需要重出的题数。"),
            _Hum(content=prompt),
        ])
        raw = chunk_text(response) if hasattr(response, "content") else str(response)
        parsed = _parse_json_response(raw)
        if not isinstance(parsed, list):
            raise RuntimeError(f"Repair returned non-list: {type(parsed).__name__}")
        # Force the IDs back onto the bad slots in order so we can map them.
        for i, q in enumerate(parsed):
            if i < len(bad_ids):
                q["id"] = bad_ids[i]
        return validate_questions(parsed, minimum=len(bad_ids), maximum=len(bad_ids))

    # ── Stage 5: finalize ──

    async def _stage_finalize(self) -> AsyncGenerator[str, None]:
        self.questions = validate_questions(self.questions, maximum=self.question_count)
        # Phase 5B: calibrate LLM-self-reported difficulty by k-NN against
        # difficulty anchors. Best-effort — no-op when anchors aren't loaded.
        # calibrate_difficulties does sync embeddings; offload to a thread so
        # we don't stall the event loop while the SSE response is open.
        try:
            from backend.graphs.difficulty_anchors import calibrate_difficulties
            calibrated, total = await asyncio.to_thread(
                calibrate_difficulties, self.topic, self.questions,
            )
            self.ctx["difficulty_calibrated"] = (calibrated, total)
            if calibrated:
                # Re-emit updated questions so the client sees the new difficulty.
                for q in self.questions:
                    if "difficulty_llm" in q:
                        yield sse_event({"type": "question_update", "data": q})
        except Exception as exc:
            logger.warning("Difficulty calibration skipped: %s", exc)

        # Judge the final artifact, including repaired text and calibrated
        # difficulty. One repair attempt only; a failed recheck is an explicit
        # degraded result, never an unbounded generation loop.
        if self.ctx.get("is_cold_start") and not self.ctx.get("drill_ctx", {}).get("recent_questions"):
            quality = {"status": "not_applicable", "reason": "cold_start"}
        else:
            plan = self.ctx.get("plan")
            raw_wps = (
                [s.weak_point for s in (plan.slots if plan else []) if s.weak_point]
                or self.ctx.get("all_weak", [])
            )
            validation_ctx = ValidationContext(
                topic=self.topic, user_id=self.user_id,
                target_difficulty_distribution=(plan.difficulty_distribution() if plan else None),
                weak_points=list(dict.fromkeys(wp for wp in raw_wps if wp)),
                recent_questions=self.ctx.get("drill_ctx", {}).get("recent_questions", []),
            )
            final_validation = None
            try:
                async for kind, value in stream_awaitable_sse(
                    asyncio.to_thread(self._run_validators, validation_ctx),
                    heartbeat_interval=PIPELINE_HEARTBEAT_SECONDS,
                    timeout=VALIDATION_TIMEOUT_SECONDS,
                    cancel_on_exit=False,
                ):
                    if kind == "sse":
                        yield value
                    else:
                        final_validation = value
                bad_ids, reasons, summaries, checked = final_validation or ([], {}, [], False)
                all_ok = not any("=fail(" in s or s == "fail" for s in summaries)
                quality = {
                    "status": "passed" if checked and all_ok and not bad_ids else "degraded",
                    "bad_ids": bad_ids, "checks": summaries,
                    "reason": "validation_incomplete" if not checked else "",
                }
            except TimeoutError:
                quality = {"status": "degraded", "reason": "validation_timeout"}
        self.questions = validate_questions(self.questions, maximum=self.question_count)
        if len(self.questions) != self.question_count:
            quality = {**quality, "status": "degraded", "reason": "question_count_mismatch",
                       "requested": self.question_count, "actual": len(self.questions)}
        self.ctx["final_validation"] = quality
        yield sse_event({"type": "quality", "data": quality})
        final_meta = {**(self.session_meta or {}), "question_quality": quality,
                      "artifact_validation": {"repaired": bool(self.ctx.get("format_repaired")), "schema": "artifacts-v1"},
                      "training_spec": {"question_count": self.question_count, "estimated_minutes": self.question_count * 3}}
        final_meta.pop("sr_question_targets", None)  # only this finalized artifact may assign SR targets
        # The generator may attest to its own assigned slot, but cannot choose
        # a point ID. Do not infer a link from text, a seed's position, or a
        # pre-repair version of the question. Missing attestations cost no retry.
        repaired_ids = self.ctx.get("semantic_repaired_ids") or set()
        if (self.ctx.get("uses_sr_slots") and not self.ctx.get("seed_count") and not self.ctx.get("format_repaired")
                and quality.get("status") == "passed" and len(self.questions) == self.question_count):
            bindings = {}
            for i, (q, slot) in enumerate(zip(self.questions, self.ctx["plan"].slots), 1):
                if (i not in repaired_ids and q["id"] == i and type(q.get("sr_slot")) is int and q["sr_slot"] == i
                        and isinstance(slot.weak_point_id, str) and slot.weak_point_id and slot.weak_point):
                    bindings[str(i)] = {"weak_point_id": slot.weak_point_id, "point": slot.weak_point}
            if bindings:
                final_meta["sr_question_targets"] = bindings
        await asyncio.to_thread(
            create_session,
            self.session_id, self.mode, self.topic,
            questions=self.questions, user_id=self.user_id,
            meta=final_meta,
            **({"task_claim": self.task_claim} if self.task_claim else {}),
        )

        # Persist retrieval-stage RAG metrics
        stats = self.ctx.get("retrieval_stats")
        if stats and stats.rag_metrics:
            try:
                from backend.storage.rag_metrics_store import save_rag_metrics
                m = stats.rag_metrics
                await asyncio.to_thread(
                    save_rag_metrics,
                    self.session_id, self.user_id, self.topic, "question_gen",
                    relevance=m.get("relevance"),
                    coverage=m.get("coverage"),
                    diversity=m.get("diversity"),
                    chunk_count=stats.final_chunks,
                    detail={
                        "chunk_details": m.get("chunk_details", []),
                        # True when the knowledge cache served this round, so the
                        # dashboard can tell a fresh measurement from a reused one.
                        "from_cache": bool(m.get("from_cache")),
                        "dense_chunks": stats.dense_chunks,
                        "sparse_chunks": stats.sparse_chunks,
                        "sparse_only_chunks": stats.sparse_only_chunks,
                        "sparse_status": stats.sparse_status,
                        "sparse_failures": list(stats.sparse_failures),
                    },
                )
            except Exception as exc:
                logger.warning("Failed to persist RAG metrics: %s", exc)

        save_live(drill_sessions, self.session_id, "drill", self.user_id, {
            "topic": self.topic,
            "questions": self.questions,
            "user_id": self.user_id,
        })
        topic_name = self.ctx.get("topic_name")
        if not topic_name or topic_name == self.topic:
            try:
                topics = await asyncio.to_thread(load_topics, self.user_id) or {}
                info = topics.get(self.topic)
                if isinstance(info, dict) and info.get("name"):
                    topic_name = str(info["name"])
                elif self.topic == "resume_gaps":
                    topic_name = "简历补充知识"
                else:
                    from backend.memory import _load_profile
                    archived = (await asyncio.to_thread(_load_profile, self.user_id) or {}).get("archived_topic_names")
                    if isinstance(archived, dict) and isinstance(archived.get(self.topic), str) and archived[self.topic].strip():
                        topic_name = archived[self.topic].strip()
            except Exception:
                pass
        topic_name = topic_name or self.topic
        result = {
            "session_id": self.session_id,
            "topic": self.topic,
            "topic_name": topic_name,
            "mode": self.mode,
            "total": len(self.questions),
            "quality": quality,
        }
        # ``complete`` carries the durable result; ``done`` is only the
        # transport terminator.  Keep the legacy fields on ``done`` so older
        # clients that read session_id directly continue to work.
        yield sse_event({"type": "complete", "data": result})
        yield sse_event({"type": "done", **result})
