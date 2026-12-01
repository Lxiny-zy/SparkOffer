from unittest.mock import Mock

import pytest

from backend.graphs import seed_pool
from backend.graphs.validators import SemanticDuplicateValidator, ValidationContext
from backend.utils.question_text import question_text_key


def check(rows, recent=()):
    return SemanticDuplicateValidator().validate(
        [{"id": i, "question": text} for i, text in enumerate(rows, 1)],
        ValidationContext(topic="db", user_id="u", recent_questions=list(recent)),
    )


def embeddings(monkeypatch, vectors):
    monkeypatch.setattr("backend.llm_provider.get_embedding", lambda: object())
    cache = Mock()
    cache.embed_text.side_effect = lambda text, **_: vectors[text]
    monkeypatch.setattr("backend.redis_cache.get_cache", lambda: cache)
    return cache


def test_seed_filter_compares_full_stems_and_preserves_different_questions(monkeypatch):
    prefix = "A database migration has the following read and write constraints: "
    exact, other = prefix + "how do you test snapshot reads?", prefix + "how do you handle failed writes?"
    monkeypatch.setattr(seed_pool, "_load_pool", lambda _: [
        {"question": "  " + exact.upper().replace(" ", "  ")}, {"question": other},
        {"question": "\n" + other, "weak_points": ["db"]}, {"question": "C++ or C?"},
    ])
    rows = seed_pool.draft_from_seed_pool("db", ["db"], avoid_recent=[exact, "C or C?"], seed=1)
    assert [question_text_key(r["question"]) for r in rows] == [question_text_key(other), "c++ or c?"]


def test_exact_history_and_batch_survive_provider_outage(monkeypatch):
    monkeypatch.setattr("backend.llm_provider.get_embedding", Mock(side_effect=RuntimeError("offline")))
    result = check(["  Repeat   OLD ", "Fresh", "\nFRESH ", "Another"], ["repeat old"])
    assert result.bad_ids == [1, 3] and not result.ok and not result.complete
    assert "历史" in result.reasons[1] and "同批" in result.reasons[3]
    assert result.summary == "semantic_incomplete; 2 duplicate(s)"


@pytest.mark.parametrize("invalid", [None, [0, 0], [float("nan"), 1], [1, 0, 0], []])
def test_unusable_or_incompatible_vectors_are_not_a_semantic_pass(monkeypatch, invalid):
    embeddings(monkeypatch, {"old": invalid, "new": [1, 0]})
    result = check(["new"], ["old"])
    assert result.ok and not result.bad_ids and not result.complete
    assert result.summary == "semantic_incomplete; 0 duplicate(s)"


def test_verified_matches_kept_with_partial_coverage_and_bounded_repair(monkeypatch):
    embeddings(monkeypatch, {"unknown": None, "old": [1, 0], "paraphrase": [1, 0]})
    result = check(["paraphrase", "old", "old", "OLD", "old", "old"], ["old", "unknown"])
    assert result.bad_ids == [1, 2, 3, 4] and not result.complete
    assert "语义" in result.reasons[1] and "完整题干" in result.reasons[2]
    assert result.summary == "semantic_incomplete; 6 duplicate(s)"


def test_only_kept_semantic_candidates_are_references(monkeypatch):
    # A≈B, B≈C, but A and C are different; dropping B must not also drop C.
    embeddings(monkeypatch, {"a": [1, 0], "b": [.94, .342], "c": [.766, .643]})
    result = check(["a", "b", "c"])
    assert result.complete and result.bad_ids == [2]


def test_no_provider_needed_when_exact_checks_settle_every_pair(monkeypatch):
    monkeypatch.setattr("backend.llm_provider.get_embedding", lambda: pytest.fail("no unknown pairs to check"))
    assert check(["alone"]).complete
    result = check(["OLD"], ["old"])
    assert result.bad_ids == [1] and result.complete and not result.ok
