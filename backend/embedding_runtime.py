"""LlamaIndex-compatible embedding boundary shared by queries and rebuilds.

Each adapter call is one SDK batch. The adapter preserves the underlying
model's batching and owns no retries: existing SDK/queue retry policies remain
bounded by this admission layer. Sync slots are held until the SDK returns,
even if an outer asyncio.to_thread waiter has timed out or disconnected.
"""
import asyncio
import hashlib
import json
import re
from pathlib import Path

from llama_index.core.base.embeddings.base import BaseEmbedding
from pydantic import PrivateAttr

from backend.ai_runtime import CallBudget, embedding_admission
from backend.config import settings


def _text_cache_identity(inner: BaseEmbedding) -> str | None:
    """Describe the bound producer, not the mutable global registry.

    Overrides behind an unchanged remote deployment/model alias are not visible
    to clients. A mutable local path isn't a release identity at all: only use
    a persistent cache for local models pinned to an HF snapshot revision.
    """
    name = str(getattr(inner, "_text_engine", None) or inner.model_name or "").strip()
    endpoint = str(getattr(inner, "api_base", "") or "").rstrip("/")
    if not name or name == "unknown":
        return None
    if endpoint:
        identity = ("api", endpoint, name, getattr(inner, "api_version", None), getattr(inner, "dimensions", None))
    else:
        path = Path(name)
        parts = path.parts
        if not path.is_absolute() or not any(
            part == "snapshots" and re.fullmatch(r"[0-9a-f]{40}", following)
            for part, following in zip(parts, parts[1:])
        ):
            return None
        identity = ("hf-snapshot", str(path), getattr(inner, "normalize", None), getattr(inner, "text_instruction", None))
    producer = (type(inner).__module__, type(inner).__qualname__, *identity)
    return hashlib.sha256(json.dumps(producer, ensure_ascii=True).encode("utf-8")).hexdigest()


class BoundedEmbedding(BaseEmbedding):
    _inner: BaseEmbedding = PrivateAttr()
    _provider_id: str = PrivateAttr()
    _cache_identity: str | None = PrivateAttr()
    _background: bool = PrivateAttr()

    def __init__(self, inner: BaseEmbedding, *, for_index=False):
        super().__init__(model_name=inner.model_name, embed_batch_size=inner.embed_batch_size,
                         num_workers=inner.num_workers)
        self._inner = inner
        self._cache_identity = _text_cache_identity(inner)
        # Query/index instances of the same endpoint share one channel quota.
        # Keys and model names must not allow a second quota for the same host.
        endpoint = str(getattr(inner, "api_base", "") or f"local:{inner.model_name}").rstrip("/")
        self._provider_id = hashlib.sha256(endpoint.encode()).hexdigest()[:24]
        self._background = for_index

    @property
    def text_cache_identity(self) -> str | None:
        return self._cache_identity

    @property
    def for_index(self) -> bool:
        return self._background

    def _budget(self):
        timeout = settings.embedding_index_call_timeout_seconds if self._background else settings.embedding_call_timeout_seconds
        return CallBudget.start(timeout)

    def _sync(self, method, *args, budget=None):
        budget = budget or self._budget()
        user = embedding_admission.acquire_sync(self._provider_id, budget, background=self._background)
        try:
            budget.remaining()
            result = method(*args)
            budget.remaining()  # Reject a late result without releasing early.
            return result
        finally:
            embedding_admission.release(self._provider_id, user, background=self._background)

    async def _async(self, method, sync_method, *args, budget=None):
        if not getattr(self._inner, "api_base", None):
            # Local embedding implementations may implement async by directly
            # calling synchronous inference. Keep that off the event loop and
            # retain its slot until the inference thread actually finishes.
            return await asyncio.to_thread(self._sync, sync_method, *args, budget=budget)
        budget = budget or self._budget()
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
    from backend.embedding_router import RoutedEmbedding
    if isinstance(inner, RoutedEmbedding):  # Already admitted per selected endpoint, not per model alias.
        return inner
    return BoundedEmbedding(inner, for_index=for_index)
