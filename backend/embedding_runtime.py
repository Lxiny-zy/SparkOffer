"""LlamaIndex-compatible embedding boundary shared by queries and rebuilds.

Each adapter call is one SDK batch. The adapter preserves the underlying
model's batching and owns no retries: existing SDK/queue retry policies remain
bounded by this admission layer. Sync slots are held until the SDK returns,
even if an outer asyncio.to_thread waiter has timed out or disconnected.
"""
import asyncio
import hashlib

from llama_index.core.base.embeddings.base import BaseEmbedding
from pydantic import PrivateAttr

from backend.ai_runtime import CallBudget, embedding_admission
from backend.config import settings


class BoundedEmbedding(BaseEmbedding):
    _inner: BaseEmbedding = PrivateAttr()
    _provider_id: str = PrivateAttr()
    _background: bool = PrivateAttr()

    def __init__(self, inner: BaseEmbedding, *, for_index=False):
        super().__init__(model_name=inner.model_name, embed_batch_size=inner.embed_batch_size,
                         num_workers=inner.num_workers)
        self._inner = inner
        # Query/index instances of the same endpoint share one channel quota.
        # Keys and model names must not allow a second quota for the same host.
        endpoint = str(getattr(inner, "api_base", "") or f"local:{inner.model_name}").rstrip("/")
        self._provider_id = hashlib.sha256(endpoint.encode()).hexdigest()[:24]
        self._background = for_index

    def _budget(self):
        timeout = settings.embedding_index_call_timeout_seconds if self._background else settings.embedding_call_timeout_seconds
        return CallBudget.start(timeout)

    def _sync(self, method, *args):
        budget = self._budget()
        user = embedding_admission.acquire_sync(self._provider_id, budget, background=self._background)
        try:
            budget.remaining()
            result = method(*args)
            budget.remaining()  # Reject a late result without releasing early.
            return result
        finally:
            embedding_admission.release(self._provider_id, user, background=self._background)

    async def _async(self, method, sync_method, *args):
        if not getattr(self._inner, "api_base", None):
            # Local embedding implementations may implement async by directly
            # calling synchronous inference. Keep that off the event loop and
            # retain its slot until the inference thread actually finishes.
            return await asyncio.to_thread(self._sync, sync_method, *args)
        budget = self._budget()
        user = await embedding_admission.acquire(self._provider_id, budget, background=self._background)
        try:
            return await budget.wait(method(*args))
        finally:
            embedding_admission.release(self._provider_id, user, background=self._background)

    def _get_query_embedding(self, query):
        return self._sync(self._inner.get_query_embedding, query)

    def _get_text_embedding(self, text):
        return self._sync(self._inner.get_text_embedding, text)

    def _get_text_embeddings(self, texts):
        return self._sync(self._inner.get_text_embedding_batch, texts)

    async def _aget_query_embedding(self, query):
        return await self._async(self._inner.aget_query_embedding, self._inner.get_query_embedding, query)

    async def _aget_text_embedding(self, text):
        return await self._async(self._inner.aget_text_embedding, self._inner.get_text_embedding, text)

    async def _aget_text_embeddings(self, texts):
        return await self._async(self._inner.aget_text_embedding_batch, self._inner.get_text_embedding_batch, texts)


def bounded_embedding(inner, *, for_index=False):
    return BoundedEmbedding(inner, for_index=for_index)
