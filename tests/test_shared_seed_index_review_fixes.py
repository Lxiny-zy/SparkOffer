"""Regression tests for the shared-seed indexer review findings.

Real build/load paths on both vector backends: ``local`` persists under a
temporary base dir; ``qdrant`` uses the in-process ``QdrantClient(":memory:")``
adapter (no daemon, no network). Embeddings are a deterministic mock.
"""
from __future__ import annotations

import asyncio
import threading

import pytest
from llama_index.core.embeddings import MockEmbedding
from llama_index.core.schema import TextNode

from backend import indexer, seed_knowledge
from backend.config import settings

USER = "aa" * 16
OTHER = "bb" * 16
EXTS = [".md", ".txt", ".py"]


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def env(tmp_path, monkeypatch, request):
    backend = getattr(request, "param", "local")
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    model = MockEmbedding(embed_dim=8)
    embedded: list[str] = []

    def embed(self, texts, *args, **kwargs):
        embedded.extend(texts)
        return [[0.5] * self.embed_dim for _ in texts]

    monkeypatch.setattr(type(model), "get_text_embedding_batch", embed)
    monkeypatch.setattr(indexer.LlamaSettings, "_embed_model", model)
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: model)
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "fixed-model")
    monkeypatch.setattr(indexer, "_current_embed_dim", lambda: 8)
    monkeypatch.setattr(indexer, "_init_llama_settings", lambda: None)
    monkeypatch.setattr(indexer, "_SHARED_SEED_RETIRED", {}, raising=False)
    client = None
    if backend == "qdrant":
        from qdrant_client import QdrantClient

        client = QdrantClient(":memory:")
        monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: True)
        monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: client)
    else:
        monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: False)
    indexer.clear_index_cache()
    with indexer._CORPUS_CACHE_LOCK:
        indexer._CORPUS_CACHE.clear()
        indexer._CORPUS_CACHE_BYTES = 0
    yield type("Env", (), {
        "root": tmp_path, "client": client, "embedded": embedded,
        "seed": tmp_path / "data" / "knowledge",
    })
    indexer.clear_index_cache()
    if client is not None:
        client.close()


def _shared_user(uid, topics):
    assert seed_knowledge.enable_shared_seed_for_user(uid)
    indexer.save_topics(
        {key: {"name": key, "icon": "", "dir": key, "enabled": True} for key in topics},
        uid,
    )


def _contents(topic, uid, top_k=10):
    return [
        chunk.content for chunk in indexer.retrieve_topic_context_with_scores(
            topic, "query", uid, top_k=top_k, build_if_missing=False,
        )
    ]


# ── 1. clean-empty sides are not queried (Qdrant never created them) ─────────

@pytest.mark.parametrize("env", ["qdrant", "local"], indirect=True)
def test_empty_overlay_or_empty_seed_side_is_skipped_not_queried(env):
    _write(env.seed / "python" / "gc.md", "# GC\nseed generational collection")
    # A seed directory with no indexable files: its side has 0 nodes.
    _write(env.seed / "java" / "notes.pdf", "not indexable")
    _shared_user(USER, ["python", "java"])
    _write(seed_knowledge.user_overlay_topic_dir(USER, "java") / "own.md", "# Own\ntenant java note")

    for topic in ("python", "java"):
        indexer.build_topic_index(topic, USER, force_rebuild=True)
    if env.client is not None:
        names = {c.name for c in env.client.get_collections().collections}
        assert indexer._kb_collection_name(USER, "python") not in names  # empty overlay
    indexer.clear_index_cache()  # exercise the persisted load path

    assert indexer.topic_index_exists("python", USER)
    assert any("seed generational collection" in c for c in _contents("python", USER))
    assert any("tenant java note" in c for c in _contents("java", USER))

    # The first overlay insert creates the collection; the façade then queries it.
    facade = indexer.build_topic_index("python", USER, build_if_missing=False)
    node = TextNode(text="deposited tenant insight", metadata={"file_name": "自动沉淀.md"})
    node.embedding = [0.5] * 8
    facade.insert_nodes([node])
    assert any(
        n.get_content() == "deposited tenant insight"
        for n in facade.as_retriever(similarity_top_k=5).retrieve("query")
    )


# ── 2. request path never waits behind a shared seed build ───────────────────

