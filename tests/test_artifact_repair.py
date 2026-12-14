import asyncio
from types import SimpleNamespace

import pytest

from backend.artifact_validation import validate_or_repair
from backend.artifacts import ScoreArtifact
from backend.ai_runtime import task_remaining


class Model:
    def __init__(self, output):
        self.output = output
        self.calls = []
    async def ainvoke(self, messages):
        self.calls.append(messages)
        remaining = task_remaining()
        assert remaining is not None and remaining <= 600.001
        return SimpleNamespace(content=self.output)


def validate(value):
    return ScoreArtifact.model_validate(value).model_dump()


def test_valid_response_makes_no_correction_request():
    model = Model("unused")
    artifact = asyncio.run(validate_or_repair('{"question_id":1,"score":null}', validate, ScoreArtifact.model_json_schema(), llm=model))
    assert not artifact.repaired and artifact.value["score"] is None
    assert model.calls == []


def test_invalid_format_gets_one_validated_correction_and_restores_deadline():
    model = Model('{"question_id":1,"score":8}')
    async def run():
        artifact = await validate_or_repair('{"question_id":1,"score":8,}', validate, ScoreArtifact.model_json_schema(), llm=model)
        assert task_remaining() is None
        return artifact
    artifact = asyncio.run(run())
    assert artifact.repaired and artifact.value["score"] == 8
    assert len(model.calls) == 1
    assert "不新增事实" in model.calls[0][-1].content


def test_second_invalid_output_is_failure_not_a_loop_or_fabricated_score():
    model = Model('{"question_id":1,"score":99}')
    with pytest.raises(ValueError):
        asyncio.run(validate_or_repair('{"question_id":1,"score":99}', validate, ScoreArtifact.model_json_schema(), llm=model))
    assert len(model.calls) == 1


def test_empty_output_is_not_used_to_invent_new_artifact():
    model = Model('{"question_id":1,"score":8}')
    with pytest.raises(ValueError):
        asyncio.run(validate_or_repair('', validate, {}, llm=model))
    assert not model.calls


def test_correction_is_bounded_and_cancellation_propagates():
    class Slow:
        async def ainvoke(self, messages):
            await asyncio.Event().wait()
    with pytest.raises(TimeoutError):
        asyncio.run(validate_or_repair('broken', validate, {}, llm=Slow(), timeout=0.01))


@pytest.mark.parametrize("repair_valid", [True, False])
def test_drill_preview_and_one_shared_repair_budget(monkeypatch, repair_valid):
    import json
    from backend.graphs import drill_pipeline
    pipeline = drill_pipeline.DrillPipeline("python", "u", question_count=5)
    pipeline.ctx = {"all_weak": ["GIL"], "drill_ctx": {}}
    raw = '[{"question":"Valid first","difficulty":2},{"question":"Second","difficulty":"bad"}]'
    repaired = '[{"question":"Valid first","difficulty":2},{"question":"Second","difficulty":3}]'
    model = Model(repaired if repair_valid else raw)
    monkeypatch.setattr(drill_pipeline, "get_langchain_llm", lambda: model)
    async def stream(*args):
        yield "token", raw
    monkeypatch.setattr(drill_pipeline, "iter_llm_stream", stream)
    monkeypatch.setattr(pipeline, "_run_validators", lambda ctx: ([1], {1: "semantic"}, ["fail"], True))
    async def unexpected(*args):
        pytest.fail("A format repair must not trigger a second semantic repair")
    monkeypatch.setattr(pipeline, "_repair_partial", unexpected)
    events = []
    async def run():
        async for frame in pipeline._stream_questions([], [], 5):
            events.append(json.loads(frame[6:]))
        async for frame in pipeline._stage_validate():
            events.append(json.loads(frame[6:]))
    if repair_valid:
        asyncio.run(run())
        final = {event["data"]["id"]: event["data"] for event in events if event["type"] in {"question", "question_update"}}
        assert list(final.values()) == pipeline.questions
        assert pipeline.ctx["repair_used"]
    else:
        with pytest.raises(ValueError):
            asyncio.run(run())
        assert pipeline.questions == []
    assert len(model.calls) == 1
    assert all(event["data"]["difficulty"] != "bad" for event in events if "data" in event)


def test_active_batch_evaluator_repairs_once_and_keeps_full_answer(monkeypatch):
    import json
    from backend.graphs import topic_drill
    answer = "完整作答 " * 2000 + "END-ANSWER"
    reference = "完整参考 " * 2000 + "END-REFERENCE"
    model = Model(json.dumps({"scores": [{"question_id": 1, "score": 8}], "overall": {"summary": "observed"}}))
    monkeypatch.setattr(topic_drill, "_get_topic_display", lambda user: {"python": "Python"})
    monkeypatch.setattr(topic_drill, "get_langchain_llm", lambda: model)
    async def retrieve(*args, **kwargs): return [reference]
    async def stream(llm, messages):
        assert "END-ANSWER" in messages[-1].content and "END-REFERENCE" in messages[-1].content
        yield "token", '{"scores":broken}'
    monkeypatch.setattr(topic_drill, "safe_retrieve_topic_context", retrieve)
    monkeypatch.setattr(topic_drill, "iter_llm_stream", stream)
    async def run():
        return [json.loads(frame[6:]) async for frame in topic_drill.stream_evaluate_drill_answers(
            "python", [{"id": 1, "question": "explain", "difficulty": 3}], [{"question_id": 1, "answer": answer}], "u")]
    events = asyncio.run(run())
    result = events[-1]["data"]
    assert result["artifact_validation"]["repaired"] and len(model.calls) == 1
    assert result["scores"][0]["score"] == 8
