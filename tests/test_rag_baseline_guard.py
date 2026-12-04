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


def _load_comparable_latest(base: dict) -> dict | None:
    """Load latest.json when present and assert it is comparable to baseline.json."""
    fresh_path = BASELINE_PATH.parent / "latest.json"
    if not fresh_path.exists():
        return None
    fresh_doc = json.loads(fresh_path.read_text(encoding="utf-8"))
    base_prov = base.get("provenance") or {}
    fresh_prov = fresh_doc.get("provenance") or {}
    base_head = base.get("headline") or {}
    fresh_head = fresh_doc.get("headline") or {}

    assert fresh_prov.get("eval_set_sha256") == base_prov.get("eval_set_sha256"), (
        "latest.json eval_set_sha256 does not match baseline.json — "
        "regenerate both reports on the same eval set"
    )
    assert fresh_prov.get("retrieval_path") == base_prov.get("retrieval_path"), (
        f"latest.json retrieval_path ({fresh_prov.get('retrieval_path')!r}) "
        f"does not match baseline.json ({base_prov.get('retrieval_path')!r})"
    )
    assert fresh_head.get("n_queries") == base_head.get("n_queries"), (
        f"latest.json n_queries ({fresh_head.get('n_queries')}) "
        f"does not match baseline.json ({base_head.get('n_queries')})"
    )
    return fresh_doc


def test_baseline_hit_rate_has_not_regressed():
    """The actual guard. Compares the committed floor against a freshly measured
    run when one is available in this environment; otherwise asserts the recorded
    floor is still a meaningful claim."""
    base = _baseline()
    headline = base["headline"]
    hit_keys = [k for k in headline if k.startswith("hit_rate_at_")]
    assert hit_keys, "baseline headline records no hit_rate_at_<k>"
    recorded = headline[hit_keys[0]]
    recorded_wilson = headline.get("hit_rate_wilson95_lower")
    assert recorded_wilson is not None, "baseline headline records no hit_rate_wilson95_lower"

    fresh_doc = _load_comparable_latest(base)
    if fresh_doc is None:
        # Nothing newer to compare against — just hold the baseline to a sane floor
        # so an accidentally zeroed/truncated file is caught.
        assert recorded > 0.0, "baseline hit rate is 0 — regenerate the report"
        assert recorded_wilson > 0.0, "baseline wilson95 lower bound is 0 — regenerate the report"
        return

    fresh = fresh_doc.get("headline") or {}
    if hit_keys[0] not in fresh:
        pytest.skip(f"latest.json measured a different k than {hit_keys[0]}")
    assert fresh[hit_keys[0]] >= recorded - TOLERANCE, (
        f"retrieval regressed: {hit_keys[0]} {fresh[hit_keys[0]]:.3f} "
        f"vs baseline {recorded:.3f} (tolerance {TOLERANCE})"
    )
    assert "hit_rate_wilson95_lower" in fresh, (
        "latest.json headline missing hit_rate_wilson95_lower"
    )
    assert fresh["hit_rate_wilson95_lower"] >= recorded_wilson - TOLERANCE, (
        f"retrieval confidence bound regressed: wilson95_lower "
        f"{fresh['hit_rate_wilson95_lower']:.3f} vs baseline {recorded_wilson:.3f} "
        f"(tolerance {TOLERANCE})"
    )


def test_baseline_mrr_has_not_regressed():
    base = _baseline()
    baseline_mrr = base["headline"].get("mrr")
    if baseline_mrr is None:
        pytest.skip("baseline records no MRR")
    fresh_doc = _load_comparable_latest(base)
    if fresh_doc is None:
        assert baseline_mrr > 0.0
        return
    fresh = fresh_doc.get("headline") or {}
    if "mrr" not in fresh:
        pytest.skip("latest.json records no MRR")
    assert fresh["mrr"] >= baseline_mrr - TOLERANCE, (
        f"ranking regressed: MRR {fresh['mrr']:.3f} vs baseline {baseline_mrr:.3f}"
    )


def _sample_report(
    *,
    eval_sha: str = "sha-v2",
    via: str = "topic_context",
    n_queries: int = 55,
    hit_rate: float = 0.96,
    wilson: float = 0.87,
    mrr: float = 0.84,
) -> dict:
    return {
        "headline": {
            "n_queries": n_queries,
            "hit_rate_at_8": hit_rate,
            "hit_rate_wilson95_lower": wilson,
            "mrr": mrr,
        },
        "provenance": {
            "git_sha": "abc1234",
            "eval_set_sha256": eval_sha,
            "retrieval_path": via,
            "top_k": 8,
            "embedding_target": "bge-m3",
            "vector_backend": "qdrant",
        },
    }


@pytest.mark.parametrize(
    ("override", "expected_msg"),
    [
        ({"eval_sha": "drifted-sha"}, "eval_set_sha256"),
        ({"via": "drill"}, "retrieval_path"),
        ({"n_queries": 18}, "n_queries"),
        ({"wilson": 0.75}, "wilson95_lower"),
    ],
)
def test_latest_report_rejects_incomparable_provenance_and_wilson_regression(
    tmp_path, monkeypatch, override, expected_msg,
):
    base_file = tmp_path / "baseline.json"
    latest_file = tmp_path / "latest.json"
    base_file.write_text(json.dumps(_sample_report()), encoding="utf-8")
    latest_file.write_text(json.dumps(_sample_report(**override)), encoding="utf-8")
    monkeypatch.setattr(__import__(__name__), "BASELINE_PATH", base_file)

    with pytest.raises(AssertionError, match=expected_msg):
        test_baseline_hit_rate_has_not_regressed()
