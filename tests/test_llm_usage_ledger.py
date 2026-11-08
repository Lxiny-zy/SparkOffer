"""Tests for the LLM token/cost ledger (backend/storage/llm_usage_store.py).

The claim this ledger backs is "prompt-prefix caching is measured, not assumed",
so the tests focus on the one property that makes the measurement honest: a
provider that never reports cached tokens must read as UNMEASURED, never as a 0%
cache hit rate. Everything else here guards the write path against breaking the
LLM call that produced it.
"""
import sqlite3

import pytest

from backend.storage import llm_usage_store as store
from backend.llm_provider import _extract_usage


# ── _extract_usage: reading what providers actually return ──

class _Resp:
    def __init__(self, usage_metadata=None, response_metadata=None):
        self.usage_metadata = usage_metadata
        self.response_metadata = response_metadata


def test_extract_reads_langchain_usage_metadata():
    r = _Resp(usage_metadata={
        "input_tokens": 1200,
        "output_tokens": 300,
        "input_token_details": {"cache_read": 1024},
        "output_token_details": {"reasoning": 128},
    })
    u = _extract_usage(r)
    assert u["input_tokens"] == 1200
    assert u["output_tokens"] == 300
    assert u["cache_read_tokens"] == 1024
    assert u["reasoning_tokens"] == 128


def test_extract_falls_back_to_openai_compatible_block():
    """Gateways that skip langchain's normalized shape still expose raw usage."""
    r = _Resp(response_metadata={"token_usage": {
        "prompt_tokens": 800,
        "completion_tokens": 100,
        "prompt_tokens_details": {"cached_tokens": 512},
    }})
    u = _extract_usage(r)
    assert u["input_tokens"] == 800
    assert u["output_tokens"] == 100
    assert u["cache_read_tokens"] == 512


def test_extract_leaves_cache_none_when_provider_is_silent():
    """THE core invariant: silence is None, not 0."""
    r = _Resp(usage_metadata={"input_tokens": 500, "output_tokens": 50})
    u = _extract_usage(r)
    assert u["input_tokens"] == 500
    assert u["cache_read_tokens"] is None


def test_extract_survives_a_response_with_no_usage_at_all():
    u = _extract_usage(object())
    assert u == {
        "input_tokens": None, "output_tokens": None,
        "cache_read_tokens": None, "reasoning_tokens": None,
    }


# ── Telemetry must never break the call it is measuring ──
#
# _record_usage runs AFTER the provider call succeeded, with the result about to
# be handed back to the caller. Anything that throws here would convert a good
# response into a failed request — the worst possible trade for a metric.

def test_record_usage_survives_a_hostile_response_object():
    from backend.llm_provider import _record_usage

    class Hostile:
        def __getattr__(self, name):
            raise RuntimeError("attribute access exploded")

    # Must not raise.
    _record_usage(Hostile(), {"name": "ch", "model": "m"}, "invoke", 0.0)


def test_record_usage_survives_a_broken_ledger(monkeypatch):
    from backend import llm_provider

    def _boom(**_kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "record_usage", _boom)

    class Resp:
        usage_metadata = {"input_tokens": 5, "output_tokens": 1}
        response_metadata: dict = {}

    llm_provider._record_usage(Resp(), {"name": "ch", "model": "m"}, "invoke", 0.0)


# ── _clean_int: hostile provider payloads ──

@pytest.mark.parametrize("bad", [None, True, False, "abc", -5, 10**12, object()])
def test_clean_int_rejects_nonsense(bad):
    assert store._clean_int(bad) is None


def test_clean_int_accepts_zero_as_a_real_value():
    """A reported 0 is meaningful (cache genuinely missed) and must survive."""
    assert store._clean_int(0) == 0


# ── summary(): the honest denominator ──

