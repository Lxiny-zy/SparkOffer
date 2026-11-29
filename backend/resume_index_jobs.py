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
from collections.abc import AsyncIterator
from typing import Any

from backend.ai_runtime import bind_deadline, reset_deadline
from backend.config import settings
from backend.resume_card_index import ResumeIndexError, build_index
from backend.storage import resume_card_index as store
from backend.utils import request_context

logger = logging.getLogger("uvicorn")

MAX_CONCURRENT_BUILDS = 2
MAX_JOB_EVENTS = 200
INTERRUPTED_MESSAGE = "上次构建因服务重启而中断，请重新构建"
GENERIC_FAILURE = "简历索引构建失败，请稍后重试"


class BuildJob:
    def __init__(self, user_id: str):
        self.user_id = user_id
        self.events: list[dict[str, Any]] = []
        self.done = False
        self.task: asyncio.Task | None = None
        self._signal = asyncio.Event()

    def publish(self, event: dict[str, Any]) -> None:
        if len(self.events) >= MAX_JOB_EVENTS and event.get("type") == "progress":
            # Keep the log bounded; terminal events are always recorded.
            self.events[-1] = event
        else:
            self.events.append(event)
        self._wake()

    def finish(self) -> None:
        self.done = True
        self._wake()

    def _wake(self) -> None:
        signal, self._signal = self._signal, asyncio.Event()
        signal.set()

    async def follow(self) -> AsyncIterator[dict[str, Any]]:
        """Yield every event from the start, then live ones until the job ends."""
        cursor = 0
        while True:
            signal = self._signal
            while cursor < len(self.events):
                yield self.events[cursor]
                cursor += 1
            if self.done:
                return
            await signal.wait()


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


async def start_build(user_id: str) -> BuildJob:
    """Start a build, or return the one already running for this user."""
    running = current_job(user_id)
    if running is not None:
        return running
    job = BuildJob(user_id)
    _jobs[user_id] = job
    try:
        await asyncio.to_thread(store.mark_build_started, user_id)
    except Exception:
        _jobs.pop(user_id, None)
        raise
    origin = request_context.get_request_id() or request_context.new_request_id()
    # Fresh context: the job must not inherit the request's deadline or lease.
    job.task = asyncio.create_task(_run(job, origin), context=contextvars.Context())
    return job


async def _run(job: BuildJob, origin_request_id: str) -> None:
    user_id = job.user_id
    tokens = request_context.bind(
        request_id=origin_request_id, user_id=user_id, route="", stage="bg:resume_index",
    )
    deadline = bind_deadline(settings.ai_task_timeout_seconds)

    async def emit(message: str) -> None:
        job.publish({"type": "progress", "message": message})

    try:
        async with _build_slots():
            async with asyncio.timeout(settings.ai_task_timeout_seconds):
                index, resume, signature = await build_index(user_id, emit)
        await asyncio.to_thread(
            store.save_index, user_id,
            index=index, resume_sha256=resume.sha256,
            resume_filename=resume.filename, kb_signature=signature,
        )
        job.publish({"type": "complete", "data": {
            "stats": index["stats"],
            "binding_method": index["binding_method"],
            "warnings": index["warnings"],
        }})
    except asyncio.CancelledError:
        await _record_failure(user_id, INTERRUPTED_MESSAGE)
        job.publish({"type": "error", "message": INTERRUPTED_MESSAGE})
        raise
    except ResumeIndexError as exc:
        await _record_failure(user_id, str(exc))
        job.publish({"type": "error", "message": str(exc)})
    except TimeoutError:
        message = "简历索引构建超时，请稍后重试"
        await _record_failure(user_id, message)
        job.publish({"type": "error", "message": message})
    except Exception as exc:  # noqa: BLE001 — the job boundary must always record an outcome
        logger.error("Resume index build failed (%s)", type(exc).__name__)
        await _record_failure(user_id, GENERIC_FAILURE)
        job.publish({"type": "error", "message": GENERIC_FAILURE})
    finally:
        reset_deadline(deadline)
        request_context.unbind(tokens)
        job.finish()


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
