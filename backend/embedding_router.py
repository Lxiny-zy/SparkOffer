"""Route each API embedding batch within the space pinned by the index handle."""
import contextvars
import logging
import math
import threading
import time
from contextlib import contextmanager
from email.utils import parsedate_to_datetime

from llama_index.core.base.embeddings.base import BaseEmbedding
from pydantic import PrivateAttr

from backend import channel_manager as channels
from backend.ai_runtime import AIDeadlineExceeded, AIQueueFull, CallBudget
from backend.config import settings
from backend.embedding_runtime import BoundedEmbedding
from backend.embedding_space import EmbeddingSpace

logger = logging.getLogger("uvicorn")

_MAX_RETRY_AFTER_SECONDS = 30.0
_MAX_BG_429_RETRIES = 2


class EmbedEventCollector:
    """Thread-safe per-build collector for channel, retry, and 429 counters."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.retries = 0
        self.rate_limited_429 = 0
        self.channel = ""

    def record_channel(self, channel: str) -> None:
        if not channel:
            return
        with self._lock:
            self.channel = channel

    def record_retry(self) -> None:
        with self._lock:
            self.retries += 1

    def record_rate_limit(self, channel: str = "") -> None:
        with self._lock:
            self.rate_limited_429 += 1
            if channel:
                self.channel = channel

    def snapshot(self) -> tuple[int, int, str]:
        with self._lock:
            return self.retries, self.rate_limited_429, self.channel


_EMBED_EVENT_COLLECTOR: contextvars.ContextVar[EmbedEventCollector | None] = (
    contextvars.ContextVar("embed_event_collector", default=None)
)


@contextmanager
def collect_embed_events(collector: EmbedEventCollector):
    """Attach an ``EmbedEventCollector`` to the current build context."""
    token = _EMBED_EVENT_COLLECTOR.set(collector)
    try:
        yield collector
    finally:
        _EMBED_EVENT_COLLECTOR.reset(token)


def extract_retry_after(
    exc: BaseException,
    *,
    max_seconds: float = _MAX_RETRY_AFTER_SECONDS,
) -> float | None:
    """Parse a bounded Retry-After delay (in seconds) from an SDK/HTTP error."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        direct = getattr(cur, "retry_after", None)
        if isinstance(direct, (int, float)) and not isinstance(direct, bool):
            return min(max_seconds, max(0.0, float(direct)))
        headers = getattr(getattr(cur, "response", None), "headers", None)
        if headers is not None:
            raw = None
            if hasattr(headers, "get"):
                raw = headers.get("retry-after")
                if raw is None:
                    raw = headers.get("Retry-After")
            if raw is not None:
                parsed = _parse_retry_after_value(str(raw), max_seconds=max_seconds)
                if parsed is not None:
                    return parsed
        cur = cur.__cause__ or cur.__context__
    return None


def _parse_retry_after_value(raw: str, *, max_seconds: float) -> float | None:
    text = raw.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            dt = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        seconds = dt.timestamp() - time.time()
    if not math.isfinite(seconds):
        return None
    return min(max_seconds, max(0.0, seconds))


class InvalidEmbedding(ValueError):
    pass


