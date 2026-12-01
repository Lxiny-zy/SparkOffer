"""Real LlamaIndex/OpenAI serialization; no provider, Redis or business data."""
import asyncio
import hashlib
import json

import httpx
import pytest
from openai import BadRequestError

from backend import channel_manager as cm, indexer, llm_provider as provider
from backend.ai_runtime import embedding_admission
from backend.models import EmbeddingChannelConfig


def ch(name, *, host=None, keys=None, **fields):
    return {"id": name, "backend": "api", "api_model": "m", "api_base": f"https://{host or name}.invalid/v1",
            "keys": keys if keys is not None else [name], **fields}


MIRROR = {"vector_space": "release-A:normalized", "expected_dimensions": 2}


@pytest.fixture
def wire(monkeypatch):
    manager = cm.ChannelManager()
    monkeypatch.setattr(cm, "_manager", manager)
    for key in ("_embedding_instance", "_embedding_index_instance"):
        monkeypatch.setattr(provider, key, None)
    calls, outcomes = [], {}

    def respond(req):
        body = json.loads(req.content)
        key = req.headers["authorization"].split()[-1]
        calls.append((req.url.host, key))
        assert req.url.path == "/v1/embeddings" and body["model"] == "m"
        assert embedding_admission.active >= 1
        outcome = outcomes.get(key, [0.2, 0.8])
        if isinstance(outcome, int):
            return httpx.Response(outcome, json={"error": {"message": "test provider response"}})
        rows = [{"object": "embedding", "index": i, "embedding": outcome} for i, _ in enumerate(body["input"])]
        return httpx.Response(200, json={"model": "m", "object": "list", "data": rows,
                                       "usage": {"prompt_tokens": 1, "total_tokens": 1}})

    transport = httpx.MockTransport(respond)
    with httpx.Client(transport=transport) as client:
        async_client = httpx.AsyncClient(transport=transport)
        monkeypatch.setattr(provider, "_build_http_clients", lambda *a, **kw: (client, async_client))
        try:
            yield lambda *items: manager.load_channels("embedding", list(items)), calls, outcomes
        finally:
            asyncio.run(async_client.aclose())


@pytest.mark.parametrize("lane,method,arg", [("query", "get_query_embedding", "q"),
    ("query", "aget_query_embedding", "q"), ("index", "get_text_embedding_batch", ["a", "b"]),
    ("index", "aget_text_embedding_batch", ["a", "b"])])
def test_mirror_and_multi_key_failover_for_each_sdk_batch(wire, lane, method, arg):
    load, calls, outcomes = wire
    load(ch("p", keys=["bad", "backup-key"], **MIRROR), ch("other", **MIRROR))
    model = provider.get_embedding() if lane == "query" else provider.get_embedding_for_index()
    assert calls == [] and cm.get_health("embedding")[0]["current_key_index"] == 0
    outcomes.update({"bad": 401, "backup-key": 503})
    result = getattr(model, method)(arg)
    if method.startswith("a"):
        result = asyncio.run(result)
    assert result == ([[0.2, 0.8]] * 2 if isinstance(arg, list) else [0.2, 0.8])
    assert calls == [("p.invalid", "bad"), ("p.invalid", "backup-key"), ("other.invalid", "other")]
    assert all(not x["probing"] for x in cm.get_health("embedding"))
    assert embedding_admission.active == 0


@pytest.mark.parametrize("backup", [ch("other"), ch("other", vector_space="different", expected_dimensions=2),
    ch("other", vector_space=MIRROR["vector_space"], expected_dimensions=3), ch("other", **{**MIRROR, "api_model": "other-model"})])
def test_incompatible_endpoint_is_never_contacted_even_if_same_dimension(wire, backup):
    load, calls, outcomes = wire
    load(ch("p", **MIRROR), backup)
    outcomes["p"] = 403
    with pytest.raises(RuntimeError, match="vector space"):
        provider.get_embedding().get_query_embedding("q")
    assert calls == [("p.invalid", "p")]


