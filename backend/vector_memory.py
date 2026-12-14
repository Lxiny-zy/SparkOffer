"""向量记忆系统（应用层）— embedding + 时间衰减 + 薄弱点语义匹配。

底层向量存取委托给可插拔的 VectorStore 后端（numpy 默认 / qdrant 可选，
见 backend/vector_store/）。本模块只负责：
- 调 embedding（带超时/重试/断路器），算查询与内容向量；
- 时间衰减（14 天半衰期）后处理，使两个后端的最终排序一致；
- 薄弱点去重的列表内 cosine 匹配（profile.json 仍是真相源，向量库当 embedding 缓存）。
"""
import asyncio
import contextvars
import logging
from collections.abc import Sequence
from datetime import datetime, timezone

import numpy as np

from backend.llm_provider import get_embedding
from backend.memory_evidence import WeakVectorView, active_weak_point
from backend.vector_store import MemoryRecord, get_vector_store
# 底层向量工具下沉到了 vector_store.base —— 在此 re-export，保持
# graph.py / rag_retrieval.py 既有的 `from backend.vector_memory import ...` 不变。
from backend.vector_store.base import (
    MAX_VECTORS_PER_USER,
    _cosine_similarity,
)

logger = logging.getLogger("uvicorn")

# Embedding 超时配置（秒）
_EMBED_TIMEOUT_SECONDS = 30.0

SIMILARITY_THRESHOLD = 0.75  # weak point dedup
TIME_DECAY_HALF_LIFE = 14.0  # days
TIME_DECAY_WEIGHT = 0.3      # max 30% score reduction from age
# MAX_VECTORS_PER_USER 从 vector_store.base re-export（见顶部 import）


# ── Embedding helpers ──

_MAX_EMBED_RETRIES = 2  # Retry count for transient failures
_RETRY_BACKOFF_BASE = 1.5  # Exponential backoff base (seconds)


class IncompleteMemoryIndexError(RuntimeError):
    """Raised when a durable memory index operation cannot write every chunk."""


def _zero_vec() -> np.ndarray:
    """embedding 失败/熔断时的零向量兜底，维度跟随当前 embedding 模型。

    历史上这里硬编码 1536；换成 1024 维模型（如 bge-m3）后会写入/返回错误维度，
    污染检索并触发下游混维度 cosine。改为从 indexer 探测当前维度；探测本身失败时
    再退回 1536，至少不抛异常。"""
    try:
        from backend.indexer import cached_embedding_dimension
        dimension = cached_embedding_dimension()
    except ImportError:
        dimension = None
    return np.zeros(dimension or 1536, dtype=np.float32)


_MIN_REMEMBERED_EMBED_DIM = 8


def _remember_vector_dimension(vector) -> None:
    """Persist the successfully observed model dimension in indexer state.

    Rejects non-vectors (e.g. accidental `(vec, space)` tuples, strings,
    dicts, multi-dimensional arrays, or tiny synthetic/malformed vectors with
    dim < 8) so `indexer._embed_dim_cache` cannot be poisoned.
    """
    if isinstance(vector, (tuple, str, bytes, bytearray, memoryview, dict)):
        return
    if isinstance(vector, np.ndarray):
        if vector.ndim != 1 or not np.issubdtype(vector.dtype, np.number):
            return
        dim = int(vector.shape[0])
    elif isinstance(vector, Sequence):
        dim = len(vector)
        if (
            dim == 0
            or isinstance(vector[0], bool)
            or not isinstance(vector[0], (int, float, np.floating, np.integer))
        ):
            return
    else:
        return
    if dim < _MIN_REMEMBERED_EMBED_DIM:
        return
    try:
        from backend.indexer import remember_embedding_dimension
        remember_embedding_dimension(dim)
    except ImportError:
        # Keep vector embedding independent of indexer import availability.
        pass


def _space_of(embed_model) -> str:
    from backend.indexer import embedding_producer_identity
    return embedding_producer_identity(embed_model)