class RoutedEmbedding(BaseEmbedding):
    _space: EmbeddingSpace = PrivateAttr()
    _background: bool = PrivateAttr()

    def __init__(self, space, *, for_index, batch_size, workers):
        super().__init__(model_name=space.model, embed_batch_size=batch_size, num_workers=workers)
        self._space = space
        self._background = for_index

    @property
    def text_cache_identity(self):
        return self._space.fingerprint()

    def _checked(self, value, arg, batch):
        rows = value if batch else [value]
        if not rows or len(rows) != (len(arg) if batch else 1):
            raise InvalidEmbedding("Wrong number of embedding vectors")
        width = self._space.dimensions or len(rows[0])
        if not width or any(len(row) != width or not all(map(math.isfinite, row)) for row in rows):
            raise InvalidEmbedding("Invalid embedding dimensions or non-finite vector")
        return value

    @contextmanager
    def _attempt(
        self,
        ch,
        excluded,
        rotated,
        transient,
        budget,
        *,
        retry_after_hints: dict[str, float],
        rate_limited_cids: set[str],
        last_exc_holder: list[BaseException | None],
    ):
        from backend.llm_provider import (
            _extract_status_code,
            _is_transient_error,
            _redact_channel_error,
        )

        cid, token = ch["id"], ch.get("_probe_token")
        collector = _EMBED_EVENT_COLLECTOR.get()
        if collector is not None:
            collector.record_channel(ch.get("name") or cid)
        try:
            yield ch
        except (AIQueueFull, AIDeadlineExceeded):
            raise
        except Exception as exc:
            last_exc_holder[0] = exc
            budget.remaining()  # A local deadline is not evidence against a provider.
            status = _extract_status_code(exc)
            redacted = _redact_channel_error(exc, ch)
            if status in (401, 403) and "_key_index" in ch:
                if channels.reject_embedding_key(ch) and cid not in rotated:
                    logger.warning(
                        "Embedding channel '%s' key rejected (%s), rotating key: %s",
                        ch.get("name") or cid, status, redacted,
                    )
                    rotated.add(cid)
                    return  # At most one sibling credential on this logical batch.
            elif self._background and status == 429:
                channels.report_error(
                    "embedding",
                    cid,
                    token,
                    generation=ch["_generation"],
                    status_code=429,
                    background=True,
                )
                transient.add(cid)
                rate_limited_cids.add(cid)
                retry_after = extract_retry_after(exc)
                if retry_after is not None:
                    retry_after_hints[cid] = max(retry_after_hints.get(cid, 0.0), retry_after)
                if collector is not None:
                    collector.record_rate_limit(ch.get("name") or cid)
                logger.warning(
                    "Embedding channel '%s' rate-limited on index lane (429): %s",
                    ch.get("name") or cid, redacted,
                )
                excluded.add(cid)
                return
            elif status in (401, 403, 404) or isinstance(exc, InvalidEmbedding) or _is_transient_error(exc):
                channels.report_error("embedding", cid, token, generation=ch["_generation"])
                if _is_transient_error(exc):
                    transient.add(cid)
            else:
                # No retry or health penalty for a rejected input or programming error.
                logger.warning("Embedding channel '%s' request rejected: %s", ch.get("name") or cid, redacted)
                raise
            logger.warning("Embedding channel '%s' attempt failed: %s", ch.get("name") or cid, redacted)
            excluded.add(cid)
        else:
            channels.report_success(
                "embedding", cid, token, generation=ch["_generation"], key_index=ch.get("_key_index"),
            )
        finally:
            channels.release_probe("embedding", cid, token)

    def _attempts(self):
        timeout = (
            settings.embedding_index_call_timeout_seconds
            if self._background
            else settings.embedding_call_timeout_seconds
        )
        budget = CallBudget.start(timeout)
        excluded: set[str] = set()
        rotated: set[str] = set()
        transient: set[str] = set()
        rate_limited_cids: set[str] = set()
        retry_after_hints: dict[str, float] = {}
        last_exc_holder: list[BaseException | None] = [None]
        retried_non_429 = False
        bg_429_retries = 0
        non_429_attempts = 0
        collector = _EMBED_EVENT_COLLECTOR.get()

        while non_429_attempts < 3:  # Per SDK batch; vendor/SDK retries are disabled on this path.
            budget.remaining()
            ch = channels.embedding_for_space(self._space, excluded)
            delay_seconds = 0.0
            is_bg_429_retry = False
            if ch is None and transient:
                only_rate_limited = self._background and transient.issubset(rate_limited_cids)
                if only_rate_limited and bg_429_retries < _MAX_BG_429_RETRIES:
                    excluded.difference_update(transient)
                    ch = channels.embedding_for_space(self._space, excluded)
                    if ch is not None:
                        bg_429_retries += 1
                        is_bg_429_retry = True
                        hint = retry_after_hints.pop(ch["id"], None)
                        delay_seconds = (
                            hint
                            if hint is not None
                            else min(_MAX_RETRY_AFTER_SECONDS, 0.5 * (2 ** (bg_429_retries - 1)))
                        )
                        if collector is not None:
                            collector.record_retry()
                elif not retried_non_429:
                    # Prefer another compatible endpoint; keep one bounded retry for a sole provider.
                    excluded.difference_update(transient)
                    ch = channels.embedding_for_space(self._space, excluded)
                    retried_non_429 = True
                    if ch is not None:
                        hint = retry_after_hints.pop(ch["id"], None)
                        delay_seconds = hint if hint is not None else 0.25
                        if collector is not None:
                            collector.record_retry()
            if ch is None:
                break
            if not is_bg_429_retry:
                non_429_attempts += 1
            yield (
                self._attempt(
                    ch,
                    excluded,
                    rotated,
                    transient,
                    budget,
                    retry_after_hints=retry_after_hints,
                    rate_limited_cids=rate_limited_cids,
                    last_exc_holder=last_exc_holder,
                ),
                budget,
                delay_seconds,
            )
        if last_exc_holder[0] is not None:
            raise RuntimeError("No available embedding channel for the index's vector space") from last_exc_holder[0]
        raise RuntimeError("No available embedding channel for the index's vector space")

    def _run(self, method, arg, *, batch=False):
        from backend.llm_provider import _embedding_channel_client
        for lease, budget, delay_seconds in self._attempts():
            with lease as ch:
                if delay_seconds > 0:
                    budget.backoff_sync(delay_seconds)
                raw = _embedding_channel_client(ch, self._background)
                gate = BoundedEmbedding(raw, for_index=self._background)
                result = gate._sync(getattr(raw, method), arg, budget=budget)
                return self._checked(result, arg, batch)

    async def _arun(self, method, arg, *, batch=False):
        from backend.llm_provider import _embedding_channel_client
        for lease, budget, delay_seconds in self._attempts():
            with lease as ch:
                if delay_seconds > 0:
                    await budget.backoff(delay_seconds)
                raw = _embedding_channel_client(ch, self._background)
                gate = BoundedEmbedding(raw, for_index=self._background)
                result = await gate._async(getattr(raw, "a" + method), getattr(raw, method), arg, budget=budget)
                return self._checked(result, arg, batch)

    def _get_query_embedding(self, query):
        return self._run("get_query_embedding", query)

    async def _aget_query_embedding(self, query):
        return await self._arun("get_query_embedding", query)

    def _get_text_embedding(self, text):
        return self._run("get_text_embedding", text)

    async def _aget_text_embedding(self, text):
        return await self._arun("get_text_embedding", text)

    def _get_text_embeddings(self, texts):
        return self._run("get_text_embedding_batch", texts, batch=True)

    async def _aget_text_embeddings(self, texts):
        return await self._arun("get_text_embedding_batch", texts, batch=True)