def test_same_endpoint_works_without_mirror_declaration_but_same_model_on_another_host_does_not(wire):
    load, calls, outcomes = wire
    load(ch("p"), ch("other"), ch("sibling", host="p"))
    outcomes["p"] = 404
    assert provider.get_embedding().get_query_embedding("q") == [0.2, 0.8]
    assert calls == [("p.invalid", "p"), ("p.invalid", "sibling")]


def test_bad_dimensions_never_reach_index_and_retries_are_bounded(wire):
    load, calls, outcomes = wire
    load(*(ch(k, **MIRROR) for k in "abcd"))
    outcomes.update({k: [1.0] for k in "abc"})
    with pytest.raises(RuntimeError, match="vector space"):
        provider.get_embedding_for_index().get_text_embedding_batch(["one", "two"])
    assert [k for _, k in calls] == list("abc")
    assert [h["error_count"] for h in cm.get_health("embedding")] == [1, 1, 1, 0]


def test_request_error_is_not_a_health_failure(wire):
    load, calls, outcomes = wire
    load(ch("p", **MIRROR), ch("other", **MIRROR))
    outcomes["p"] = 400
    with pytest.raises(BadRequestError):
        provider.get_embedding().get_query_embedding("invalid")
    assert calls == [("p.invalid", "p")]
    assert cm.get_health("embedding")[0]["error_count"] == 0


def test_changed_backup_preserves_manifest_and_epoch_but_changed_primary_fences_old_handle(wire, tmp_path):
    load, calls, _ = wire
    one = ch("p")
    load(one)
    old = provider.get_embedding()
    spec = {"channels": [{"backend": "api", "priority": 1, "api_model": "m", "api_base": one["api_base"]}]}
    legacy = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
    assert indexer._embedding_fingerprint() == old.text_cache_identity == legacy
    indexer._save_embedding_fingerprint(tmp_path, legacy)
    epoch = cm.get_embedding_epoch()
    load({**one, "priority": 4, "keys": ["new-key"]}, ch("backup", priority=9))
    assert indexer._embedding_fingerprint_matches(tmp_path) and cm.get_embedding_epoch() == epoch
    load(ch("replacement"), {**one, "priority": 2})
    assert not indexer._embedding_fingerprint_matches(tmp_path)
    with pytest.raises(RuntimeError, match="vector space"):
        old.get_text_embedding("must not adopt replacement")
    assert calls == []
    load(one)
    assert indexer._embedding_fingerprint() == legacy and cm.get_embedding_epoch() == epoch + 2


def test_mirror_must_be_explicit_and_dimensioned():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        EmbeddingChannelConfig(vector_space="release-A")
    with pytest.raises(ValidationError):
        EmbeddingChannelConfig(backend="local", **MIRROR)


def test_persisted_local_index_survives_compatible_mirror_and_refuses_foreign_space(wire, tmp_path, monkeypatch):
    from llama_index.core import Settings
    load, calls, outcomes = wire
    load(ch("p", **MIRROR), ch("mirror", **MIRROR))
    monkeypatch.setattr(Settings, "_embed_model", provider.get_embedding())
    source, cache = tmp_path / "kb", tmp_path / "index"
    source.mkdir()
    (source / "guide.md").write_text("Unique reference: retention of published interview transcripts.", encoding="utf-8")
    indexer._build_or_load_local_index(cache, source, False, required_exts=[".md"])
    before = [(p.name, p.read_bytes()) for p in sorted(cache.iterdir()) if p.is_file()]
    assert calls and {k for _, k in calls} == {"p"}
    calls.clear()
    load(ch("p", **MIRROR), ch("replacement", **MIRROR))
    stored = indexer._build_or_load_local_index(cache, source, False, build_if_missing=False)
    assert not calls  # Loading from disk required zero embedding requests.
    outcomes["p"] = 401
    result = stored.as_retriever(similarity_top_k=1).retrieve("retention")
    assert result and "Unique reference" in result[0].node.get_content()
    assert [k for _, k in calls] == ["p", "replacement"]
    load(ch("foreign"))  # Same model name, same response width, unrelated space.
    with pytest.raises(indexer.IndexNotReady):
        indexer._build_or_load_local_index(cache, source, False, build_if_missing=False)
    assert before == [(p.name, p.read_bytes()) for p in sorted(cache.iterdir()) if p.is_file()]