def current_embedding_space() -> str:
    """Vector-space identity of the current query embedding instance."""
    return _space_of(get_embedding())


async def _embed(text: str) -> np.ndarray:
    """Async embed text with timeout, retry, and circuit breaker protection.

    Returns zero vector on failure (graceful degradation). Callers that store
    or compare against stored vectors need the space: use _embed_with_space.
    """
    vec, _space = await _embed_with_space(text)
    return vec


async def _embed_with_space(text: str) -> tuple[np.ndarray, str | None]:
    """Like _embed, plus the vector-space identity of the instance that encoded.

    Uses asyncio.to_thread so the blocking llama_index sync call runs in a
    thread pool where asyncio.wait_for can actually cancel it.
    The zero-vector fallback has space None.
    """
    from backend.embedding_tasks import get_circuit_breaker

    cb = get_circuit_breaker()
    for attempt in range(_MAX_EMBED_RETRIES + 1):
        permit = cb.acquire()
        if permit is None:
            logger.debug("Embedding circuit breaker OPEN, returning zero vector")
            return _zero_vec(), None
        try:
            vec, space = await asyncio.wait_for(
                asyncio.to_thread(_embed_sync_with_space, text),
                timeout=_EMBED_TIMEOUT_SECONDS,
            )
            cb.record_success(permit)
            _remember_vector_dimension(vec)
            return np.array(vec, dtype=np.float32), space
        except asyncio.CancelledError:
            cb.release_probe(permit)
            raise
        except asyncio.TimeoutError:
            cb.record_failure(permit)
            if attempt < _MAX_EMBED_RETRIES:
                backoff = _RETRY_BACKOFF_BASE ** (attempt + 1)
                logger.warning(
                    f"Embedding timeout (attempt {attempt + 1}/{_MAX_EMBED_RETRIES + 1}), "
                    f"retrying in {backoff:.1f}s: {text[:50]!r}..."
                )
                await asyncio.sleep(backoff)
            else:
                logger.warning(f"Embedding timeout after all retries: {text[:50]!r}...")
        except Exception as e:
            cb.record_failure(permit)
            if attempt < _MAX_EMBED_RETRIES:
                backoff = _RETRY_BACKOFF_BASE ** (attempt + 1)
                logger.warning(
                    f"Embedding error (attempt {attempt + 1}/{_MAX_EMBED_RETRIES + 1}), "
                    f"retrying in {backoff:.1f}s: {e}"
                )
                await asyncio.sleep(backoff)
            else:
                logger.error(f"Embedding permanently failed: {e}")

    return _zero_vec(), None


def _embed_sync_with_space(text: str) -> tuple[list[float], str]:
    """Synchronous single-text embedding (runs in thread pool)."""
    embed_model = get_embedding()
    return embed_model.get_text_embedding(text), _space_of(embed_model)


async def _embed_batch(texts: list[str]) -> list[np.ndarray]:
    """Async batch embed; returns float32 vectors (zero vectors on failure)."""
    return [vec for vec, _space in await _embed_batch_with_space(texts)]


async def _embed_batch_with_space(
    texts: list[str],
) -> list[tuple[np.ndarray, str | None]]:
    """Async batch embed with timeout, retry, and circuit breaker.

    For large batches, splits into smaller chunks to avoid single-point failures.
    Returns (vector, space) per text; each chunk carries the identity of the
    instance that encoded it, so a config switch between chunks is visible.
    Zero-vector fallbacks have space None.
    """
    if not texts:
        return []

    from backend.embedding_tasks import get_circuit_breaker

    cb = get_circuit_breaker()

    # Split large batches into chunks of 10 to limit blast radius
    CHUNK_SIZE = 10
    if len(texts) > CHUNK_SIZE:
        results = []
        for i in range(0, len(texts), CHUNK_SIZE):
            chunk = texts[i:i + CHUNK_SIZE]
            chunk_results = await _embed_batch_chunk(chunk, cb)
            results.extend(chunk_results)
        return results

    return await _embed_batch_chunk(texts, cb)


