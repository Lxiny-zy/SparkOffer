"""RAG retrieval-quality eval — measures whether knowledge retrieval actually
surfaces relevant chunks.

This is the missing counterpart to ``backend/eval/run.py``: that harness scores
the *generated questions* (coverage / difficulty / diversity / llm_judge); this
one scores the *retrieval step itself*, which until now had no metric at all.

Consumes ``data/eval/rag_queries.json``. For each query we run the real
retrieval path and score every returned chunk by keyword matching — no per-chunk
ground-truth labeling required (you extend the set by adding ``must_include_any``
/ ``expected_keywords``, same as the existing file documents).

Metrics (k = ``--top-k``):
  - HitRate@k    : fraction of queries with >=1 chunk hitting ``must_include_any``.
                   The closest proxy to "did retrieval surface anything usable".
  - MRR@k        : mean reciprocal rank of the FIRST hit chunk. Sensitive to
                   ranking quality — this is the number that should move when a
                   reranker (P1-F) is added.
  - KwCoverage@k : fraction of ``expected_keywords`` found across the union of
                   top-k chunks. Proxy for recall completeness.
  - Precision@k  : hit chunks / returned chunks. Relevance density — exposes
                   "retrieved a lot but mostly irrelevant".

NOTE on rigor: these are keyword-proxy metrics, not strict IR recall (which would
need exhaustive per-chunk relevance labels). They are designed for *before/after*
comparison across retrieval changes (chunking, hybrid, rerank), which is exactly
what the optimization plan needs. Absolute values are less meaningful than deltas.

Usage
-----
    python -m backend.eval.rag_recall                      # all queries, k=5, dense path
    python -m backend.eval.rag_recall --top-k 10
    python -m backend.eval.rag_recall --topic python       # one topic only
    python -m backend.eval.rag_recall --via drill          # exercise the RRF fusion path
    python -m backend.eval.rag_recall --user-id 0c6f9fc1   # pin the retrieval user
    python -m backend.eval.rag_recall --output-csv backend/eval/reports/rag_baseline.csv
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from backend.config import settings
from backend.indexer import load_topics, safe_retrieve_topic_context
from backend.seed_knowledge import is_shared_seed_user, list_user_topic_files

logger = logging.getLogger("uvicorn")

QUERIES_PATH = settings.base_dir / "data" / "eval" / "rag_queries.json"
REPORTS_DIR = Path(__file__).parent / "reports"


# ── User discovery ──────────────────────────────────────────────────────────

def _shared_user_has_md(uid: str) -> bool:
    for info in load_topics(uid).values():
        dir_name = info.get("dir") if isinstance(info, dict) else None
        if not isinstance(dir_name, str):
            continue
        files = list_user_topic_files(uid, dir_name) or []
        if any(rel.lower().endswith(".md") for rel, _path in files):
            return True
    return False


def _discover_user() -> str | None:
    """Find a user whose knowledge dir actually contains indexed docs.

    Retrieval is scoped per-user (``user_knowledge_path`` = data/users/{id}/knowledge),
    so the eval needs a user with a populated knowledge base. We pick the first
    user dir that has at least one .md under knowledge/ and a topics.json.
    Shared-seed users keep knowledge/ empty, so for them the effective
    seed + overlay view of their topics is checked instead.
    Override with --user-id when you want a specific one.
    """
    users_root = settings.base_dir / "data" / "users"
    if not users_root.exists():
        return None
    for user_dir in sorted(users_root.iterdir()):
        if not user_dir.is_dir():
            continue
        uid = user_dir.name
        knowledge = settings.user_knowledge_path(uid)
        topics = settings.user_topics_path(uid)
        if topics.exists() and knowledge.exists() and any(knowledge.rglob("*.md")):
            return uid
        if topics.exists() and is_shared_seed_user(uid) and _shared_user_has_md(uid):
            return uid
    return None


# ── Scoring ──────────────────────────────────────────────────────────────────

def _chunk_hits(chunk: str, keywords: list[str]) -> bool:
    """A chunk 'hits' if it contains any of ``keywords`` (case-insensitive substring).

    Substring match works for both CJK ('多头') and latin ('multi-head') terms.
    """
    low = chunk.lower()
    return any(kw.lower() in low for kw in keywords if kw)


def _score_query(chunks: list[str], q: dict, k: int) -> dict:
    """Compute per-query metrics from the retrieved chunk list (already top-k)."""
    must_any = q.get("must_include_any", [])
    expected = q.get("expected_keywords", [])

    hit_flags = [_chunk_hits(c, must_any) for c in chunks]
    n_hits = sum(hit_flags)

    # HitRate: at least one hit chunk.
    hit_rate = 1.0 if n_hits > 0 else 0.0

    # MRR: reciprocal rank of the first hit chunk (rank starts at 1).
    mrr = 0.0
    for rank, flag in enumerate(hit_flags, start=1):
        if flag:
            mrr = 1.0 / rank
            break

    # KwCoverage: how many expected_keywords appear anywhere in the top-k union.
    if expected:
        union_low = "\n".join(chunks).lower()
        covered = sum(1 for kw in expected if kw and kw.lower() in union_low)
        kw_cov = covered / len(expected)
    else:
        kw_cov = 0.0

    # Precision: hit chunks / returned chunks (guard empty).
    precision = (n_hits / len(chunks)) if chunks else 0.0

    return {
        "hit_rate": hit_rate,
        "mrr": mrr,
        "kw_cov": kw_cov,
        "precision": precision,
        "n_chunks": len(chunks),
        "n_hits": n_hits,
    }


# ── Retrieval ──────────────────────────────────────────────────────────────────

async def _retrieve(
    topic: str,
    query: str,
    user_id: str,
    k: int,
    via: str,
    *,
    sparse_top_k: int | None = None,
) -> list[str]:
    """Run one query through the chosen retrieval path; return chunk texts."""
    if via == "drill":
        # Exercise the RRF fusion path. Treating the single eval query as the
        # sole weak_point means a fallback query is appended (see retrieve_for_drill),
        # so this measures the fused pipeline, not a clean single-query recall.
        from backend.graphs.rag_retrieval import retrieve_for_drill
        chunks, _stats = await retrieve_for_drill(
            topic=topic, user_id=user_id, weak_points=[query],
            fallback_query=f"{topic} 核心知识点", per_query_top_k=k,
            sparse_top_k=sparse_top_k, final_top_n=k,
        )
        return chunks
    # Default: dense single-query retrieval — the atomic capability all paths build on.
    return await safe_retrieve_topic_context(topic, query, user_id, top_k=k)


# ── Aggregation / reporting ──────────────────────────────────────────────────

_METRIC_KEYS = ["hit_rate", "mrr", "kw_cov", "precision"]


def _mean(rows: list[dict], key: str) -> float:
    return sum(r[key] for r in rows) / len(rows) if rows else 0.0


def wilson_lower_bound(successes: int, n: int, z: float = 1.96) -> float:
    """Lower bound of the 95% Wilson score interval for a hit-rate proportion.

    Why Wilson and not the normal approximation: this eval's headline number
    saturates (every query hits at K≥5), and at p=1 the normal interval has zero
    width — it would report "100%, ±0", which is exactly the overclaim a small
    sample cannot support. Wilson stays informative at the boundary: 55/55 yields
    ~0.935, i.e. "we measured 100% and the true rate is at least ~94%".

    Computed here rather than by hand in a doc so the bound is always consistent
    with the run that produced it.
    """
    if n <= 0:
        return 0.0
    p = successes / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = p + z2 / (2 * n)
    margin = z * ((p * (1 - p) / n + z2 / (4 * n * n)) ** 0.5)
    return max(0.0, (center - margin) / denom)


def _percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile. Reported instead of the mean because retrieval
    latency is long-tailed — a single cold index load would move an average."""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(pct / 100.0 * len(ordered) + 0.5)) - 1))
    return ordered[idx]