def test_request_path_raises_busy_instead_of_waiting_for_seed_build(env, monkeypatch):
    _write(env.seed / "python" / "gc.md", "# GC\nseed body")
    _shared_user(USER, ["python"])
    # A background builder owns the shared seed lock (whatever its key shape).
    seed_lock = threading.RLock()
    original_get_lock = indexer._get_build_lock
    monkeypatch.setattr(
        indexer, "_get_build_lock",
        lambda key: seed_lock if key[0] == "__shared_seed__" else original_get_lock(key),
    )
    held, release = threading.Event(), threading.Event()

    def background_seed_build():
        with seed_lock:
            held.set()
            release.wait(10)

    holder = threading.Thread(target=background_seed_build)
    holder.start()
    assert held.wait(5)
    outcome = []

    def request():
        try:
            indexer.build_topic_index("python", USER, build_if_missing=False)
            outcome.append("returned")
        except indexer.IndexNotReady as exc:
            outcome.append(exc)

    worker = threading.Thread(target=request)
    worker.start()
    worker.join(timeout=3)
    blocked = worker.is_alive()
    release.set()
    holder.join(5)
    worker.join(5)
    assert not blocked, "request-path load blocked on the shared seed lock"
    assert len(outcome) == 1 and isinstance(outcome[0], indexer.IndexBusy)


# ── 3. per-topic seed identity + retirement of superseded artefacts ──────────

@pytest.mark.parametrize("env", ["qdrant", "local"], indirect=True)
def test_seed_edit_rebuilds_only_that_topic_and_retires_its_old_snapshot(env):
    from qdrant_client import models as qm

    _write(env.seed / "python" / "gc.md", "# GC\npython seed body")
    _write(env.seed / "java" / "jit.md", "# JIT\njava seed body v1")
    _shared_user(USER, ["python", "java"])
    _shared_user(OTHER, ["python", "java"])

    def seed_names(dir_name):
        identity = indexer._shared_seed_identity(dir_name)
        return (
            indexer._shared_seed_collection(dir_name, identity),
            indexer._shared_seed_cache_dir(dir_name, identity),
        )

    for uid in (USER, OTHER):
        for topic in ("python", "java"):
            indexer.build_topic_index(topic, uid, force_rebuild=True)
    py_collection, py_cache = seed_names("python")
    old_java_collection, old_java_cache = seed_names("java")
    assert py_cache.is_dir() and old_java_cache.is_dir()
    assert indexer._index_cache[(OTHER, "java")][1].seed_collection == old_java_collection

    decoys = []
    if env.client is not None:
        prefix = indexer._shared_seed_collection_prefix("java")
        decoys = [
            indexer._kb_collection_name(OTHER, "java"),  # tenant collection
            prefix + "f" * 31,                             # wrong tail length
            prefix.replace("java", "javb") + "0" * 32,   # another namespace
            "kb_seed_unrelated",
        ]
        for name in decoys:
            if not env.client.collection_exists(name):
                env.client.create_collection(
                    name, vectors_config=qm.VectorParams(size=8, distance=qm.Distance.COSINE),
                )

    _write(env.seed / "java" / "jit.md", "# JIT\njava seed body v2")
    env.embedded.clear()
    indexer.build_topic_index("python", USER, force_rebuild=True)
    indexer.build_topic_index("java", USER, force_rebuild=True)

    assert seed_names("python") == (py_collection, py_cache)
    assert not any("python seed body" in text for text in env.embedded)
    assert any("java seed body v2" in text for text in env.embedded)
    new_java_collection, new_java_cache = seed_names("java")
    assert new_java_collection != old_java_collection
    assert new_java_cache.is_dir() and not old_java_cache.exists()
    assert py_cache.is_dir()
    # The other tenant's cached façade bound to the retired snapshot is evicted.
    assert (OTHER, "java") not in indexer._index_cache
    assert (OTHER, "python") in indexer._index_cache
    if env.client is not None:
        names = {c.name for c in env.client.get_collections().collections}
        assert old_java_collection not in names
        assert {new_java_collection, py_collection, *decoys} <= names
    assert any("java seed body v2" in c for c in _contents("java", OTHER))


# ── 4. Qdrant readiness for a shared user's own (non-seed) topic ─────────────

@pytest.mark.parametrize("env", ["qdrant", "local"], indirect=True)
def test_shared_users_own_topic_without_seed_dir_is_ready(env):
    _write(env.seed / "python" / "gc.md", "# GC\nseed body")
    _shared_user(USER, ["python", "mine"])
    _write(seed_knowledge.user_overlay_topic_dir(USER, "mine") / "n.md", "# Mine\nprivate note")
    indexer.build_topic_index("mine", USER, force_rebuild=True)
    assert indexer.topic_index_exists("mine", USER)


# ── 7. chunk count from stores, without parsing the corpus ───────────────────