async def _embed_batch_chunk(texts: list[str], cb) -> list[tuple[np.ndarray, str | None]]:
    """Embed a single chunk with retry logic."""
    timeout = max(_EMBED_TIMEOUT_SECONDS, len(texts) * 3.0)

    for attempt in range(_MAX_EMBED_RETRIES + 1):
        permit = cb.acquire()
        if permit is None:
            logger.debug(
                "Embedding circuit breaker OPEN, returning %d zero vectors",
                len(texts),
            )
            return [(_zero_vec(), None) for _ in texts]
        try:
            vecs, space = await asyncio.wait_for(
                asyncio.to_thread(_embed_batch_sync_with_space, texts),
                timeout=timeout,
            )
            vecs = list(vecs)
            if len(vecs) != len(texts):
                raise ValueError(
                    "Embedding batch returned "
                    f"{len(vecs)} vectors for {len(texts)} texts"
                )
            converted = [(np.array(v, dtype=np.float32), space) for v in vecs]
            cb.record_success(permit)
            if converted:
                _remember_vector_dimension(converted[0][0])
            return converted
        except asyncio.CancelledError:
            cb.release_probe(permit)
            raise
        except asyncio.TimeoutError:
            cb.record_failure(permit)
            if attempt < _MAX_EMBED_RETRIES:
                backoff = _RETRY_BACKOFF_BASE ** (attempt + 1)
                logger.warning(
                    f"Batch embedding timeout ({len(texts)} texts, attempt {attempt + 1}), "
                    f"retrying in {backoff:.1f}s"
                )
                await asyncio.sleep(backoff)
            else:
                logger.warning(f"Batch embedding timeout after all retries ({len(texts)} texts)")
        except Exception as e:
            cb.record_failure(permit)
            if attempt < _MAX_EMBED_RETRIES:
                backoff = _RETRY_BACKOFF_BASE ** (attempt + 1)
                logger.warning(
                    f"Batch embedding error (attempt {attempt + 1}), retrying in {backoff:.1f}s: {e}"
                )
                await asyncio.sleep(backoff)
            else:
                logger.error(f"Batch embedding permanently failed ({len(texts)} texts): {e}")

    return [(_zero_vec(), None) for _ in texts]


def _embed_batch_sync_with_space(texts: list[str]) -> tuple[list[list[float]], str]:
    """Synchronous batch embedding (runs in thread pool)."""
    embed_model = get_embedding()
    return embed_model.get_text_embedding_batch(texts), _space_of(embed_model)


# ── Sync-compatible wrappers (bridge async → sync for legacy callers) ──

def _run_async(coro):
    """Run an async coroutine in the existing event loop or a new one."""
    running_loop = None
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None

    if running_loop and running_loop.is_running():
        # Already inside an event loop — use thread executor to avoid nesting.
        # No `with` block: __exit__ does shutdown(wait=True), which would block
        # on the worker until the coroutine truly finishes even after result()
        # raised TimeoutError — the caller would stall the full internal
        # retry-with-backoff duration (well past this deadline) and only then
        # get the timeout. shutdown(wait=False) abandons the worker instead.
        # The deadline covers the worst case (retries × per-call timeout +
        # backoff) so a successfully-degrading inner call isn't cut short.
        import concurrent.futures
        ctx = contextvars.copy_context()
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(ctx.run, asyncio.run, coro)
            deadline = (_MAX_EMBED_RETRIES + 1) * (_EMBED_TIMEOUT_SECONDS + _RETRY_BACKOFF_BASE ** _MAX_EMBED_RETRIES) + 5.0
            return future.result(timeout=deadline)
        finally:
            pool.shutdown(wait=False)
    else:
        return asyncio.run(coro)


