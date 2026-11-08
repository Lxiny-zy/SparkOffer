import pytest

from backend.eval.lexical import BM25, rrf
from backend.eval.hybrid_experiment import metrics, validate_fixture


def test_lexical_retrieval_preserves_api_and_version_terms():
    corpus = ["asyncio.TaskGroup was introduced in Python 3.11", "Python supports list comprehensions", "数据库事务支持回滚"]
    assert BM25(corpus).search("asyncio.TaskGroup Python 3.11")[0][0] == 0
    assert BM25(corpus).search("事务回滚")[0][0] == 2


def test_fusion_does_not_count_duplicates_in_one_ranking():
    assert rrf([1, 1, 1, 2], [2, 1]) == rrf([1, 2], [2, 1])


def test_metrics_and_fixture_validation():
    assert metrics(["wrong", "right"], ["right"]) == {"hit": 1, "recall": 1, "mrr": 0.5}
    with pytest.raises(ValueError):
        validate_fixture({"chunks": [{"id": "a", "text": "text"}], "queries": [{"id": "q", "relevant_ids": ["missing"]}]})