@pytest.mark.parametrize("env", ["qdrant", "local"], indirect=True)
def test_shared_chunk_count_reads_stores_and_subtracts_masked_seed(env, monkeypatch):
    for name in ("a.md", "b.md", "sub/c.md"):
        _write(env.seed / "python" / name, f"# {name}\nseed {name} body")
    _shared_user(USER, ["python"])
    seed_knowledge.delete_user_topic_file(USER, "python", "a.md")
    replaced = seed_knowledge.ensure_user_overlay_file(USER, "python", "b.md")
    replaced.write_text("# b\ntenant replacement", encoding="utf-8")
    _write(seed_knowledge.user_overlay_topic_dir(USER, "python") / "own.md", "# own\nmine")
    indexer.build_topic_index("python", USER, force_rebuild=True)
    expected = len(indexer.load_topic_corpus("python", USER))  # c + b(tenant) + own

    def no_parse(*_a, **_k):
        raise AssertionError("topic_chunk_count must not parse sources")

    monkeypatch.setattr(indexer, "load_topic_corpus", no_parse)
    monkeypatch.setattr(indexer, "_load_nodes_streaming", no_parse)
    assert expected == 3
    assert indexer.topic_chunk_count("python", USER) == expected


# ── 8. tombstones match exact seed-relative paths only ───────────────────────

class _Node:
    def __init__(self, metadata):
        self.metadata = metadata


def test_masking_uses_relative_path_never_basename(tmp_path):
    seed = tmp_path / "seed"
    elsewhere = tmp_path / "old-root"
    nested = _Node({
        "file_path": str(elsewhere / "b" / "README.md"), "file_name": "README.md",
        indexer._SOURCE_RELPATH_KEY: "b/README.md",
    })
    root = _Node({
        "file_path": str(elsewhere / "README.md"), "file_name": "README.md",
        indexer._SOURCE_RELPATH_KEY: "README.md",
    })
    unresolved = _Node({"file_path": str(elsewhere / "x" / "README.md"), "file_name": "README.md"})
    assert not indexer._seed_node_is_masked(nested, seed, {"README.md"})
    assert indexer._seed_node_is_masked(root, seed, {"README.md"})
    assert not indexer._seed_node_is_masked(unresolved, seed, {"README.md"})


def test_shared_seed_nodes_persist_relative_path_and_mask_nested_duplicates(env):
    _write(env.seed / "python" / "a" / "README.md", "# A\nalpha readme")
    _write(env.seed / "python" / "b" / "README.md", "# B\nbeta readme")
    _shared_user(USER, ["python"])
    seed_knowledge.delete_user_topic_file(USER, "python", "a/README.md")
    facade = indexer.build_topic_index("python", USER, force_rebuild=True)
    relpaths = {
        node.metadata.get(indexer._SOURCE_RELPATH_KEY)
        for node in facade.seed_index.docstore.docs.values()
    }
    assert relpaths == {"a/README.md", "b/README.md"}
    node = next(iter(facade.seed_index.docstore.docs.values()))
    assert indexer._SOURCE_RELPATH_KEY in node.excluded_embed_metadata_keys
    hits = [n.get_content() for n in facade.as_retriever(similarity_top_k=5).retrieve("readme")]
    assert any("beta readme" in h for h in hits)
    assert not any("alpha readme" in h for h in hits)


# ── 9. hidden paths are outside the shared view; legacy unchanged ────────────

def test_shared_view_skips_hidden_paths_but_legacy_still_indexes_them(env):
    _write(env.seed / "python" / "gc.md", "# GC\nvisible seed")
    _write(env.seed / "python" / ".hidden" / "secret.md", "# S\nhidden seed dir")
    _write(env.seed / "python" / ".draft.md", "# D\nhidden seed file")
    _shared_user(USER, ["python"])
    _write(seed_knowledge.user_overlay_topic_dir(USER, "python") / ".tmp.md", "# T\nhidden overlay")

    corpus = "\n".join(c.content for c in indexer.load_topic_corpus("python", USER))
    assert "visible seed" in corpus
    assert "hidden" not in corpus
    facade = indexer.build_topic_index("python", USER, force_rebuild=True)
    indexed = " ".join(
        n.get_content()
        for side in (facade.seed_index, facade.overlay_index)
        for n in side.docstore.docs.values()
    )
    assert "visible seed" in indexed and "hidden" not in indexed

    legacy = "cc" * 16
    _write(settings.user_knowledge_path(legacy) / "python" / ".legacy.md", "# L\nlegacy hidden")
    indexer.save_topics({"python": {"name": "p", "icon": "", "dir": "python"}}, legacy)
    assert not seed_knowledge.is_shared_seed_user(legacy)
    legacy_index = indexer.build_topic_index("python", legacy, force_rebuild=True)
    assert any("legacy hidden" in n.get_content() for n in legacy_index.docstore.docs.values())
    assert any("legacy hidden" in c.content for c in indexer.load_topic_corpus("python", legacy))


# ── 10. façade API surface ───────────────────────────────────────────────────