def _print_group(label: str, rows: list[dict]):
    if not rows:
        return
    hits = sum(1 for r in rows if r["hit_rate"] > 0)
    print(
        f"  {label:<22} "
        f"HitRate={_mean(rows, 'hit_rate'):.3f}  "
        f"MRR={_mean(rows, 'mrr'):.3f}  "
        f"KwCov={_mean(rows, 'kw_cov'):.3f}  "
        f"Prec={_mean(rows, 'precision'):.3f}  "
        f"(n={len(rows)}, wilson95≥{wilson_lower_bound(hits, len(rows)):.3f})"
    )


def _resolve_queries_path(raw: str | None) -> Path:
    if not raw:
        return QUERIES_PATH
    path = Path(raw)
    if not path.is_absolute() and not path.exists():
        candidate = settings.base_dir / path
        if candidate.exists():
            return candidate
    return path


async def _main_async(args: argparse.Namespace) -> int:
    queries_path = _resolve_queries_path(getattr(args, "queries", ""))
    if not queries_path.exists():
        print(f"ERROR: eval set not found at {queries_path}", file=sys.stderr)
        return 2
    spec = json.loads(queries_path.read_text(encoding="utf-8"))
    queries: list[dict] = spec.get("queries", [])

    if args.topic:
        queries = [q for q in queries if q.get("topic") == args.topic]
    if not queries:
        print(f"ERROR: no queries matched topic={args.topic!r}", file=sys.stderr)
        return 2

    user_id = args.user_id or _discover_user()
    if not user_id:
        print(
            "ERROR: no user with a populated knowledge base found under data/users/.\n"
            "       Configure a user's knowledge dir first, or pass --user-id.",
            file=sys.stderr,
        )
        return 2

    sparse_top_k = getattr(args, "sparse_top_k", None)
    concurrency = max(1, int(getattr(args, "concurrency", 1) or 1))
    topic_map = load_topics(user_id)
    print(
        f"RAG recall eval · user={user_id} · via={args.via} · k={args.top_k} · "
        f"sparse_top_k={sparse_top_k} · concurrency={concurrency} · "
        f"{len(queries)} queries · topics={list(topic_map.keys())}"
    )
    print("-" * 78)

    eligible: list[dict] = []
    for q in queries:
        topic = q.get("topic", "")
        if topic not in topic_map:
            logger.warning("Skipping %s — topic %r not in user's topics.json", q.get("id"), topic)
            continue
        eligible.append(q)

    sem = asyncio.Semaphore(concurrency)

    if concurrency > 1 and args.via == "drill":
        # Pre-warm per-topic Qdrant handles and BM25 lexical caches sequentially
        # before concurrent eval fan-out so cold BM25 single-build slots don't
        # artificially skip the first batch of queries as index_busy.
        from backend.graphs.hybrid_retrieval import load_topic_lexical_index
        from backend.indexer import build_topic_index

        for t in dict.fromkeys(q.get("topic", "") for q in eligible):
            try:
                build_topic_index(t, user_id, build_if_missing=False)
            except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
                logger.debug("Pre-warm build_topic_index skipped for %s: %s", t, exc)
            if sparse_top_k is None or sparse_top_k > 0:
                try:
                    load_topic_lexical_index(t, user_id)
                except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
                    logger.debug("Pre-warm load_topic_lexical_index skipped for %s: %s", t, exc)

    async def _eval_one(q: dict) -> dict:
        topic = q.get("topic", "")
        async with sem:
            t0 = time.perf_counter()
            try:
                chunks = await _retrieve(
                    topic, q["query"], user_id, args.top_k, args.via,
                    sparse_top_k=sparse_top_k,
                )
            except Exception as e:
                logger.exception("Retrieval failed for %s: %s", q.get("id"), e)
                chunks = []
            ms = (time.perf_counter() - t0) * 1000.0

        m = _score_query(chunks, q, args.top_k)
        return {
            "id": q.get("id", ""),
            "topic": topic,
            "difficulty": q.get("difficulty", "unspecified"),
            "type": q.get("type", "unspecified"),
            **m,
            "ms": round(ms, 0),
        }

    results: list[dict] = list(await asyncio.gather(*(_eval_one(q) for q in eligible)))
    for row in results:
        mark = "✓" if row["hit_rate"] else "✗"
        print(
            f"  {mark} {row['id']:<12} {row['topic']:<7} "
            f"hit={row['hit_rate']:.0f} mrr={row['mrr']:.2f} kwcov={row['kw_cov']:.2f} "
            f"prec={row['precision']:.2f} ({row['n_hits']}/{row['n_chunks']} chunks, {row['ms']:.0f}ms)"
        )

    if not results:
        print("ERROR: no queries were evaluated (topic mismatch?).", file=sys.stderr)
        return 2

    print("-" * 78)
    print("Overall:")
    _print_group("ALL", results)

    # Headline split: hard should score below easy — if it doesn't, the set still
    # lacks discriminating power (the whole reason v2 added hard queries).
    by_diff: dict[str, list[dict]] = {}
    for r in results:
        by_diff.setdefault(r["difficulty"], []).append(r)
    if len(by_diff) > 1:
        print("By difficulty:")
        for d, rows in sorted(by_diff.items()):
            _print_group(d, rows)

    by_topic: dict[str, list[dict]] = {}
    for r in results:
        by_topic.setdefault(r["topic"], []).append(r)
    if len(by_topic) > 1:
        print("By topic:")
        for t, rows in sorted(by_topic.items()):
            _print_group(t, rows)

    by_type: dict[str, list[dict]] = {}
    for r in results:
        by_type.setdefault(r["type"], []).append(r)
    if len(by_type) > 1 or "unspecified" not in by_type:
        print("By type:")
        for t, rows in sorted(by_type.items()):
            _print_group(t, rows)

    # Flag the queries that fully missed — these are the actionable failures.
    misses = [r["id"] for r in results if r["hit_rate"] == 0.0]
    if misses:
        print(f"\nFull misses ({len(misses)}): {', '.join(misses)}")

    out_path = Path(args.output_csv) if args.output_csv else REPORTS_DIR / f"rag_recall_{int(time.time())}.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["id", "topic", "difficulty", "type", "hit_rate", "mrr",
                           "kw_cov", "precision", "n_chunks", "n_hits", "ms"],
        )
        writer.writeheader()
        writer.writerows(results)
    print(f"\nWrote {len(results)} rows to {out_path}")

    # Companion JSON summary. The CSV is per-query detail; this is the citable
    # headline plus the provenance needed to answer "reproduce it": which eval-set
    # hash, which git SHA, which embedding target, which retrieval path. Without
    # these a quoted Hit@3 is a number without a measurement attached.
    summary = build_summary(results, args, user_id)
    json_path = out_path.with_suffix(".json")
    json_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote summary to {json_path}")
    return 0


