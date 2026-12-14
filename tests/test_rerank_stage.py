"""The rerank stage — the pipeline's final ranking authority.

Two defects lived here, both of the same kind: the stage silently ranked on a
different question than the fan-out searched with.

  1. A JD query (1500 chars) was truncated to the reranker's 512-char cap without
     a word, so the last word on what reaches the prompt was based on the first
     third of the JD — usually the company blurb, not the tech requirements.
  2. The five per-weak-point sub-queries were concatenated into one multi-intent
     query, re-creating exactly the diluted query the fan-out exists to avoid.
"""
import asyncio
import logging

import pytest

from backend.graphs import job_prep, rag_retrieval
from backend.reranker import MAX_QUERY_CHARS


# ── per-query rerank + fusion ──


@pytest.fixture
def rerank_calls(monkeypatch):
    """Capture what queries the rerank stage actually issues."""
    calls: list[str] = []

    async def fake_rerank(query, chunks, top_n=10, **_kwargs):
        calls.append(query)
        # Rank the chunk that "matches" this query first, so fusion is observable.
        matching = [c for c in chunks if query.split()[0] in c]
        rest = [c for c in chunks if c not in matching]
        return matching + rest, "applied"

    monkeypatch.setattr("backend.reranker.rerank", fake_rerank)
    return calls


def _run(queries, chunks, **kwargs):
    return asyncio.run(
        rag_retrieval._rerank_if_available(queries, chunks, **kwargs)
    )


def test_each_subquery_is_reranked_separately(rerank_calls):
    """Not one call with the intents concatenated — one per intent, then fused."""
    ranked, status = _run(
        ["alpha 概念不牢", "beta 事件循环"],
        ["alpha doc", "beta doc", "gamma doc"],
        concurrency=2,
    )

    assert status == "applied"
    assert sorted(rerank_calls) == ["alpha 概念不牢", "beta 事件循环"]
    # Neither call may carry the other's intent.
    assert not any("alpha" in c and "beta" in c for c in rerank_calls)
    # Both intents' best chunk survives fusion ahead of the unmatched one.
    assert set(ranked[:2]) == {"alpha doc", "beta doc"}
    assert ranked[-1] == "gamma doc"


def test_single_query_caller_still_makes_one_call(rerank_calls):
    """JD prep passes one query; it must not start paying for N calls."""
    _run(["only one"], ["a", "b"])
    assert len(rerank_calls) == 1


def test_duplicate_queries_are_not_reranked_twice(rerank_calls):
    """RRF sums per-ranking contributions, so feeding one ranking in twice would
    double that chunk's score — a self-vote, not evidence."""
    _run(["same", "same", " same "], ["a", "b"])
    assert len(rerank_calls) == 1


def test_partial_failure_still_fuses_what_succeeded(monkeypatch, caplog):
    """One flaky sub-query must not throw away the other's ranking."""
    async def flaky(query, chunks, top_n=10, **_kwargs):
        if "boom" in query:
            raise RuntimeError("provider 500")
        return list(reversed(chunks)), "applied"

    monkeypatch.setattr("backend.reranker.rerank", flaky)
    with caplog.at_level(logging.WARNING):
        ranked, status = _run(["good", "boom"], ["a", "b", "c"], concurrency=2)

    assert status == "degraded"
    assert ranked == ["c", "b", "a"]
    assert any("fused 1/2" in r.getMessage() for r in caplog.records)


def test_all_failures_report_degraded_not_off(monkeypatch):
    """"off" means no reranker configured; "degraded" means it broke. The timeline
    renders them differently and only the second is worth investigating."""
    async def always_fails(*_a, **_k):
        raise RuntimeError("down")

    monkeypatch.setattr("backend.reranker.rerank", always_fails)
    ranked, status = _run(["a-query", "b-query"], ["a", "b"], concurrency=2)
    assert status == "degraded"
    assert ranked == ["a", "b"]


def test_unconfigured_reranker_reports_off(monkeypatch):
    async def not_configured(_query, chunks, top_n=10, **_kwargs):
        return chunks, "off"

    monkeypatch.setattr("backend.reranker.rerank", not_configured)
    ranked, status = _run(["a-query", "b-query"], ["a", "b"], concurrency=2)
    assert status == "off"
    assert ranked == ["a", "b"]


def test_chunks_dropped_by_the_provider_are_kept_at_the_tail(monkeypatch):
    """A provider that returns fewer documents than it was given must not cause
    silent context loss."""
    async def drops_one(_query, chunks, top_n=10, **_kwargs):
        return chunks[:1], "applied"

    monkeypatch.setattr("backend.reranker.rerank", drops_one)
    ranked, status = _run(["q1", "q2"], ["a", "b", "c"], concurrency=2)
    assert status == "applied"
    assert set(ranked) == {"a", "b", "c"}, "no chunk may vanish at the rerank stage"
    assert ranked[0] == "a"


def test_single_chunk_skips_reranking(rerank_calls):
    ranked, status = _run(["q"], ["only"])
    assert (ranked, status) == (["only"], "off")
    assert rerank_calls == []


# ── the JD distilled rerank query ──


def test_jd_rerank_query_fits_the_provider_cap():
    """A raw JD prefix is 1500 chars against a 512 cap; the distilled query must
    fit so nothing is silently dropped by the provider."""
    jd = "负责 RAG 检索链路的设计与落地。" * 200
    q = job_prep._jd_rerank_query(["python", "agent"], jd)

    assert len(q) <= MAX_QUERY_CHARS
    # Leads with the matched topics — already the JD's extracted signal.
    assert q.startswith("python agent ")
    # …and still carries real JD text, not just the topic names.
    assert "RAG" in q


