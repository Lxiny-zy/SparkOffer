"""Phase 3 RAG retrieval — per-weak-point queries + RRF fusion + semantic dedup.

Replaces the legacy "concat 5 weak_points into one query + generic topic
query + c[:100] prefix dedup" pipeline. The legacy approach diluted
semantic signal (you can't ask a vector DB about 5 things at once and
expect strong ranking) and the prefix dedup missed paraphrased near-duplicates.

This module:
1. Issues one RAG query per top-N weak_point, concurrently.
2. Retrieves tenant/topic-scoped BM25 candidates from the effective corpus
   (shared seed plus user changes when enabled).
3. Fuses dense and sparse rankings via Reciprocal Rank Fusion (RRF) — a robust
   parameter-light merge that doesn't require score calibration.
4. Drops near-duplicate chunks via embedding cosine ≥ ``SIMILARITY_THRESHOLD``.
5. Caches every embedding hop via Redis so repeat queries hit memory.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from typing import Iterable

import numpy as np

from backend.indexer import (
    safe_retrieve_topic_context_with_scores,
    ChunkWithMeta,
    _format_chunk_with_lineage,
)
from backend.redis_cache import get_cache
from backend.vector_store.base import _cosine_similarity
from backend.utils.safe_logging import log_content_failure

logger = logging.getLogger("uvicorn")
_DEFAULT_SAFE_RETRIEVE = safe_retrieve_topic_context_with_scores
_SPARSE_WARN_COOLDOWN_S = 300.0
_sparse_warn_last: dict[tuple[str, str, str], float] = {}


SIMILARITY_THRESHOLD = 0.85   # cosine — > this means "the same chunk paraphrased"
RRF_K = 60                    # standard RRF smoothing constant
PER_QUERY_TOP_K = 5
FINAL_TOP_N = 10              # post-fusion, pre-context-cap

# Concurrency cap for embedding requests. The retrieval fan-out and the dedup
# phase both hit the SAME embedding key, so they share this bound: 5 simultaneous
# requests tripped DashScope's per-key concurrency, making every request stall to
# its full timeout. 2 stays under the throttle while still ~2.5× faster than
# serial. The two phases run sequentially, so the effective bound is never doubled.
_EMBED_CONCURRENCY = 2


@dataclass
class RetrievalStats:
    """Reportable metrics for the timeline detail."""
    queries: int
    raw_chunks: int
    fused_chunks: int
    final_chunks: int
    embed_cache_hits: int
    embed_cache_misses: int
    reranker_status: str = "off"   # "applied" | "degraded" | "off"
    rag_metrics: dict | None = None  # serialized RetrievalMetrics from rag_metrics.py
    failed_queries: int = 0
    failure_codes: list[str] = field(default_factory=list)
    failure_details: list[dict] = field(default_factory=list)
    dedup_embedding_failures: int = 0
    stage_latency_ms: dict[str, float] | None = None
    final_chunk_details: list[dict] | None = None
    dense_chunks: int = 0
    sparse_chunks: int = 0
    sparse_only_chunks: int = 0
    sparse_status: str = "off"   # "applied" | "off" | "degraded" | "empty"
    sparse_failures: list[str] = field(default_factory=list)
    sparse_failure_details: list[dict] = field(default_factory=list)
    dense_index_not_ready: bool = False


def _chunk_fusion_key(cm: ChunkWithMeta) -> str:
    """Stable identity key so identical generic subsection bodies across
    distinct sections/files never overwrite each other in RRF or metadata maps.
    """
    if cm.node_id:
        return cm.node_id
    return f"{cm.source_file}\x00{cm.header_path}\x00{cm.content}"


def _retrieval_failure_code(exc: BaseException) -> str:
    """Normalize sub-query failures for evaluator diagnostics."""
    from backend.indexer import IndexBusy, IndexNotReady

    if isinstance(exc, IndexBusy):
        return "index_busy"
    if isinstance(exc, IndexNotReady):
        return "index_not_ready"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    return type(exc).__name__ or "error"


def _log_sparse_skip(user_id: str, topic: str, code: str) -> None:
    """Log index_busy at INFO and rate-limit corpus_limit WARNINGs."""
    if code == "index_busy":
        logger.info("RAG sparse retrieval skipped for topic=%s (%s)", topic, code)
        return
    now = time.monotonic()
    key = (str(user_id), str(topic), str(code))
    last = _sparse_warn_last.get(key)
    if last is None or (now - last) >= _SPARSE_WARN_COOLDOWN_S:
        _sparse_warn_last[key] = now
        if len(_sparse_warn_last) > 512:
            _sparse_warn_last.clear()
            _sparse_warn_last[key] = now
        logger.warning(
            "RAG sparse retrieval skipped for topic=%s (%s)", topic, code,
        )
    else:
        logger.info(
            "RAG sparse retrieval skipped for topic=%s (%s, suppressed warning)", topic, code,
        )


async def retrieve_for_drill(
    topic: str,
    user_id: str,
    weak_points: list[str],
    fallback_query: str,
    *,
    per_query_top_k: int | None = None,
    sparse_top_k: int | None = None,
    final_top_n: int | None = None,
    timeout: float | None = None,
    embed_concurrency: int | None = None,
    dedup_threshold: float | None = None,
    reranker_read_timeout: float | None = None,
    strict: bool = False,
) -> tuple[list[str], RetrievalStats]:
    """Run the Phase 3 retrieval pipeline.

    Args:
        topic: topic key (e.g. "python")
        user_id: scopes the index cache
        weak_points: top-N weak_point text strings (caller already ranked them)
        fallback_query: a generic-topic query used when weak_points is empty
            or as the "exploration" companion query

    Returns:
        (chunks, stats) where chunks is the final fused+deduped list and
        stats summarizes what happened (for the timeline UI).
    """
    return await _retrieve_fused(
        [topic], user_id, weak_points, fallback_query,
        per_query_top_k=per_query_top_k, sparse_top_k=sparse_top_k,
        final_top_n=final_top_n,
        timeout=timeout, embed_concurrency=embed_concurrency,
        dedup_threshold=dedup_threshold,
        reranker_read_timeout=reranker_read_timeout, strict=strict,
    )


async def retrieve_for_job_prep(
    topics: list[str],
    user_id: str,
    queries: list[str],
    fallback_query: str,
    *,
    per_query_top_k: int | None = None,
    sparse_top_k: int | None = None,
    final_top_n: int | None = None,
    timeout: float | None = None,
    rerank_query: str | None = None,
    sparse_queries: list[str] | None = None,
) -> tuple[list[str], RetrievalStats]:
    """Multi-topic variant for JD prep.

    JD prep spans several knowledge topics at once, so the fan-out is the cross
    product of (topic × query) rather than a single topic's weak points. Everything
    after retrieval — RRF fusion, semantic dedup, reranking, metrics — is the same
    pipeline the drill uses; previously JD prep had none of it and simply
    concatenated whatever ``gather_topic_contexts`` returned.

    ``rerank_query`` matters here specifically: a JD query is far longer than the
    reranker's input cap, so the caller distills one instead of letting the
    provider silently keep only its head.
    """
    return await _retrieve_fused(
        topics, user_id, queries, fallback_query,
        per_query_top_k=per_query_top_k, sparse_top_k=sparse_top_k,
        final_top_n=final_top_n,
        timeout=timeout, rerank_query=rerank_query, sparse_queries=sparse_queries,
    )


async def _retrieve_fused(
    topics: list[str],
    user_id: str,
    weak_points: list[str],
    fallback_query: str,
    *,
    per_query_top_k: int | None = None,
    sparse_top_k: int | None = None,
    final_top_n: int | None = None,
    timeout: float | None = None,
    embed_concurrency: int | None = None,
    dedup_threshold: float | None = None,
    reranker_read_timeout: float | None = None,
    rerank_query: str | None = None,
    sparse_queries: list[str] | None = None,
    strict: bool = False,
) -> tuple[list[str], RetrievalStats]:
    """Shared fan-out → RRF → dedup → rerank → metrics pipeline.

    ``topics`` holds one entry for the drill and several for JD prep; each query
    is issued against every topic and all rankings are fused together.

    ``rerank_query`` overrides what the rerank stage ranks on. Without it, each
    retrieval sub-query is reranked and the rankings fused (see
    :func:`_rerank_if_available`). A caller whose sub-query is too long for the
    reranker's own cap should pass a distilled one here rather than let it be
    silently truncated.
    """
    # Resolve retrieval knobs at call time so a settings save hot-applies. An
    # explicit arg (e.g. from an eval harness) still wins over the configured value.
    from backend.ai_config import get_retrieval_setting
    per_query_top_k = (
        per_query_top_k if per_query_top_k is not None
        else get_retrieval_setting("per_query_top_k")
    )
    sparse_top_k = (
        sparse_top_k if sparse_top_k is not None
        else get_retrieval_setting("sparse_top_k")
    )
    sparse_top_k = max(0, int(sparse_top_k or 0))
    final_top_n = (
        final_top_n if final_top_n is not None
        else get_retrieval_setting("final_top_n")
    )
    timeout = timeout if timeout is not None else get_retrieval_setting("per_query_timeout")
    embed_concurrency = (
        embed_concurrency if embed_concurrency is not None
        else get_retrieval_setting("embed_concurrency")
    )
    dedup_threshold = (
        dedup_threshold if dedup_threshold is not None
        else get_retrieval_setting("dedup_threshold")
    )
    reranker_read_timeout = (
        reranker_read_timeout if reranker_read_timeout is not None
        else get_retrieval_setting("reranker_read_timeout")
    )

    queries: list[str] = list(weak_points[:5])  # cap, prevent fanout abuse
    if not queries:
        queries.append(fallback_query)
    elif len(queries) < 3:
        queries.append(fallback_query)

    # Deduplicate. RRF sums per-ranking contributions, so issuing the same query
    # twice would feed one ranking in twice and double that chunk's score — a
    # self-vote, not evidence. This matters when the caller's query list already
    # contains the fallback (JD prep passes the JD as both), and it also drops a
    # wasted embedding round-trip per duplicate.
    queries = list(dict.fromkeys(q for q in queries if q and q.strip()))
    if not queries:
        return [], RetrievalStats(
            queries=0, raw_chunks=0, fused_chunks=0, final_chunks=0,
            embed_cache_hits=0, embed_cache_misses=0,
        )

    scoped_topics = list(dict.fromkeys(t for t in topics if t and t.strip()))
    if not scoped_topics:
        return [], RetrievalStats(
            queries=0, raw_chunks=0, fused_chunks=0, final_chunks=0,
            embed_cache_hits=0, embed_cache_misses=0,
        )
    # One sub-query per (topic, query). Labels keep failure diagnostics readable
    # when several topics are in play.
    fanout: list[tuple[str, str]] = [
        (topic, query) for topic in scoped_topics for query in queries
    ]

    started = time.perf_counter()
    stage_started = started
    stage_latency_ms: dict[str, float] = {}
    sem = asyncio.Semaphore(embed_concurrency)

    async def _bounded(topic: str, query: str):
        async with sem:
            if strict:
                from backend.indexer import async_retrieve_topic_context_with_scores
                return await async_retrieve_topic_context_with_scores(
                    topic, query, user_id, top_k=per_query_top_k,
                    timeout=timeout, build_if_missing=False,
                )
            if safe_retrieve_topic_context_with_scores is not _DEFAULT_SAFE_RETRIEVE:
                return await safe_retrieve_topic_context_with_scores(
                    topic, query, user_id, top_k=per_query_top_k, timeout=timeout,
                    build_if_missing=False,
                )
            from backend.indexer import (
                IndexBusy,
                IndexNotReady,
                _schedule_topic_rebuild,
                async_retrieve_topic_context_with_scores,
            )
            try:
                return await async_retrieve_topic_context_with_scores(
                    topic, query, user_id, top_k=per_query_top_k,
                    timeout=timeout, build_if_missing=False,
                )
            except IndexBusy as exc:
                return exc
            except IndexNotReady as exc:
                _schedule_topic_rebuild(topic, user_id)
                return exc
            except asyncio.TimeoutError as exc:
                return exc
            except Exception as exc:  # noqa: BLE001 - soft degrade on request path
                return exc

    effective_sparse_queries = list(
        dict.fromkeys(q for q in (sparse_queries or queries) if q and q.strip())
    ) or list(queries)

    topic_lexical: dict[str, tuple] = {}
    sparse_failure_details: list[dict] = []
    sparse_failure_codes: list[str] = []

    def _add_sparse_failure(topic: str, code: str) -> None:
        sparse_failure_details.append({"topic": topic, "code": code})
        if code not in sparse_failure_codes:
            sparse_failure_codes.append(code)

    if sparse_top_k > 0:
        async def _run_sparse():
            from backend.graphs.hybrid_retrieval import (
                load_topic_lexical_index,
                search_topic_queries,
            )

            load_started = time.perf_counter()
            load_results = []
            # A cold corpus load parses documents and builds term counters. Keep it
            # sequential within this request, overlapping dense retrieval but not
            # creating one CPU-heavy worker per topic.
            for topic in scoped_topics:
                try:
                    result = await asyncio.to_thread(load_topic_lexical_index, topic, user_id)
                except Exception as exc:  # noqa: BLE001 - sparse is additive; dense must still return
                    result = exc
                load_results.append(result)
            load_ms = round((time.perf_counter() - load_started) * 1000, 2)

            loaded_map: dict[str, tuple] = {}
            for topic, result in zip(scoped_topics, load_results):
                if isinstance(result, BaseException):
                    _add_sparse_failure(topic, type(result).__name__)
                    log_content_failure(
                        logger, "RAG sparse corpus load failed", exc=result,
                        level=logging.WARNING, topic=topic,
                    )
                    continue
                lexical_index, corpus, disabled_reason = result
                if disabled_reason:
                    _add_sparse_failure(topic, disabled_reason)
                    _log_sparse_skip(user_id, topic, disabled_reason)
                if lexical_index is not None:
                    loaded_map[topic] = (lexical_index, corpus)

            search_started = time.perf_counter()
            if loaded_map:
                def _search_all_topics():
                    out = {}
                    for topic, (lexical_index, _corpus) in loaded_map.items():
                        try:
                            out[topic] = search_topic_queries(
                                lexical_index, effective_sparse_queries, sparse_top_k,
                            )
                        except Exception as exc:  # noqa: BLE001 - degrade only this topic to dense
                            out[topic] = exc
                    return out

                rankings_map = await asyncio.to_thread(_search_all_topics)
            else:
                rankings_map = {}
            search_ms = round((time.perf_counter() - search_started) * 1000, 2)
            return load_ms, search_ms, loaded_map, rankings_map

        sparse_task = asyncio.create_task(_run_sparse())
        try:
            raw_results = await asyncio.gather(
                *[_bounded(topic, query) for topic, query in fanout],
                return_exceptions=True,
            )
            stage_latency_ms["dense_fanout"] = round((time.perf_counter() - stage_started) * 1000, 2)
            sparse_budget = max(0.05, float(timeout))
            try:
                sparse_index_latency, sparse_search_latency, loaded_map, sparse_rankings = (
                    await asyncio.wait_for(sparse_task, timeout=sparse_budget)
                )
            except asyncio.TimeoutError:
                sparse_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await sparse_task
                for topic in scoped_topics:
                    _add_sparse_failure(topic, "timeout")
                logger.warning("RAG sparse retrieval timed out after %.1fs; degrading to dense", sparse_budget)
                sparse_index_latency = round((time.perf_counter() - stage_started) * 1000, 2)
                sparse_search_latency = 0.0
                loaded_map = {}
                sparse_rankings = {}
        finally:
            if not sparse_task.done():
                sparse_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await sparse_task

        stage_latency_ms["sparse_index"] = sparse_index_latency
        stage_latency_ms["sparse_search"] = sparse_search_latency

        for topic, (lexical_index, corpus) in loaded_map.items():
            result = sparse_rankings.get(topic)
            if isinstance(result, BaseException):
                _add_sparse_failure(topic, type(result).__name__)
                log_content_failure(
                    logger, "RAG sparse ranking failed", exc=result,
                    level=logging.WARNING, topic=topic,
                )
            elif isinstance(result, dict):
                topic_lexical[topic] = (lexical_index, corpus, result)
    else:
        raw_results = await asyncio.gather(
            *[_bounded(topic, query) for topic, query in fanout],
            return_exceptions=True,
        )
        stage_latency_ms["dense_fanout"] = round((time.perf_counter() - stage_started) * 1000, 2)

    per_query_chunks: list[list[ChunkWithMeta]] = []
    per_query_keys: list[list[str]] = []
    failure_codes: list[str] = []
    failure_details: list[dict] = []
    sparse_score_map: dict[str, float] = {}
    sparse_raw_count = 0
    sparse_keys_seen: set[str] = set()
    dense_keys_seen: set[str] = set()
    chunk_meta_map: dict[str, ChunkWithMeta] = {}
    for query_index, ((topic, q), r) in enumerate(zip(fanout, raw_results)):
        if isinstance(r, BaseException):
            code = _retrieval_failure_code(r)
            failure_codes.append(code)
            failure_details.append({
                "query_index": query_index,
                "topic": topic,
                "query_len": len(q),
                "code": code,
                "error_type": type(r).__name__,
            })
            log_content_failure(
                logger, "RAG sub-query failed", exc=r, content=q,
                level=logging.WARNING, topic=topic, query_index=query_index,
            )
            per_query_chunks.append([])
            per_query_keys.append([])
        else:
            per_query_chunks.append(r)
            seen_in_ranking: list[str] = []
            seen_set: set[str] = set()
            for cm in r:
                ck = _chunk_fusion_key(cm)
                if ck not in seen_set:
                    seen_set.add(ck)
                    seen_in_ranking.append(ck)
            per_query_keys.append(seen_in_ranking)
            dense_keys_seen.update(seen_in_ranking)

    if sparse_top_k > 0:
        for topic in scoped_topics:
            lexical_entry = topic_lexical.get(topic)
            if lexical_entry is None:
                continue
            _lexical_index, corpus, rankings = lexical_entry
            for sq in effective_sparse_queries:
                sparse_rows = rankings.get(sq, [])
                sparse_raw_count += len(sparse_rows)
                sparse_keys: list[str] = []
                for corpus_index, ck, score in sparse_rows:
                    if ck not in sparse_keys:
                        sparse_keys.append(ck)
                    sparse_keys_seen.add(ck)
                    sparse_score_map[ck] = max(sparse_score_map.get(ck, 0.0), float(score))
                    if ck not in chunk_meta_map and 0 <= corpus_index < len(corpus):
                        chunk_meta_map[ck] = corpus[corpus_index]
                per_query_keys.append(sparse_keys)

    sparse_only_keys = sparse_keys_seen - dense_keys_seen

    failed_queries = len(failure_details)

    dense_count = sum(len(r) for r in per_query_chunks)
    raw_count = dense_count + sparse_raw_count

    # RRF fusion keyed by chunk identity (node_id or source+header+body) so
    # identical generic subsection bodies (e.g. "### 优缺点" under RDB vs AOF)
    # stay distinct and retain accurate metadata.
    for chunk_list in per_query_chunks:
        for cm in chunk_list:
            ck = _chunk_fusion_key(cm)
            prev = chunk_meta_map.get(ck)
            if prev is None or float(cm.score or 0.0) > float(prev.score or 0.0):
                chunk_meta_map[ck] = cm

    stage_started = time.perf_counter()
    fused_ranked = _reciprocal_rank_fusion(per_query_keys, k=RRF_K)
    fused_score_map = dict(fused_ranked)
    fused_keys = [ck for ck, _score in fused_ranked]
    stage_latency_ms["rrf"] = round((time.perf_counter() - stage_started) * 1000, 2)

    # Map each fused key to a unique text representation. Real retrievals from
    # indexer already carry "[source_file > header_path]\n<body>"; if a caller
    # or test passes headless ChunkWithMeta objects whose raw bodies collide,
    # disambiguate them with their section lineage so neither overwrites the
    # other in dedup, reranking, or final metadata alignment.
    raw_text_counts: dict[str, int] = {}
    for ck in fused_keys:
        cm = chunk_meta_map[ck]
        raw_text_counts[cm.content] = raw_text_counts.get(cm.content, 0) + 1

    key_to_text: dict[str, str] = {}
    text_to_key: dict[str, str] = {}
    chunks_post_fusion: list[str] = []
    for idx, ck in enumerate(fused_keys):
        cm = chunk_meta_map[ck]
        display = cm.content
        if raw_text_counts.get(display, 0) > 1:
            display = _format_chunk_with_lineage(display, cm.source_file, cm.header_path)
        if display in text_to_key:
            display = f"{display}\n<!-- chunk:{idx} -->"
        key_to_text[ck] = display
        text_to_key[display] = ck
        chunks_post_fusion.append(display)

    # Semantic dedup — now also returns embeddings for metrics computation.
    stage_started = time.perf_counter()
    deduped, hits, misses, dedup_embeddings = await _semantic_dedup(
        chunks_post_fusion,
        threshold=dedup_threshold,
        embed_concurrency=embed_concurrency,
    )
    dedup_embedding_failures = sum(emb is None for emb in dedup_embeddings)
    stage_latency_ms["dedup"] = round((time.perf_counter() - stage_started) * 1000, 2)

    rerank_queries = [rerank_query] if rerank_query else (queries or [fallback_query])
    stage_started = time.perf_counter()
    reranked, reranker_status = await _rerank_if_available(
        rerank_queries, deduped,
        read_timeout=reranker_read_timeout, concurrency=embed_concurrency,
    )
    stage_latency_ms["rerank"] = round((time.perf_counter() - stage_started) * 1000, 2)

    final = reranked[:final_top_n]

    # Build aligned metadata and embeddings for final chunks
    final_sources: list[str] = []
    final_embeddings: list = []
    final_chunk_details: list[dict] = []
    dedup_emb_map = {text: emb for text, emb in zip(deduped, dedup_embeddings)}
    from backend.rag_ids import stable_chunk_id
    for rank, chunk_text in enumerate(final, start=1):
        ck = text_to_key.get(chunk_text)
        cm = chunk_meta_map.get(ck) if ck is not None else None
        src = f"{cm.source_file}" if cm else ""
        if cm and cm.header_path:
            src = f"{src} > {cm.header_path}" if src else cm.header_path
        final_sources.append(src)
        final_embeddings.append(dedup_emb_map.get(chunk_text))
        source_file = cm.source_file if cm else ""
        header_path = cm.header_path if cm else ""
        final_chunk_details.append({
            "rank": rank,
            "node_id": cm.node_id if cm and cm.node_id else stable_chunk_id(
                chunk_text, source_file, header_path,
            ),
            "source_file": source_file,
            "header_path": header_path,
            "dense_score": round(float(cm.score), 6)
            if cm and ck in dense_keys_seen and cm.score is not None else None,
            "sparse_score": round(float(sparse_score_map[ck]), 6)
            if ck in sparse_score_map else None,
            "rrf_score": round(
                float(fused_score_map.get(ck, 0.0) if ck is not None else 0.0), 8,
            ),
        })

    # Compute RAG retrieval quality metrics (embedding-only, zero LLM cost).
    # compute_retrieval_metrics returns None when it can't measure (degraded
    # embeddings, dim mismatch) — keep rag_metrics None in that case so we don't
    # persist a fake all-zeros record that looks like collapsed retrieval.
    rag_metrics_dict = None
    try:
        from backend.rag_metrics import compute_retrieval_metrics
        metrics = await compute_retrieval_metrics(
            query_texts=queries,
            chunks=final,
            chunk_embeddings=final_embeddings,
            chunk_sources=final_sources,
        )
        if metrics is not None:
            rag_metrics_dict = metrics.to_dict()
            details = rag_metrics_dict.get("chunk_details")
            if isinstance(details, list) and len(details) == len(final_chunk_details):
                for item, detail in zip(details, final_chunk_details):
                    if isinstance(item, dict):
                        item["dense_score"] = detail.get("dense_score")
                        item["sparse_score"] = detail.get("sparse_score")
    except Exception as exc:
        log_content_failure(logger, "RAG metrics computation failed", exc=exc, level=logging.WARNING)

    if sparse_top_k <= 0:
        sparse_status = "off"
    elif sparse_failure_codes:
        sparse_status = "degraded"
    elif sparse_raw_count > 0:
        sparse_status = "applied"
    else:
        sparse_status = "empty"
    dense_index_not_ready = any(
        code in {"index_not_ready", "index_busy"} for code in failure_codes
    )

    stats = RetrievalStats(
        queries=len(fanout),
        raw_chunks=raw_count,
        fused_chunks=len(chunks_post_fusion),
        final_chunks=len(final),
        embed_cache_hits=hits,
        embed_cache_misses=misses,
        reranker_status=reranker_status,
        rag_metrics=rag_metrics_dict,
        failed_queries=failed_queries,
        failure_codes=failure_codes,
        failure_details=failure_details,
        dedup_embedding_failures=dedup_embedding_failures,
        stage_latency_ms={
            **stage_latency_ms,
            "total": round((time.perf_counter() - started) * 1000, 2),
        },
        final_chunk_details=final_chunk_details,
        dense_chunks=dense_count,
        sparse_chunks=sparse_raw_count,
        sparse_only_chunks=len(sparse_only_keys),
        sparse_status=sparse_status,
        sparse_failures=sparse_failure_codes,
        sparse_failure_details=sparse_failure_details,
        dense_index_not_ready=dense_index_not_ready,
    )
    return final, stats


# ── RRF ──

def _reciprocal_rank_fusion(rankings: Iterable[list[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    """Standard RRF: score(c) = Σ 1 / (k + rank_i(c)).

    Lower rank = higher in the original list = larger score contribution.
    """
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, chunk in enumerate(ranking, start=1):
            scores[chunk] = scores.get(chunk, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)


# ── Semantic dedup ──

async def _semantic_dedup(
    chunks: list[str],
    *,
    threshold: float | None = None,
    embed_concurrency: int | None = None,
) -> tuple[list[str], int, int, list]:
    """Drop chunks whose cosine to a kept chunk ≥ SIMILARITY_THRESHOLD.

    Returns (kept_chunks, cache_hits, cache_misses, kept_embeddings).
    """
    if not chunks:
        return [], 0, 0, []

    from backend.ai_config import get_retrieval_setting
    threshold = (
        threshold if threshold is not None
        else get_retrieval_setting("dedup_threshold")
    )
    embeddings, hits, misses = await _embed_many(
        chunks, embed_concurrency=embed_concurrency,
    )
    kept: list[str] = []
    kept_embs: list = []
    kept_matrix: np.ndarray | None = None

    for chunk, emb in zip(chunks, embeddings):
        if emb is None:
            kept.append(chunk)
            kept_embs.append(None)
            continue
        if kept_matrix is None:
            kept.append(chunk)
            kept_embs.append(emb)
            kept_matrix = emb[np.newaxis, :]
            continue
        sims = _cosine_similarity(emb, kept_matrix)
        if float(np.max(sims)) >= threshold:
            continue
        kept.append(chunk)
        kept_embs.append(emb)
        kept_matrix = np.vstack((kept_matrix, emb))

    return kept, hits, misses, kept_embs


# ── Embedding with cache ──

async def _embed_many(
    texts: list[str], *, embed_concurrency: int | None = None,
) -> tuple[list[np.ndarray | None], int, int]:
    """Embed a list of texts, hitting the Redis/LRU cache first.

    Cache miss → call the LlamaIndex embedding model in a thread.
    Failures degrade to ``None`` for that slot — never raise.
    """
    if not texts:
        return [], 0, 0
    cache = get_cache()
    # A single snapshot owns cache reads, inference, and writes. A settings
    # reload mid-batch must never relabel late vectors under the new model.
    from backend.llm_provider import get_embedding
    try:
        embed_model = await asyncio.to_thread(get_embedding)
    except Exception as exc:
        log_content_failure(logger, "RAG dedup embedding backend unavailable", exc=exc, level=logging.WARNING)
        return [None] * len(texts), 0, len(texts)

    # Probe the cache for all texts in a single thread hop: keeps a slow Redis
    # GET (socket_timeout up to 3s) off the event loop, and for the in-memory
    # LRU it's one context switch instead of N synchronous calls.
    def _probe_cache() -> tuple[list[np.ndarray | None], int, list[tuple[int, str]]]:
        probed: list[np.ndarray | None] = [None] * len(texts)
        hit = 0
        miss: list[tuple[int, str]] = []
        for idx, text in enumerate(texts):
            cached = cache.get_embedding(text, model=embed_model)
            if cached is not None:
                probed[idx] = cached
                hit += 1
            else:
                miss.append((idx, text))
        return probed, hit, miss

    out, hits, misses_to_compute = await asyncio.to_thread(_probe_cache)

    if not misses_to_compute:
        return out, hits, 0

    # Cap concurrency to the same bound as the retrieval fan-out — both hit the
    # SAME embedding key, and an unbounded gather (one task per miss, easily 20+
    # on a cold cache) tripped the per-key throttle, stalling every request to
    # its timeout and silently voiding dedup.
    from backend.ai_config import get_retrieval_setting
    concurrency = (
        embed_concurrency if embed_concurrency is not None
        else get_retrieval_setting("embed_concurrency")
    )
    sem = asyncio.Semaphore(concurrency)

    def _embed_and_cache(text: str) -> np.ndarray:
        # Both the sync LlamaIndex embed call and the cache write run in the
        # worker thread, so neither blocks the event loop.
        vec = embed_model.get_text_embedding(text)
        arr = np.asarray(vec, dtype=np.float32)
        cache.set_embedding(text, arr, model=embed_model)
        return arr

    async def _one(text: str) -> np.ndarray | None:
        async with sem:
            try:
                return await asyncio.to_thread(_embed_and_cache, text)
            except Exception as exc:
                log_content_failure(
                    logger, "RAG dedup embed failed", exc=exc,
                    content=text, level=logging.WARNING,
                )
                return None

    computed = await asyncio.gather(*[_one(text) for _, text in misses_to_compute])
    for (idx, _text), arr in zip(misses_to_compute, computed):
        out[idx] = arr

    return out, hits, len(misses_to_compute)


# ── Reranker ──

async def _rerank_if_available(
    queries: list[str],
    chunks: list[str],
    *,
    read_timeout: float | None = None,
    concurrency: int | None = None,
) -> tuple[list[str], str]:
    """Apply Cross-Encoder reranking if configured, otherwise pass through.

    Returns (chunks, status): "applied" | "degraded" | "off" — surfaced in the
    pipeline timeline so the user can see whether reranking actually ran.

    One rerank per query, RRF-fused — NOT one call with the queries concatenated.
    This module's whole premise is that you cannot ask a retriever about five
    things at once and expect strong ranking, which is why the fan-out issues one
    query per weak point; handing the cross-encoder ``" ".join(weak_points)``
    walked straight back into the diluted multi-intent query the fan-out exists to
    avoid, at the stage that has the FINAL say over what reaches the prompt.
    Fusing per-query rankings also preserves coverage across every planned weak
    point, which reranking toward one merged query does not — and coverage is a
    tracked metric.

    A single-query caller (JD prep) takes the one-call path, so its cost is
    unchanged; only the multi-weak-point drill pays for the extra calls, bounded
    by ``concurrency`` because the reranker channel throttles per key the same way
    the embedding endpoint does.

    rerank() already returns (chunks, "off") when no reranker is configured, so
    we don't pre-check the config here — doing so would call get_channel() twice
    and rotate the channel's key index an extra time on every drill.
    """
    if len(chunks) <= 1:
        return chunks, "off"

    effective = [q for q in dict.fromkeys(q.strip() for q in queries) if q]
    if not effective:
        return chunks, "off"

    from backend.reranker import rerank

    if len(effective) == 1:
        try:
            return await rerank(
                effective[0], chunks, top_n=len(chunks), read_timeout=read_timeout,
            )
        except Exception as e:
            log_content_failure(logger, "Reranker unavailable, skipping", exc=e, level=logging.WARNING)
            return chunks, "degraded"

    if concurrency is None:
        from backend.ai_config import get_retrieval_setting
        concurrency = get_retrieval_setting("embed_concurrency")
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async def _one(query: str) -> tuple[list[str], str] | None:
        async with sem:
            try:
                return await rerank(
                    query, chunks, top_n=len(chunks), read_timeout=read_timeout,
                )
            except Exception as e:
                log_content_failure(
                    logger, "Reranker sub-query failed", exc=e,
                    content=query, level=logging.WARNING,
                )
                return None

    results = await asyncio.gather(*[_one(q) for q in effective])

    rankings = [
        ranked for ranked, status in (r for r in results if r is not None)
        if status == "applied"
    ]
    if not rankings:
        # Distinguish "no reranker configured" (every call reported off) from
        # "configured but every call failed" — the timeline renders them
        # differently and the second one is worth investigating.
        if all(r is not None and r[1] == "off" for r in results):
            return chunks, "off"
        return chunks, "degraded"

    partial_failure = len(rankings) < len(effective)
    if partial_failure:
        logger.warning(
            "Reranker fused %d/%d sub-queries; the rest failed or were unavailable",
            len(rankings), len(effective),
        )

    fused = [text for text, _score in _reciprocal_rank_fusion(rankings, k=RRF_K)]
    # Any chunk no ranking returned (a provider that dropped documents) keeps its
    # pre-rerank position at the tail rather than being silently discarded.
    seen = set(fused)
    fused.extend(c for c in chunks if c not in seen)
    return fused, ("degraded" if partial_failure else "applied")
