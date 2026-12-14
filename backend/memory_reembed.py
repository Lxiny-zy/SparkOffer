"""Re-embed long-term memory rows produced in a different vector space.

Memory rows record the embedding space that produced them and searches only
rank rows from the query's space (see vector_memory). After the embedding
model changes, every old row drops out of recall until it is re-embedded from
its stored text. This job does that, at most MAX_VECTORS_PER_USER rows per
user, and is triggered at startup and after an embedding channel save.

The job is a cheap no-op when nothing is stale. It writes a vector only when
the instance that encoded it reports the job's target space; if the space
changes mid-run it stops and leaves the rest for the trigger of that change.
"""
import asyncio
import dataclasses
import logging

import numpy as np

from backend.vector_memory import (
    MAX_VECTORS_PER_USER,
    _embed_batch_with_space,
    current_embedding_space,
)
from backend.vector_store import get_vector_store

logger = logging.getLogger("uvicorn")

TASK_ID = "memory_reembed"

# Single flight within the process. The queue already deduplicates by task id;
# this also covers direct callers. Both flags are only touched on the event
# loop between awaits, so no lock is needed.
_running = False
_rerun_requested = False


def _usable(vec: np.ndarray) -> bool:
    return vec.ndim == 1 and vec.size > 0 and bool(np.all(np.isfinite(vec))) and bool(np.any(vec))


async def reembed_stale_memories(
    *, reason: str, raise_on_failure: bool = False,
) -> dict:
    """Re-embed every user's rows whose space differs from the current one.

    Returns counts: users touched, rows re-embedded, rows skipped (fetched but
    left stale because the run stopped), rows failed (no usable vector this
    time), and the target space. A call arriving while a run is active is
    coalesced: the active run makes one more pass after it finishes.

    When ``raise_on_failure`` is True (used by ``schedule_memory_reembed``), a
    pass that finishes with transient embedding failures (``counts["failed"] > 0``
    and not aborted due to ``space_changed`` / ``store_rejected``) raises a
    retryable ``RuntimeError`` so ``EmbeddingTaskQueue`` retries the job instead
    of marking it completed while historical rows remain unsearchable.
    """
    global _running, _rerun_requested
    if _running:
        _rerun_requested = True
        logger.info("Memory re-embed already running; rerun requested (%s)", reason)
        return {"coalesced": True}
    _running = True
    try:
        while True:
            _rerun_requested = False
            result = (
                await _reembed_pass(reason, raise_on_failure=True)
                if raise_on_failure
                else await _reembed_pass(reason)
            )
            if not _rerun_requested:
                return result
            reason = "rerun"
    finally:
        _running = False


async def _reembed_pass(reason: str, *, raise_on_failure: bool = False) -> dict:
    target = await asyncio.to_thread(current_embedding_space)
    store = await asyncio.to_thread(get_vector_store)
    users = await asyncio.to_thread(store.users_with_stale_records, target)
    counts = {"users": 0, "reembedded": 0, "skipped": 0, "failed": 0, "target": target}
    if not users:
        return counts

    logger.info(
        "Memory re-embed (%s): %d user(s) have rows outside space %s",
        reason, len(users), target[:12],
    )
    for position, user_id in enumerate(users):
        stale = await asyncio.to_thread(
            store.stale_records, user_id, target, MAX_VECTORS_PER_USER,
        )
        if not stale:
            continue
        counts["users"] += 1
        embedded = await _embed_batch_with_space([record.content for record in stale])

        replacements = []
        space_changed = False
        for record, (vec, space) in zip(stale, embedded):
            vec = np.asarray(vec, dtype=np.float32)
            if space is not None and space != target:
                space_changed = True
                counts["skipped"] += 1
            elif space is None or not _usable(vec):
                counts["failed"] += 1
            else:
                replacements.append(
                    dataclasses.replace(record, embedding=vec, embedding_space=target)
                )
        counts["failed"] += max(0, len(stale) - len(embedded))

        if replacements:
            try:
                await asyncio.to_thread(store.add, user_id, replacements)
            except RuntimeError as exc:
                # Qdrant refuses vectors whose dimension differs from the
                # collection. Retrying cannot fix that; it needs the migrate
                # script, so stop instead of looping through every user.
                logger.warning(
                    "Memory re-embed stopped: the vector store rejected the new "
                    "vectors (%s). Recreate the memory collection first.", exc,
                )
                counts["skipped"] += len(replacements)
                counts["stopped"] = "store_rejected"
                return counts
            counts["reembedded"] += len(replacements)
            # If Qdrant self-healed a dimension change during add(), clear its
            # flag and request one follow-up pass if any users still have parked
            # placeholder rows outside `users`.
            if getattr(store, "consume_reembed_needed", lambda: False)():
                global _rerun_requested
                _rerun_requested = True
            # A row removed by a concurrent cap cleanup may have been re-added.
            await asyncio.to_thread(store.cleanup_oldest, user_id, MAX_VECTORS_PER_USER)

        if space_changed:
            logger.warning(
                "Memory re-embed stopped: the embedding space changed during the "
                "run; %d user(s) left for the next trigger.", len(users) - position - 1,
            )
            counts["stopped"] = "space_changed"
            return counts

    level = logging.WARNING if counts["failed"] else logging.INFO
    logger.log(level, "Memory re-embed (%s) finished: %s", reason, counts)
    if raise_on_failure and counts["failed"] > 0:
        raise RuntimeError(
            f"Memory re-embed ({reason}) failed to embed {counts['failed']} stale row(s) "
            f"(reembedded={counts['reembedded']}, target={target[:12]}); retryable"
        )
    return counts


def schedule_memory_reembed(reason: str, *, request_id: str | None = None) -> bool:
    """Queue the re-embed job as low-priority background work.

    Must run on the event loop thread (the queue is an asyncio queue). Sync
    routes call it through anyio.from_thread and pass their request id, since
    that hop does not carry contextvars. A trigger while the job is pending or
    running coalesces into one follow-up run.
    """
    from backend.embedding_tasks import TaskPriority, get_task_queue
    from backend.utils import request_context

    tokens = request_context.bind(request_id=request_id) if request_id else []
    try:
        return get_task_queue().submit(
            TASK_ID,
            reembed_stale_memories,
            priority=TaskPriority.LOW,
            max_retries=2,
            label="重新嵌入长期记忆向量",
            coalesce=True,
            reason=reason,
            raise_on_failure=True,
        )
    finally:
        request_context.unbind(tokens)
