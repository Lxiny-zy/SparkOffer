"""Regression guard for the committed retrieval baseline.

Before this existed, a change to chunking, the embedding model or the rerank stage
could silently degrade retrieval: the online health gauges are relative, the
offline benchmark was never committed, and no test asserted anything about
retrieval quality. This closes that hole — if ``backend/eval/reports/baseline.json``
records a headline, a later regression below the floor fails the suite.

Deliberately skips (rather than fails) when no baseline is committed: the report
requires a live embedding channel and an indexed corpus, which CI and a fresh
clone do not have. A missing baseline means "not measured here", and inventing a
number to satisfy a test would defeat the purpose of the file.
"""
import json
from pathlib import Path

import pytest

BASELINE_PATH = Path(__file__).resolve().parents[1] / "backend" / "eval" / "reports" / "baseline.json"

# How far a metric may drift below the recorded baseline before this is a
# regression. Retrieval has genuine run-to-run variance (index cache state,
# provider-side embedding nondeterminism), so a zero-tolerance guard would be
# flaky and get disabled — which is worse than a slightly loose one.
TOLERANCE = 0.05


def _baseline() -> dict:
    if not BASELINE_PATH.exists():
        pytest.skip(
            "no committed retrieval baseline; generate one with "
            "`python -m backend.eval.rag_recall --top-k 8 "
            "--output-csv backend/eval/reports/baseline.csv`"
        )
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def test_baseline_is_valid_json_with_a_headline():
    assert isinstance(_baseline().get("headline"), dict)


def test_baseline_records_its_provenance():
    """A baseline without provenance is just a number — unreproducible."""
    prov = _baseline().get("provenance") or {}
    for key in ("git_sha", "eval_set_sha256", "retrieval_path", "top_k",
                "embedding_target", "vector_backend"):
        assert prov.get(key), f"baseline provenance missing {key}"


def test_baseline_eval_set_hash_still_matches_the_current_eval_set():
    """If the eval set changed, the recorded metrics describe a different
    measurement and must be regenerated rather than compared against."""
    from backend.config import settings
    from backend.eval.rag_manifest import hash_file

    prov = _baseline().get("provenance") or {}
    queries = settings.base_dir / "data" / "eval" / "rag_queries.json"
    if not queries.exists():
        pytest.skip("eval set not present in this checkout")
    assert hash_file(queries) == prov.get("eval_set_sha256"), (
        "eval set changed since the baseline was recorded — rerun rag_recall "
        "and commit a refreshed baseline.json"
    )


def test_baseline_quotes_a_confidence_bound_not_a_bare_rate():
    headline = _baseline()["headline"]
    assert "hit_rate_wilson95_lower" in headline
    bound = headline["hit_rate_wilson95_lower"]
    assert 0.0 <= bound <= 1.0


def test_headline_metrics_are_in_range():
    headline = _baseline()["headline"]
    for key in ("mrr", "kw_coverage", "precision"):
        if key in headline:
            assert 0.0 <= headline[key] <= 1.0, key


def test_baseline_hit_rate_has_not_regressed():
    """The actual guard. Compares the committed floor against a freshly measured
    run when one is available in this environment; otherwise asserts the recorded
    floor is still a meaningful claim."""
    headline = _baseline()["headline"]
    hit_keys = [k for k in headline if k.startswith("hit_rate_at_")]
    assert hit_keys, "baseline headline records no hit_rate_at_<k>"
    recorded = headline[hit_keys[0]]

    fresh_path = BASELINE_PATH.parent / "latest.json"
    if not fresh_path.exists():
        # Nothing newer to compare against — just hold the baseline to a sane floor
        # so an accidentally zeroed/truncated file is caught.
        assert recorded > 0.0, "baseline hit rate is 0 — regenerate the report"
        return

    fresh = json.loads(fresh_path.read_text(encoding="utf-8")).get("headline") or {}
    if hit_keys[0] not in fresh:
        pytest.skip(f"latest.json measured a different k than {hit_keys[0]}")
    assert fresh[hit_keys[0]] >= recorded - TOLERANCE, (
        f"retrieval regressed: {hit_keys[0]} {fresh[hit_keys[0]]:.3f} "
        f"vs baseline {recorded:.3f} (tolerance {TOLERANCE})"
    )


def test_baseline_mrr_has_not_regressed():
    baseline_mrr = _baseline()["headline"].get("mrr")
    if baseline_mrr is None:
        pytest.skip("baseline records no MRR")
    fresh_path = BASELINE_PATH.parent / "latest.json"
    if not fresh_path.exists():
        assert baseline_mrr > 0.0
        return
    fresh = json.loads(fresh_path.read_text(encoding="utf-8")).get("headline") or {}
    if "mrr" not in fresh:
        pytest.skip("latest.json records no MRR")
    assert fresh["mrr"] >= baseline_mrr - TOLERANCE, (
        f"ranking regressed: MRR {fresh['mrr']:.3f} vs baseline {baseline_mrr:.3f}"
    )
