"""Tests for the frozen-eval summary: Wilson bound, percentiles, provenance.

These guard the claim "the headline retrieval numbers are reproducible". The
Wilson case is the important one: the eval's hit rate saturates at K≥5, and a
bare 100% on 55 samples is an overclaim the bound exists to prevent.
"""
import argparse

from backend.eval.rag_recall import (
    _percentile,
    build_summary,
    wilson_lower_bound,
)


# ── Wilson lower bound ──

def test_wilson_matches_the_documented_55_of_55_bound():
    """55/55 → ~0.935. This is the exact figure the project's write-up cites, so
    the implementation is pinned against it."""
    assert round(wilson_lower_bound(55, 55), 3) == 0.935


def test_wilson_is_informative_at_saturation():
    """The whole reason for choosing Wilson over the normal approximation: at p=1
    the normal interval has zero width (would claim 100% ± 0)."""
    bound = wilson_lower_bound(55, 55)
    assert 0.0 < bound < 1.0


def test_wilson_bound_tightens_as_the_sample_grows():
    """Same perfect rate, more evidence → a stronger claim is justified."""
    assert wilson_lower_bound(10, 10) < wilson_lower_bound(100, 100)


def test_wilson_never_exceeds_the_point_estimate():
    for successes, n in [(0, 10), (1, 10), (5, 10), (9, 10), (10, 10), (42, 55)]:
        assert wilson_lower_bound(successes, n) <= successes / n + 1e-9


def test_wilson_handles_zero_successes_and_empty_sample():
    assert wilson_lower_bound(0, 10) == 0.0
    assert wilson_lower_bound(0, 0) == 0.0


# ── Percentiles ──

def test_percentile_reports_a_real_observation():
    assert _percentile([10, 20, 30, 40, 50], 50) in (30, 40)


def test_p95_is_not_dragged_down_by_the_body():
    """Latency is long-tailed; p95 must surface the slow tail, not average it away."""
    values = [100.0] * 19 + [5000.0]
    assert _percentile(values, 95) >= 1000.0


def test_percentile_of_empty_is_zero():
    assert _percentile([], 50) == 0.0


# ── build_summary ──

def _rows():
    return [
        {"id": "q1", "topic": "python", "difficulty": "hard", "type": "semantic_gap",
         "hit_rate": 1.0, "mrr": 1.0, "kw_cov": 0.8, "precision": 0.4,
         "n_chunks": 5, "n_hits": 2, "ms": 200},
        {"id": "q2", "topic": "java", "difficulty": "hard", "type": "long_tail",
         "hit_rate": 0.0, "mrr": 0.0, "kw_cov": 0.0, "precision": 0.0,
         "n_chunks": 5, "n_hits": 0, "ms": 240},
        {"id": "q3", "topic": "agent", "difficulty": "easy", "type": "direct",
         "hit_rate": 1.0, "mrr": 0.5, "kw_cov": 1.0, "precision": 0.6,
         "n_chunks": 5, "n_hits": 3, "ms": 260},
    ]


def _args(**kw):
    base = {"top_k": 5, "via": "topic_context", "topic": ""}
    base.update(kw)
    return argparse.Namespace(**base)


def test_summary_carries_the_confidence_bound_in_the_headline():
    """Not a footnote — a consumer reading only `headline` still sees the bound."""
    s = build_summary(_rows(), _args(), "u1")
    assert "hit_rate_wilson95_lower" in s["headline"]
    assert s["headline"]["hit_rate_wilson95_lower"] <= s["headline"]["hit_rate_at_5"]


def test_summary_key_names_the_k_it_was_measured_at():
    """Prevents a Hit@8 number being quoted as Hit@5."""
    assert "hit_rate_at_8" in build_summary(_rows(), _args(top_k=8), "u1")["headline"]


def test_summary_lists_actionable_misses():
    assert build_summary(_rows(), _args(), "u1")["full_misses"] == ["q2"]


def test_summary_splits_by_difficulty():
    by_diff = build_summary(_rows(), _args(), "u1")["by_difficulty"]
    assert by_diff["hard"]["n"] == 2
    assert by_diff["easy"]["hit_rate"] == 1.0


def test_provenance_pins_everything_needed_to_rerun():
    prov = build_summary(_rows(), _args(), "u1")["provenance"]
    for key in ("git_sha", "eval_set_sha256", "retrieval_path", "top_k",
                "embedding_target", "vector_backend", "generated_at"):
        assert prov[key] not in (None, ""), key


def test_provenance_records_the_resolved_vector_backend():
    """The raw setting is blank by default and inferred from qdrant_url; a blank
    here would erase the numpy-vs-qdrant distinction the provenance is for."""
    prov = build_summary(_rows(), _args(), "u1")["provenance"]
    assert prov["vector_backend"] in ("numpy", "qdrant")


def test_eval_set_path_is_posix_so_reports_diff_across_platforms():
    prov = build_summary(_rows(), _args(), "u1")["provenance"]
    assert "\\" not in prov["eval_set_path"]


def test_summary_states_its_own_limits():
    """A quoted metric should travel with its caveats attached."""
    caveats = " ".join(build_summary(_rows(), _args(), "u1")["caveats"]).lower()
    assert "keyword" in caveats      # not exhaustive IR labels
    assert "saturated" in caveats    # read the bound, not the point estimate


def test_summary_is_json_serializable():
    import json
    json.dumps(build_summary(_rows(), _args(), "u1"), ensure_ascii=False)