@pytest.fixture
def ledger(monkeypatch):
    """In-memory DB carrying just the llm_usage table."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE llm_usage (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id        TEXT DEFAULT '',
            user_id           TEXT DEFAULT '',
            route             TEXT DEFAULT '',
            stage             TEXT DEFAULT '',
            channel           TEXT DEFAULT '',
            model             TEXT DEFAULT '',
            call_kind         TEXT DEFAULT '',
            input_tokens      INTEGER,
            cache_read_tokens INTEGER,
            output_tokens     INTEGER,
            reasoning_tokens  INTEGER,
            latency_ms        REAL,
            created_at        TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    monkeypatch.setattr(store, "get_db", lambda: conn)
    return conn


def test_silent_provider_yields_null_rate_not_zero(ledger):
    """A gateway that never reports cached tokens must not read as 0% hit rate."""
    for _ in range(3):
        assert store.record_usage(input_tokens=1000, output_tokens=100) is True

    pc = store.summary()["prefix_cache"]
    assert pc["calls_total"] == 3
    assert pc["calls_reported"] == 0
    assert pc["provider_reports_cache"] is False
    # The distinction that makes the metric trustworthy.
    assert pc["token_hit_rate"] is None


def test_hit_rate_uses_only_reported_calls_as_denominator(ledger):
    """Unreported calls must not dilute the rate toward a fake low number."""
    # Reported: 1000 prompt tokens, 750 served from cache.
    store.record_usage(input_tokens=1000, cache_read_tokens=750)
    # Unreported: large prompt, no cache field. Must be excluded from the ratio.
    store.record_usage(input_tokens=9000)

    pc = store.summary()["prefix_cache"]
    assert pc["calls_total"] == 2
    assert pc["calls_reported"] == 1
    assert pc["reported_input_tokens"] == 1000
    # 750/1000, NOT 750/10000.
    assert pc["token_hit_rate"] == 0.75


def test_reported_zero_cache_is_a_real_miss(ledger):
    """An explicit 0 means the cache missed — that IS measured, so rate is 0.0."""
    store.record_usage(input_tokens=1000, cache_read_tokens=0)
    pc = store.summary()["prefix_cache"]
    assert pc["calls_reported"] == 1
    assert pc["provider_reports_cache"] is True
    assert pc["token_hit_rate"] == 0.0


def test_summary_groups_by_stage(ledger):
    store.record_usage(stage="generate", input_tokens=500, output_tokens=200)
    store.record_usage(stage="generate", input_tokens=700, output_tokens=100)
    store.record_usage(stage="evaluate", input_tokens=100, output_tokens=10)

    by_stage = {row["stage"]: row for row in store.summary()["by_stage"]}
    assert by_stage["generate"]["calls"] == 2
    assert by_stage["generate"]["input_tokens"] == 1200
    assert by_stage["evaluate"]["calls"] == 1


def test_latency_is_explicitly_an_average_not_a_median(ledger):
    for latency in (10, 10, 1000):
        store.record_usage(stage="generate", latency_ms=latency)
    row = store.summary()["by_stage"][0]
    assert row["avg_latency_ms"] == 340.0


def test_unset_stage_is_labelled_not_dropped(ledger):
    store.record_usage(input_tokens=10)
    stages = [row["stage"] for row in store.summary()["by_stage"]]
    assert "(unset)" in stages


def test_write_failure_returns_false_instead_of_raising(monkeypatch):
    """Telemetry must never propagate an exception into the LLM call path."""
    class _Broken:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "get_db", lambda: _Broken())
    assert store.record_usage(input_tokens=1) is False


def test_summary_reports_unavailable_when_table_is_missing(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(store, "get_db", lambda: conn)
    out = store.summary()
    assert out["available"] is False


def test_oversized_field_values_are_truncated_not_rejected(ledger):
    """A pathological model name must not lose the whole cost row."""
    assert store.record_usage(model="m" * 500, input_tokens=5) is True
    row = ledger.execute("SELECT model, input_tokens FROM llm_usage").fetchone()
    assert len(row["model"]) == 120
    assert row["input_tokens"] == 5
