"""Background embedding task queue — fire-and-forget with retry, circuit breaker, and error isolation.

Design goals:
- Large knowledge base indexing runs purely in background (no HTTP timeout risk)
- Retry with exponential backoff for transient embedding API failures
- Circuit breaker prevents cascading failures when embedding service is down
- Task deduplication prevents redundant work
- Graceful degradation: failures are logged but never crash the main process
"""
import asyncio
import hashlib
import logging
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from backend.config import settings
from backend.utils import request_context

logger = logging.getLogger("uvicorn")


# ── Circuit Breaker ──

class CircuitState(Enum):
    CLOSED = "closed"       # Normal operation
    OPEN = "open"           # Failing, reject calls
    HALF_OPEN = "half_open" # Testing recovery


@dataclass(frozen=True)
class CircuitPermit:
    """Admission provenance for one circuit-breaker protected call."""
    half_open_epoch: int | None = None


class EmbeddingCircuitBreaker:
    """Circuit breaker for embedding API calls.

    Prevents cascading failures when the embedding service is unstable.
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout: float = 60.0,
        half_open_max_calls: int = 2,
    ):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.half_open_max_calls = half_open_max_calls

        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._success_count = 0
        self._last_failure_time = 0.0
        self._half_open_calls = 0
        self._half_open_epoch = 0
        # Counters are mutated from the worker loop AND from embedding worker
        # threads (asyncio.to_thread); guard every transition so updates aren't
        # lost and the breaker trips deterministically.
        self._lock = threading.Lock()

    def _maybe_recover_locked(self) -> None:
        """Promote OPEN → HALF_OPEN once the recovery window elapses. Caller holds _lock."""
        if self._state == CircuitState.OPEN:
            if time.time() - self._last_failure_time >= self.recovery_timeout:
                self._state = CircuitState.HALF_OPEN
                self._half_open_calls = 0
                self._success_count = 0
                self._half_open_epoch += 1
                logger.info("Embedding circuit breaker: OPEN → HALF_OPEN")

    @property
    def state(self) -> CircuitState:
        with self._lock:
            self._maybe_recover_locked()
            return self._state

    def acquire(self) -> CircuitPermit | None:
        """Acquire a call permit, retaining HALF_OPEN probe provenance."""
        with self._lock:
            self._maybe_recover_locked()
            if self._state == CircuitState.CLOSED:
                return CircuitPermit()
            if self._state == CircuitState.HALF_OPEN:
                # Admit at most half_open_max_calls probe calls. Previously
                # _half_open_calls was never incremented, so this throttle never
                # fired and every caller flooded a still-recovering service.
                if self._half_open_calls < self.half_open_max_calls:
                    self._half_open_calls += 1
                    return CircuitPermit(self._half_open_epoch)
                return None
            return None  # OPEN

    def can_execute(self) -> bool:
        """Backward-compatible boolean admission API.

        Internal concurrent callers use acquire() so completion/cancellation can
        be tied to the exact HALF_OPEN generation that admitted the request.
        """
        return self.acquire() is not None

    def record_success(self, permit: CircuitPermit | None = None):
        with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                if (
                    permit is None
                    or permit.half_open_epoch != self._half_open_epoch
                ):
                    # A completion without admission provenance cannot be
                    # associated with the current recovery probe.  In
                    # particular, a late legacy caller must not close the
                    # circuit or consume another probe's slot.
                    return
                self._half_open_calls = max(0, self._half_open_calls - 1)
                self._success_count += 1
                if self._success_count >= self.half_open_max_calls:
                    self._state = CircuitState.CLOSED
                    self._failure_count = 0
                    self._success_count = 0
                    self._half_open_calls = 0
                    logger.info("Embedding circuit breaker: HALF_OPEN → CLOSED (recovered)")
            else:
                self._failure_count = max(0, self._failure_count - 1)

    def record_failure(self, permit: CircuitPermit | None = None):
        with self._lock:
            # A request admitted before the current HALF_OPEN generation must
            # not fail the new recovery probe. Success and cancellation already
            # carry this provenance; failure must obey the same rule.
            if (
                self._state == CircuitState.HALF_OPEN
                and (
                    permit is None
                    or permit.half_open_epoch != self._half_open_epoch
                )
            ):
                # Tokenless completions are legacy/unadmitted callbacks. They
                # cannot be allowed to reopen or otherwise mutate HALF_OPEN.
                return
            self._failure_count += 1
            self._last_failure_time = time.time()
            if self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.OPEN
                self._half_open_calls = 0
                logger.warning("Embedding circuit breaker: HALF_OPEN → OPEN (still failing)")
            elif self._failure_count >= self.failure_threshold:
                self._state = CircuitState.OPEN
                logger.warning(
                    f"Embedding circuit breaker: CLOSED → OPEN "
                    f"(failures={self._failure_count}, threshold={self.failure_threshold})"
                )

    def release_probe(self, permit: CircuitPermit | None = None):
        """Release a HALF_OPEN admission when its task is cancelled."""
        with self._lock:
            if (
                self._state == CircuitState.HALF_OPEN
                and permit is not None
                and permit.half_open_epoch == self._half_open_epoch
            ):
                self._half_open_calls = max(0, self._half_open_calls - 1)

    def reset(self):
        with self._lock:
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._success_count = 0
            self._half_open_calls = 0


# Global circuit breaker instance — guards the retrieval / memory embedding path
# (vector_memory._embed*). Query-time, latency-sensitive.
_circuit_breaker = EmbeddingCircuitBreaker()

# Dedicated breaker for the background QUEUE (_execute_task gate). Kept SEPARATE
# from the retrieval breaker on purpose: previously both shared one global breaker,
# so a transient retrieval-path failure would trip it and then silently reject
# every queued KB rebuild ("嵌入服务持续不可用") WITHOUT issuing a single embedding
# request — looking exactly like "provider down" when the provider was fine.
# Higher threshold tolerates brief 429 bursts from bounded parallel index batches.
_queue_circuit_breaker = EmbeddingCircuitBreaker(failure_threshold=8, recovery_timeout=60.0)


def get_circuit_breaker() -> EmbeddingCircuitBreaker:
    return _circuit_breaker


def get_queue_circuit_breaker() -> EmbeddingCircuitBreaker:
    return _queue_circuit_breaker


# ── Background Task Queue ──

class TaskPriority(Enum):
    HIGH = 1      # Incremental inserts (small, fast)
    NORMAL = 2    # Profile rebuilds
    LOW = 3       # Full index rebuilds


@dataclass(order=True)
class EmbeddingTask:
    priority: int
    task_id: str = field(compare=False)
    func: Callable = field(compare=False)
    args: tuple = field(compare=False, default_factory=tuple)
    kwargs: dict = field(compare=False, default_factory=dict)
    max_retries: int = field(compare=False, default=3)
    retry_count: int = field(compare=False, default=0)
    created_at: float = field(compare=False, default_factory=time.time)
    # Optional metadata for status reporting (UI surfaced)
    user_id: str = field(compare=False, default="")
    topic: str = field(compare=False, default="")
    label: str = field(compare=False, default="")  # human-readable, e.g. "rebuild python"
    file_count: int = field(compare=False, default=0)
    # Correlation id of the request that queued this task, captured at submit
    # time. Workers are long-lived tasks created at startup, so they inherit the
    # startup context and NOT the submitter's — without carrying the id on the
    # task, a rebuild that fails minutes after its upload records against no
    # request at all, and "the upload succeeded but retrieval is empty" cannot be
    # traced from the id the user was shown. See utils/request_context.py.
    origin_request_id: str = field(compare=False, default="")


@dataclass
class TaskStatus:
    """Per-task status snapshot for UI polling."""
    task_id: str
    user_id: str
    topic: str
    label: str
    state: str  # pending | running | completed | failed
    submitted_at: float
    started_at: float = 0.0
    finished_at: float = 0.0
    file_count: int = 0
    retry_count: int = 0
    error: str = ""
    message: str = ""
    progress_done: int = 0   # embedded nodes so far (full rebuild only)
    progress_total: int = 0  # total nodes to embed; 0 = unknown / not started


@dataclass(frozen=True)
class TaskSubmitResult:
    """Synchronous result of putting a task into the in-process queue."""
    task_id: str
    submitted: bool
    reason: str | None = None


def _redact_task_error(exc: BaseException) -> str:
    """Redact API keys, proxy credentials, and URL query tokens from task logs."""
    from backend.utils.safe_logging import redact_secrets

    text = str(exc)
    try:
        from backend.ai_config import get_effective
        from backend.channel_manager import get_all_channels
        from backend.llm_provider import _redact_channel_error

        for ch in get_all_channels("embedding"):
            text = _redact_channel_error(text, ch)
        env_key = get_effective("embedding", "api_key")
        if env_key:
            text = text.replace(str(env_key), "[redacted]")
        text = _redact_channel_error(text)
    except Exception:
        pass
    text = re.sub(
        r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@",
        r"\1[redacted]@",
        text,
    )
    text = re.sub(
        r"([?&](?:api[-_]?key|key|access[-_]?token|auth[-_]?token|token|secret|password|passwd|sig|signature)=)([^&#\s\"']+)",
        r"\1[redacted]",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"(Bearer\s+)[^\s,;\"')\]]+", r"\1[redacted]", text, flags=re.IGNORECASE)
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "[redacted]", text)
    text = redact_secrets(text)
    return text[:400]


def _public_task_error(exc: BaseException) -> str:
    """Concise, non-sensitive Chinese summary for user-visible TaskStatus.error."""
    from backend.ai_runtime import AIDeadlineExceeded, AIQueueFull
    from backend.embedding_router import InvalidEmbedding
    from backend.indexer import IndexSnapshotChanged

    if isinstance(exc, FileNotFoundError):
        return "知识库源文件不存在，请刷新后重试"
    if isinstance(exc, IndexSnapshotChanged):
        return "索引构建期间源文件已变更，正在按最新内容更新"
    if isinstance(exc, ValueError) and not isinstance(exc, InvalidEmbedding):
        return "文档解析或参数异常，请检查上传文件内容"
    if isinstance(exc, (TimeoutError, AIDeadlineExceeded)):
        return "向量化请求超时，请稍后重试"
    if isinstance(exc, AIQueueFull):
        return "向量化队列繁忙，请稍后重试"
    return "向量索引任务执行失败，请稍后重试"


@contextmanager
def _ensure_request_id():
    if request_context.get_request_id():
        yield
        return
    tokens = request_context.bind(request_id=request_context.new_request_id())
    try:
        yield
    finally:
        request_context.unbind(tokens)


def _topic_exists_for_user(topic: str, user_id: str) -> bool:
    """Return False when user topics are initialized/mocked and ``topic`` was deleted."""
    import backend.indexer as _idx

    try:
        has_user_state = (
            settings.user_topics_path(user_id).exists()
            or settings.user_knowledge_path(user_id).exists()
            or _idx.load_topics is not _idx._ORIG_LOAD_TOPICS
        )
        if not has_user_state:
            return True
        return topic in _idx.load_topics(user_id)
    except Exception:
        return True


def _recover_lost_insert(topic: str, user_id: str, *, enqueue: bool = True) -> None:
    """The source append already committed; never silently drop its index update."""
    if not _topic_exists_for_user(topic, user_id):
        from backend.storage.rebuild_queue import delete_pending
        delete_pending(user_id, topic)
        logger.info("Skipping lost-insert recovery for deleted topic: %s/%s", user_id, topic)
        return
    from backend.indexer import mark_topic_index_dirty

    try:
        mark_topic_index_dirty(topic, user_id)
    except Exception:
        logger.exception("Could not mark stale index for %s/%s", user_id, topic)
    # A marker failure must not prevent scheduling, or vice versa. During
    # shutdown just record intent: starting a fresh worker here would race stop().
    if not enqueue:
        from backend.storage.rebuild_queue import mark_pending
        mark_pending(user_id, topic, reason="incremental insert interrupted")
        return
    rebuild = try_schedule_index_rebuild(topic, user_id)  # persists intent before submission
    if not rebuild.submitted:
        logger.warning("Recovery rebuild deferred for %s/%s: %s", user_id, topic, rebuild.reason)


class EmbeddingTaskQueue:
    """Async background task queue for embedding operations.

    Features:
    - Priority queue (HIGH > NORMAL > LOW)
    - Task deduplication by task_id
    - Retry with exponential backoff
    - Circuit breaker integration
    - Concurrent worker limit
    """

    def __init__(self, max_workers: int = 2, max_queue_size: int = 100):
        self._queue: asyncio.PriorityQueue = None  # Initialized lazily
        self._loop: asyncio.AbstractEventLoop | None = None
        self._state_lock = threading.RLock()
        self._active_tasks: set[str] = set()
        self._pending_ids: set[str] = set()
        # Latest coalesced rerun per task id. Rebuild requests arriving while a
        # build is pending/running must not be dropped: the source files may
        # have changed after that build took its snapshot.
        self._followup_tasks: dict[str, EmbeddingTask] = {}
        self._max_workers = max_workers
        self._max_queue_size = max_queue_size
        self._workers: list[asyncio.Task] = []
        # Detached background tasks (delayed retries + auto-start). Tracked so
        # they aren't GC'd mid-flight and can be cancelled on stop().
        self._bg_tasks: set[asyncio.Task] = set()
        # asyncio.to_thread cancellation does not stop its underlying thread.
        # Keep those executions alive and wait for them during stop() so an old
        # task cannot overlap a same-id task after restart.
        self._sync_executions: set[asyncio.Task] = set()
        self._started = False
        self._stopping = False
        self._epoch: int = 0
        self._inflight_enqueues: int = 0
        self._stats = {"completed": 0, "failed": 0, "retried": 0, "dropped": 0}
        # task_id -> TaskStatus. Bounded retention via _gc_statuses().
        self._statuses: dict[str, "TaskStatus"] = {}
        self._status_retention = 3600.0  # keep finished tasks 1 hour
        self._last_gc_at = 0.0           # rate-limit GC sweeps

    @staticmethod
    def _record_durable_failure(task: "EmbeddingTask", error: str) -> None:
        """Count terminal queue failures for rebuilds and memory syncs in durable ledgers.

        A task can fail before its callable starts (bounded queue, shutdown,
        or an open circuit). Those paths must consume the same durable retry
        budget as callable failures, otherwise every restart retries them forever.
        """
        if task.task_id.startswith("memory:") and task.user_id:
            session_id = task.args[0] if task.args else None
            sid = str(session_id or "").strip()
            if not sid:
                return
            try:
                from backend.storage.memory_sync_outbox import record_failure
                record_failure(
                    task.user_id,
                    sid,
                    error,
                    expected_hash=task.kwargs.get("outbox_hash"),
                )
            except Exception as exc:
                logger.warning(
                    "Could not record durable memory sync failure %s/%s: %s",
                    task.user_id, sid, exc,
                )
            return

        if not task.task_id.startswith("rebuild:") or not task.user_id or not task.topic:
            return
        try:
            from backend.storage.rebuild_queue import record_failure
            generation = task.kwargs.get("intent_generation")
            if generation:
                record_failure(task.user_id, task.topic, error, generation=generation)
            else:
                record_failure(task.user_id, task.topic, error)
        except Exception as exc:
            logger.warning(
                "Could not record durable rebuild queue failure %s/%s: %s",
                task.user_id, task.topic, exc,
            )

    async def start(self):
        """Start background workers."""
        with self._state_lock:
            if self._started:
                return
            if self._stopping:
                raise RuntimeError("Embedding task queue is still stopping")
            self._loop = asyncio.get_running_loop()
            self._queue = asyncio.PriorityQueue()
            self._started = True
            self._epoch += 1
        for i in range(self._max_workers):
            worker = asyncio.create_task(self._worker(f"embed-worker-{i}"))
            self._workers.append(worker)
        logger.info(f"Embedding task queue started with {self._max_workers} workers")

    async def stop(self):
        """Gracefully stop workers."""
        with self._state_lock:
            if self._stopping:
                return
            self._stopping = True
            self._epoch += 1
        completed = False
        try:
            with self._state_lock:
                abandoned_ids = (
                    set(self._pending_ids)
                    | set(self._active_tasks)
                    | set(self._followup_tasks)
                )
                self._started = False
            workers = list(self._workers)
            background = list(self._bg_tasks)
            for worker in workers:
                worker.cancel()
            for task in background:
                task.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)
            if background:
                await asyncio.gather(*background, return_exceptions=True)

            # Worker cancellation only detaches to_thread calls. Wait for those
            # real executions before clearing dedup state or permitting start().
            executions = list(self._sync_executions)
            if executions:
                await asyncio.gather(*executions, return_exceptions=True)

            self._workers.clear()
            self._bg_tasks.clear()

            if self._queue is not None:
                while True:
                    try:
                        queued = self._queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    abandoned_ids.add(queued.task_id)
                    self._queue.task_done()

            for task_id in abandoned_ids:
                self._mark_abandoned(task_id, "Embedding task queue stopped")
            with self._state_lock:
                self._pending_ids.clear()
                self._active_tasks.clear()
                self._followup_tasks.clear()
                self._inflight_enqueues = 0
                self._queue = None
                self._loop = None
            completed = True
        finally:
            # If stop itself is cancelled, keep start blocked: detached sync
            # executions may still be running and cannot safely overlap a restart.
            if completed:
                with self._state_lock:
                    self._stopping = False

    @property
    def is_stopping(self) -> bool:
        return self._stopping

    def _occupied_slots_unlocked(self) -> int:
        """Count physically queued items plus deferred submits not yet placed onto _queue."""
        queued = self._queue.qsize() if self._queue is not None else 0
        return queued + max(0, self._inflight_enqueues)

    def submit(
        self,
        task_id: str,
        func: Callable,
        *args,
        priority: TaskPriority = TaskPriority.NORMAL,
        max_retries: int = 3,
        user_id: str = "",
        topic: str = "",
        label: str = "",
        file_count: int = 0,
        coalesce: bool = False,
        **kwargs,
    ) -> bool:
        """Submit a task to the queue. Returns False if deduplicated or queue full.

        Optional metadata (user_id / topic / label / file_count) is surfaced via
        get_status() / list_statuses() so UI can poll progress.
        """
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        task = EmbeddingTask(
            priority=priority.value,
            task_id=task_id,
            func=func,
            args=args,
            kwargs=kwargs,
            max_retries=max_retries,
            user_id=user_id,
            topic=topic,
            label=label,
            file_count=file_count,
            # Captured here, on the submitting request's stack. Reading it inside
            # the worker would be too late — that context belongs to startup.
            origin_request_id=request_context.get_request_id(),
        )
        queue_full_dropped = False
        marshal_loop: asyncio.AbstractEventLoop | None = None
        should_auto_start = False
        submit_epoch = 0

        with self._state_lock:
            if self._stopping:
                self._stats["dropped"] += 1
                logger.warning("Embedding task queue is stopping, rejecting: %s", task_id)
                return False

            if task_id in self._pending_ids or task_id in self._active_tasks:
                if not coalesce:
                    logger.debug(f"Embedding task deduplicated: {task_id}")
                    return False
                previous = self._followup_tasks.get(task_id)
                if previous is not None:
                    # A force request is sticky; a later ordinary edit must not
                    # downgrade the already-requested full rebuild.
                    if (
                        "force_invalidate" in task.kwargs
                        or "force_invalidate" in previous.kwargs
                    ):
                        task.kwargs["force_invalidate"] = bool(
                            task.kwargs.get("force_invalidate")
                            or previous.kwargs.get("force_invalidate")
                        )
                self._followup_tasks[task_id] = task
                logger.info("Embedding task follow-up coalesced: %s", task_id)
                return True

            if not self._started and running_loop is None:
                self._stats["dropped"] += 1
                logger.warning(
                    "Embedding task queue not started and no running event loop, rejecting: %s",
                    task_id,
                )
                return False

            target_loop = self._loop
            on_queue_loop = (
                self._started
                and self._queue is not None
                and (target_loop is None or running_loop is target_loop)
            )
            queue_full = (
                self._max_queue_size > 0
                and self._occupied_slots_unlocked() >= self._max_queue_size
            )
            if queue_full:
                self._stats["dropped"] += 1
                queue_full_dropped = True
            else:
                # Reserve dedup id + publish a pending status synchronously, even when the
                # loop isn't up yet — otherwise concurrent submits in the startup window
                # would each enqueue a duplicate and get_status() would return None.
                self._pending_ids.add(task_id)
                self._statuses[task_id] = TaskStatus(
                    task_id=task_id, user_id=user_id, topic=topic, label=label,
                    state="pending", submitted_at=time.time(),
                    file_count=file_count, message="队列中，等待执行",
                )
                self._gc_statuses()

                if self._started:
                    if on_queue_loop and self._queue is not None:
                        try:
                            self._queue.put_nowait(task)
                        except asyncio.QueueFull:
                            self._pending_ids.discard(task_id)
                            self._statuses.pop(task_id, None)
                            self._stats["dropped"] += 1
                            queue_full_dropped = True
                    elif target_loop is not None and not target_loop.is_closed():
                        marshal_loop = target_loop
                        submit_epoch = self._epoch
                        self._inflight_enqueues += 1
                    else:
                        self._pending_ids.discard(task_id)
                        self._statuses.pop(task_id, None)
                        self._stats["dropped"] += 1
                        logger.warning(
                            "Embedding task queue loop unavailable, rejecting: %s",
                            task_id,
                        )
                        return False
                else:
                    should_auto_start = True
                    submit_epoch = self._epoch
                    self._inflight_enqueues += 1

        if queue_full_dropped:
            logger.warning(f"Embedding task queue full, dropping: {task_id}")
            self._record_durable_failure(task, "队列已满，重建任务未入队")
            return False

        if marshal_loop is not None:
            try:
                marshal_loop.call_soon_threadsafe(self._enqueue_on_loop, task, submit_epoch)
            except RuntimeError:
                with self._state_lock:
                    if self._epoch == submit_epoch:
                        self._inflight_enqueues = max(0, self._inflight_enqueues - 1)
                    self._pending_ids.discard(task_id)
                    self._statuses.pop(task_id, None)
                    self._stats["dropped"] += 1
                logger.warning(
                    "Embedding task queue loop closed while marshaling: %s",
                    task_id,
                )
                self._promote_followup(task_id)
                return False
        elif should_auto_start:
            # Loop not started yet: start it, then enqueue this exact task.
            self._track(self._auto_start_and_enqueue(task, submit_epoch))
        return True

    def _enqueue_on_loop(self, task: "EmbeddingTask", epoch: int | None = None) -> None:
        """Enqueue a cross-thread submitted task on the queue's owning event loop."""
        queue_full = False
        aborted = False
        stale_epoch = False
        with self._state_lock:
            if epoch is not None and self._epoch != epoch:
                stale_epoch = True
            else:
                if epoch is not None:
                    self._inflight_enqueues = max(0, self._inflight_enqueues - 1)
                if (
                    not self._started
                    or self._stopping
                    or self._queue is None
                    or task.task_id not in self._pending_ids
                ):
                    self._pending_ids.discard(task.task_id)
                    aborted = True
                else:
                    try:
                        self._queue.put_nowait(task)
                    except asyncio.QueueFull:
                        self._pending_ids.discard(task.task_id)
                        self._stats["dropped"] += 1
                        self._update_status(
                            task.task_id, state="failed",
                            finished_at=time.time(), error="队列已满",
                        )
                        queue_full = True
        if stale_epoch:
            logger.debug("Ignoring stale cross-thread enqueue for %s (epoch=%s)", task.task_id, epoch)
            return
        if aborted:
            self._mark_abandoned(task.task_id, "Embedding task queue stopped")
            self._promote_followup(task.task_id)
        elif queue_full:
            logger.warning("Embedding task queue full, dropping: %s", task.task_id)
            self._record_durable_failure(task, "队列已满，重建任务未入队")
            if task.task_id.startswith("insert:"):
                _recover_lost_insert(task.topic, task.user_id)
            self._promote_followup(task.task_id)

    async def _auto_start_and_enqueue(self, task: "EmbeddingTask", expected_epoch: int | None = None):
        slot_released = False
        def _release_inflight_unlocked() -> None:
            nonlocal slot_released
            if not slot_released and expected_epoch is not None:
                self._inflight_enqueues = max(0, self._inflight_enqueues - 1)
                slot_released = True
        try:
            with self._state_lock:
                if (
                    self._stopping
                    or (expected_epoch is not None and self._epoch != expected_epoch and not self._started)
                    or task.task_id not in self._pending_ids
                ):
                    _release_inflight_unlocked()
                    self._pending_ids.discard(task.task_id)
                    self._mark_abandoned(task.task_id, "Embedding task queue stopped")
                    self._promote_followup(task.task_id)
                    return
            await self.start()
            aborted = False
            with self._state_lock:
                _release_inflight_unlocked()
                if (
                    not self._started
                    or self._stopping
                    or self._queue is None
                    or task.task_id not in self._pending_ids
                ):
                    self._pending_ids.discard(task.task_id)
                    aborted = True
                else:
                    self._queue.put_nowait(task)
            if aborted:
                self._mark_abandoned(task.task_id, "Embedding task queue stopped")
                self._promote_followup(task.task_id)
        except asyncio.CancelledError:
            with self._state_lock:
                _release_inflight_unlocked()
                self._pending_ids.discard(task.task_id)
            self._mark_abandoned(task.task_id, "Embedding task enqueue cancelled")
            self._promote_followup(task.task_id)
            raise
        except asyncio.QueueFull:
            with self._state_lock:
                _release_inflight_unlocked()
                self._pending_ids.discard(task.task_id)
                self._stats["dropped"] += 1
            logger.warning(f"Embedding task queue full, dropping: {task.task_id}")
            self._record_durable_failure(task, "队列已满，重建任务未入队")
            if task.task_id.startswith("insert:"):
                _recover_lost_insert(task.topic, task.user_id)
            self._update_status(task.task_id, state="failed",
                                finished_at=time.time(), error="队列已满")
            self._promote_followup(task.task_id)
        except Exception:
            with self._state_lock:
                _release_inflight_unlocked()
                self._pending_ids.discard(task.task_id)
            self._mark_abandoned(task.task_id, "Embedding task enqueue failed")
            self._promote_followup(task.task_id)
            raise

    async def _enqueue_when_space(self, task: "EmbeddingTask", epoch: int | None = None):
        """Enqueue an accepted follow-up without occupying a worker."""
        try:
            with self._state_lock:
                if epoch is not None and self._epoch != epoch:
                    return
                if (
                    not self._started
                    or self._stopping
                    or self._queue is None
                    or task.task_id not in self._pending_ids
                ):
                    self._pending_ids.discard(task.task_id)
                    self._mark_abandoned(task.task_id, "Embedding task queue stopped")
                    return
                q = self._queue
            await q.put(task)
        except asyncio.CancelledError:
            with self._state_lock:
                if epoch is None or self._epoch == epoch:
                    self._pending_ids.discard(task.task_id)
            self._mark_abandoned(task.task_id, "Follow-up enqueue cancelled")
            raise
        except Exception:
            with self._state_lock:
                if epoch is None or self._epoch == epoch:
                    self._pending_ids.discard(task.task_id)
            self._mark_abandoned(task.task_id, "Follow-up enqueue failed")
            raise

    def _promote_followup(self, task_id: str) -> None:
        """Move a coalesced rerun into the queue after a terminal attempt."""
        with self._state_lock:
            if not self._started or self._stopping or self._queue is None:
                return
            followup = self._followup_tasks.pop(task_id, None)
            if followup is None:
                return
            self._pending_ids.add(task_id)
            self._statuses[task_id] = TaskStatus(
                task_id=task_id,
                user_id=followup.user_id,
                topic=followup.topic,
                label=followup.label,
                state="pending",
                submitted_at=time.time(),
                file_count=followup.file_count,
                message="Source changed; follow-up rebuild queued",
            )
            epoch = self._epoch
        self._track(self._enqueue_when_space(followup, epoch))

    def _track(self, coro) -> asyncio.Task:
        """Run a detached coroutine, keeping a reference so it isn't GC'd mid-flight
        and surfacing any exception in the logs."""
        t = asyncio.create_task(coro)
        self._bg_tasks.add(t)
        t.add_done_callback(self._on_bg_done)
        return t

    def _on_bg_done(self, t: asyncio.Task):
        self._bg_tasks.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc is not None:
                logger.error(f"Embedding queue background task errored: {exc}")

    def _track_sync_execution(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._sync_executions.add(task)
        task.add_done_callback(self._on_sync_execution_done)
        return task

    def _on_sync_execution_done(self, task: asyncio.Task) -> None:
        self._sync_executions.discard(task)
        if not task.cancelled():
            # Retrieve an exception even if its worker was cancelled and no
            # longer awaits the shielded task.
            task.exception()

    def _mark_abandoned(self, task_id: str, error: str) -> None:
        recover_args: tuple[str, str] | None = None
        with self._state_lock:
            status = self._statuses.get(task_id)
            if status is None or status.state not in {"pending", "running"}:
                return
            self._update_status(
                task_id,
                state="failed",
                finished_at=time.time(),
                error=error,
                message=error,
            )
            if task_id.startswith("insert:") and status.user_id and status.topic:
                recover_args = (status.topic, status.user_id)
        if recover_args is not None:
            _recover_lost_insert(recover_args[0], recover_args[1], enqueue=False)

    def _spawn_retry(self, task: EmbeddingTask, delay: float):
        """Reserve the dedup id and schedule a delayed re-enqueue off the worker."""
        with self._state_lock:
            if not self._started or self._stopping:
                return
            self._pending_ids.add(task.task_id)
            epoch = self._epoch
        self._track(self._schedule_retry(task, delay, epoch))

    async def _schedule_retry(self, task: EmbeddingTask, delay: float, epoch: int | None = None):
        """Re-enqueue `task` after `delay`s WITHOUT occupying a worker.

        The worker returns as soon as it spawns this, so the backoff sleep no
        longer pins it (which previously starved every other queued task during
        a retry). Uses put_nowait: a full queue drops the retry instead of
        deadlocking — a blocking put run inside a worker can wedge all workers
        once the queue fills and every worker is awaiting put."""
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            with self._state_lock:
                if epoch is None or self._epoch == epoch:
                    self._pending_ids.discard(task.task_id)
            raise
        stopped = False
        queue_full = False
        with self._state_lock:
            if epoch is not None and self._epoch != epoch:
                return
            if not self._started or self._stopping or self._queue is None:
                self._pending_ids.discard(task.task_id)
                stopped = True
            elif epoch is not None and task.task_id not in self._pending_ids:
                return
            elif self._max_queue_size > 0 and self._occupied_slots_unlocked() >= self._max_queue_size:
                self._pending_ids.discard(task.task_id)
                self._stats["dropped"] += 1
                queue_full = True
            else:
                try:
                    self._queue.put_nowait(task)
                except asyncio.QueueFull:
                    self._pending_ids.discard(task.task_id)
                    self._stats["dropped"] += 1
                    queue_full = True
        if stopped:
            self._mark_abandoned(task.task_id, "Embedding task queue stopped")
            return
        if queue_full:
            logger.warning(f"Embedding task queue full, dropping retry: {task.task_id}")
            self._record_durable_failure(task, "队列已满，重建重试已丢弃")
            if task.task_id.startswith("insert:"):
                _recover_lost_insert(task.topic, task.user_id)
            self._update_status(task.task_id, state="failed",
                                finished_at=time.time(), error="队列已满，重试已丢弃")
            self._promote_followup(task.task_id)

    async def _worker(self, name: str):
        """Worker loop: pull tasks and execute with retry."""
        while self._started:
            try:
                task: EmbeddingTask = await asyncio.wait_for(
                    self._queue.get(), timeout=5.0
                )
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            with self._state_lock:
                self._pending_ids.discard(task.task_id)
                self._active_tasks.add(task.task_id)
                self._update_status(task.task_id,
                                    state="running", started_at=time.time(),
                                    message="正在执行")

            # Re-bind the queueing request's correlation context for the whole
            # attempt. Everything downstream inherits it: _execute_task's retry /
            # failure logs, the task function itself (asyncio.to_thread copies the
            # context, so build_topic_index and rebuild_queue.record_failure are
            # covered), and therefore the error ring buffer. `route` stays empty
            # and `stage` marks this as deferred work, so a background record is
            # never mistaken for the request itself.
            tokens = request_context.bind(
                request_id=task.origin_request_id,
                user_id=task.user_id,
                route="",
                stage=f"bg:{task.task_id.split(':', 1)[0]}",
            )
            try:
                await self._execute_task(task)
            except Exception as e:
                logger.error("[%s] Unhandled error in task %s: %s", name, task.task_id, _redact_task_error(e))
                self._update_status(task.task_id, state="failed",
                                    finished_at=time.time(), error=_public_task_error(e))
            finally:
                request_context.unbind(tokens)
                with self._state_lock:
                    self._active_tasks.discard(task.task_id)
                    still_pending = task.task_id in self._pending_ids
                self._queue.task_done()
                # A retry reserves pending_ids. Only promote a dirty rerun once
                # the current attempt is terminal; otherwise it would run in
                # parallel with its retry under the same id.
                if not still_pending:
                    self._promote_followup(task.task_id)
                self._gc_statuses()

    async def _execute_task(self, task: EmbeddingTask):
        """Execute a single task with circuit breaker and retry logic."""
        cb = get_queue_circuit_breaker()

        permit = cb.acquire()
        if permit is None:
            # Circuit is open — re-enqueue after the recovery timeout WITHOUT
            # sleeping here (that would pin this worker for ~recovery_timeout,
            # starving the rest of the queue). _spawn_retry defers the put.
            if task.retry_count < task.max_retries:
                task.retry_count += 1
                backoff = cb.recovery_timeout + 5.0
                logger.info(
                    f"Circuit breaker OPEN, deferring task {task.task_id} for {backoff:.0f}s"
                )
                self._update_status(task.task_id, state="pending",
                                    message=f"嵌入任务队列熔断中（近期连续失败），{backoff:.0f}s 后重试")
                self._spawn_retry(task, backoff)
            else:
                with self._state_lock:
                    self._stats["failed"] += 1
                logger.warning(f"Task {task.task_id} exhausted retries (circuit open)")
                self._record_durable_failure(
                    task, "嵌入任务连续失败触发队列熔断，重建任务已耗尽重试"
                )
                if task.task_id.startswith("insert:"):
                    _recover_lost_insert(task.topic, task.user_id)
                self._update_status(task.task_id, state="failed",
                                    finished_at=time.time(),
                                    error="嵌入任务连续失败触发队列熔断，请查看后端日志定位首个失败原因")
            return

        try:
            # Execute the task function
            if asyncio.iscoroutinefunction(task.func):
                await task.func(*task.args, **task.kwargs)
            else:
                execution = self._track_sync_execution(
                    asyncio.to_thread(task.func, *task.args, **task.kwargs)
                )
                await asyncio.shield(execution)

            cb.record_success(permit)
            with self._state_lock:
                self._stats["completed"] += 1
            logger.debug(f"Embedding task completed: {task.task_id}")
            self._update_status(task.task_id, state="completed",
                                finished_at=time.time(), message="完成")

        except asyncio.CancelledError:
            cb.release_probe(permit)
            raise
        except Exception as e:
            from backend.embedding_router import InvalidEmbedding
            from backend.indexer import IndexNotReady, IndexSnapshotChanged

            is_local_state_error = (
                isinstance(e, (ValueError, FileNotFoundError, IndexSnapshotChanged, IndexNotReady))
                and not isinstance(e, InvalidEmbedding)
            )
            if is_local_state_error:
                cb.release_probe(permit)
            else:
                cb.record_failure(permit)

            if isinstance(e, IndexNotReady) and task.task_id.startswith("insert:"):
                logger.info(
                    "Embedding task %s index not ready (%s); recovering via rebuild without retries",
                    task.task_id, _redact_task_error(e),
                )
                _recover_lost_insert(task.topic, task.user_id)
                self._update_status(
                    task.task_id,
                    state="completed",
                    finished_at=time.time(),
                    message="基础索引未就绪，已转为后台重建",
                )
                return

            with self._state_lock:
                has_followup = task.task_id in self._followup_tasks
            if isinstance(e, IndexSnapshotChanged) and has_followup:
                logger.info(
                    "Embedding task %s snapshot changed with follow-up pending; skipping stale retry",
                    task.task_id,
                )
                return

            redacted_err = _redact_task_error(e)
            if task.retry_count < task.max_retries:
                task.retry_count += 1
                with self._state_lock:
                    self._stats["retried"] += 1
                # Exponential backoff: 2s, 4s, 8s. Computed from retry_count-1
                # because retry_count was just incremented above (so the first
                # retry waits 2s, not 4s).
                backoff = min(2 ** (task.retry_count - 1) * 2, 30)
                logger.warning(
                    "Embedding task %s failed (attempt %d/%d), retrying in %ss: %s",
                    task.task_id, task.retry_count, task.max_retries, backoff, redacted_err,
                )
                # Defer the re-enqueue to a detached task so the backoff doesn't
                # occupy this worker, and use put_nowait (never a blocking put).
                self._update_status(
                    task.task_id, retry_count=task.retry_count, state="pending",
                    message=f"失败重试 {task.retry_count}/{task.max_retries}，{backoff}s 后重试",
                )
                self._spawn_retry(task, backoff)
            else:
                with self._state_lock:
                    self._stats["failed"] += 1
                logger.error(
                    "Embedding task %s permanently failed after %d retries: %s",
                    task.task_id, task.max_retries, redacted_err,
                )
                self._record_durable_failure(task, f"{type(e).__name__}: {redacted_err}")
                if task.task_id.startswith("insert:"):
                    _recover_lost_insert(task.topic, task.user_id)
                self._update_status(task.task_id, state="failed",
                                    finished_at=time.time(), error=_public_task_error(e))

    def get_stats(self) -> dict:
        with self._state_lock:
            q = self._queue
            stats_copy = dict(self._stats)
            active_count = len(self._active_tasks)
        return {
            **stats_copy,
            "queue_size": q.qsize() if q else 0,
            "active": active_count,
            "circuit_state": _circuit_breaker.state.value,
            "queue_circuit_state": _queue_circuit_breaker.state.value,
        }

    # ── Status tracking API ──

    def _update_status(self, task_id: str, **patch):
        """Apply attribute updates to a TaskStatus entry if present."""
        with self._state_lock:
            st = self._statuses.get(task_id)
            if st is None:
                return
            for k, v in patch.items():
                if hasattr(st, k):
                    setattr(st, k, v)

    def set_progress(self, task_id: str, done: int, total: int):
        """Report embedding progress for a running task (called from the build thread).

        Surfaced via get_status()/list_statuses() so the UI can render a real
        progress bar instead of just an elapsed timer. Also refreshes `message`
        so even a text-only client shows forward movement.
        """
        with self._state_lock:
            st = self._statuses.get(task_id)
            if st is None:
                return
            st.progress_done = done
            st.progress_total = total
            if total > 0:
                st.message = f"嵌入向量 {done}/{total}"

    def _gc_statuses(self, *, force: bool = False):
        """Drop finished statuses older than retention window to bound memory.

        Rate-limited to at most once per minute unless force=True. Called both
        from submit() (new task arriving) and from worker (task completing) so
        long-idle queues don't permanently leak status entries.
        """
        with self._state_lock:
            now = time.time()
            if not force and now - self._last_gc_at < 60.0:
                return
            self._last_gc_at = now
            cutoff = now - self._status_retention
            stale = [
                tid for tid, st in self._statuses.items()
                if st.state in ("completed", "failed") and st.finished_at and st.finished_at < cutoff
            ]
            for tid in stale:
                self._statuses.pop(tid, None)

    def get_status(self, task_id: str) -> "TaskStatus | None":
        with self._state_lock:
            return self._statuses.get(task_id)

    def list_statuses(self, user_id: str | None = None,
                      task_id_prefix: str | None = None,
                      limit: int = 50) -> list["TaskStatus"]:
        """Return statuses optionally filtered by user / id prefix, newest first."""
        with self._state_lock:
            items = list(self._statuses.values())
        if user_id:
            items = [s for s in items if s.user_id == user_id]
        if task_id_prefix:
            items = [s for s in items if s.task_id.startswith(task_id_prefix)]
        items.sort(key=lambda s: s.submitted_at, reverse=True)
        return items[:limit]


# Global task queue singleton
_task_queue = EmbeddingTaskQueue(
    max_workers=settings.embedding_queue_workers,
    max_queue_size=settings.embedding_queue_max_size,
)


def get_task_queue() -> EmbeddingTaskQueue:
    return _task_queue


# ── Convenience functions for common embedding background tasks ──

def try_schedule_index_rebuild(topic: str, user_id: str, file_count: int = 0,
                               label: str | None = None,
                               force_invalidate: bool = False, *, passive: bool = False,
                               recovery_generation: str | None = None) -> TaskSubmitResult:
    """Schedule a topic index rebuild and expose whether it really entered the queue."""
    task_id = f"rebuild:{user_id}:{topic}"
    inflight = _task_queue.get_status(task_id)
    is_inflight = bool(inflight and inflight.state in {"pending", "running"})
    with _ensure_request_id():
        # Durable intent BEFORE submitting: the in-process queue does not survive a
        # restart, so without this marker a rebuild interrupted by a deploy/OOM/reboot
        # is lost silently and retrieval degrades to empty context indefinitely.
        # Recorded even when the submit below is rejected — queue_full is precisely
        # the case that most needs recovering on the next start.
        generation = recovery_generation
        if recovery_generation is None:
            try:
                from backend.storage.rebuild_queue import mark_pending
                intent = mark_pending(user_id, topic, reason="scheduled", force_invalidate=force_invalidate, passive=passive)
                if intent is not None:
                    if intent.status == "failed":
                        return TaskSubmitResult(task_id=task_id, submitted=False, reason="retry_exhausted")
                    generation = intent.generation
                    force_invalidate = intent.force_invalidate
            except Exception as exc:
                logger.warning("Could not persist rebuild intent for %s/%s: %s", user_id, topic, exc)
        submitted = _task_queue.submit(
            task_id,
            _do_index_rebuild,
            topic, user_id,
            priority=TaskPriority.LOW,
            max_retries=2,
            user_id=user_id,
            topic=topic,
            label=label or f"重建 {topic} 向量索引",
            file_count=file_count,
            force_invalidate=force_invalidate,
            intent_generation=generation,
            coalesce=not passive and recovery_generation is None,
        )
    if submitted:
        return TaskSubmitResult(
            task_id=task_id, submitted=True,
            reason="followup_queued" if is_inflight else None,
        )

    status = _task_queue.get_status(task_id)
    if _task_queue.is_stopping:
        reason = "queue_stopping"
    elif status and status.state in {"pending", "running"}:
        reason = "already_queued"
    else:
        reason = "queue_full"
    return TaskSubmitResult(task_id=task_id, submitted=False, reason=reason)


def schedule_index_rebuild(topic: str, user_id: str, file_count: int = 0,
                           label: str | None = None,
                           force_invalidate: bool = False, *, passive: bool = False) -> str:
    """Schedule a topic index rebuild in background and return its task_id.

    This compatibility wrapper intentionally keeps the old return type. Callers
    that need to distinguish queued / deduplicated / dropped should use
    try_schedule_index_rebuild().
    """
    result = try_schedule_index_rebuild(
        topic, user_id, file_count=file_count, label=label,
        force_invalidate=force_invalidate, passive=passive,
    )
    if not result.submitted and result.reason in {"queue_full", "queue_stopping"}:
        # Source-mutating compatibility callers historically ignore the submit
        # result.  Preserve correctness when the bounded queue rejects work by
        # invalidating only the fingerprint: retrieval can no longer re-cache
        # stale vectors and will rebuild from the source of truth.
        from backend.indexer import mark_topic_index_dirty

        mark_topic_index_dirty(topic, user_id)
    return result.task_id


def schedule_shared_seed_build(dir_name: str, *, force: bool = False) -> bool:
    """Enqueue a deduplicated background build for one global shared-seed topic."""
    if not dir_name:
        return False
    task_id = f"shared_seed:{dir_name}"
    if not force:
        status = _task_queue.get_status(task_id)
        if status is not None:
            if status.state in {"pending", "running"}:
                return False
            if status.state == "failed" and status.finished_at and (time.time() - status.finished_at) < 60.0:
                return False
    has_loop = False
    try:
        asyncio.get_running_loop()
        has_loop = True
    except RuntimeError:
        has_loop = False
    if not _task_queue._started and not has_loop:
        return False
    with _ensure_request_id():
        return _task_queue.submit(
            task_id,
            _do_shared_seed_build,
            dir_name,
            force=force,
            priority=TaskPriority.LOW,
            max_retries=2,
            topic=dir_name,
            label=f"构建共享知识库 {dir_name}",
            coalesce=force,
        )


def schedule_incremental_insert(
    topic: str, user_id: str, text: str, source: str = "auto_evolution",
) -> bool:
    """Schedule an incremental index insert in background."""
    # Hash the full text (not hash(text) % 10000): the modulo bucketed distinct
    # fragments into 10k slots, so two different texts for the same (user, topic)
    # could collide and the second was silently dropped as a "duplicate".
    text_key = hashlib.md5(text.encode("utf-8")).hexdigest()[:16]
    task_id = f"insert:{user_id}:{topic}:{source}:{text_key}"
    with _ensure_request_id():
        submitted = _task_queue.submit(
            task_id,
            _do_incremental_insert,
            topic, user_id, text, source,
            priority=TaskPriority.HIGH,
            max_retries=3,
            user_id=user_id, topic=topic,
        )
    if not submitted:
        # Callers append to the source file before scheduling.  If this exact
        # insert is deduplicated or the bounded queue is full, force subsequent
        # retrieval to rebuild from that durable source instead of serving an
        # indefinitely stale persisted index.
        _recover_lost_insert(topic, user_id)
    return submitted


def schedule_profile_vector_rebuild(user_id: str):
    """Schedule a profile vector index rebuild in background."""
    task_id = f"profile_rebuild:{user_id}"
    with _ensure_request_id():
        _task_queue.submit(
            task_id,
            _do_profile_vector_rebuild,
            user_id,
            priority=TaskPriority.NORMAL,
            max_retries=2,
            user_id=user_id,
        )


def schedule_session_memory_index(
    session_id: str | None,
    topic: str | None,
    summary: str,
    weak_points: list[dict],
    user_id: str,
    strong_points: list[dict] | None = None,
    insight_text: str = "",
    *,
    operation_id: str = "",
    outbox_hash: str | None = None,
) -> bool:
    """Schedule session memory indexing in background with crash-safe outbox intent."""
    uid = str(user_id or "").strip()
    sid = str(session_id or "").strip()
    resolved_hash = outbox_hash
    if sid and uid and resolved_hash is None:
        try:
            from backend.storage import memory_sync_outbox
            resolved_hash = memory_sync_outbox.mark_pending(
                uid,
                sid,
                {
                    "topic": topic,
                    "summary": summary,
                    "weak_points": weak_points,
                    "strong_points": strong_points,
                    "insight_text": insight_text,
                },
                operation_id=operation_id,
                topic=topic or "",
            ) or None
        except Exception as exc:
            logger.warning("Could not persist memory sync intent for %s/%s: %s", uid, sid, exc)

    task_id = f"memory:{uid}:{sid}" if sid else f"memory:{uid}:none:{time.time():.0f}"
    with _ensure_request_id():
        return _task_queue.submit(
            task_id,
            _do_session_memory_index,
            session_id, topic, summary, weak_points, user_id, strong_points, insight_text,
            priority=TaskPriority.HIGH,
            max_retries=3,
            user_id=user_id,
            topic=topic or "",
            coalesce=bool(sid),
            outbox_hash=resolved_hash,
        )


_ORIG_SCHEDULE_SESSION_MEMORY_INDEX = schedule_session_memory_index
schedule_memory_indexing = schedule_session_memory_index


# ── Task implementations ──

def _do_index_rebuild(topic: str, user_id: str, force_invalidate: bool = False, *, intent_generation: str | None = None):
    """Synchronous index rebuild (runs in thread pool)."""
    from backend.indexer import build_topic_index, invalidate_topic_index
    from backend.storage.rebuild_queue import clear_pending, delete_pending
    # Report embedding progress back to this task's status so the UI shows a real
    # progress bar. task_id is deterministic (see schedule_index_rebuild).
    task_id = f"rebuild:{user_id}:{topic}"

    def _progress(done: int, total: int):
        _task_queue.set_progress(task_id, done, total)

    if not _topic_exists_for_user(topic, user_id):
        invalidate_topic_index(topic, user_id, keep_revision=False)
        delete_pending(user_id, topic)
        clear_pending(user_id, topic, intent_generation)
        logger.info("Background index rebuild purged deleted topic: topic=%s, user=%s", topic, user_id)
        return

    if force_invalidate:
        invalidate_topic_index(topic, user_id)
    try:
        build_topic_index(topic, user_id, force_rebuild=True, progress_cb=_progress)
    except (ValueError, FileNotFoundError) as exc:
        msg = str(exc)
        if msg.startswith("Unknown topic:"):
            invalidate_topic_index(topic, user_id, keep_revision=False)
            delete_pending(user_id, topic)
            clear_pending(user_id, topic, intent_generation)
            logger.info("Background index rebuild cleared unknown topic: topic=%s, user=%s", topic, user_id)
            return
        if msg.startswith("No documents found in ") or msg.startswith("Knowledge directory not found: "):
            invalidate_topic_index(topic, user_id)
            clear_pending(user_id, topic, intent_generation)
            logger.info("Background index rebuild cleared empty source: topic=%s, user=%s", topic, user_id)
            return
        raise
    clear_pending(user_id, topic, intent_generation)
    logger.info(f"Background index rebuild completed: topic={topic}, user={user_id}")


def _do_shared_seed_build(dir_name: str, force: bool = False) -> None:
    """Synchronous shared-seed index build (runs in thread pool)."""
    from backend.indexer import build_shared_seed_topic_index

    task_id = f"shared_seed:{dir_name}"

    def _progress(done: int, total: int) -> None:
        _task_queue.set_progress(task_id, done, total)

    build_shared_seed_topic_index(dir_name, force=force, progress_cb=_progress)
    logger.info("Background shared-seed index build completed: dir=%s", dir_name)


def _do_incremental_insert(topic: str, user_id: str, text: str, source: str = "auto_evolution"):
    """Synchronous incremental insert (runs in thread pool)."""
    if not _topic_exists_for_user(topic, user_id):
        from backend.storage.rebuild_queue import delete_pending
        delete_pending(user_id, topic)
        logger.info("Skipping incremental insert for deleted topic: topic=%s, user=%s", topic, user_id)
        return
    from backend.indexer import incremental_insert_to_index
    try:
        incremental_insert_to_index(topic, user_id, text, source=source)
    except ValueError as exc:
        if str(exc).startswith("Unknown topic:"):
            from backend.storage.rebuild_queue import delete_pending
            delete_pending(user_id, topic)
            logger.info("Incremental insert cleared unknown topic: topic=%s, user=%s", topic, user_id)
            return
        raise


def _do_profile_vector_rebuild(user_id: str):
    """Synchronous profile vector rebuild (runs in thread pool)."""
    from backend.vector_memory import rebuild_index_from_profile
    rebuild_index_from_profile(user_id)


async def _do_session_memory_index(
    session_id,
    topic,
    summary,
    weak_points,
    user_id,
    strong_points,
    insight_text,
    *,
    outbox_hash: str | None = None,
):
    """Async session memory indexing."""
    from backend.vector_memory import index_session_memory
    await index_session_memory(
        session_id=session_id,
        topic=topic,
        summary=summary,
        weak_points=weak_points,
        user_id=user_id,
        strong_points=strong_points,
        insight_text=insight_text,
        require_complete=True,
    )
    uid = str(user_id or "").strip()
    sid = str(session_id or "").strip()
    if uid and sid:
        from backend.storage.memory_sync_outbox import clear_pending
        clear_pending(uid, sid, expected_hash=outbox_hash)


_do_memory_index = _do_session_memory_index