def search_memory_sync(
    query: str,
    user_id: str,
    chunk_types: list[str] | None = None,
    topic: str | None = None,
    top_k: int = 5,
) -> list[dict]:
    """Sync wrapper for search_memory."""
    return _run_async(search_memory(query, user_id, chunk_types, topic, top_k))


def find_similar_weak_point_sync(
    new_point: str,
    existing_points: list[dict],
    user_id: str,
    threshold: float = SIMILARITY_THRESHOLD,
) -> int | None:
    """Sync wrapper for find_similar_weak_point."""
    return _run_async(find_similar_weak_point(new_point, existing_points, user_id, threshold))


def index_session_memory_sync(
    session_id: str | None,
    topic: str | None,
    summary: str,
    weak_points: list[dict],
    user_id: str,
    strong_points: list[dict] | None = None,
    insight_text: str = "",
    require_complete: bool = False,
):
    """Sync wrapper for index_session_memory."""
    return _run_async(index_session_memory(
        session_id=session_id, topic=topic, summary=summary,
        weak_points=weak_points, user_id=user_id,
        strong_points=strong_points, insight_text=insight_text,
        require_complete=require_complete,
    ))


def _time_decay(created_at: str) -> float:
    """Exponential time decay. Returns a multiplier in (0.7, 1.0].

    Blended as TIME_DECAY_WEIGHT * decay + (1 - TIME_DECAY_WEIGHT); with weight
    0.3 the oldest items retain ~70% weight (the design's max 30% reduction)."""
    try:
        dt = datetime.fromisoformat(created_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        age = (datetime.now(timezone.utc) - dt).total_seconds() / 86400
    except (ValueError, TypeError):
        return 1.0
    decay = 0.5 ** (max(age, 0.0) / TIME_DECAY_HALF_LIFE)
    # Blend: score * (weight * decay + (1 - weight))
    return TIME_DECAY_WEIGHT * decay + (1 - TIME_DECAY_WEIGHT)


# ── Write ──

def _weak_vector_chunks(user_id, topic, session_id, weak_points):
    from backend.memory import _load_profile_with_history

    if not weak_points:
        return []
    # Legacy/current aliases and operation identity may be older than the
    # bounded profile.json projection, so vector binding always reads archive.
    view = WeakVectorView(_load_profile_with_history(user_id), operation_id=session_id)
    # The operation journal, not a model-provided id or wording, links an LLM
    # merge's resulting canonical points to this durable training operation.
    if committed := view.committed:
        return [("weak_point", p["point"], p.get("topic"), session_id, {"weak_point_id": pid})
                for pid, p in committed.items()]
    chunks = []
    for value in weak_points:
        content = value.get("point") if isinstance(value, dict) else value
        scope = (value.get("topic") or topic) if isinstance(value, dict) else topic
        if not isinstance(content, str) or not content.strip():
            continue
        # Non-journal background jobs can only prove an unambiguous current
        # same-topic exact match. A replay lacking journal evidence cannot
        # attach the old operation to a new lifecycle using reused wording.
        point = None if session_id and session_id.startswith("session-sync:") else view.resolve(content, scope, {})
        meta = {"weak_point_id": point["id"]} if point else {"weak_point_binding": "unresolved"}
        chunks.append(("weak_point", point["point"] if point else content, scope, session_id, meta))
    return chunks


async def index_session_memory(
    session_id: str | None,
    topic: str | None,
    summary: str,
    weak_points: list[dict],
    user_id: str,
    strong_points: list[dict] | None = None,
    insight_text: str = "",
    require_complete: bool = False,
):
    """Embed and store memory chunks for a completed session.

    Background callers retain graceful degradation and write only usable
    vectors. Durable callers set ``require_complete`` so a missing or invalid
    vector fails before any partial write can be mistaken for completion.
    """
    chunks: list[tuple[str, str, str | None, str | None, dict]] = []

    if summary:
        chunks.append(("session_summary", summary, topic, session_id, {}))

    if weak_points:
        chunks.extend(await asyncio.to_thread(_weak_vector_chunks, user_id, topic, session_id, weak_points))

    if insight_text and insight_text.strip() != (summary or "").strip():
        chunks.append(("insight", insight_text[:2000], topic, session_id, {}))

    if not chunks:
        return

    # Async batch embed with timeout
    texts = [c[1] for c in chunks]
    embedded = await _embed_batch_with_space(texts)

    if len(embedded) != len(chunks):
        message = (
            "index_session_memory: embedding batch returned "
            f"{len(embedded)} vectors for {len(chunks)} chunks"
        )
        if require_complete:
            raise IncompleteMemoryIndexError(message)
        logger.warning("%s; usable results will still be indexed.", message)

    usable: list[tuple[
        tuple[str, str, str | None, str | None, dict], np.ndarray, str | None,
    ]] = []
    invalid_count = max(0, len(chunks) - len(embedded))
    for chunk, (vector, space) in zip(chunks, embedded):
        vec = np.asarray(vector, dtype=np.float32)
        if (
            vec.ndim != 1
            or vec.size == 0
            or not np.all(np.isfinite(vec))
            or not np.any(vec)
        ):
            invalid_count += 1
            continue
        usable.append((chunk, vec, space))

    dimensions = {vec.size for _, vec, _ in usable}
    spaces = {space for _, _, space in usable}
    if require_complete and (
        invalid_count
        or len(usable) != len(chunks)
        or len(dimensions) != 1
        or len(spaces) != 1
    ):
        if invalid_count:
            reason = f"{invalid_count} invalid/missing vectors"
        elif len(dimensions) != 1:
            reason = f"mixed embedding dimensions: {sorted(dimensions)}"
        else:
            reason = "mixed embedding spaces"
        raise IncompleteMemoryIndexError(
            "Durable session memory index is incomplete: "
            f"{reason} for {len(chunks)} chunks"
        )

    if usable and (len(dimensions) > 1 or len(spaces) > 1):
        # Keep only records matching the latest valid (embedding_space, dim)
        # so a mid-batch model switch never sends mixed dimensions/spaces to store.add.
        target_space = usable[-1][2]
        target_dim = usable[-1][1].size
        filtered = [
            item for item in usable
            if item[2] == target_space and item[1].size == target_dim
        ]
        dropped = len(usable) - len(filtered)
        if dropped:
            logger.warning(
                "index_session_memory: dropped %d/%d chunk(s) with mismatched "
                "embedding space/dimension (keeping dim=%d, space=%s).",
                dropped, len(usable), target_dim, target_space,
            )
        usable = filtered

    now = datetime.now(timezone.utc).isoformat()
    # embedding 失败/熔断时 _embed_batch 会返回全零兜底向量；这些零向量不能当正常
    # record 入库，否则脏行会污染后续检索（且可能是错误维度）。写库前过滤掉全零项。
    records = [
        MemoryRecord(
            content=content, chunk_type=chunk_type, topic=t,
            session_id=sid, embedding=vec, created_at=now, metadata=meta,
            embedding_space=space,
        )
        for (chunk_type, content, t, sid, meta), vec, space in usable
    ]
    if not records:
        logger.warning("index_session_memory: 所有向量均为兜底零向量，跳过写库。")
        return

    # Backend init (Qdrant probe), write, and cleanup are sync — wrap them in
    # to_thread so the event loop is never blocked.
    def _write_records() -> tuple[object, bool]:
        store = get_vector_store()
        store.add(user_id, records)
        reembed_needed = bool(getattr(store, "consume_reembed_needed", lambda: False)())
        return store, reembed_needed

    store, reembed_needed = await asyncio.to_thread(_write_records)
    if reembed_needed:
        _schedule_dim_self_heal_reembed()
    logger.info(f"Indexed {len(records)} memory chunks for session {session_id or 'unknown'}.")

    # Auto-cleanup oldest beyond the per-user cap.
    await asyncio.to_thread(store.cleanup_oldest, user_id, MAX_VECTORS_PER_USER)


# ── Read ──

async def search_memory(
    query: str,
    user_id: str,
    chunk_types: list[str] | None = None,
    topic: str | None = None,
    top_k: int = 5,
) -> list[dict]:
    """Semantic search with time decay. Returns [{content, chunk_type, topic, score, created_at}]."""
    # Embed query (async with timeout)
    query_vec, query_space = await _embed_with_space(query)
    if not np.any(query_vec):
        # Breaker-open / failed embedding fallback. A zero vector scores 0 against
        # every row; numpy would still return arbitrary memories as "relevant"
        # while Qdrant returns none. No query vector means no semantic recall.
        return []

    # Backend search returns raw cosine; we apply time decay + sort + top_k here
    # so numpy and qdrant produce identical final ordering. Pull the full filtered
    # set (limit=MAX_VECTORS_PER_USER) — decaying then truncating MUST happen after
    # retrieval, not before. Deserialize/cosine/decay/sort are CPU-bound over ≤500
    # rows → keep them off the event loop. get_vector_store() is called inside the
    # worker too, so a Qdrant init/connection error surfaces here and is caught below.
    def _search_and_rank() -> list[dict]:
        from backend.memory import _load_profile_with_history
        view = WeakVectorView(_load_profile_with_history(user_id))
        store = get_vector_store()
        # Rank only rows produced in the query's vector space. A same-dimension
        # model switch leaves old rows numerically comparable but semantically
        # meaningless; they come back once memory_reembed re-embeds them.
        hits = store.search(
            user_id, query_vec,
            chunk_types=chunk_types, topic=topic, limit=MAX_VECTORS_PER_USER,
            embedding_space=query_space,
        )
        results = []
        for h in hits:
            if h.score <= 0.0:
                continue
            identity = {}
            if h.chunk_type == "weak_point":
                current = view.resolve(h.content, h.topic, getattr(h, "metadata", {}) or {})
                if current is None:
                    continue
                content = current["point"]
                identity["weak_point_id"] = current["id"]
            else:
                content = view.history_text(h.content, h.topic)
            results.append({
                **identity,
                "content": content,
                "chunk_type": h.chunk_type,
                "topic": h.topic,
                "session_id": h.session_id,
                "score": h.score * _time_decay(h.created_at),
                "created_at": h.created_at,
            })
        results.sort(key=lambda x: x["score"], reverse=True)
        distinct = []
        seen_weak_ids = set()
        seen_session_texts = set()
        for result in results:
            if (pid := result.get("weak_point_id")) is not None:
                if pid in seen_weak_ids:
                    continue
                seen_weak_ids.add(pid)
            else:
                dedup_key = (result.get("session_id") or "", result["content"].strip())
                if dedup_key in seen_session_texts:
                    continue
                seen_session_texts.add(dedup_key)
            distinct.append(result)
        return distinct[:top_k]

    # Qdrant-only：向量后端不可用时记忆搜索优雅置空（无个性化召回），绝不崩调用方
    # （assistant / qa_arena）。写入路径走后台队列另有重试，不受此影响。
    try:
        return await asyncio.to_thread(_search_and_rank)
    except Exception as e:
        logger.warning("search_memory degraded to empty (vector backend unavailable): %s", e)
        return []


async def find_similar_weak_point(
    new_point: str,
    existing_points: list[dict],
    user_id: str,
    threshold: float = SIMILARITY_THRESHOLD,
) -> int | None:
    """Find index of most similar existing weak point via embedding similarity.
    Returns index into existing_points, or None if no match above threshold."""
    if not existing_points:
        return None

    # Embed the new point first: its space decides which cached vectors are
    # comparable at all. Cross-space cached vectors are misses (re-embedded).
    new_vec, space = await _embed_with_space(new_point)
    if not np.any(new_vec):
        # Breaker-open / failed fallback: no vector, no semantic match.
        return None

    # Pull cached weak_point embeddings from the store (content → embedding).
    # Both get_vector_store() (Qdrant connectivity probe) and iter_embeddings()
    # are sync I/O → run off the event loop and fall back to cache-miss on error
    # so transient Qdrant outages never crash weak-point deduplication.
    def _load_cached_embeddings() -> dict[str, np.ndarray]:
        store = get_vector_store()
        return store.iter_embeddings(user_id, "weak_point", embedding_space=space)

    try:
        cached = await asyncio.to_thread(_load_cached_embeddings)
    except Exception as exc:
        logger.warning(
            "find_similar_weak_point cache lookup degraded to empty (vector backend unavailable): %s",
            exc,
        )
        cached = {}
    # Resolve a vector for every existing weak point — cache hits plus a single
    # batch embed for the misses — then do ONE matrix cosine + argmax, instead of
    # N reshape(1,-1) calls each recomputing new_vec's norm (cf. search_memory).
    indices: list[int] = []
    vectors: list = []
    missing_texts: list[str] = []
    missing_slots: list[int] = []

    for i, wp in enumerate(existing_points):
        if isinstance(wp, dict) and not active_weak_point(wp):
            continue
        point_text = wp.get("point", "") if isinstance(wp, dict) else str(wp)
        if not point_text:
            continue
        indices.append(i)
        # 缓存命中还需维度一致：换过 embedding 模型后旧缓存维度与 new_vec 不符，
        # 此时当作 miss 重嵌入 —— 既避免 np.stack 异维度崩溃，又顺带自愈缓存。
        if point_text in cached and cached[point_text].shape == new_vec.shape:
            vectors.append(cached[point_text])
        else:
            missing_slots.append(len(vectors))
            vectors.append(None)  # placeholder, filled after the batch embed
            missing_texts.append(point_text)

    # Embed uncached points once and write them back into `cached`, so a point
    # rewritten by an LLM UPDATE isn't re-embedded on every subsequent call.
    if missing_texts:
        embedded = await _embed_batch_with_space(missing_texts)
        for slot, text, (vec, vec_space) in zip(missing_slots, missing_texts, embedded):
            if vec_space != space:
                continue  # failed, or encoded by a different model: not comparable
            vec_np = np.array(vec, dtype=np.float32)
            vectors[slot] = vec_np
            cached[text] = vec_np

    if not vectors:
        return None

    # 维度过滤要在 stack 之前：批量 embed 失败时返回的零向量维度走探测/默认值，
    # 可能与缓存向量不同——混合维度会让 np.stack 直接抛 ValueError（第 421 行的
    # 守卫在 stack 之后，protect 不到）。逐条剔除异维向量，保持 indices 对齐。
    aligned = [
        (idx, vec) for idx, vec in zip(indices, vectors)
        if vec is not None and vec.shape == new_vec.shape
    ]
    if not aligned:
        logger.warning(
            "weak_point 去重维度不一致（全部候选与 new_vec %s 不符），跳过本次匹配。",
            new_vec.shape,
        )
        return None
    indices = [idx for idx, _ in aligned]
    matrix = np.stack([vec for _, vec in aligned])

    sims = _cosine_similarity(new_vec, matrix)
    best_pos = int(np.argmax(sims))
    if float(sims[best_pos]) >= threshold:
        return indices[best_pos]
    return None


# ── Maintenance ──


def _schedule_dim_self_heal_reembed() -> None:
    """Schedule background memory re-embed after a Qdrant dimension self-heal.

    Works from both the asyncio event loop thread (e.g. index_session_memory)
    and synchronous worker threads (e.g. rebuild_index_from_profile).
    """
    try:
        from backend.memory_reembed import schedule_memory_reembed
        from backend.utils.request_context import get_request_id

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            from backend.embedding_tasks import get_task_queue

            queue = get_task_queue()
            workers = getattr(queue, "_workers", None) or []
            loop = workers[0].get_loop() if workers else None
            if loop is not None and loop.is_running():
                rid = get_request_id() or None
                loop.call_soon_threadsafe(
                    lambda: schedule_memory_reembed("qdrant_dim_self_heal", request_id=rid),
                )
                return
        schedule_memory_reembed("qdrant_dim_self_heal")
    except Exception as exc:
        logger.warning("Failed to schedule memory re-embed after dim self-heal: %s", exc)


def _embed_batch_sync_chunked(texts: list[str]) -> tuple[list[np.ndarray], str]:
    """Synchronously embed texts in chunks of 10 and validate every vector."""
    CHUNK_SIZE = 10
    vectors: list[np.ndarray] = []
    spaces: set[str] = set()
    dimensions: set[int] = set()

    for i in range(0, len(texts), CHUNK_SIZE):
        chunk = texts[i:i + CHUNK_SIZE]
        raw_vecs, space = _embed_batch_sync_with_space(chunk)
        raw_vecs = list(raw_vecs)
        if len(raw_vecs) != len(chunk):
            raise IncompleteMemoryIndexError(
                "rebuild_index_from_profile: embedding batch returned "
                f"{len(raw_vecs)} vectors for {len(chunk)} texts"
            )
        for raw in raw_vecs:
            vec = np.asarray(raw, dtype=np.float32)
            if (
                vec.ndim != 1
                or vec.size == 0
                or not np.all(np.isfinite(vec))
                or not np.any(vec)
            ):
                raise IncompleteMemoryIndexError(
                    "rebuild_index_from_profile: invalid or zero embedding vector"
                )
            vectors.append(vec)
            dimensions.add(int(vec.size))
        spaces.add(space)

    if len(dimensions) != 1:
        raise IncompleteMemoryIndexError(
            f"rebuild_index_from_profile: mixed embedding dimensions {sorted(dimensions)}"
        )
    if len(spaces) != 1:
        raise IncompleteMemoryIndexError(
            "rebuild_index_from_profile: embedding space changed mid-rebuild"
        )
    if vectors:
        _remember_vector_dimension(vectors[0])
    return vectors, next(iter(spaces))


def rebuild_index_from_profile(user_id: str):
    """Rebuild weak_point vectors from current profile.json."""
    from backend.memory import _load_profile

    profile = _load_profile(user_id)
    weak_points = profile.get("weak_points", [])

    # Filter the wp dicts FIRST, then derive texts — zipping filtered texts
    # against the unfiltered weak_points list misaligns topic/created_at/
    # metadata for every record after a skipped (empty-point) entry.
    valid_wps = [
        wp for wp in weak_points
        if isinstance(wp, dict) and wp.get("id") and wp.get("point") and active_weak_point(wp)
    ]
    if not valid_wps:
        store = get_vector_store()
        store.delete_by_type(user_id, "weak_point")
        return

    texts = [wp["point"] for wp in valid_wps]
    # Embed and validate all texts BEFORE deleting existing vectors so an
    # embedding outage or invalid response never wipes the user's index.
    vectors, space = _embed_batch_sync_chunked(texts)
    now = datetime.now(timezone.utc).isoformat()

    records = [
        MemoryRecord(
            content=text,
            chunk_type="weak_point",
            topic=wp.get("topic"),
            session_id=None,
            embedding=vec,
            created_at=wp.get("first_seen") or now,
            metadata={"weak_point_id": wp["id"], "times_seen": wp.get("times_seen", 1)},
            embedding_space=space,
        )
        for text, vec, wp in zip(texts, vectors, valid_wps)
    ]
    store = get_vector_store()
    store.delete_by_type(user_id, "weak_point")
    store.add(user_id, records)
    if getattr(store, "consume_reembed_needed", lambda: False)():
        _schedule_dim_self_heal_reembed()
    store.cleanup_oldest(user_id, MAX_VECTORS_PER_USER)
    logger.info(f"Rebuilt {len(records)} weak_point vectors for user {user_id}.")
