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


class TurnBudgetExceeded(RuntimeError):
    """Turn-level model/tool call cap or explicit cancellation was reached.

    This is a turn-policy stop signal, NOT a provider/channel health failure:
    LLM failover must re-raise it immediately without retrying or cooling down
    the channel.
    """

    status_code: int = 409

    def __init__(self, code: str, detail: str = "", *, status_code: int = 409):
        self.code = code
        self.detail = detail or code
        self.status_code = status_code
        super().__init__(self.detail)


class TurnBudget:
    """Thread-safe turn-level budget fence shared across model and tool calls."""

    def __init__(
        self,
        *,
        max_model_calls: int | None = None,
        max_tool_calls: int | None = None,
        cancel_event: threading.Event | asyncio.Event | None = None,
        started_at: float | None = None,
    ):
        self.max_model_calls = max_model_calls
        self.max_tool_calls = max_tool_calls
        self.cancel_event = cancel_event
        self.started_at = time.monotonic() if started_at is None else float(started_at)
        self.model_calls: int = 0
        self.tool_calls: int = 0
        self._model_stages: list[str] = []
        self._tool_names: list[str] = []
        self._lock = threading.Lock()

    def is_cancelled(self) -> bool:
        event = self.cancel_event
        return bool(event is not None and event.is_set())

    def check_cancelled(self) -> None:
        if self.is_cancelled():
            raise TurnBudgetExceeded("TURN_CANCELLED", "当前回合已取消")

    def check_and_record_model_call(self, stage: str = "") -> int:
        with self._lock:
            if self.is_cancelled():
                raise TurnBudgetExceeded("TURN_CANCELLED", "当前回合已取消")
            if self.max_model_calls is not None and self.model_calls >= self.max_model_calls:
                raise TurnBudgetExceeded(
                    "MODEL_CALL_BUDGET_EXCEEDED",
                    f"本回合模型调用次数已达上限 ({self.max_model_calls})",
                )
            self.model_calls += 1
            if stage:
                self._model_stages.append(str(stage))
            return self.model_calls

    def check_and_record_tool_call(self, tool_name: str = "") -> int:
        with self._lock:
            if self.is_cancelled():
                raise TurnBudgetExceeded("TURN_CANCELLED", "当前回合已取消")
            if self.max_tool_calls is not None and self.tool_calls >= self.max_tool_calls:
                raise TurnBudgetExceeded(
                    "TOOL_CALL_BUDGET_EXCEEDED",
                    f"本回合工具调用次数已达上限 ({self.max_tool_calls})",
                )
            self.tool_calls += 1
            if tool_name:
                self._tool_names.append(str(tool_name))
            return self.tool_calls

    def active_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.started_at)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "model_calls": self.model_calls,
                "max_model_calls": self.max_model_calls,
                "tool_calls": self.tool_calls,
                "max_tool_calls": self.max_tool_calls,
                "cancelled": self.is_cancelled(),
                "active_seconds": round(self.active_seconds(), 3),
                "model_stages": list(self._model_stages),
                "tool_names": list(self._tool_names),
            }


_ACTIVE_TURN_BUDGET: contextvars.ContextVar[TurnBudget | None] = contextvars.ContextVar(
    "_ACTIVE_TURN_BUDGET", default=None,
)


def get_active_turn_budget() -> TurnBudget | None:
    return _ACTIVE_TURN_BUDGET.get()


def set_active_turn_budget(budget: TurnBudget | None) -> contextvars.Token:
    return _ACTIVE_TURN_BUDGET.set(budget)


@contextmanager
def turn_budget_scope(budget: TurnBudget | None):
    token = _ACTIVE_TURN_BUDGET.set(budget)
    try:
        yield budget
    finally:
        _ACTIVE_TURN_BUDGET.reset(token)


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