def build_summary(results: list[dict], args: argparse.Namespace, user_id: str) -> dict:
    """Citable headline metrics + the provenance that makes them reproducible."""
    from backend.ai_config import get_retrieval_setting
    from backend.eval.lexical import LEXICAL_TOKENIZER_VERSION
    from backend.eval.rag_manifest import _git_sha, hash_file

    queries_path = _resolve_queries_path(getattr(args, "queries", ""))
    try:
        eval_set_rel = queries_path.relative_to(settings.base_dir).as_posix()
    except ValueError:
        eval_set_rel = queries_path.as_posix()
    raw_sparse_k = getattr(args, "sparse_top_k", None)
    if args.via == "drill":
        resolved_sparse_k = int(
            raw_sparse_k if raw_sparse_k is not None else get_retrieval_setting("sparse_top_k")
        )
    else:
        resolved_sparse_k = 0

    hits = sum(1 for r in results if r["hit_rate"] > 0)
    latencies = [float(r["ms"]) for r in results]
    by_difficulty: dict[str, list[dict]] = {}
    for r in results:
        by_difficulty.setdefault(r["difficulty"], []).append(r)

    return {
        "headline": {
            "n_queries": len(results),
            f"hit_rate_at_{args.top_k}": round(_mean(results, "hit_rate"), 4),
            # The bound is part of the headline, not a footnote: a saturated
            # hit rate on 55 samples must never be quoted as a bare 100%.
            "hit_rate_wilson95_lower": round(wilson_lower_bound(hits, len(results)), 4),
            "mrr": round(_mean(results, "mrr"), 4),
            "kw_coverage": round(_mean(results, "kw_cov"), 4),
            "precision": round(_mean(results, "precision"), 4),
            "latency_ms": {
                "p50": round(_percentile(latencies, 50), 1),
                "p95": round(_percentile(latencies, 95), 1),
            },
        },
        "by_difficulty": {
            d: {
                "n": len(rows),
                "hit_rate": round(_mean(rows, "hit_rate"), 4),
                "mrr": round(_mean(rows, "mrr"), 4),
            }
            for d, rows in sorted(by_difficulty.items())
        },
        "full_misses": [r["id"] for r in results if r["hit_rate"] == 0.0],
        "provenance": {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "git_sha": _git_sha(),
            # as_posix() so a report generated on Windows and one from the Linux
            # container carry the identical path string and stay diffable.
            "eval_set_path": eval_set_rel,
            "eval_set_sha256": hash_file(queries_path),
            "retrieval_path": args.via,
            "top_k": args.top_k,
            "sparse_top_k": resolved_sparse_k,
            "tokenizer_version": (
                LEXICAL_TOKENIZER_VERSION
                if args.via == "drill" and resolved_sparse_k > 0
                else "none"
            ),
            "user_id": user_id,
            "topic_filter": args.topic or "all",
            "embedding_target": settings.active_embedding_target(),
            # Resolved mode, not the raw setting: the field is empty by default and
            # inferred from qdrant_url, so recording it verbatim would log a blank
            # for the very deployment difference this provenance exists to capture.
            "vector_backend": settings.vector_backend_mode(),
        },
        "caveats": [
            "Keyword-proxy relevance judgment, not exhaustive per-chunk IR labels; "
            "deltas across retrieval changes are meaningful, absolute values less so.",
            "Hit rate at this K may be saturated — read hit_rate_wilson95_lower, not the point estimate.",
            "latency covers the retrieval hop only (query embedding + vector search), "
            "not fusion/dedup/rerank/generation.",
        ],
    }


