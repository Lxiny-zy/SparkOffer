import asyncio
from types import SimpleNamespace

import httpx
import pytest

from backend import llm_provider
from backend.storage import database, llm_attempts
from backend.utils import request_context


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "attempts.db")
    database._local.conn = None
    database.init_all_tables()
    monkeypatch.setattr(llm_provider, "_record_usage", lambda *a: None)
    monkeypatch.setattr(llm_provider, "_record_usage_fields", lambda *a: None)
    monkeypatch.setattr(llm_provider, "_SAME_CHANNEL_BACKOFF_SECONDS", 0)
    try:
        yield database.get_db()
    finally:
        database._local.conn.close()
        database._local.conn = old_conn


def test_retry_attempts_share_call_and_request_run(ledger, monkeypatch):
    model = llm_provider.ResilientChatModel()
    channel = {"id": "one", "name": "one", "max_tokens": 100, "context_window": 10000}
    monkeypatch.setattr(model, "_select_channel", lambda tried: channel if not tried else None)
    calls = []
    class Fake:
        async def ainvoke(self, messages):
            calls.append(1)
            if len(calls) == 1:
                raise httpx.ConnectError("private error text must not be stored")
            return SimpleNamespace(content="ok")
    monkeypatch.setattr(model, "_make_and_bind", lambda channel: Fake())
    token = request_context.bind(run_id="run", request_id="request", user_id="user", session_id="session")
    try:
        asyncio.run(model.ainvoke([]))
    finally:
        request_context.unbind(token)
    rows = llm_attempts.recent("run")
    assert len(rows) == 2
    assert len({row["call_id"] for row in rows}) == 1
    assert {row["status"] for row in rows} == {"succeeded", "failed"}
    assert all(row["request_id"] == "request" and row["session_id"] == "session" for row in rows)
    assert all(row["input_tokens"] is None for row in rows)
    assert all(row["prompt_version"] and row["schema_version"] and row["channel_policy_version"] for row in rows)
    assert "private error text" not in repr(rows)
    summary = llm_attempts.summary()
    assert summary["calls"] == 1 and summary["attempts"] == 2
    assert summary["usage_reported"] == 0


def test_stream_without_usage_still_has_execution_record(ledger, monkeypatch):
    model = llm_provider.ResilientChatModel()
    channel = {"id": "one", "name": "one", "max_tokens": 100, "context_window": 10000}
    monkeypatch.setattr(model, "_select_channel", lambda tried: channel)
    class Fake:
        async def astream(self, messages):
            yield SimpleNamespace(content="hello")
    monkeypatch.setattr(model, "_make_and_bind", lambda channel: Fake())
    async def run():
        return [chunk async for chunk in model.astream([])]
    asyncio.run(run())
    row = llm_attempts.recent()[0]
    assert row["status"] == "succeeded"
    assert row["first_output_ms"] is not None
    assert row["input_tokens"] is row["output_tokens"] is None


def test_real_percentiles_are_not_average(ledger):
    for index, latency in enumerate([10, 10, 1000]):
        llm_attempts.start_attempt(attempt_id=str(index), call_id=str(index), run_id="run", attempt_number=1)
        llm_attempts.finish_attempt(str(index), status="succeeded", error_type="", queue_ms=1, first_output_ms=5, latency_ms=latency, usage={})
    summary = llm_attempts.summary()
    assert summary["p50_ms"] == 10
    assert summary["p95_ms"] == 1000


def test_versions_exclude_secrets_and_track_channel_changes():
    from backend.trace_versions import attempt_versions
    channel = {"model": "m", "api_key": "secret-a", "temperature": 0.2}
    first = attempt_versions(channel)
    assert first == attempt_versions({**channel, "api_key": "secret-b"})
    assert first["channel_policy_version"] != attempt_versions({**channel, "temperature": 0.8})["channel_policy_version"]
    assert "secret" not in repr(first)


def test_telemetry_extraction_start_and_finish_cannot_break_call(ledger, monkeypatch):
    from backend import trace_versions
    model = llm_provider.ResilientChatModel()
    channel = {"id": "one", "name": "one", "max_tokens": 100, "context_window": 10000}
    monkeypatch.setattr(model, "_select_channel", lambda tried: channel)
    class Fake:
        async def ainvoke(self, messages): return SimpleNamespace(content="ok")
    monkeypatch.setattr(model, "_make_and_bind", lambda channel: Fake())
    def broken(*args, **kwargs): raise RuntimeError("telemetry only")
    monkeypatch.setattr(trace_versions, "attempt_versions", broken)
    monkeypatch.setattr(llm_attempts, "start_attempt", broken)
    monkeypatch.setattr(llm_attempts, "finish_attempt", broken)
    assert asyncio.run(model.ainvoke([])).content == "ok"


def test_attempt_version_migration_preserves_existing_rows(ledger):
    llm_attempts.start_attempt(attempt_id="old", call_id="old", run_id="old", attempt_number=1)
    for column in ("prompt_version", "schema_version", "retrieval_version", "channel_policy_version"):
        ledger.execute(f"ALTER TABLE llm_attempts DROP COLUMN {column}")
    ledger.commit()
    database.init_all_tables()
    row = llm_attempts.recent("old")[0]
    assert row["attempt_id"] == "old" and row["prompt_version"] is None