def test_cancelled_half_open_probe_frees_admission_and_does_not_try_backup(wire, monkeypatch):
    load, _, _ = wire
    load(ch("p", **MIRROR), ch("other", **MIRROR))
    state = cm._manager._states["embedding"]["p"]
    state.healthy, state.cooldown_until = False, 0

    async def run():
        started = asyncio.Event()
        async def pending(req):
            assert req.url.host == "p.invalid"
            started.set()
            await asyncio.Event().wait()
        async with httpx.AsyncClient(transport=httpx.MockTransport(pending)) as client:
            monkeypatch.setattr(provider, "_build_http_clients", lambda *a, **kw: (None, client))
            task = asyncio.create_task(provider.get_embedding().aget_query_embedding("q"))
            await asyncio.wait_for(started.wait(), 2)
            assert state.probing and embedding_admission.active == 1
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not state.probing and not state.healthy and state.error_count == 0
            assert embedding_admission.active == 0
    asyncio.run(run())


def test_owner_connection_test_rejects_wrong_declared_dimension(wire, monkeypatch):
    from backend.models import TestChannelRequest
    from backend.routers import settings_router
    monkeypatch.setattr(settings_router, "_validate_test_network", lambda *a: None)
    def response(req):
        return httpx.Response(200, json={"data": [{"embedding": [1., 0.], "index": 0}]})
    monkeypatch.setattr(settings_router, "_probe_client", lambda *a, **kw: httpx.AsyncClient(transport=httpx.MockTransport(response)))
    request = TestChannelRequest(section="embedding", channel=ch("p", vector_space="release-A", expected_dimensions=3))
    result = asyncio.run(settings_router.test_channel(request, user_id="owner"))
    assert not result["ok"] and result["dimensions"] == 2


def test_qdrant_index_queries_use_mirror_without_rewriting_points(wire, tmp_path, monkeypatch):
    from llama_index.core import Settings
    from qdrant_client import QdrantClient
    load, calls, outcomes = wire
    load(ch("p", **MIRROR), ch("backup", **MIRROR))
    monkeypatch.setattr(Settings, "_embed_model", provider.get_embedding())
    monkeypatch.setattr(indexer, "_embed_dim_cache", None)
    client = QdrantClient(":memory:")
    monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: client)
    source, manifest = tmp_path / "docs", tmp_path / "manifest"
    source.mkdir()
    (source / "ops.md").write_text("Release marker: rotate credentials without changing vector space.", encoding="utf-8")
    def build(create=False):
        return indexer._build_or_load_qdrant_index("notes", source, False, [".md"], build_if_missing=create, manifest_dir=manifest)
    def points():
        return [(p.id, p.vector, p.payload) for p in client.scroll("notes", with_vectors=True, with_payload=True)[0]]
    try:
        build(True)
        before = points()
        assert before
        for method in ("upsert", "update_vectors", "delete", "delete_collection", "create_collection"):
            monkeypatch.setattr(client, method, lambda *a, **kw: pytest.fail("query path attempted a Qdrant write"))
        outcomes["p"] = 401
        calls.clear()
        hits = build().as_retriever(similarity_top_k=1).retrieve("rotate")
        assert hits and "Release marker" in hits[0].node.get_content()
        assert "backup" in [k for _, k in calls]
        load(ch("unrelated", expected_dimensions=2))
        with pytest.raises(indexer.IndexNotReady):
            build()
        after = points()
        assert [(p[0], p[2]) for p in after] == [(p[0], p[2]) for p in before]
        for old, new in zip(before, after):
            # In-process Qdrant normalizes cosine vectors in float32 on query.
            assert new[1] == pytest.approx(old[1], abs=1e-7)
        assert "unrelated" not in [k for _, k in calls]
    finally:
        client.close()
