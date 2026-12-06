"""Index recovery contracts with temporary source files and no provider calls."""
import asyncio

import pytest
from llama_index.core.embeddings import MockEmbedding

from backend import indexer


@pytest.mark.parametrize("backend", ["local", "qdrant"])
def test_source_dirty_retries_only_the_changed_file(tmp_path, monkeypatch, backend):
    source, cache = tmp_path / "source", tmp_path / "cache/python"
    source.mkdir()
    (source / "keep.md").write_text("# Stable\nunchanged reference", encoding="utf-8")
    edited = source / "edit.md"
    edited.write_text("# Edited\nold reference", encoding="utf-8")
    model = MockEmbedding(embed_dim=8)
    calls = []
    fail = False

    def embed(self, texts, *args, **kwargs):
        calls.extend(texts)
        if fail:
            raise RuntimeError("offline provider")
        return [[0.5] * self.embed_dim for _ in texts]

    monkeypatch.setattr(type(model), "get_text_embedding_batch", embed)
    monkeypatch.setattr(indexer.LlamaSettings, "_embed_model", model)
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: model)
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "fixed-model")
    monkeypatch.setattr(indexer, "_current_embed_dim", lambda: 8)
    monkeypatch.setattr(type(indexer.settings), "user_index_cache_path", lambda *args: cache.parent)
    client = None
    if backend == "qdrant":
        from qdrant_client import QdrantClient
        client = QdrantClient(":memory:")  # actual in-process Qdrant adapter; no daemon or network
        monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: client)

    def build():
        if client is not None:
            return indexer._build_or_load_qdrant_index("notes", source, True, [".md"], manifest_dir=cache)
        return indexer._build_or_load_local_index(cache, source, True, [".md"])

    try:
        build()
        assert indexer._embedding_fingerprint_matches(cache)
        old_manifest = indexer._load_manifest(cache)
        if client is not None:
            before = {p.id for p in client.scroll("notes", limit=20)[0]}
            assert before
        edited.write_text("# Edited\nnew reference", encoding="utf-8")
        indexer.mark_topic_index_dirty("python", "isolated")
        calls.clear()
        fail = True
        with pytest.raises(RuntimeError, match="offline provider"):
            build()
        assert indexer._load_manifest(cache) == old_manifest
        assert indexer._embedding_fingerprint_matches(cache, allow_dirty=True)
        assert not indexer._embedding_fingerprint_matches(cache)
        if client is not None:
            assert {p.id for p in client.scroll("notes", limit=20)[0]} == before
        fail = False
        calls.clear()
        build()
        assert calls and any("new reference" in value for value in calls)
        assert not any("unchanged reference" in value for value in calls)
        assert indexer._embedding_fingerprint_matches(cache)
        calls.clear()
        indexer.mark_topic_index_dirty("python", "isolated")
        build()  # no-op rebuild also clears a dirty marker after validating the same snapshot
        assert not calls and indexer._embedding_fingerprint_matches(cache)
    finally:
        if client is not None:
            client.close()


def test_readiness_cannot_use_a_stale_qdrant_handle(tmp_path, monkeypatch):
    cache = tmp_path / "python"
    indexer._save_embedding_fingerprint(cache, "fixed-model")
    monkeypatch.setattr(type(indexer.settings), "user_index_cache_path", lambda *args: tmp_path)
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "fixed-model")
    monkeypatch.setattr(indexer, "_cache_get", lambda key: object())
    monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: True)
    monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: type("Gone", (), {"collection_exists": lambda self, c: False})())
    assert not indexer.topic_index_exists("python", "isolated")


def test_truncated_embedding_batch_fails_before_nodes_are_published():
    from llama_index.core.schema import TextNode
    nodes = [TextNode(text="a"), TextNode(text="b")]

    class Truncated:
        def get_text_embedding_batch(self, _texts):
            return []

    with pytest.raises(RuntimeError, match="incomplete batch"):
        indexer._embed_nodes_with_progress(nodes, Truncated(), lambda *_: None)
    assert all(node.embedding is None for node in nodes)