def main():
    p = argparse.ArgumentParser(
        prog="python -m backend.eval.rag_recall",
        description="Measure RAG retrieval quality (HitRate / MRR / KwCoverage / Precision).",
    )
    p.add_argument("--top-k", type=int, default=5, help="Chunks to retrieve per query (default: 5)")
    p.add_argument("--topic", default="", help="Restrict to one topic (python/java/agent)")
    p.add_argument("--via", choices=["topic_context", "drill"], default="topic_context",
                   help="Retrieval path: 'topic_context' = dense single-query (default), "
                        "'drill' = RRF fusion pipeline")
    p.add_argument("--sparse-top-k", type=int, default=None,
                   help="Override sparse_top_k for --via drill (0..20, 0=off)")
    p.add_argument("--queries", default="",
                   help="Path to queries JSON (default: data/eval/rag_queries.json)")
    p.add_argument("--user-id", default="", help="Retrieval user (default: auto-discover)")
    p.add_argument("--output-csv", default="", help="CSV path (default: reports/rag_recall_<ts>.csv)")
    p.add_argument("--concurrency", type=int, default=1, help="Max concurrent queries (default: 1)")
    args = p.parse_args()
    if args.sparse_top_k is not None and not 0 <= args.sparse_top_k <= 20:
        p.error("--sparse-top-k must be 0..20")
    if args.concurrency < 1:
        p.error("--concurrency must be >= 1")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    # Bootstrap the same subsystems main.py starts — retrieval needs the embedding
    # channel pool, and index build touches DB-less LlamaIndex settings.
    try:
        from backend.ai_config import init_config
        init_config()
    except Exception as e:
        logger.warning("ai_config.init_config failed (%s) — relying on .env", e)
    # Set LlamaSettings.embed_model exactly like main.py's lifespan. Without this,
    # a disk-cache-hit retrieval falls back to LlamaIndex's default OpenAI ada-002
    # against the public OpenAI endpoint — every query then times out (the cause
    # of the all-zero baseline report).
    try:
        from backend.indexer import _init_llama_settings
        _init_llama_settings()
    except Exception as e:
        logger.warning("_init_llama_settings failed: %s", e)
    try:
        from backend.storage.database import init_all_tables
        init_all_tables()
    except Exception as e:
        logger.warning("init_all_tables failed: %s", e)

    try:
        exit_code = asyncio.run(_main_async(args))
    except KeyboardInterrupt:
        print("\nAborted", file=sys.stderr)
        exit_code = 130
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
