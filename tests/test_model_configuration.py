"""Capacity migration, compatible fallback and full evidence contracts."""
import asyncio
import copy
import json
from types import SimpleNamespace

import httpx
import pytest

from backend import ai_config, channel_manager, context_assembler, llm_provider, qa_arena
from backend.models import LLMChannelConfig
from backend.model_limits import ModelLimits


def test_capacity_has_one_default_and_smaller_models_remain_explicit():
    model = LLMChannelConfig(model="configured", api_base="http://localhost/v1")
    assert (model.context_window, model.max_output_tokens) == (1_000_000, 128_000)
    assert not {"tier", "max_tokens", "timeout"}.intersection(model.model_dump())
    old = LLMChannelConfig(model="old", max_tokens=2000, context_window=32000, tier="small")
    assert old.max_output_tokens == 2000 and old.context_window == 32000
    with pytest.raises(ValueError):
        LLMChannelConfig(context_window=32000, max_output_tokens=128000)


def test_legacy_read_is_nonmutating_and_save_consolidates_without_key_loss(tmp_path, monkeypatch):
    legacy = {"llm": {"channels": [{"id": "a", "model": "old", "keys": ["private"], "context_window": 0,
                                    "max_tokens": 0, "tier": "small", "timeout": 240}]},
              "tuning": {"default_context_window": 200000, "max_output_tokens": 80000, "retrieval": {"per_query_top_k": 5}}}
    monkeypatch.setattr(ai_config, "_cache", copy.deepcopy(legacy))
    monkeypatch.setattr(ai_config, "AI_CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(ai_config, "_reload_channel_manager", lambda: None)
    channels = ai_config.get_channels("llm")
    assert ai_config._cache == legacy and not ai_config.AI_CONFIG_PATH.exists()
    assert channels[0]["context_window"] == 200000 and channels[0]["max_output_tokens"] == 80000
    assert channels[0]["keys"] == [f"{ai_config.SECRET_MASK}#0"]
    assert set(ai_config.get_tuning_config()["values"]) == {"retrieval"}
    ai_config.save_channels({"llm": channels})
    saved = json.loads(ai_config.AI_CONFIG_PATH.read_text())
    assert saved["llm"]["channels"][0]["keys"] == ["private"]
    assert not {"max_tokens", "tier", "timeout"}.intersection(saved["llm"]["channels"][0])
    assert saved["tuning"] == {"retrieval": {"per_query_top_k": 5}}


def test_backup_capacity_does_not_shrink_primary_budget(monkeypatch):
    channels = [{"context_window": 1_000_000, "max_output_tokens": 128000, "priority": 1},
                {"context_window": 32000, "max_output_tokens": 2000, "priority": 2}]
    monkeypatch.setattr(channel_manager, "get_all_channels", lambda _: channels)
    assert context_assembler.resolve_input_budget() == 870000


@pytest.mark.parametrize("mode", ["invoke", "ainvoke", "astream"])
def test_failover_skips_too_small_backup_without_truncating_input(monkeypatch, mode):
    model = llm_provider.ResilientChatModel()
    channels = [{"id": name, "name": name, "context_window": window, "max_output_tokens": output}
                for name, window, output in [("primary", 1_000_000, 128000), ("small", 32000, 2000), ("backup", 1_000_000, 128000)]]
    monkeypatch.setattr(model, "_select_channel", lambda tried: next((c for c in channels if c["id"] not in tried), None))
    monkeypatch.setattr(llm_provider, "_MAX_SAME_CHANNEL_ATTEMPTS", 1)
    monkeypatch.setattr(llm_provider, "_record_usage", lambda *a: None)
    text = "long evidence " * 25000 + "END-EVIDENCE"
    messages = [{"role": "user", "content": text}]
    seen = []
    class Fake:
        def __init__(self, channel): self.channel = channel
        def invoke(self, received, **kwargs):
            seen.append((self.channel["id"], received))
            if self.channel["id"] == "primary": raise httpx.ConnectError("offline")
            return SimpleNamespace(content="ok")
        async def ainvoke(self, received, **kwargs): return self.invoke(received, **kwargs)
        async def astream(self, received, **kwargs): yield self.invoke(received, **kwargs)
    monkeypatch.setattr(model, "_make_and_bind", Fake)
    if mode == "invoke": model.invoke(messages)
    else:
        async def run():
            if mode == "ainvoke": await model.ainvoke(messages)
            else: return [chunk async for chunk in model.astream(messages)]
        asyncio.run(run())
    assert [name for name, _ in seen] == ["primary", "backup"]
    assert all(received == messages and received[0]["content"].endswith("END-EVIDENCE") for _, received in seen)


def test_channel_provider_parameters_are_not_task_overrides(monkeypatch):
    captured = {}
    monkeypatch.setattr(llm_provider, "ChatOpenAI", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr(llm_provider, "_build_http_clients", lambda *a, **kw: (None, None))
    llm_provider.ResilientChatModel()._make_llm({"model": "m", "max_output_tokens": 128000, "provider_max_tokens": 128000})
    assert captured["max_tokens"] == 128000 and "temperature" not in captured and captured["extra_body"] is None
    llm_provider.ResilientChatModel()._make_llm({"model": "m", "reasoning_effort": "adaptive", "temperature": 0})
    assert captured["extra_body"] == {"reasoning_effort": "adaptive"} and captured["temperature"] == 0


def test_default_declared_capacity_is_not_sent_as_provider_max_tokens(monkeypatch):
    captured = {}
    monkeypatch.setattr(llm_provider, "ChatOpenAI", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr(llm_provider, "_build_http_clients", lambda *a, **kw: (None, None))
    llm_provider.ResilientChatModel()._make_llm({"model": "m"})
    assert "max_tokens" not in captured


@pytest.mark.parametrize("status", [401, 403, 404])
def test_channel_auth_and_model_errors_are_failover_eligible(status):
    request = httpx.Request("POST", "https://provider.example/v1/chat")
    response = httpx.Response(status, request=request)
    error = httpx.HTTPStatusError("channel-specific failure", request=request, response=response)
    assert not llm_provider._is_fatal_config_error(error)


def test_long_qa_preserves_all_turns_images_and_complete_response(monkeypatch):
    history = [{"role": "user" if index % 2 == 0 else "assistant", "content": f"turn-{index}:" + "x" * 6000} for index in range(30)]
    history[0]["images"] = ["original-image"]
    response = "complete answer " * 3000 + "END-ANSWER"
    received, saved = [], []
    async def memory(*args): return "memory"
    monkeypatch.setattr(qa_arena, "_build_memory_context", memory)
    image_data_url = "data:image/png;base64,eA=="
    monkeypatch.setattr(qa_arena, "_image_data_url", lambda *args: image_data_url)
    monkeypatch.setattr(qa_arena, "_user_content", lambda text, images, *args: [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": images[0]}}] if images else text)
    monkeypatch.setattr(qa_arena.store, "save_message", lambda *args, **kwargs: saved.append(args[3]) or True)
    class Fake:
        async def astream(self, messages):
            received.extend(messages)
            yield SimpleNamespace(content=response)
    monkeypatch.setattr(qa_arena, "get_langchain_llm", Fake)
    async def run(): return [frame async for frame in qa_arena._stream_chat_answer("s", "u", history, "current", message_version=0)]
    asyncio.run(run())
    assert len(received) == 33 and received[1]["content"][1]["image_url"]["url"] == image_data_url
    assert received[30]["content"] == history[-1]["content"]
    assert saved == [response]


def test_full_jd_and_resume_evidence_survive_generation(monkeypatch, tmp_path):
    from backend.graphs import job_prep, resume_interview
    evidence = "reference " * 4000 + "END-REFERENCE"
    monkeypatch.setattr(job_prep, "_has_resume", lambda user: True)
    monkeypatch.setattr(job_prep, "retrieve_resume_chunks", lambda *a, **kw: [evidence])
    assert job_prep._get_resume_context("u", True)[0] == evidence
    seen = []
    class Fake:
        def invoke(self, messages): seen.append(messages); return SimpleNamespace(content="opening")
    monkeypatch.setattr(resume_interview, "retrieve_resume_chunks", lambda *a, **kw: [evidence])
    monkeypatch.setattr(resume_interview, "_retrieve_all_topic_knowledge", lambda *a: evidence)
    monkeypatch.setattr(resume_interview, "get_profile_summary", lambda *a: "profile")
    monkeypatch.setattr(resume_interview, "get_langchain_llm", Fake)
    state = resume_interview._make_init_interview("u")({})
    assert state["system_prompt"] == seen[0][0].content and state["system_prompt"].count(evidence) == 2
    assert seen[0][0].content.count("END-REFERENCE") == 2


def test_jd_prompt_preserves_tail_beyond_old_character_caps(monkeypatch):
    from backend.graphs import job_prep
    from backend.utils import sse_helpers
    jd = "job requirements " * 1000 + "TAIL-REQUIREMENT"
    seen = []
    async def knowledge(*a, **kw): return "reference"
    async def stream(messages, **kwargs):
        seen.extend(messages)
        yield "text", json.dumps([{"question": "q", "difficulty": 3} for _ in range(4)])
    monkeypatch.setattr(job_prep, "_get_knowledge_for_jd", knowledge)
    monkeypatch.setattr(job_prep, "_get_resume_context", lambda *a: ("resume", True))
    monkeypatch.setattr(job_prep, "get_profile_summary", lambda *a: "profile")
    monkeypatch.setattr(job_prep, "get_langchain_llm", lambda: object())
    monkeypatch.setattr(sse_helpers, "stream_llm_sse", stream)
    preview = {"role_summary": "engineer"}
    async def run(): return [event async for event in job_prep.stream_generate_job_prep_questions(jd, preview, "u")]
    events = asyncio.run(run())
    assert any(kind == "result" for kind, _ in events)
    assert "TAIL-REQUIREMENT" in seen[-1].content
    assert preview["jd_text"] == jd


def test_knowledge_section_and_assistant_evidence_are_not_clipped(monkeypatch):
    from backend import assistant, knowledge_training
    text = "原理与应用机制 " * 1500 + "END-SECTION"
    sections = knowledge_training.split_knowledge_sections("notes.md", "# Mechanism\n" + text)
    assert any(section.content.endswith("END-SECTION") for section in sections)
    monkeypatch.setattr(assistant, "get_session", lambda *a, **kw: {
        "transcript": [{"role": "user", "content": text}], "mode": "resume"})
    result = asyncio.run(assistant._execute_tool("get_session_transcript", {"session_id": "s"}, "u"))
    assert "END-SECTION" in result["data"]


def test_llamaindex_uses_shared_provider_and_declared_capacity(monkeypatch):
    from backend.llama_runtime import SharedLlamaLLM
    captured = []
    class Fake:
        def invoke(self, messages): captured.append(messages); return SimpleNamespace(content="sync")
        async def ainvoke(self, messages): captured.append(messages); return SimpleNamespace(content="async")
        async def astream(self, messages):
            captured.append(messages)
            yield SimpleNamespace(content="one")
            yield SimpleNamespace(content="two")
    monkeypatch.setattr(llm_provider, "get_langchain_llm", Fake)
    monkeypatch.setattr(channel_manager, "get_all_channels", lambda _: [{"model": "primary", "context_window": 1_000_000, "max_output_tokens": 128000}])
    adapter = SharedLlamaLLM()
    assert adapter.metadata.context_window == 1_000_000 and adapter.metadata.num_output == 128000
    assert adapter.complete("full input").text == "sync"
    async def run():
        assert (await adapter.acomplete("full input")).text == "async"
        stream = await adapter.astream_complete("full input")
        return [item async for item in stream]
    chunks = asyncio.run(run())
    assert chunks[-1].text == "onetwo"
    assert all(messages[0]["content"] == "full input" for messages in captured)
    from llama_index.core.llms import ChatMessage
    assert asyncio.run(adapter.achat([ChatMessage(role="user", content="chat input")])).message.content == "async"


def test_migration_tool_preserves_source_credentials_and_rejects_overwrite(tmp_path):
    from scripts.migrate_llm_config import convert, write_new
    source = {"llm": {"channels": [{"model": "m", "api_base": "https://endpoint.invalid", "keys": ["private-value"], "max_tokens": 80000, "context_window": 200000, "tier": "large"}]}, "embedding": {"channels": [{"api_model": "embedding", "keys": ["embedding-private"]}]}}
    original = copy.deepcopy(source)
    converted, report = convert(source, modern_capacity=True)
    assert source == original and converted["embedding"] == source["embedding"]
    assert converted["llm"]["channels"][0]["keys"] == ["private-value"]
    assert report[0]["after"] == {"context_window": 1000000, "max_output_tokens": 128000}
    assert "private" not in repr(report)
    target = tmp_path / "converted.json"
    write_new(target, converted)
    with pytest.raises(FileExistsError):
        write_new(target, {})
    assert json.loads(target.read_text()) == converted


@pytest.mark.parametrize("count", [5, 10, 15])
def test_first_training_generates_requested_batch_with_complete_evidence(monkeypatch, count):
    from backend.graphs import drill_pipeline
    pipeline = drill_pipeline.DrillPipeline("python", "first-time-user", question_count=count)
    evidence = "完整冷启动知识参考 " * 2000 + "END-COLD-REFERENCE"
    pipeline.ctx = {"is_cold_start": True, "topic_name": "Python", "knowledge_ctx": evidence, "knowledge_chunks": 3}
    output = json.dumps([{"question": f"Question {i}", "difficulty": 2} for i in range(count)])
    monkeypatch.setattr(drill_pipeline, "get_langchain_llm", lambda: object())
    async def stream(_model, messages):
        assert evidence in messages[-1].content
        assert f"{count} 道" in messages[-1].content
        for start in range(0, len(output), 31):
            yield "token", output[start:start + 31]
    monkeypatch.setattr(drill_pipeline, "iter_llm_stream", stream)
    async def run():
        return [json.loads(frame[6:]) async for frame in pipeline._stage_generate()]
    events = asyncio.run(run())
    assert len(pipeline.questions) == count
    assert [question["id"] for question in pipeline.questions] == list(range(1, count + 1))
    assert [event["data"] for event in events if event["type"] == "question"] == pipeline.questions


@pytest.mark.parametrize(
    "window,expected_output",
    [
        (32_000, 15_000),
        (64_000, 31_000),
        (128_000, 63_000),
        (130_000, 64_000),
        (200_000, 128_000),
        (1_000_000, 128_000),
    ],
)
def test_small_window_channels_adapt_default_max_output_tokens(window, expected_output):
    from backend.model_limits import DEFAULT_CONTEXT_WINDOW, DEFAULT_MAX_OUTPUT_TOKENS, REQUEST_HEADROOM

    assert DEFAULT_CONTEXT_WINDOW == 1_000_000
    assert DEFAULT_MAX_OUTPUT_TOKENS == 128_000

    limits = ModelLimits.from_channel({"context_window": window})
    assert limits.context_window == window
    assert limits.max_output_tokens == expected_output
    assert limits.input_budget() == window - expected_output - REQUEST_HEADROOM > 0

    normalized = ai_config.normalize_llm_channel({"model": "m", "context_window": window})
    assert normalized["context_window"] == window
    assert normalized["max_output_tokens"] == expected_output

    # Explicit invalid max_output_tokens still fails closed.
    if window <= DEFAULT_MAX_OUTPUT_TOKENS + REQUEST_HEADROOM:
        with pytest.raises(ValueError):
            ModelLimits.from_channel({"context_window": window, "max_output_tokens": 128_000}).input_budget()


def test_validate_request_reserves_smaller_positive_provider_max_tokens():
    channel = {
        "context_window": 32_000,
        "provider_max_tokens": 4_096,
    }
    checked = context_assembler.validate_request(
        [{"role": "user", "content": "hello"}],
        channel,
    )
    assert checked["window"] == 32_000
    assert checked["output_reserved"] == 4_096
    assert checked["budget"] == 32_000 - 4_096 - 2_000
