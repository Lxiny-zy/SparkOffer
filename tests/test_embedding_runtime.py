import asyncio
import threading
import time

import httpx
import pytest
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.embeddings.openai import OpenAIEmbedding
from pydantic import PrivateAttr

from backend import ai_runtime, embedding_runtime, llm_provider
from backend.utils import request_context


class BlockingEmbedding(BaseEmbedding):
    api_base: str = "https://embedding.example/v1"
    _started: threading.Event = PrivateAttr(default_factory=threading.Event)
    _release: threading.Event = PrivateAttr(default_factory=threading.Event)

    def _get_query_embedding(self, query):
        return self._get_text_embedding(query)

    def _get_text_embedding(self, text):
        self._started.set()
        self._release.wait(2)
        return [1.0, 0.0]

    async def _aget_query_embedding(self, query):
        self._started.set()
        while not self._release.is_set():
            await asyncio.sleep(0.005)
        return [1.0, 0.0]


@pytest.fixture
def gate(monkeypatch):
    gate = ai_runtime.Admission("embedding")
    monkeypatch.setattr(embedding_runtime, "embedding_admission", gate)
    for key, value in {"embedding_concurrency": 2, "embedding_channel_concurrency": 2,
                       "embedding_user_concurrency": 2, "embedding_background_concurrency": 1,
                       "embedding_max_waiters": 8}.items():
        monkeypatch.setattr(ai_runtime.settings, key, value)
    return gate


def test_sdk_batches_keep_order_and_work_through_llamaindex_boundary(gate):
    requests = []
    def handle(request):
        import json
        payload = json.loads(request.content)
        texts = payload["input"]
        requests.append(texts)
        assert gate.active == 1
        return httpx.Response(200, json={"data": [{"embedding": [float(text), 1.0], "index": i} for i, text in enumerate(texts)]})
    transport = httpx.MockTransport(handle)
    inner = OpenAIEmbedding(model_name="fixture", api_key="fixture", api_base="https://embedding.example/v1",
                            http_client=httpx.Client(transport=transport), async_http_client=httpx.AsyncClient(transport=transport),
                            embed_batch_size=2, max_retries=0)
    bounded = embedding_runtime.BoundedEmbedding(inner)
    assert bounded.get_text_embedding_batch(["1", "2", "3"]) == [[1, 1], [2, 1], [3, 1]]
    assert asyncio.run(bounded.aget_query_embedding("4")) == [4, 1]
    assert requests == [["1", "2"], ["3"], ["4"]]
    assert gate.active == 0


def test_cancelled_sync_waiter_does_not_release_live_embedding_slot(gate):
    inner = BlockingEmbedding()
    bounded = embedding_runtime.BoundedEmbedding(inner)
    async def run():
        task = asyncio.create_task(asyncio.to_thread(bounded.get_query_embedding, "q"))
        assert await asyncio.to_thread(inner._started.wait, 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert gate.active == 1
        inner._release.set()
        while gate.active:
            await asyncio.sleep(0.005)
    asyncio.run(run())
    assert gate.active == 0


def test_async_cancel_releases_provider_call(gate):
    inner = BlockingEmbedding()
    bounded = embedding_runtime.BoundedEmbedding(inner)
    async def run():
        task = asyncio.create_task(bounded.aget_query_embedding("q"))
        while not inner._started.is_set():
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert gate.active == 0


def test_rebuilds_leave_capacity_and_share_total_with_queries(gate):
    async def run():
        token = request_context.bind(user_id="rebuild-user")
        first = await gate.acquire("same-endpoint", ai_runtime.CallBudget.start(), background=True)
        request_context.unbind(token)
        waiting = asyncio.create_task(gate.acquire("same-endpoint", ai_runtime.CallBudget.start(), background=True))
        token = request_context.bind(user_id="query-user")
        query = await gate.acquire("same-endpoint", ai_runtime.CallBudget.start())
        request_context.unbind(token)
        assert gate.active == 2 and gate.background_active == 1
        await asyncio.sleep(0.01)
        assert not waiting.done()
        gate.release("same-endpoint", query)
        gate.release("same-endpoint", first, background=True)
        second = await waiting
        gate.release("same-endpoint", second, background=True)
    asyncio.run(run())
    assert gate.active == gate.waiters == gate.background_active == 0


def test_waiting_embedding_obeys_request_deadline_and_queue_cap(gate, monkeypatch):
    monkeypatch.setattr(ai_runtime.settings, "embedding_concurrency", 1)
    monkeypatch.setattr(ai_runtime.settings, "embedding_max_waiters", 0)
    user = gate.acquire_sync("endpoint", ai_runtime.CallBudget.start())
    with pytest.raises(ai_runtime.AIQueueFull):
        gate.acquire_sync("endpoint", ai_runtime.CallBudget.start())
    monkeypatch.setattr(ai_runtime.settings, "embedding_max_waiters", 1)
    with pytest.raises(ai_runtime.AIDeadlineExceeded):
        gate.acquire_sync("endpoint", ai_runtime.CallBudget(time.monotonic() + 0.01))
    gate.release("endpoint", user)
    assert gate.waiters == 0


def test_query_and_index_factories_always_wrap_the_same_provider(gate, monkeypatch):
    monkeypatch.setattr(llm_provider, "_embedding_instance", None)
    monkeypatch.setattr(llm_provider, "_embedding_index_instance", None)
    monkeypatch.setattr(llm_provider, "_create_embedding", lambda **kwargs: BlockingEmbedding())
    query, index = llm_provider.get_embedding(), llm_provider.get_embedding_for_index()
    assert isinstance(query, embedding_runtime.BoundedEmbedding)
    assert isinstance(index, embedding_runtime.BoundedEmbedding)
    assert query._provider_id == index._provider_id
    assert index._background and not query._background
