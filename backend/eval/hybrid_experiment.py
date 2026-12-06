"""Compare dense, lexical, fused and reranked retrieval on frozen text chunks.

Input fixture: {chunks: [{id,text}], queries: [{id,query,relevant_ids}]}.
--execute uses configured embedding/reranker APIs; without it only a plan is
written. Exhaustive relevant_ids are preferred to keyword proxy labels.
"""
import argparse
import asyncio
import hashlib
import json
import time
from pathlib import Path

import numpy as np

from backend.eval.lexical import BM25, LEXICAL_TOKENIZER_VERSION, rrf


def validate_fixture(fixture):
    chunks, queries = fixture["chunks"], fixture["queries"]
    ids = [chunk["id"] for chunk in chunks]
    if not chunks or len(set(ids)) != len(ids) or any(not chunk.get("text", "").strip() for chunk in chunks):
        raise ValueError("chunks must be nonempty and uniquely identified")
    if not queries or any(not query.get("relevant_ids") or not set(query["relevant_ids"]).issubset(ids) for query in queries):
        raise ValueError("every query requires known relevant_ids")


def metrics(ranking, relevant):
    hits = [position for position, item in enumerate(ranking, 1) if item in relevant]
    return {"hit": int(bool(hits)), "recall": len(hits) / len(relevant), "mrr": 1 / hits[0] if hits else 0}


async def execute(fixture, top_k):
    from backend.llm_provider import get_embedding
    from backend.graphs.rag_retrieval import _rerank_if_available
    from backend.indexer import _embedding_fingerprint
    from backend.ai_config import get_config_version
    fingerprint, config_version = _embedding_fingerprint(), get_config_version()
    chunks = fixture["chunks"]
    texts = [chunk["text"] for chunk in chunks]
    lexical = BM25(texts)
    embedding = get_embedding()
    started = time.perf_counter()
    vectors = np.asarray(await asyncio.to_thread(embedding.get_text_embedding_batch, texts), dtype=float)
    norm = np.linalg.norm(vectors, axis=1)
    if np.any(norm == 0):
        raise ValueError("zero embeddings cannot form a measured experiment")
    vectors /= norm[:, None]
    index_ms = (time.perf_counter() - started) * 1000
    rows = []
    for query in fixture["queries"]:
        started = time.perf_counter()
        vector = np.asarray(await asyncio.to_thread(embedding.get_query_embedding, query["query"]), dtype=float)
        vector_norm = np.linalg.norm(vector)
        if vector_norm == 0:
            raise ValueError("query embedding missing")
        dense = list(np.argsort(-(vectors @ (vector / vector_norm)))[:top_k].astype(int))
        dense_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        sparse = [index for index, score in lexical.search(query["query"], top_k)]
        hybrid = rrf(dense, sparse, top_k=top_k)
        fusion_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        reranked, status = await _rerank_if_available([query["query"]], [texts[index] for index in hybrid])
        rerank_ms = (time.perf_counter() - started) * 1000
        rank_lookup = {texts[index]: index for index in hybrid}
        rankings = {"dense": dense, "bm25": sparse, "hybrid": hybrid}
        if status == "applied":
            rankings["hybrid_rerank"] = [rank_lookup[text] for text in reranked]
        for name, ranking in rankings.items():
            ranked_ids = [chunks[index]["id"] for index in ranking]
            rows.append({"query_id": query["id"], "strategy": name, "ranking": ranked_ids,
                         **metrics(ranked_ids, query["relevant_ids"]), "dense_ms": dense_ms,
                         "fusion_ms": fusion_ms, "rerank_ms": rerank_ms if name == "hybrid_rerank" else None,
                         "reranker_status": status})
    return {"rows": rows, "embedding_fingerprint": fingerprint, "state_stable": fingerprint == _embedding_fingerprint() and config_version == get_config_version(),
            "index_ms": index_ms, "vector_bytes": vectors.nbytes,
            "scope": "exact dense similarity on frozen chunks; excludes production vector-store/network overhead"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    raw = args.fixture.read_bytes()
    fixture = json.loads(raw)
    validate_fixture(fixture)
    if not 1 <= args.top_k <= 50:
        parser.error("top-k must be 1..50")
    from backend.eval.rag_manifest import _git_sha

    report = {
        "experiment": "frozen-hybrid-v2",
        "tokenizer_version": LEXICAL_TOKENIZER_VERSION,
        "git_sha": _git_sha(),
        "fixture_sha256": hashlib.sha256(raw).hexdigest(),
        "live_execution": args.execute,
        "top_k": args.top_k,
        "query_count": len(fixture["queries"]),
    }
    if args.execute:
        from backend.ai_config import init_config
        init_config()
        report.update(asyncio.run(execute(fixture, args.top_k)))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {'live results' if args.execute else 'experiment plan (no API calls)'}: {args.output}")


if __name__ == "__main__":
    main()