def test_jd_rerank_query_prefers_requirements_over_company_boilerplate():
    """The core of the fix: shortening the prefix was never enough, because the
    problem is WHICH part of a JD gets used, not how much. A JD opens with company
    boilerplate and closes with the tech stack."""
    boilerplate = (
        "我们是一家专注于企业数字化转型的科技公司，成立于 2015 年，"
        "累计服务超过 500 家客户，团队氛围开放包容，福利完善，五险一金。" * 8
    )
    requirements = (
        "任职要求：精通 Python，熟悉 asyncio 与 GIL 机制，"
        "有 RAG 检索链路与 Agent 平台落地经验。"
    )
    jd = f"{boilerplate}\n公司福利：免费三餐\n{requirements}"

    # What the old code handed the reranker: the first 512 chars.
    old = jd.strip()[:MAX_QUERY_CHARS]
    assert "RAG" not in old and "asyncio" not in old

    new = job_prep._jd_rerank_query(["python", "agent"], jd)
    assert len(new) <= MAX_QUERY_CHARS
    assert "asyncio" in new and "RAG" in new
    # The requirement line alone is far denser than a 512-char boilerplate slice.
    assert len(new) < MAX_QUERY_CHARS
    assert "五险一金" not in new


def test_jd_rerank_query_falls_back_to_the_tail_when_unstructured():
    """A JD pasted as one blob has no lines to select; the tail still beats the
    head, because that is where the requirements are."""
    jd = "公司介绍。" * 200 + "要求：熟悉 Kubernetes 与 Istio。"
    q = job_prep._jd_rerank_query([], jd)

    assert len(q) <= MAX_QUERY_CHARS
    assert "Kubernetes" in q


def test_jd_signal_excerpt_respects_its_budget():
    jd = "\n".join(f"任职要求 {i}：熟悉某项技术栈的细节实现" for i in range(50))
    excerpt = job_prep._jd_signal_excerpt(jd, 120)
    assert len(excerpt) <= 120
    assert excerpt.startswith("任职要求 0")


def test_jd_signal_excerpt_handles_zero_budget():
    assert job_prep._jd_signal_excerpt("要求：任何内容", 0) == ""


def test_jd_rerank_query_without_matched_topics_falls_back_to_the_jd():
    q = job_prep._jd_rerank_query([], "x" * 900)
    assert q == "x" * MAX_QUERY_CHARS


def test_jd_rerank_query_survives_overlong_topic_list():
    """Topics alone exceeding the cap must not produce a negative slice."""
    q = job_prep._jd_rerank_query(["t" * 300, "u" * 300], "the jd body")
    assert len(q) == MAX_QUERY_CHARS
    assert q.startswith("t")


def test_jd_prep_passes_the_distilled_query_to_the_rerank_stage(monkeypatch):
    """End-to-end on the seam: the JD path must hand down a distilled query rather
    than let the 1500-char search query be truncated to its first third."""
    seen: dict = {}

    async def fake_retrieve(_topic, _query, _user_id, **_kwargs):
        return []

    async def capture_rerank(queries, chunks, **_kwargs):
        seen["queries"] = list(queries)
        return chunks, "off"

    monkeypatch.setattr(
        rag_retrieval, "safe_retrieve_topic_context_with_scores", fake_retrieve,
    )
    monkeypatch.setattr(rag_retrieval, "_rerank_if_available", capture_rerank)

    long_jd = "Python 后端与 Agent 平台。" * 150
    asyncio.run(rag_retrieval.retrieve_for_job_prep(
        ["python"], "u1", [long_jd[:1500]], long_jd[:1500],
        rerank_query=job_prep._jd_rerank_query(["python"], long_jd),
    ))

    assert len(seen["queries"]) == 1
    assert len(seen["queries"][0]) <= MAX_QUERY_CHARS
    assert seen["queries"][0].startswith("python ")


def test_reranker_warns_when_it_truncates_a_query(monkeypatch, caplog):
    """The guard against this whole class of bug returning: truncation used to be
    completely silent."""
    import backend.reranker as reranker_mod

    monkeypatch.setattr(
        reranker_mod, "_get_reranker_config",
        lambda *_a, **_k: {"api_base": "http://x", "api_model": "m", "api_key": "k"},
    )

    # Bail out right after the truncation check, before any network. _cache_key is
    # sync and called outside rerank()'s try block, so raising here propagates.
    def stop_before_network(*_a, **_k):
        raise RuntimeError("stop after the truncation check")

    monkeypatch.setattr(reranker_mod, "_cache_key", stop_before_network)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError, match="stop after the truncation check"):
            asyncio.run(reranker_mod.rerank("q" * 900, ["a", "b"], top_n=2))

    warning = next(
        r for r in caplog.records if "truncated" in r.getMessage()
    )
    assert "900" in warning.getMessage()
    assert str(MAX_QUERY_CHARS) in warning.getMessage()


def test_reranker_does_not_warn_for_a_query_within_the_cap(monkeypatch, caplog):
    import backend.reranker as reranker_mod

    monkeypatch.setattr(
        reranker_mod, "_get_reranker_config",
        lambda *_a, **_k: {"api_base": "http://x", "api_model": "m", "api_key": "k"},
    )

    def stop_before_network(*_a, **_k):
        raise RuntimeError("stop")

    monkeypatch.setattr(reranker_mod, "_cache_key", stop_before_network)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError):
            asyncio.run(reranker_mod.rerank("short query", ["a", "b"], top_n=2))

    assert not any("truncated" in r.getMessage() for r in caplog.records)
