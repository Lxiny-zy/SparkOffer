import asyncio

from backend.eval.lexical import BM25, tokens
from backend.graphs import hybrid_retrieval, rag_retrieval
from backend.indexer import ChunkWithMeta


def test_exact_code_identifiers_keep_their_distinctive_tokens():
    assert "-xx:maxtenuringthreshold" in tokens("-XX:MaxTenuringThreshold")
    assert "std::vector" in tokens("std::vector")
    assert "c++" in tokens("C++")
    assert "@transactional" in tokens("@Transactional")

    corpus = [
        "JVM -XX:MaxTenuringThreshold controls object promotion.",
        "C++ uses std::vector; Java code has @Transactional.",
        "A generic Python example without those identifiers.",
    ]
    assert BM25(corpus).search("-XX:MaxTenuringThreshold")[0][0] == 0
    assert BM25(corpus).search("std::vector")[0][0] == 1
    assert BM25(corpus).search("C++")[0][0] == 1
    assert BM25(corpus).search("@Transactional")[0][0] == 1


def test_bm25_index_cache_is_scoped_by_tenant_and_revision(monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache()
    corpora = {
        ("u1", "java"): [
            ChunkWithMeta(
                content="Only tenant one documents JVM Error E0425.",
                score=0.0,
                source_file="one.md",
                header_path="",
                node_id="u1-only",
            )
        ],
        ("u2", "java"): [
            ChunkWithMeta(
                content="Tenant two documents a Python syntax error.",
                score=0.0,
                source_file="two.md",
                header_path="",
                node_id="u2-only",
            )
        ],
    }
    revisions = {("u1", "java"): "r1", ("u2", "java"): "r1"}
    monkeypatch.setattr(
        hybrid_retrieval,
        "_load_topic_corpus",
        lambda topic, user_id: corpora[(user_id, topic)],
    )
    monkeypatch.setattr(
        hybrid_retrieval,
        "_topic_corpus_revision",
        lambda topic, user_id: revisions[(user_id, topic)],
    )

    first, first_corpus, first_error = hybrid_retrieval.load_topic_lexical_index(
        "java", "u1"
    )
    second, second_corpus, second_error = hybrid_retrieval.load_topic_lexical_index(
        "java", "u2"
    )
    again, again_corpus, again_error = hybrid_retrieval.load_topic_lexical_index(
        "java", "u1"
    )

    assert first_error is second_error is again_error is None
    assert first.search("E0425", 5)[0][1] == "u1-only"
    assert second.search("E0425", 5) == []
    assert again is first
    assert first_corpus[0].node_id == again_corpus[0].node_id == "u1-only"
    assert second_corpus[0].node_id == "u2-only"

    revisions[("u1", "java")] = "r2"
    corpora[("u1", "java")] = [
        ChunkWithMeta(
            content="Only tenant one now documents JVM Error E1234.",
            score=0.0,
            source_file="one.md",
            header_path="",
            node_id="u1-updated",
        )
    ]
    updated, updated_corpus, _ = hybrid_retrieval.load_topic_lexical_index("java", "u1")
    assert updated is not first
    assert updated.search("E1234", 5)[0][1] == "u1-updated"
    assert updated_corpus[0].node_id == "u1-updated"
    hybrid_retrieval.clear_topic_lexical_cache()


def test_oversized_topic_degrades_to_dense_without_caching(monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache()
    monkeypatch.setattr(hybrid_retrieval, "MAX_BM25_TEXT_CHARS", 3)
    corpus = [
        ChunkWithMeta(
            content="four",
            score=0.0,
            source_file="large.md",
            header_path="",
            node_id="large",
        )
    ]
    monkeypatch.setattr(hybrid_retrieval, "_load_topic_corpus", lambda *_args: corpus)
    monkeypatch.setattr(
        hybrid_retrieval, "_topic_corpus_revision", lambda *_args: "large-r1"
    )

    index, loaded, reason = hybrid_retrieval.load_topic_lexical_index("python", "u1")

    assert index is None
    assert loaded == corpus
    assert reason == "corpus_limit"
    assert ("u1", "python") not in hybrid_retrieval._cache
    hybrid_retrieval.clear_topic_lexical_cache()


def test_sparse_only_exact_symbol_survives_dense_miss(monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache()
    dense = ChunkWithMeta(
        content="General JVM garbage collection guidance.",
        score=0.95,
        source_file="gc.md",
        header_path="Overview",
        node_id="dense-general",
    )
    exact = ChunkWithMeta(
        content="JVM error E0425 is fixed by changing -XX:MaxTenuringThreshold.",
        score=0.0,
        source_file="errors.md",
        header_path="E0425",
        node_id="exact-error",
    )
    corpus = [dense, exact]
    monkeypatch.setattr(
        hybrid_retrieval,
        "_load_topic_corpus",
        lambda _topic, _user: corpus,
    )
    monkeypatch.setattr(
        hybrid_retrieval,
        "_topic_corpus_revision",
        lambda _topic, _user: "fixture-r1",
    )

    async def dense_only(_topic, _query, _user, **_kwargs):
        return [dense]

    async def no_dedup(chunks, **_kwargs):
        return chunks, 0, 0, [None] * len(chunks)

    async def no_rerank(_queries, chunks, **_kwargs):
        return chunks, "off"

    monkeypatch.setattr(
        rag_retrieval, "safe_retrieve_topic_context_with_scores", dense_only
    )
    monkeypatch.setattr(rag_retrieval, "_semantic_dedup", no_dedup)
    monkeypatch.setattr(rag_retrieval, "_rerank_if_available", no_rerank)

    chunks, stats = asyncio.run(
        rag_retrieval.retrieve_for_drill(
            "java",
            "u1",
            ["E0425 -XX:MaxTenuringThreshold"],
            "garbage collection",
            per_query_top_k=1,
            sparse_top_k=5,
            final_top_n=5,
        )
    )

    assert any("E0425" in chunk for chunk in chunks)
    assert stats.sparse_status == "applied"
    assert stats.sparse_chunks >= 1
    assert stats.sparse_only_chunks >= 1
    assert stats.dense_chunks >= 1
    assert any(
        detail["node_id"] == "exact-error" and detail["sparse_score"]
        for detail in stats.final_chunk_details
    )
    assert "sparse_index" in stats.stage_latency_ms
    assert "sparse_search" in stats.stage_latency_ms
    hybrid_retrieval.clear_topic_lexical_cache()


def test_sparse_top_k_zero_skips_lexical_load_completely(monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache()
    dense = ChunkWithMeta(
        content="Dense only result.",
        score=0.92,
        source_file="gc.md",
        header_path="Overview",
        node_id="dense-only",
    )

    def forbidden_load(*_args, **_kwargs):
        raise AssertionError("load_topic_lexical_index must not be called when sparse_top_k=0")

    monkeypatch.setattr(hybrid_retrieval, "load_topic_lexical_index", forbidden_load)

    async def dense_only(_topic, _query, _user, **_kwargs):
        return [dense]

    async def no_dedup(chunks, **_kwargs):
        return chunks, 0, 0, [None] * len(chunks)

    async def no_rerank(_queries, chunks, **_kwargs):
        return chunks, "off"

    monkeypatch.setattr(rag_retrieval, "safe_retrieve_topic_context_with_scores", dense_only)
    monkeypatch.setattr(rag_retrieval, "_semantic_dedup", no_dedup)
    monkeypatch.setattr(rag_retrieval, "_rerank_if_available", no_rerank)

    chunks, stats = asyncio.run(
        rag_retrieval.retrieve_for_drill(
            "java",
            "u1",
            ["GC tuning"],
            "garbage collection",
            per_query_top_k=2,
            sparse_top_k=0,
            final_top_n=5,
        )
    )

    assert chunks == ["Dense only result."]
    assert stats.sparse_status == "off"
    assert stats.sparse_chunks == 0
    assert stats.sparse_only_chunks == 0
    assert "sparse_index" not in stats.stage_latency_ms
    assert "sparse_search" not in stats.stage_latency_ms


def test_warm_bm25_hit_does_not_need_the_cold_build_slot(monkeypatch):
    hybrid_retrieval.clear_topic_lexical_cache()
    corpus = [ChunkWithMeta(
        content="MaxTenuringThreshold tuning", score=0.0, source_file="gc.md",
        header_path="", node_id="gc-1",
    )]
    monkeypatch.setattr(hybrid_retrieval, "_load_topic_corpus", lambda *_args: corpus)
    monkeypatch.setattr(hybrid_retrieval, "_topic_corpus_revision", lambda *_args: "rev-1")
    first, _corpus, reason = hybrid_retrieval.load_topic_lexical_index("java", "u1")
    assert first is not None and reason is None

    # Simulate another request holding the cold-build slot.
    assert hybrid_retrieval._build_semaphore.acquire(blocking=False)
    try:
        warm, _corpus, reason = hybrid_retrieval.load_topic_lexical_index("java", "u1")
        cold, _corpus, cold_reason = hybrid_retrieval.load_topic_lexical_index("java", "u2")
    finally:
        hybrid_retrieval._build_semaphore.release()
    assert warm is first and reason is None
    assert cold is None and cold_reason == "index_busy"
    hybrid_retrieval.clear_topic_lexical_cache()