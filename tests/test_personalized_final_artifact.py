import asyncio
import json

import pytest

from backend.eval.strategies import personalized
from backend.graphs import drill_pipeline
from backend.graphs.validators import ValidationResult


@pytest.mark.parametrize("ending", ["complete", "error", "truncated"])
def test_eval_uses_final_versions_and_rejects_incomplete_runs(monkeypatch, ending):
    cleaned = []
    monkeypatch.setattr(personalized, "_materialize_persona", lambda *a: "eval_probe")
    monkeypatch.setattr(personalized, "_cleanup_persona", cleaned.append)
    class Pipeline:
        def __init__(self, **kwargs): pass
        async def run(self):
            yield 'data: ' + json.dumps({"type": "question", "data": {"id": 1, "question": "old", "difficulty": 1}})
            yield 'data: ' + json.dumps({"type": "question_update", "data": {"id": 1, "question": "fixed", "difficulty": 4}})
            if ending != "truncated":
                yield 'data: ' + json.dumps({"type": ending, "data": {"session_id": "s"}})
    monkeypatch.setattr(drill_pipeline, "DrillPipeline", Pipeline)
    coro = personalized.PersonalizedStrategy().generate_questions({}, "python")
    if ending == "complete":
        assert asyncio.run(coro) == [{"id": 1, "question": "fixed", "difficulty": 4}]
    else:
        with pytest.raises(RuntimeError): asyncio.run(coro)
    assert cleaned == ["eval_probe"]


def test_final_validation_sees_calibrated_artifact_and_persists_quality(monkeypatch):
    pipeline = drill_pipeline.DrillPipeline("python", "u1")
    pipeline.questions = [{"id": 1, "question": "repaired text", "difficulty": 3}]
    pipeline.ctx = {"all_weak": ["GIL"], "drill_ctx": {}}
    observed = []
    class Validator:
        name = "difficulty"
        def validate(self, questions, ctx):
            observed.append(questions[0]["difficulty"])
            return ValidationResult(ok=False, bad_ids=[1], summary="out of plan")
    def calibrate(topic, questions):
        questions[0]["difficulty"] = 5
        questions[0]["difficulty_llm"] = 3
        return 1, 1
    saved = {}
    monkeypatch.setattr(drill_pipeline, "DEFAULT_VALIDATORS", [Validator()])
    monkeypatch.setattr("backend.graphs.difficulty_anchors.calibrate_difficulties", calibrate)
    monkeypatch.setattr(drill_pipeline, "create_session", lambda *a, **k: saved.update(k))
    monkeypatch.setattr(drill_pipeline, "save_live", lambda *a, **k: None)
    async def run(): return [json.loads(e[6:]) async for e in pipeline._stage_finalize()]
    events = asyncio.run(run())
    assert observed == [5]
    assert saved["meta"]["question_quality"]["status"] == "degraded"
    assert next(e for e in events if e["type"] == "complete")["data"]["quality"]["bad_ids"] == [1]
