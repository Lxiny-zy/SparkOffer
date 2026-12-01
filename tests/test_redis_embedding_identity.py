"""Same-dimensional vectors from different producers are still incompatible."""
import asyncio
import json

import httpx
import numpy as np
import pytest

from backend import ai_config, channel_manager, llm_provider
from backend.graphs import rag_retrieval
from backend.redis_cache import RedisCache


class SharedBytes(dict):
    def set(self, key, value, ex):
        self[key] = value


@pytest.fixture
def runtime(monkeypatch):
    data = SharedBytes()
    calls = []
    manager = channel_manager.ChannelManager()
    monkeypatch.setattr(channel_manager, "_manager", manager)
    monkeypatch.setattr(llm_provider, "_embedding_instance", None)
    monkeypatch.setattr(llm_provider, "_embedding_config_version", -1)
    monkeypatch.setattr(ai_config, "_config_version", 0)

    def bind(model, endpoint="https://embed.invalid/v1", key="demo"):
        manager.load_channels("embedding", [{"id": "one", "backend": "api", "api_model": model,
                                             "api_base": endpoint, "keys": [key]}])

    def restart_cache():
        cache = RedisCache()
        cache._redis = data
        monkeypatch.setattr(rag_retrieval, "get_cache", lambda: cache)
        return cache

    def accept(request):
        body = json.loads(request.content)
        assert request.url.path.endswith("/embeddings")
        calls.append((request.url.host, body["model"]))
        vec = [1.0, 0.0] if body["model"] == "model-a" else [0.0, 1.0]
        return httpx.Response(200, json={"object": "list", "data": [{"object": "embedding", "index": 0, "embedding": vec}],
                                         "model": body["model"], "usage": {"prompt_tokens": 1, "total_tokens": 1}})

    with httpx.Client(transport=httpx.MockTransport(accept)) as client:
        monkeypatch.setattr(llm_provider, "_build_http_clients", lambda *a, **kw: (client, None))
        restart_cache()
        yield bind, restart_cache, calls, data


def retrieve(text="same"):
    vecs, hits, misses = asyncio.run(rag_retrieval._embed_many([text], embed_concurrency=1))
    assert vecs[0] is not None
    return vecs[0].tolist(), hits, misses


def test_persisted_vector_isolated_on_restart_without_global_config_churn(runtime, monkeypatch):
    bind, restart, calls, data = runtime
    bind("model-a")
    assert retrieve() == ([1.0, 0.0], 0, 1)
    # A chat-only config change recreates the embedding singleton, not its identity.
    monkeypatch.setattr(ai_config, "_config_version", 3)
    assert retrieve() == ([1.0, 0.0], 1, 0)
    # A fresh process with the same starting config counter but a different model.
    bind("model-b")
    monkeypatch.setattr(ai_config, "_config_version", 0)
    restart()
    assert retrieve() == ([0.0, 1.0], 0, 1)
    # Credential rotation doesn't change what model produced the vectors.
    bind("model-b", key="replacement")
    monkeypatch.setattr(ai_config, "_config_version", 1)
    assert retrieve() == ([0.0, 1.0], 1, 0)
    bind("model-b", endpoint="https://other.invalid/v1")
    monkeypatch.setattr(ai_config, "_config_version", 2)
    assert retrieve() == ([0.0, 1.0], 0, 1)
    assert calls == [("embed.invalid", "model-a"), ("embed.invalid", "model-b"), ("other.invalid", "model-b")]
    assert len(data) == 3
    assert not any("demo" in k or "replacement" in k or "embed.invalid" in k for k in data)


def test_old_inflight_result_uses_bound_model_after_settings_switch(runtime, monkeypatch):
    bind, restart, _, _ = runtime
    bind("model-a")
    old = llm_provider.get_embedding()
    bind("model-b")
    monkeypatch.setattr(ai_config, "_config_version", 1)
    new = llm_provider.get_embedding()
    cache = restart()
    cache.set_embedding("race", np.array([1, 0]), model=old)
    assert cache.get_embedding("race", model=new) is None
    assert cache.get_embedding("race", model=old).tolist() == [1, 0]
    assert retrieve("race") == ([0, 1], 0, 1)


def test_unknown_producer_never_shares_a_default_namespace():
    class Unknown:
        def get_text_embedding(self, text):
            return [1, 2]

    cache = RedisCache()
    model = Unknown()
    assert cache.embed_text("x", model=model).tolist() == [1, 2]
    assert cache.get_embedding("x", model=model) is None
