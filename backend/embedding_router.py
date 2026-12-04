"""Route each API embedding batch within the space pinned by the index handle."""
from contextlib import contextmanager
import logging
import math

from llama_index.core.base.embeddings.base import BaseEmbedding
from pydantic import PrivateAttr

from backend import channel_manager as channels
from backend.ai_runtime import AIDeadlineExceeded, AIQueueFull, CallBudget
from backend.config import settings
from backend.embedding_runtime import BoundedEmbedding
from backend.embedding_space import EmbeddingSpace

logger = logging.getLogger("uvicorn")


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
    def _attempt(self, ch, excluded, rotated, transient, budget):
        from backend.llm_provider import (
            _extract_status_code,
            _is_transient_error,
            _redact_channel_error,
        )

        cid, token = ch["id"], ch.get("_probe_token")
        try:
            yield ch
        except (AIQueueFull, AIDeadlineExceeded):
            raise
        except Exception as exc:
            budget.remaining()  # A local deadline is not evidence against a provider.
            status = _extract_status_code(exc)
            redacted = _redact_channel_error(exc, ch)
            if status in (401, 403) and "_key_index" in ch:
                if channels.reject_embedding_key(ch) and cid not in rotated:
                    logger.warning("Embedding channel '%s' key rejected (%s), rotating key: %s", ch.get("name") or cid, status, redacted)
                    rotated.add(cid)
                    return  # At most one sibling credential on this logical batch.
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
            channels.report_success("embedding", cid, token, generation=ch["_generation"], key_index=ch.get("_key_index"))
        finally:
            channels.release_probe("embedding", cid, token)

    def _attempts(self):
        budget = CallBudget.start(settings.embedding_index_call_timeout_seconds if self._background else settings.embedding_call_timeout_seconds)
        excluded, rotated, transient = set(), set(), set()
        retried = False
        for _ in range(3):  # Per SDK batch; vendor/SDK retries are disabled on this path.
            budget.remaining()
            ch = channels.embedding_for_space(self._space, excluded)
            delay = False
            if ch is None and transient and not retried:
                # Prefer another compatible endpoint; keep one bounded retry for a sole provider.
                excluded.difference_update(transient)
                ch = channels.embedding_for_space(self._space, excluded)
                retried = delay = True
            if ch is None:
                break
            yield self._attempt(ch, excluded, rotated, transient, budget), budget, delay
        raise RuntimeError("No available embedding channel for the index's vector space")

    def _run(self, method, arg, *, batch=False):
        from backend.llm_provider import _embedding_channel_client
        for lease, budget, delay in self._attempts():
            with lease as ch:
                if delay:
                    budget.backoff_sync(0.25)
                raw = _embedding_channel_client(ch, self._background)
                gate = BoundedEmbedding(raw, for_index=self._background)
                result = gate._sync(getattr(raw, method), arg, budget=budget)
                return self._checked(result, arg, batch)

    async def _arun(self, method, arg, *, batch=False):
        from backend.llm_provider import _embedding_channel_client
        for lease, budget, delay in self._attempts():
            with lease as ch:
                if delay:
                    await budget.backoff(0.25)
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
