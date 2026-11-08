"""Request-wide deadlines and bounded admission shared by sync/async model calls.

Admission is process-scoped, matching the current single-worker deployment.
Synchronous SDK calls cannot be killed: the worker retains its slot until it
actually returns, while the waiting business operation stops at its deadline.
"""
from __future__ import annotations

import asyncio
import contextvars
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager
from dataclasses import dataclass, field

from backend.config import settings
from backend.utils.request_context import get_user_id

_DEADLINE = contextvars.ContextVar("ai_task_deadline", default=None)
_SYNC_WORKERS = ThreadPoolExecutor(max_workers=32, thread_name_prefix="llm-bounded")


class AIDeadlineExceeded(TimeoutError):
    """The task or logical-call budget expired, not a channel health failure."""


class AIQueueFull(RuntimeError):
    """Admission queue is bounded so overload is explicit."""


def bind_deadline(seconds: float):
    current = _DEADLINE.get()
    deadline = time.monotonic() + seconds
    return _DEADLINE.set(min(current, deadline) if current is not None else deadline)


def reset_deadline(token):
    _DEADLINE.reset(token)


def task_remaining() -> float | None:
    deadline = _DEADLINE.get()
    return None if deadline is None else max(0.0, deadline - time.monotonic())


@dataclass
class CallBudget:
    deadline: float
    attempts: int = 0
    call_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @classmethod
    def start(cls, timeout: float | None = None):
        deadline = time.monotonic() + (settings.ai_task_timeout_seconds if timeout is None else timeout)
        task_deadline = _DEADLINE.get()
        return cls(min(deadline, task_deadline) if task_deadline is not None else deadline)

    def remaining(self) -> float:
        value = self.deadline - time.monotonic()
        if value <= 0:
            raise AIDeadlineExceeded("本次 AI 处理已超时，请稍后重试")
        return value

    def attempt(self):
        self.remaining()
        if self.attempts >= settings.llm_max_attempts:
            raise AIDeadlineExceeded("本次 AI 请求已达到重试上限，请稍后重试")
        self.attempts += 1

    async def wait(self, awaitable):
        try:
            remaining = self.remaining()
        except AIDeadlineExceeded:
            if hasattr(awaitable, "close"):
                awaitable.close()
            raise
        try:
            return await asyncio.wait_for(awaitable, remaining)
        except TimeoutError as exc:
            raise AIDeadlineExceeded("本次 AI 处理已超时，请稍后重试") from exc

    async def backoff(self, seconds: float):
        if seconds >= self.remaining():
            raise AIDeadlineExceeded("剩余处理时间不足以重试")
        await asyncio.sleep(seconds)

    def backoff_sync(self, seconds: float):
        if seconds >= self.remaining():
            raise AIDeadlineExceeded("剩余处理时间不足以重试")
        time.sleep(seconds)


class Admission:
    def __init__(self, resource="llm"):
        self.resource = resource
        self.lock = threading.Lock()
        self.active = 0
        self.background_active = 0
        self.channels: dict[str, int] = {}
        self.users: dict[str, int] = {}
        self.waiters = 0

    def _limit(self, name):
        return getattr(settings, f"{self.resource}_{name}")

    def _take(self, channel: str, user: str, background=False) -> bool:
        with self.lock:
            if (self.active >= self._limit("concurrency")
                or self.channels.get(channel, 0) >= self._limit("channel_concurrency")
                or self.users.get(user, 0) >= self._limit("user_concurrency")):
                return False
            if background:
                # When capacity > 1, index rebuilds leave at least one slot for
                # interactive requests. Both lanes still share the total cap.
                background_limit = min(self._limit("background_concurrency"), max(1, self._limit("concurrency") - 1))
                if self.background_active >= background_limit:
                    return False
            self.active += 1
            self.background_active += int(background)
            self.channels[channel] = self.channels.get(channel, 0) + 1
            self.users[user] = self.users.get(user, 0) + 1
            return True

    def release(self, channel: str, user: str, background=False):
        with self.lock:
            self.active -= 1
            self.background_active -= int(background)
            for buckets, key in ((self.channels, channel), (self.users, user)):
                if buckets[key] == 1:
                    del buckets[key]
                else:
                    buckets[key] -= 1

    @contextmanager
    def _queued(self):
        with self.lock:
            if self.waiters >= self._limit("max_waiters"):
                raise AIQueueFull("AI 服务当前繁忙，请稍后重试")
            self.waiters += 1
        try:
            yield
        finally:
            with self.lock:
                self.waiters -= 1

    async def acquire(self, channel: str, budget: CallBudget, *, background=False) -> str:
        user = get_user_id() or "background"
        budget.remaining()
        if self._take(channel, user, background):
            return user
        with self._queued():
            while True:
                await asyncio.sleep(min(0.05, budget.remaining()))
                budget.remaining()
                if self._take(channel, user, background):
                    return user

    def acquire_sync(self, channel: str, budget: CallBudget, *, background=False) -> str:
        user = get_user_id() or "background"
        budget.remaining()
        if self._take(channel, user, background):
            return user
        with self._queued():
            while True:
                time.sleep(min(0.05, budget.remaining()))
                budget.remaining()
                if self._take(channel, user, background):
                    return user

    def run_sync(self, channel: str, budget: CallBudget, fn):
        user = self.acquire_sync(channel, budget)
        context = contextvars.copy_context()
        try:
            future = _SYNC_WORKERS.submit(context.run, fn)
        except BaseException:
            self.release(channel, user)
            raise
        # Do not release on timeout: the synchronous SDK may still be running.
        future.add_done_callback(lambda _future: self.release(channel, user))
        try:
            result = future.result(timeout=budget.remaining())
            budget.remaining()  # Fence a result that completed after its budget.
            return result
        except FutureTimeout as exc:
            raise AIDeadlineExceeded("本次 AI 处理已超时，请稍后重试") from exc


admission = Admission()
embedding_admission = Admission("embedding")