def test_index_embedding_runs_bounded_parallel_batches_in_order_and_context(monkeypatch):
    import contextvars
    import threading
    import time

    from llama_index.core.schema import TextNode

    marker = contextvars.ContextVar("index_embedding_test_marker", default="missing")
    marker.set("request-context")
    monkeypatch.setattr(indexer, "_EMBED_BATCH_SIZE", 2)
    monkeypatch.setattr(indexer, "_EMBED_NUM_WORKERS", 2)
    lock = threading.Lock()
    active = peak = 0
    seen_contexts = []

    class ConcurrentEmbedding:
        api_base = "https://embedding.example/v1"

        def get_text_embedding_batch(self, texts):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                seen_contexts.append(marker.get())
            time.sleep(0.03)
            with lock:
                active -= 1
            return [[float(text)] for text in texts]

    nodes = [TextNode(text=str(i)) for i in range(5)]
    progress = []
    indexer._embed_nodes_with_progress(nodes, ConcurrentEmbedding(), lambda done, total: progress.append((done, total)))

    assert peak == 2
    assert seen_contexts == ["request-context"] * 3
    assert [node.embedding for node in nodes] == [[0.0], [1.0], [2.0], [3.0], [4.0]]
    assert progress[0] == (0, 5) and progress[-1] == (5, 5)
    assert all(total == 5 for _, total in progress)


def test_index_embedding_failure_does_not_assign_partial_node_embeddings(monkeypatch):
    import time

    from llama_index.core.schema import TextNode

    monkeypatch.setattr(indexer, "_EMBED_BATCH_SIZE", 2)
    monkeypatch.setattr(indexer, "_EMBED_NUM_WORKERS", 2)

    class OneFailedBatch:
        api_base = "https://embedding.example/v1"

        def get_text_embedding_batch(self, texts):
            if texts == ["2", "3"]:
                raise RuntimeError("provider failed")
            time.sleep(0.02)
            return [[float(text)] for text in texts]

    nodes = [TextNode(text=str(i)) for i in range(4)]
    with pytest.raises(RuntimeError, match="provider failed"):
        indexer._embed_nodes_with_progress(nodes, OneFailedBatch())
    assert all(node.embedding is None for node in nodes)


def test_local_index_embedding_stays_serial(monkeypatch):
    import threading
    import time

    from llama_index.core.schema import TextNode

    monkeypatch.setattr(indexer, "_EMBED_BATCH_SIZE", 1)
    monkeypatch.setattr(indexer, "_EMBED_NUM_WORKERS", 4)
    lock = threading.Lock()
    active = peak = 0

    class LocalEmbedding:
        def get_text_embedding_batch(self, texts):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.01)
            with lock:
                active -= 1
            return [[1.0] for _ in texts]

    indexer._embed_nodes_with_progress(
        [TextNode(text=str(i)) for i in range(3)], LocalEmbedding(),
    )
    assert peak == 1


def test_busy_reads_degrade_without_enqueuing_another_rebuild(monkeypatch):
    def busy(*args, **kwargs):
        raise indexer.IndexBusy("already rebuilding")
    monkeypatch.setattr(indexer, "retrieve_topic_context_with_scores", busy)
    monkeypatch.setattr(indexer, "retrieve_topic_context", busy)
    monkeypatch.setattr(indexer, "_schedule_topic_rebuild", lambda *_: pytest.fail("unexpected rebuild"))
    assert asyncio.run(indexer.safe_retrieve_topic_context_with_scores("topic", "q", "u")) == []
    assert asyncio.run(indexer.safe_retrieve_topic_context("topic", "q", "u")) == []


def test_incremental_retry_reuses_the_same_node_ids_and_never_builds_a_cold_store(tmp_path, monkeypatch):
    batches = []
    class Store:
        def insert_nodes(self, nodes):
            batches.append([n.node_id for n in nodes])
            if len(batches) == 1:
                raise OSError("write acknowledgement interrupted")

    def only_load(_topic, _user, *, build_if_missing):
        assert build_if_missing is False
        return Store()

    monkeypatch.setattr(indexer, "build_topic_index", only_load)
    monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: True)
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: MockEmbedding(embed_dim=8))
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "model")
    monkeypatch.setattr(type(indexer.settings), "user_index_cache_path", lambda *_: tmp_path)
    try:
        with pytest.raises(OSError, match="acknowledgement"):
            indexer.incremental_insert_to_index("python", "retry-user", "versioned fragment")
        indexer.incremental_insert_to_index("python", "retry-user", "versioned fragment")
        assert batches[0] and batches[0] == batches[1]
    finally:
        indexer.evict_topic_cache("python", "retry-user")
