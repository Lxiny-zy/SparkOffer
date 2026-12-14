"""Detached builds of the resume knowledge index.

A build costs two LLM calls and can take minutes, so it runs as its own task:
closing the browser only stops *observing* it. Observers replay the job's
event log from the start, so a reconnecting page catches up on progress.

Scope matches the rest of the backend: single process, in-memory registry.
A restart loses the running task; the ``building`` row it leaves behind is
closed as interrupted the next time its status is read, and the previous
index (if any) stays usable.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from backend.ai_runtime import bind_deadline, reset_deadline
from backend.config import settings
from backend.resume_card_index import (
    SUPPLEMENT_TOPIC_KEY,
    ResumeIndexError,
    build_index,
    knowledge_signature,
    supplement_gaps,
)
from backend.storage import resume_card_index as store
from backend.utils import request_context

logger = logging.getLogger("uvicorn")

MAX_CONCURRENT_BUILDS = 2
MAX_JOB_EVENTS = 200
INTERRUPTED_MESSAGE = "上次构建因服务重启而中断，请重新构建"
GENERIC_FAILURE = "简历索引构建失败，请稍后重试"


JobKind = Literal["build", "supplement"]


class ResumeIndexConflict(ValueError):
    """A resume index job of a different kind is already running for this user."""


class BuildJob:
    def __init__(self, user_id: str, kind: JobKind = "build"):
        self.user_id = user_id
        self.kind: JobKind = kind
        self.events: list[dict[str, Any]] = []
        self._entries: list[tuple[int, dict[str, Any]]] = []
        self._seq: int = 0
        self.done = False
        self.task: asyncio.Task | None = None
        self._signal = asyncio.Event()

    def publish(self, event: dict[str, Any]) -> None:
        self._seq += 1
        entry = (self._seq, event)
        if len(self.events) >= MAX_JOB_EVENTS and event.get("type") == "progress":
            # Keep the log bounded; overwrite the tail progress slot with a new
            # monotonic sequence number so live observers still receive it.
            self.events[-1] = event
            self._entries[-1] = entry
        else:
            self.events.append(event)
            self._entries.append(entry)
        self._wake()

    def finish(self) -> None:
        self.done = True
        self._wake()

    def _wake(self) -> None:
        signal, self._signal = self._signal, asyncio.Event()
        signal.set()

    async def follow(self, heartbeat_seconds: float = 30.0) -> AsyncIterator[dict[str, Any]]:
        """Yield every event from the start, then live ones until the job ends.

        Emits ``{"type": "ping"}`` on ``heartbeat_seconds`` idle intervals so
        proxies do not tear down long-running streams.
        """
        last_seq = 0
        while True:
            signal = self._signal
            pending = [(seq, ev) for seq, ev in self._entries if seq > last_seq]
            for seq, ev in pending:
                last_seq = seq
                yield ev
            if self.done:
                if any(seq > last_seq for seq, _ in self._entries):
                    continue
                return
            if self._signal is not signal:
                continue
            if heartbeat_seconds is None or heartbeat_seconds <= 0:
                await signal.wait()
                continue
            waiter = asyncio.create_task(signal.wait())
            try:
                done, _ = await asyncio.wait({waiter}, timeout=heartbeat_seconds)
                if not done:
                    waiter.cancel()
                    try:
                        await waiter
                    except asyncio.CancelledError:
                        pass
                    yield {"type": "ping"}
            except BaseException:
                waiter.cancel()
                try:
                    await waiter
                except asyncio.CancelledError:
                    pass
                raise


_jobs: dict[str, BuildJob] = {}
_slots: asyncio.Semaphore | None = None


def _build_slots() -> asyncio.Semaphore:
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(MAX_CONCURRENT_BUILDS)
    return _slots


def current_job(user_id: str) -> BuildJob | None:
    job = _jobs.get(user_id)
    return job if job is not None and not job.done else None


@dataclass(frozen=True)
class JobOutcome:
    """What a finished job persists and reports."""
    index: dict[str, Any]
    resume_sha256: str
    resume_filename: str
    kb_signature: str
    complete: dict[str, Any]


JobRunner = Callable[[Callable[[str], Awaitable[None]]], Awaitable[JobOutcome]]


async def start_build(user_id: str) -> BuildJob:
    """Start a full index build, or attach to whatever job is already running."""
    async def runner(emit) -> JobOutcome:
        # mark_build_started intentionally retains the previous successful
        # payload. Pass it through so a rebuild can keep stable resume point IDs
        # when the analyzer makes a small, unambiguous wording change.
        row = await asyncio.to_thread(store.get_index_row, user_id)
        previous_index = row.get("index") if row else None
        index, resume, signature = await build_index(
            user_id, emit, previous_index=previous_index,
        )
        return JobOutcome(
            index=index, resume_sha256=resume.sha256, resume_filename=resume.filename,
            kb_signature=signature,
            complete={
                "stats": index["stats"],
                "binding_method": index["binding_method"],
                "warnings": index["warnings"],
            },
        )

    return await _start(user_id, runner, kind="build", stage="bg:resume_index")


async def start_supplement(user_id: str, point_ids: list[str] | None) -> BuildJob:
    """Supplement knowledge-base gaps of the current index (one job per user)."""
    async def runner(emit) -> JobOutcome:
        row = await asyncio.to_thread(store.get_index_row, user_id)
        if not row or not row["index"]:
            raise ResumeIndexError("还没有简历知识索引，请先构建索引")
        index, report = await supplement_gaps(user_id, row["index"], emit, point_ids)
        # New notes must reach retrieval too (interview RAG, scattered mode).
        from backend.embedding_tasks import schedule_index_rebuild
        from backend.indexer import evict_topic_cache

        evict_topic_cache(SUPPLEMENT_TOPIC_KEY, user_id)
        schedule_index_rebuild(SUPPLEMENT_TOPIC_KEY, user_id, label="resume_gap_supplement")
        # The index now accounts for the files it just wrote: refresh the
        # signature so they don't read as an unexplained knowledge change.
        signature = await asyncio.to_thread(knowledge_signature, user_id)
        return JobOutcome(
            index=index, resume_sha256=row["resume_sha256"], resume_filename=row["resume_filename"],
            kb_signature=signature,
            complete={**report, "stats": index["stats"]},
        )

    return await _start(user_id, runner, kind="supplement", stage="bg:resume_gap_supplement")


async def _start(user_id: str, runner: JobRunner, *, kind: JobKind, stage: str) -> BuildJob:
    running = current_job(user_id)
    if running is not None:
        if running.kind != kind:
            if running.kind == "build":
                raise ResumeIndexConflict("简历知识索引正在构建中，请等待构建完成后再补写缺口")
            raise ResumeIndexConflict("知识库缺口正在补写中，请等待补写完成后再重建索引")
        return running
    job = BuildJob(user_id, kind=kind)
    _jobs[user_id] = job
    try:
        await asyncio.to_thread(store.mark_build_started, user_id)
    except BaseException:
        # Includes cancellation: a registered job with no task would never
        # finish, and every later build/supplement would attach to it.
        if _jobs.get(user_id) is job:
            _jobs.pop(user_id, None)
        raise
    origin = request_context.get_request_id() or request_context.new_request_id()
    # Fresh context: the job must not inherit the request's deadline or lease.
    job.task = asyncio.create_task(_run(job, runner, origin, stage), context=contextvars.Context())
    return job


async def _run(job: BuildJob, runner: JobRunner, origin_request_id: str, stage: str) -> None:
    user_id = job.user_id
    tokens = request_context.bind(
        request_id=origin_request_id, user_id=user_id, route="", stage=stage,
    )
    deadline = bind_deadline(settings.ai_task_timeout_seconds)

    async def emit(message: str) -> None:
        job.publish({"type": "progress", "message": message})

    try:
        async with _build_slots():
            async with asyncio.timeout(settings.ai_task_timeout_seconds):
                outcome = await runner(emit)
        await asyncio.to_thread(
            store.save_index, user_id,
            index=outcome.index, resume_sha256=outcome.resume_sha256,
            resume_filename=outcome.resume_filename, kb_signature=outcome.kb_signature,
        )
        job.publish({"type": "complete", "data": outcome.complete})
    except asyncio.CancelledError:
        await _record_failure(user_id, INTERRUPTED_MESSAGE)
        job.publish({"type": "error", "message": INTERRUPTED_MESSAGE})
        raise
    except ResumeIndexError as exc:
        await _record_failure(user_id, str(exc))
        job.publish({"type": "error", "message": str(exc)})
    except TimeoutError:
        message = "处理超时，请稍后重试"
        await _record_failure(user_id, message)
        job.publish({"type": "error", "message": message})
    except Exception as exc:  # noqa: BLE001 — the job boundary must always record an outcome
        logger.error("Resume index job failed (%s)", type(exc).__name__)
        await _record_failure(user_id, GENERIC_FAILURE)
        job.publish({"type": "error", "message": GENERIC_FAILURE})
    finally:
        reset_deadline(deadline)
        request_context.unbind(tokens)
        job.finish()
        if _jobs.get(user_id) is job:
            _jobs.pop(user_id, None)


async def stop() -> None:
    """Cancel and await all in-flight resume index jobs."""
    jobs = list(_jobs.values())
    tasks = [job.task for job in jobs if job.task is not None and not job.task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    for job in jobs:
        if _jobs.get(job.user_id) is job and (job.done or job.task is None or job.task.done()):
            _jobs.pop(job.user_id, None)


async def _record_failure(user_id: str, message: str) -> None:
    try:
        await asyncio.to_thread(store.mark_build_failed, user_id, message)
    except Exception as exc:  # noqa: BLE001
        logger.error("Unable to record resume index failure (%s)", type(exc).__name__)


def reconcile_status(user_id: str, row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Close a persisted ``building`` state that has no live worker (sync; DB)."""
    if row and row.get("build_status") == store.BUILD_RUNNING and current_job(user_id) is None:
        if store.mark_interrupted_if_running(user_id, INTERRUPTED_MESSAGE):
            return store.get_index_row(user_id)
    return row
