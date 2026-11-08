import asyncio

import pytest

from backend.artifacts import EvaluationResult, JobPreview, MemoryOperations, validate_questions
from backend.graphs import drill_pipeline


@pytest.mark.parametrize("question", [
    {"id": 1, "question": " "}, {"id": 1, "question": {}},
    {"id": 1, "question": "valid", "difficulty": 9},
    {"id": 1, "question": "valid", "difficulty": True},
])
def test_invalid_questions_cannot_be_persisted(question, monkeypatch):
    pipeline = drill_pipeline.DrillPipeline("python", "u")
    pipeline.questions = [question]
    pipeline.ctx = {"is_cold_start": True}
    monkeypatch.setattr(drill_pipeline, "create_session", lambda *args, **kwargs: pytest.fail("invalid artifact saved"))
    async def run():
        return [event async for event in pipeline._stage_finalize()]
    with pytest.raises(ValueError):
        asyncio.run(run())


def test_empty_and_duplicate_question_batches_are_invalid():
    with pytest.raises(ValueError):
        validate_questions([])
    with pytest.raises(ValueError):
        validate_questions([{"id": 1, "question": "one"}, {"id": "1", "question": "two"}])


@pytest.mark.parametrize("score", [True, 11, -1, "NaN", float("inf")])
def test_bad_score_does_not_become_a_plausible_default(score):
    with pytest.raises(ValueError):
        EvaluationResult.model_validate({"scores": [{"question_id": 1, "score": score}], "overall": {}})


def test_missing_score_is_explicit_unknown_not_zero():
    result = EvaluationResult.model_validate({"scores": [{"question_id": 1, "score": None}], "overall": {}})
    assert result.scores[0].score is None
    assert result.overall.avg_score is None


def test_job_preview_validates_nested_shapes():
    with pytest.raises(ValueError):
        JobPreview.model_validate({"role_summary": "Engineer", "focus_areas": [{"area": "Python", "priority": "invented"}]})


@pytest.mark.parametrize("ops", [
    {"weak_point_ops": [{"action": "ADD", "point": " "}]},
    {"weak_point_ops": [{"action": "UPDATE", "index": True}]},
    {"weak_point_ops": [{"action": "DELETE", "index": 1}]},
    {"improvements": [{"weak_index": -1}]},
])
def test_invalid_memory_operations_cannot_reach_profile_mutation(ops):
    with pytest.raises(ValueError):
        MemoryOperations.model_validate(ops)


def test_memory_indexes_accept_canonical_numeric_strings():
    ops = MemoryOperations.model_validate({"weak_point_ops": [{"action": "UPDATE", "index": "2", "new_point": "corrected"}]})
    assert ops.weak_point_ops[0].index == 2


@pytest.mark.parametrize("count", [5, 10, 15])
def test_training_size_reaches_slot_plan_and_prompt(count):
    from backend.prompts.strategies import allocate_slots, render_strategy_block
    from backend.prompts.interviewer import sized_drill_prompt
    plan = allocate_slots([{"point": "GIL", "mastery": 30}], set(), seed=42, total_slots=count)
    assert len(plan.slots) == count
    assert sum(plan.difficulty_distribution().values()) == count
    assert f"{count} 道题" in render_strategy_block(plan)
    assert f"{count} 道" in sized_drill_prompt(count)
    assert f"{count} 道" in sized_drill_prompt(count, cold=True)