def test_facade_aretrieve_and_rejects_unsupported_retriever_options(env):
    _write(env.seed / "python" / "gc.md", "# GC\nseed body")
    _shared_user(USER, ["python"])
    facade = indexer.build_topic_index("python", USER, force_rebuild=True)
    retriever = facade.as_retriever(similarity_top_k=3)
    sync = [n.get_content() for n in retriever.retrieve("gc")]
    assert sync and [n.get_content() for n in asyncio.run(retriever.aretrieve("gc"))] == sync
    with pytest.raises(TypeError, match="filters"):
        facade.as_retriever(similarity_top_k=3, filters=object())
    with pytest.raises(NotImplementedError):
        _ = facade.docstore


# ── 11. concurrent request-path readers never spuriously raise IndexBusy ─────

@pytest.mark.parametrize("env", ["qdrant", "local"], indirect=True)
def test_concurrent_readonly_retrievals_share_without_spurious_index_busy(env, monkeypatch):
    import time as _time
    from concurrent.futures import ThreadPoolExecutor

    _write(env.seed / "python" / "gc.md", "# GC\nreference counting and generational gc")
    _shared_user(USER, ["python"])
    indexer.build_topic_index("python", USER, force_rebuild=True)

    legacy = "cc" * 16
    _write(settings.user_knowledge_path(legacy) / "python" / "gc.md", "# GC\nlegacy generational gc")
    indexer.save_topics({"python": {"name": "p", "icon": "", "dir": "python"}}, legacy)
    indexer.build_topic_index("python", legacy, force_rebuild=True)

    orig_rev = indexer._topic_sources_revision

    def slow_rev(*args, **kwargs):
        _time.sleep(0.03)
        return orig_rev(*args, **kwargs)

    monkeypatch.setattr(indexer, "_topic_sources_revision", slow_rev)

    for uid in (USER, legacy):
        # Cold _index_cache: 4 concurrent readers must wait briefly and all succeed.
        with indexer._index_cache_lock:
            indexer._index_cache.clear()
        with ThreadPoolExecutor(max_workers=4) as pool:
            cold_results = list(
                pool.map(
                    lambda _, target_uid=uid: indexer.retrieve_topic_context_with_scores(
                        "python", "gc", target_uid, top_k=3, build_if_missing=False
                    ),
                    range(4),
                )
            )
        assert all(len(r) > 0 for r in cold_results)

        # Warm _index_cache: 4 concurrent readers also all succeed with zero IndexBusy.
        with ThreadPoolExecutor(max_workers=4) as pool:
            warm_results = list(
                pool.map(
                    lambda _, target_uid=uid: indexer.retrieve_topic_context_with_scores(
                        "python", "gc", target_uid, top_k=3, build_if_missing=False
                    ),
                    range(4),
                )
            )
        assert all(len(r) > 0 for r in warm_results)


def test_writer_lock_still_raises_index_busy_immediately_for_readonly_caller(env):
    import time as _time

    _write(env.seed / "python" / "gc.md", "# GC\nseed body")
    _shared_user(USER, ["python"])

    held, release = threading.Event(), threading.Event()

    def writer():
        with indexer.index_mutation_lock("python", USER):
            held.set()
            release.wait(10)

    t = threading.Thread(target=writer)
    t.start()
    assert held.wait(5)
    t0 = _time.perf_counter()
    try:
        with pytest.raises(indexer.IndexBusy):
            indexer.build_topic_index("python", USER, build_if_missing=False)
        elapsed = _time.perf_counter() - t0
        assert elapsed < 0.5, f"expected immediate IndexBusy, waited {elapsed:.2f}s"
    finally:
        release.set()
        t.join(5)


@pytest.mark.parametrize("env", ["qdrant"], indirect=True)
def test_concurrent_cold_readers_survive_slow_embed_dim_probe_without_index_busy(env, monkeypatch):
    import time as _time
    from concurrent.futures import ThreadPoolExecutor

    _write(env.seed / "python" / "gc.md", "# GC\ncold dim probe concurrency test")
    _shared_user(USER, ["python"])
    indexer.build_topic_index("python", USER, force_rebuild=True)
    with indexer._index_cache_lock:
        indexer._index_cache.clear()

    probe_calls = 0

    def slow_dim():
        nonlocal probe_calls
        probe_calls += 1
        _time.sleep(1.7)
        return 8

    monkeypatch.setattr(indexer, "_embed_dim_cache", None)
    monkeypatch.setattr(indexer, "_current_embed_dim", slow_dim)
    orig_shared = indexer._build_shared_topic_index

    def slow_shared(*args, **kwargs):
        _time.sleep(1.7)
        return orig_shared(*args, **kwargs)

    monkeypatch.setattr(indexer, "_build_shared_topic_index", slow_shared)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(
                lambda _: indexer.retrieve_topic_context_with_scores(
                    "python", "gc", USER, top_k=3, build_if_missing=False
                ),
                range(4),
            )
        )
    assert all(len(r) > 0 for r in results)
    assert probe_calls >= 1
