"""Offline regression suite for data, memory, SM-2, timezone, and SQLite fixes (D-03..D-12, U-05)."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

import backend.memory as memory
import backend.memory_evidence as memory_evidence
import backend.memory_reembed as memory_reembed
import backend.qa_arena as qa_arena
import backend.spaced_repetition as sr
import backend.vector_memory as vm
from backend import auth, graph, live_store, workspace
from backend.auth import get_current_user
from backend.config import settings
from backend.routers import profile as profile_router
from backend.routers import qa_arena as qa_router
from backend.storage import (
    algorithm,
    database,
    integrity,
    knowledge_cards,
    maintenance,
    profile_history_archive,
    qa_sessions,
    rebuild_queue,
    sessions,
    workspace as workspace_store,
)
from backend.vector_store import qdrant_store as qdrant_store_mod
from backend.vector_store.base import EMBEDDING_SPACE_KEY, MemoryRecord
from backend.vector_store.numpy_store import NumpyVectorStore
from backend.vector_store.qdrant_store import QdrantVectorStore


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    root = tmp_path / "app"
    db_path = root / "data" / "interviews.db"
    cp_path = root / "data" / "checkpoints.db"
    old_db_path = database.DB_PATH
    old_local_conn = getattr(database._local, "conn", None)

    monkeypatch.setattr(settings, "base_dir", root)
    monkeypatch.setattr(settings, "db_path", db_path)
    monkeypatch.setattr(settings, "checkpoint_db_path", cp_path)
    database.DB_PATH = db_path
    database._local.conn = None
    database.init_all_tables()
    try:
        yield root
    finally:
        temp_conn = getattr(database._local, "conn", None)
        if temp_conn is not None:
            temp_conn.close()
        database.DB_PATH = old_db_path
        database._local.conn = old_local_conn


# ── 1. [P1] D-03: Cross-Stack Timezone Unification ──


def test_review_timezone_helper_and_fallback(monkeypatch):
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Shanghai")
    tz_cst = sr.review_timezone()
    assert datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc).astimezone(tz_cst).hour == 8

    monkeypatch.setenv("APP_TIMEZONE", "Invalid/NoSuchZone_XYZ")
    tz_fallback = sr.review_timezone()
    assert tz_fallback.utcoffset(None) == timedelta(hours=8)

    # Custom date monkeypatch compatibility
    class FakeDate(date):
        @classmethod
        def today(cls):
            return cls(2030, 5, 20)

    monkeypatch.setattr(sr, "date", FakeDate)
    assert sr.review_today_iso() == "2030-05-20"
    assert sr.sm2_update({}, 8.0)["next_review"] == "2030-05-21"


def test_timezone_unification_across_cards_workspace_profile_and_algorithm(isolated_env, monkeypatch):
    monkeypatch.setattr(sr, "review_today_date", lambda: date(2026, 12, 7))

    # Knowledge cards use review_today_iso()
    knowledge_cards.upsert_cards("u1", "golang", "understand", [{
        "id": "c-due", "title": "GMP", "knowledge": "scheduler", "source_refs": [],
    }])
    conn = database.get_db()
    conn.execute(
        "UPDATE knowledge_cards SET next_review = ?, resume_point_id = 'rp1' WHERE id = 'c-due'",
        ("2026-12-07",),
    )
    conn.commit()
    assert [c["id"] for c in knowledge_cards.get_due_cards(user_id="u1")] == ["c-due"]
    assert knowledge_cards.topic_due_counts("u1") == {"golang": 1}
    assert knowledge_cards.resume_point_stats("u1")["rp1"]["due"] == 1
    reviewed = knowledge_cards.record_review(user_id="u1", card_id="c-due", familiarity="known")
    assert reviewed["next_review"] == "2026-12-08"
    # Second identical click before next_review is an idempotent no-op
    again = knowledge_cards.record_review(user_id="u1", card_id="c-due", familiarity="known")
    assert again["review_count"] == 1

    # Workspace default day uses review_today_date()
    topics = {"golang": {"name": "Go 后端"}}
    prof = {"weak_points": [{"id": "w1", "point": "channel", "topic": "golang", "sr": {"next_review": "2026-12-07"}}]}
    recs = workspace.recommend_tasks(topics, prof, None)
    assert recs[0]["topic"] == "golang" and "已到复习时间" in recs[0]["reason"]

    # Realtime profile keeps full timestamps in UTC while score_history.date & next_review use APP_TIMEZONE
    memory.update_profile_realtime(
        "topic_drill", "golang", "u1",
        score_entry={"score": 5.0, "question": "GMP?", "question_id": 1, "session_id": "s1"},
        weak_point="GMP 抢占",
    )
    saved = memory.get_profile("u1")
    assert saved["updated_at"].endswith("+00:00")
    assert saved["stats"]["score_history"][-1]["date"] == "2026-12-07"
    wp = saved["weak_points"][0]
    assert wp["first_seen"].endswith("+00:00")
    assert wp["sr"]["next_review"] == "2026-12-08"  # score 5 -> fail -> interval 1 day from 2026-12-07

    # Algorithm cards use UTC timestamps
    card = algorithm.add_algorithm_card(user_id="u1", title="LRU", problem_text="Design LRU")
    assert card["created_at"].endswith("+00:00") and card["updated_at"].endswith("+00:00")
    assert algorithm.update_algorithm_card(card["id"], user_id="u1", note="O(1)") is True
    updated_card = algorithm.get_algorithm_card(card["id"], user_id="u1")
    assert updated_card["updated_at"].endswith("+00:00")


def test_retrospective_handles_naive_sqlite_and_aware_utc_without_type_error(isolated_env, monkeypatch):
    sessions.create_session(
        "s-retro", "topic_drill", "golang",
        questions=[{"id": i, "question": f"Q{i}"} for i in range(1, 6)],
        user_id="u1",
    )
    sessions.save_review("s-retro", "整体不错\n## 逐题复盘\n细节", [{"question_id": 1, "score": 8}], user_id="u1")
    # Simulate SQLite CURRENT_TIMESTAMP naive UTC string on updated_at
    conn = database.get_db()
    conn.execute(
        "UPDATE sessions SET created_at = '2026-12-06 04:00:00', updated_at = '2026-12-06 04:00:00' "
        "WHERE session_id = 's-retro'"
    )
    conn.commit()

    # Aware UTC retrospective_at 5 minutes AFTER session updated_at -> must hit cache cleanly
    with memory.profile_transaction("u1") as prof:
        prof["topic_mastery"] = {
            "golang": {
                "score": 75,
                "retrospective": "Cached report",
                "retrospective_at": "2026-12-06T04:05:00+00:00",
            }
        }

    app = FastAPI()
    app.include_router(profile_router.router)
    app.dependency_overrides[get_current_user] = lambda: "u1"
    with TestClient(app) as client:
        resp = client.post("/api/profile/topic/golang/retrospective")
        assert resp.status_code == 200
        assert "Cached report" in resp.text

        # Now make session newer than cached retrospective and verify fresh UTC stamp
        conn.execute("UPDATE sessions SET updated_at = '2026-12-06 05:00:00' WHERE session_id = 's-retro'")
        conn.commit()
        captured_prompts = []

        async def fake_stream_llm(messages, **_kwargs):
            captured_prompts.append(messages[-1].content)
            yield ("result", "Fresh retrospective markdown")

        monkeypatch.setattr("backend.utils.sse_helpers.stream_llm_sse", fake_stream_llm)
        resp2 = client.post("/api/profile/topic/golang/retrospective")
        assert resp2.status_code == 200
        assert "Fresh retrospective markdown" in resp2.text
        # 5 questions in session -> prompt must say 1/5, not hardcoded 1/10
        assert "答题 1/5" in captured_prompts[0]

    fresh_prof = memory.get_profile("u1")
    assert fresh_prof["topic_mastery"]["golang"]["retrospective_at"].endswith("+00:00")


# ── 2. [P1] D-04: Qdrant Self-Healing & Migration ──


@pytest.mark.asyncio
async def test_qdrant_dimension_mismatch_self_heals_and_reembeds_all_tenants(isolated_env, monkeypatch):
    qclient = QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store_mod, "QdrantClient", lambda **_kw: qclient)
    store = QdrantVectorStore(url="http://unused", api_key=None, collection_name="sparkoffer_memory")

    # Seed 2-dim records for two tenants
    store.add("user-a", [MemoryRecord(
        content="goroutine leak", chunk_type="weak_point", topic="golang", session_id="s1",
        embedding=np.array([1.0, 0.0], dtype=np.float32), created_at="2026-12-01T00:00:00+00:00",
        metadata={"weak_point_id": "wp-a"}, embedding_space="old-2d",
    )])
    store.add("user-b", [MemoryRecord(
        content="MVCC snapshot", chunk_type="insight", topic="mysql", session_id="s2",
        embedding=np.array([0.0, 1.0], dtype=np.float32), created_at="2026-12-02T00:00:00+00:00",
        metadata={"note": "keep"}, embedding_space="old-2d",
    )])
    assert store._collection_dim() == 2

    # Switch model to 4-dim and write a new record for user-a: must NOT raise RuntimeError!
    store.add("user-a", [MemoryRecord(
        content="channel deadlock", chunk_type="insight", topic="golang", session_id="s3",
        embedding=np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32), created_at="2026-12-03T00:00:00+00:00",
        metadata={}, embedding_space="new-4d",
    )])
    assert store._collection_dim() == 4
    assert store.consume_reembed_needed() is True

    # Verify low-memory tuning (on_disk + quantization) is active on recreated collection
    col_cfg = qclient.get_collection("sparkoffer_memory").config
    assert col_cfg.params.vectors.on_disk is True
    assert col_cfg.params.vectors.quantization_config is not None

    # Historical payloads for user-a ("goroutine leak") and user-b ("MVCC snapshot") survived as stale
    assert set(store.users_with_stale_records("new-4d")) == {"user-a", "user-b"}

    # Re-embed pass converts all preserved historical payloads to real 4-dim vectors
    monkeypatch.setattr(memory_reembed, "get_vector_store", lambda: store)
    monkeypatch.setattr(memory_reembed, "current_embedding_space", lambda: "new-4d")

    async def fake_embed_batch(texts):
        return [(np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32), "new-4d") for _ in texts]

    monkeypatch.setattr(memory_reembed, "_embed_batch_with_space", fake_embed_batch)
    res = await memory_reembed.reembed_stale_memories(reason="dim_heal")
    assert res["reembedded"] == 2 and res["failed"] == 0
    assert store.users_with_stale_records("new-4d") == []

    hits_b = store.search("user-b", np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32), embedding_space="new-4d")
    assert len(hits_b) == 1 and hits_b[0].content == "MVCC snapshot" and hits_b[0].topic == "mysql"


def test_migrate_script_recreate_scrolls_qdrant_native_payloads(isolated_env, monkeypatch):
    from scripts import migrate_memory_to_qdrant as migrate_script

    qclient = QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store_mod, "QdrantClient", lambda **_kw: qclient)
    monkeypatch.setattr(settings, "qdrant_url", "http://in-memory")
    monkeypatch.setattr(settings, "qdrant_memory_collection", "sparkoffer_memory")

    # Populate Qdrant ONLY (SQLite memory_vectors is empty) with 2-dim data
    seed_store = QdrantVectorStore("http://in-memory", None, "sparkoffer_memory")
    seed_store.add("u-native", [MemoryRecord(
        content="raft log replication", chunk_type="insight", topic="golang", session_id="s9",
        embedding=np.array([1.0, 0.0], dtype=np.float32), created_at="2026-12-01T00:00:00+00:00",
        metadata={}, embedding_space="old-2d",
    )])

    class Fake4DEmbed:
        text_cache_identity = "new-4d"

        def get_text_embedding_batch(self, texts):
            return [[0.5, 0.5, 0.5, 0.5] for _ in texts]

    monkeypatch.setattr(migrate_script, "get_embedding", lambda: Fake4DEmbed())
    monkeypatch.setattr(migrate_script, "_space_of", lambda _m: "new-4d")
    monkeypatch.setattr(sys, "argv", ["migrate_memory_to_qdrant", "--recreate"])

    migrate_script.main()

    check_store = QdrantVectorStore("http://in-memory", None, "sparkoffer_memory")
    assert check_store._collection_dim() == 4
    hits = check_store.search("u-native", np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32), embedding_space="new-4d")
    assert len(hits) == 1 and hits[0].content == "raft log replication"


@pytest.mark.asyncio
async def test_ensure_profile_artifacts_propagates_transient_store_error_for_durable_sync(
    isolated_env, monkeypatch,
):
    captured = []
    monkeypatch.setattr(memory, "_save_insight", lambda *_a, **_kw: True)

    async def flaky_store(**kwargs):
        captured.append(kwargs)
        raise RuntimeError("vector failed once")

    monkeypatch.setattr(vm, "index_session_memory", flaky_store)

    # Durable session-sync operations propagate transient store errors so
    # sync_pending_at is retried rather than silently marked complete, while
    # insight_text="" avoids duplicate session_summary + insight chunks.
    with pytest.raises(RuntimeError, match="vector failed once"):
        await memory._ensure_profile_artifacts(
            mode="topic_drill", topic="golang", session_summary="summary",
            weak_points=[], strong_points=[], user_id="u1",
            operation_id="session-sync:s1:profile",
        )
    assert len(captured) == 1 and captured[0]["insight_text"] == ""


# ── 3. [P1] D-05: Topic Canonicalization, No LLM IMPROVE Bypass, SR Init ──


def test_topic_canonicalization_no_improve_bypass_and_sr_init(isolated_env, monkeypatch):
    topics_path = settings.user_topics_path("u1")
    topics_path.parent.mkdir(parents=True, exist_ok=True)
    topics_path.write_text(json.dumps({
        "golang": {"name": "Go 后端", "dir": "golang", "enabled": True},
        "llm_agents": {"name": "大模型与 Agent", "dir": "llm_agents", "enabled": True},
    }, ensure_ascii=False), encoding="utf-8")

    # Seed one existing active weak point on golang
    with memory.profile_transaction("u1") as prof:
        prof["weak_points"] = [{
            "id": "wp-go", "point": "slice 扩容", "topic": "golang",
            "times_seen": 1, "improved": False,
        }]

    class FakeLLM:
        async def ainvoke(self, _messages, **_kw):
            return SimpleNamespace(content=json.dumps({
                "weak_point_ops": [
                    {"action": "ADD", "topic": "大模型与 Agent", "point": "ReAct 循环终止条件"},
                    {"action": "ADD", "topic": "字节跳动 Agent 工程师", "point": "业务指标拆解"},
                    {"action": "ADD", "topic": "redis", "point": "AOF 重写"},
                ],
                # LLM tries to graduate index 0 in a single session — must be ignored!
                "improvements": [{"weak_index": 0, "reason": "answered well once"}],
                "strong_point_ops": [
                    {"action": "ADD", "topic": "GOLANG", "point": "并发模型清晰"},
                ],
            }, ensure_ascii=False))

    monkeypatch.setattr(memory, "get_langchain_llm", lambda: FakeLLM())
    monkeypatch.setattr(memory, "_ensure_profile_artifacts", lambda **_kw: asyncio.sleep(0))

    asyncio.run(memory.llm_update_profile(
        mode="jd_prep",
        topic="字节跳动 Agent 工程师",
        new_weak_points=[
            {"topic": "大模型与 Agent", "point": "ReAct 循环终止条件"},
            {"topic": "字节跳动 Agent 工程师", "point": "业务指标拆解"},
            {"topic": "redis", "point": "AOF 重写"},
        ],
        new_strong_points=[{"topic": "GOLANG", "point": "并发模型清晰"}],
        topic_mastery={"Go 后端": {"score": 80, "notes": "good"}},
        communication={},
        user_id="u1",
    ))

    prof = memory.get_profile("u1")
    by_point = {w["point"]: w for w in prof["weak_points"]}
    # 1) LLM IMPROVE did NOT graduate wp-go
    assert by_point["slice 扩容"]["improved"] is False
    # 2) Display name mapped to canonical key 'llm_agents'; non-catalog strings mapped to ''
    assert by_point["ReAct 循环终止条件"]["topic"] == "llm_agents"
    assert by_point["业务指标拆解"]["topic"] == ""
    assert by_point["AOF 重写"]["topic"] == ""
    # 3) Newly created weak points have initialized `sr` state
    for label in ("ReAct 循环终止条件", "业务指标拆解", "AOF 重写"):
        assert by_point[label]["sr"]["ease_factor"] == 2.5
        assert by_point[label]["sr"]["repetitions"] == 0
        assert by_point[label]["sr"]["interval_days"] == 1
        assert by_point[label]["sr"]["next_review"]
    # 4) Strong point & topic_mastery canonicalized too
    assert prof["strong_points"][0]["topic"] == "golang"
    assert "golang" in prof["topic_mastery"]


# ── 4. [P2] D-06 & U-05: Topic Delete Cleanup, Archived Names & create_topic Guards ──


def test_topic_create_guards_and_delete_cleanup_with_archived_names(isolated_env, monkeypatch):
    app = FastAPI()
    app.include_router(profile_router.router)
    app.dependency_overrides[get_current_user] = lambda: "u1"

    with TestClient(app) as client:
        # Windows reserved names rejected with 400
        for reserved in ("CON", "aux", "COM1", "lpt9"):
            assert client.post("/api/topics", json={"name": "Bad", "key": reserved}).status_code == 400

        # Create custom hex topic + case-insensitive collision check
        created = client.post("/api/topics", json={"name": "Redis 深度突击", "key": "cb8f7fc8"})
        assert created.status_code == 200
        assert client.post("/api/topics", json={"name": "Dup", "key": "CB8F7FC8"}).status_code == 409

        # Quota enforcement (413)
        orig_max_files = settings.knowledge_upload_max_files_per_user
        monkeypatch.setattr(settings, "knowledge_upload_max_files_per_user", 1)
        assert client.post("/api/topics", json={"name": "OverQuota", "key": "overq"}).status_code == 413
        monkeypatch.setattr(settings, "knowledge_upload_max_files_per_user", orig_max_files)

        # Create artifacts tied to cb8f7fc8: high_freq md, pending_index_rebuilds, question_embeddings, completed session
        hf_path = settings.user_high_freq_path("u1") / "cb8f7fc8.md"
        hf_path.parent.mkdir(parents=True, exist_ok=True)
        hf_path.write_text("# high freq", encoding="utf-8")
        rebuild_queue.mark_pending("u1", "cb8f7fc8", reason="upload")
        conn = database.get_db()
        conn.execute(
            "INSERT INTO question_embeddings (question_hash, topic, question_text, embedding, user_id) "
            "VALUES ('h1', 'cb8f7fc8', 'Q?', X'0000803F', 'u1')"
        )
        conn.commit()
        sessions.create_session("s-hex", "topic_drill", "cb8f7fc8", user_id="u1")
        sessions.save_review("s-hex", "复盘内容", [{"question_id": 1, "score": 7}], user_id="u1")
        sessions.create_session("s-gap", "topic_drill", "resume_gaps", user_id="u1")
        sessions.save_review("s-gap", "补充复盘", [{"question_id": 1, "score": 8}], user_id="u1")

        # Delete topic cb8f7fc8
        monkeypatch.setattr(profile_router, "invalidate_topic_index", lambda *_a, **_kw: None)
        assert client.delete("/api/topics/cb8f7fc8").status_code == 200

        assert not hf_path.exists()
        assert rebuild_queue.list_pending() == []
        assert conn.execute(
            "SELECT COUNT(*) FROM question_embeddings WHERE user_id='u1' AND topic='cb8f7fc8'"
        ).fetchone()[0] == 0

        # Profile, Review, History, Export, and Interview Topics STILL resolve human-readable names!
        prof_json = client.get("/api/profile").json()
        assert prof_json["topic_names"]["cb8f7fc8"] == "Redis 深度突击"
        assert prof_json["topic_names"]["resume_gaps"] == "简历补充知识"

        rev = client.get("/api/interview/review/s-hex").json()
        assert rev["topic"] == "cb8f7fc8" and rev["topic_name"] == "Redis 深度突击"
        rev_gap = client.get("/api/interview/review/s-gap").json()
        assert rev_gap["topic_name"] == "简历补充知识"

        hist = client.get("/api/interview/history").json()
        by_sid = {it["session_id"]: it for it in hist["items"]}
        assert by_sid["s-hex"]["topic_name"] == "Redis 深度突击"
        assert by_sid["s-gap"]["topic_name"] == "简历补充知识"

        topics_list = client.get("/api/interview/topics").json()
        assert {"key": "cb8f7fc8", "name": "Redis 深度突击"} in topics_list

        # get_interview_session attaches topic_name on BOTH reviewed and in-progress paths,
        # and attaches 1..5 progress on resume sessions (meta & graph-state & reviewed).
        sess_reviewed = client.get("/api/interview/session/s-hex").json()
        assert sess_reviewed["topic"] == "cb8f7fc8"
        assert sess_reviewed["topic_name"] == "Redis 深度突击"

        sessions.create_session("s-hex-live", "topic_drill", "cb8f7fc8", user_id="u1")
        sess_live = client.get("/api/interview/session/s-hex-live").json()
        assert sess_live["topic"] == "cb8f7fc8"
        assert sess_live["topic_name"] == "Redis 深度突击"

        sessions.create_session(
            "s-res-meta", "resume", user_id="u1",
            meta={"resume_phase": "technical", "resume_is_finished": False},
        )
        res_meta = client.get("/api/interview/session/s-res-meta").json()
        assert res_meta["progress"] == "3/5 技术考察"
        assert res_meta["resume_state"] == {"phase": "technical", "is_finished": False}

        from backend.models import InterviewPhase

        class FakeResumeGraph:
            def get_state(self, _cfg):
                return SimpleNamespace(values={
                    "messages": ["hi"],
                    "phase": InterviewPhase.PROJECT_DEEP_DIVE,
                    "is_finished": False,
                })

        monkeypatch.setattr(
            "backend.graphs.resume_interview.compile_resume_interview",
            lambda _uid: FakeResumeGraph(),
        )
        sessions.create_session("s-res-graph", "resume", user_id="u1")
        res_graph = client.get("/api/interview/session/s-res-graph").json()
        assert res_graph["progress"] == "4/5 项目深挖"
        assert res_graph["resume_state"] == {
            "phase": "project_deep_dive",
            "is_finished": False,
            "recoverable": True,
        }

        sessions.save_review("s-res-graph", "简历面试复盘", [], user_id="u1")
        res_done = client.get("/api/interview/session/s-res-graph").json()
        assert res_done["progress"] == "5/5 面试结束"


# ── 5. [P2] D-10, D-11, [P3] D-12: Dedup, Sessions, Mastery, SQLite, Orphans, QA Notes, Graph ──


@pytest.mark.asyncio
async def test_vector_summary_insight_dedup_on_write_and_search(isolated_env, monkeypatch):
    store = NumpyVectorStore()
    monkeypatch.setattr(vm, "get_vector_store", lambda: store)

    async def fake_embed_batch(texts):
        return [(np.array([1.0, 0.0], dtype=np.float32), "sp-1") for _ in texts]

    async def fake_embed(_text):
        return np.array([1.0, 0.0], dtype=np.float32), "sp-1"

    monkeypatch.setattr(vm, "_embed_batch_with_space", fake_embed_batch)
    monkeypatch.setattr(vm, "_embed_with_space", fake_embed)

    # Identical summary and insight_text must write only ONE chunk
    await vm.index_session_memory(
        session_id="s-dup", topic="golang", summary="same text",
        weak_points=[], user_id="u1", insight_text="  same text  ", require_complete=True,
    )
    assert store.count("u1") == 1

    # Pre-existing legacy duplicate (session_summary + insight with same session_id & text) deduplicates in search
    store.add("u1", [MemoryRecord(
        content="same text", chunk_type="insight", topic="golang", session_id="s-dup",
        embedding=np.array([1.0, 0.0], dtype=np.float32), created_at="2026-12-06T00:00:00+00:00",
        metadata={}, embedding_space="sp-1",
    )])
    assert store.count("u1") == 2
    hits = await vm.search_memory("query", "u1", top_k=5)
    assert len(hits) == 1 and hits[0]["content"] == "same text"


def test_list_sessions_by_topic_includes_sessions_beyond_50_with_questions(isolated_env):
    for idx in range(1, 56):
        sid = f"s-{idx:03d}"
        sessions.create_session(
            sid, "topic_drill", "golang",
            questions=[{"id": j, "question": f"Q{j}"} for j in range(5)],
            user_id="u1",
        )
        sessions.save_review(sid, f"rev-{idx}", [{"question_id": 0, "score": 7}], user_id="u1")
        database.get_db().execute(
            "UPDATE sessions SET created_at = ? WHERE session_id = ?",
            (f"2026-01-01 00:{idx:02d}:00", sid),
        )
        database.get_db().commit()

    listed = sessions.list_sessions_by_topic("golang", user_id="u1", limit=50)
    assert len(listed) == 50
    assert listed[0]["session_id"] == "s-006"
    assert listed[-1]["session_id"] == "s-055"
    assert len(listed[-1]["questions"]) == 5
    assert listed[-1]["mode"] == "topic_drill"


def test_previous_topic_mastery_preserved_for_unmodified_topics_and_jd_prep(isolated_env, monkeypatch):
    monkeypatch.setattr(memory, "_ensure_profile_artifacts", lambda **_kw: asyncio.sleep(0))
    with memory.profile_transaction("u1") as prof:
        prof["topic_mastery"] = {
            "golang": {"score": 70.0},
            "mysql": {"score": 60.0},
        }
        prof["previous_topic_mastery"] = {
            "golang": {"score": 50.0},
            "mysql": {"score": 40.0},
        }

    # 1) Updating golang only must NOT wipe mysql's 40 -> 60 delta
    asyncio.run(memory.llm_update_profile(
        mode="topic_drill", topic="golang", new_weak_points=[], new_strong_points=[],
        topic_mastery={"score": 90.0}, communication={}, user_id="u1",
    ))
    after_drill = memory.get_profile("u1")
    assert after_drill["previous_topic_mastery"]["golang"]["score"] == 70.0
    assert after_drill["previous_topic_mastery"]["mysql"]["score"] == 40.0

    # 2) jd_prep with empty topic_mastery={} must NOT overwrite previous_topic_mastery
    asyncio.run(memory.llm_update_profile(
        mode="jd_prep", topic=None, new_weak_points=[], new_strong_points=[],
        topic_mastery={}, communication={}, user_id="u1", avg_score=8.0,
    ))
    after_jd = memory.get_profile("u1")
    assert after_jd["previous_topic_mastery"]["golang"]["score"] == 70.0
    assert after_jd["previous_topic_mastery"]["mysql"]["score"] == 40.0


def test_sqlite_write_loops_never_leave_dangling_transaction(isolated_env):
    conn = database.get_db()
    conn.execute(
        "CREATE TRIGGER fail_second_card BEFORE INSERT ON knowledge_cards "
        "WHEN NEW.id = 'bad-card' BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="boom"):
        knowledge_cards.upsert_cards("u1", "golang", "understand", [
            {"id": "good-card", "title": "T1", "knowledge": "K1"},
            {"id": "bad-card", "title": "T2", "knowledge": "K2"},
        ])
    assert conn.in_transaction is False
    assert conn.execute("SELECT COUNT(*) FROM knowledge_cards").fetchone()[0] == 0


def test_integrity_algorithm_exclusion_user_tables_session_delete_and_maintenance(isolated_env, monkeypatch):
    conn = database.get_db()
    conn.execute("INSERT INTO users (id, email, password) VALUES ('u1', 'u1@example.com', 'pw')")
    # Algorithm live session has no row in `sessions` by design -> NOT an orphan
    conn.execute(
        "INSERT INTO live_sessions (session_id, session_type, user_id, data) "
        "VALUES ('algo-1', 'algorithm', 'u1', '{}')"
    )
    # Missing user across newly registered user-scoped tables IS detected
    conn.execute(
        "INSERT INTO assistant_actions (action_id, user_id, mode, status) "
        "VALUES ('act-orphan', 'ghost-user', 'topic_drill', 'pending')"
    )
    conn.execute(
        "INSERT INTO job_targets (id, user_id, version, status, is_current, data) "
        "VALUES ('jt-orphan', 'ghost-user', 1, 'active', 0, '{}')"
    )
    conn.commit()

    findings = integrity.find_orphans(conn)
    assert not any(f["child"] == "live_sessions" and f["kind"] == "missing_parent" for f in findings)
    assert {(f["child"], f["kind"]) for f in findings} == {
        ("assistant_actions", "missing_user"),
        ("job_targets", "missing_user"),
    }

    # Session delete cleans checkpoints, nullifies assistant_actions.session_id, and records task completion provenance
    cp_path = settings.checkpoint_db_path
    cp_conn = sqlite3.connect(str(cp_path))
    cp_conn.execute("CREATE TABLE checkpoints (thread_id TEXT, checkpoint_id TEXT, payload TEXT)")
    cp_conn.executemany(
        "INSERT INTO checkpoints VALUES (?, 'c1', ?)",
        [("s-del", "x" * 4000), ("s-orphan-after-last", "y" * 4000)],
    )
    cp_conn.commit()
    cp_conn.close()

    plan = workspace_store.create_plan("u1", "2026-12-06", "general", 30, [{
        "kind": "topic_drill", "topic": "golang", "title": "Go", "reason": "Due",
        "estimated_minutes": 30, "target": None,
    }])
    task_id = plan["tasks"][0]["id"]
    claim_tok = workspace_store.claim_task("u1", task_id)
    sessions.create_session("s-del", "topic_drill", "golang", user_id="u1", task_claim=(task_id, claim_tok))
    sessions.save_review("s-del", "done", overall={"avg_score": 8.5}, user_id="u1")
    conn.execute(
        "INSERT INTO assistant_actions (action_id, user_id, mode, status, session_id) "
        "VALUES ('act-1', 'u1', 'topic_drill', 'started', 's-del')"
    )
    conn.commit()

    assert sessions.delete_session("s-del", user_id="u1") is True
    assert conn.execute("SELECT session_id FROM assistant_actions WHERE action_id='act-1'").fetchone()[0] is None
    task_after = workspace_store.get_task("u1", task_id)
    assert task_after["status"] == "planned"
    assert task_after["completed_before_session_delete"] is True

    # s-del checkpoint was removed immediately on delete_session
    cp_conn = sqlite3.connect(str(cp_path))
    remaining_threads = [r[0] for r in cp_conn.execute("SELECT thread_id FROM checkpoints")]
    cp_conn.close()
    assert remaining_threads == ["s-orphan-after-last"]

    # Now sessions count == 0 while users count == 1: prune_orphan_checkpoints watches & prunes after grace!
    conn.execute(
        "INSERT INTO checkpoint_orphan_watch (thread_id, first_seen_at) VALUES (?, ?)",
        ("s-orphan-after-last", time.time() - maintenance._ORPHAN_GRACE_SECONDS - 10),
    )
    conn.commit()
    rep = maintenance.MaintenanceReport(started_at=time.time())
    maintenance.prune_orphan_checkpoints(rep)
    assert rep.checkpoints_pruned == 1

    # database_sizes reports assistant_steps (no assistant_turn_steps typo) and vacuum_main_db vacuums checkpoints.db
    sizes = maintenance.database_sizes()
    assert "assistant_steps" in sizes["rows"]
    assert "assistant_turn_steps" not in sizes["rows"]
    vac = maintenance.vacuum_main_db()
    assert vac["ok"] is True and "checkpoints_reclaimed_bytes" in vac


def test_live_store_enforces_user_isolation(isolated_env):
    store = live_store.TTLDict()
    live_store.save_live(store, "live-1", "drill", "user-a", {"questions": ["Q1"]})

    # Foreign user cannot read or evict user-a's live session
    assert live_store.get_live(store, "live-1", "drill", "user-b") is None
    live_store.del_live(store, "live-1", "user-b")
    assert live_store.get_live(store, "live-1", "drill", "user-a")["questions"] == ["Q1"]

    # Owner can delete cleanly
    live_store.del_live(store, "live-1", "user-a")
    assert live_store.get_live(store, "live-1", "drill", "user-a") is None


def test_qa_notes_canonical_dir_cleanup_and_user_migration(isolated_env):
    uid = "usera1b2"
    sid = qa_sessions.create_session(uid, "QA Card")["id"]
    qa_arena._write_summary_file(uid, f"2026-12-06-go-{sid}.md", "# Card v2")
    canonical_file = settings.user_data_dir(uid) / "qa_notes" / f"2026-12-06-go-{sid}.md"
    assert canonical_file.exists()

    # Legacy file for same session (older) + another session
    legacy_dir = settings.base_dir / "data" / "qa_notes" / uid
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_other = legacy_dir / "2026-01-01-go-other.md"
    legacy_other.write_text("# Legacy other", encoding="utf-8")

    assert qa_arena.get_summary_file(sid, uid) == ("# Card v2", f"2026-12-06-go-{sid}.md")

    # Deleting QA session removes summary files for that session while keeping other sessions
    app = FastAPI()
    app.include_router(qa_router.router)
    app.dependency_overrides[get_current_user] = lambda: uid
    with TestClient(app) as client:
        assert client.delete(f"/api/qa-arena/sessions/{sid}").status_code == 200
    assert not canonical_file.exists()
    assert legacy_other.exists()

    # User migration preserves both canonical data/users/<uid>/qa_notes and legacy data/qa_notes/<uid>
    qa_arena._write_summary_file(uid, "2026-12-06-go-canon2.md", "# Canonical keep")
    conn = database.get_db()
    conn.execute("INSERT INTO users (id, email, password) VALUES (?, 'a@b.com', 'pw')", (uid,))
    conn.commit()
    auth.migrate_user_id(conn, uid, "usernew99")
    assert (settings.user_data_dir("usernew99") / "qa_notes" / "2026-12-06-go-canon2.md").exists()
    assert qa_arena.get_summary_file("other", "usernew99") == ("# Legacy other", "2026-01-01-go-other.md")
    assert not legacy_dir.exists()


def test_realtime_fast_path_graph_skipped_vectorized_and_casefold_dispute(isolated_env, monkeypatch):
    # 1) Realtime fast-path skips SQLite archive reads/writes when score=None and weak_point=None
    with memory.profile_transaction("u-fast") as prof:
        prof["weak_points"] = [{"id": "p1", "point": "Locking", "topic": "golang", "evidence": []}]

    monkeypatch.setattr(
        memory, "load_profile_history",
        lambda *_a, **_kw: pytest.fail("fast path must not open SQLite archive"),
    )
    monkeypatch.setattr(
        memory, "archive_profile_history",
        lambda *_a, **_kw: pytest.fail("fast path must not stage SQLite archive"),
    )
    memory.update_profile_realtime("qa", None, "u-fast")
    assert memory.get_profile("u-fast")["stats"]["total_answers"] == 1

    # 2) Graph skips `skipped: True`, normalizes str/int question_id, and vectorizes cosine links
    sessions.create_session(
        "s-graph", "topic_drill", "golang",
        questions=[
            {"id": 1, "question": "Goroutine scheduling"},
            {"id": 2, "question": "Channel buffering"},
            {"id": 3, "question": "Skipped question"},
        ],
        user_id="u-graph",
    )
    sessions.save_review("s-graph", "done", [
        {"question_id": "1", "score": 8},
        {"question_id": 2, "score": 7},
        {"question_id": "3", "score": 0, "skipped": True},
    ], user_id="u-graph")

    class FakeGraphEmbed:
        text_cache_identity = "g-space"

        def get_text_embedding_batch(self, texts):
            return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr("backend.llm_provider.get_embedding", lambda: FakeGraphEmbed())
    g = graph.build_graph("golang", "u-graph")
    assert [n["question"] for n in g["nodes"]] == ["Goroutine scheduling", "Channel buffering"]
    assert len(g["links"]) == 1 and g["links"][0]["similarity"] == 1.0

    # 3) Case-insensitive disputed memory text & alias matching
    disputed_prof = {
        "weak_points": [{
            "id": "d1",
            "point": "Redis Epoll Threading",
            "topic": "redis",
            "review_status": "disputed",
            "user_reviews": [{"disputed": True, "point": "Old IO Alias"}],
        }]
    }
    assert memory_evidence.reviewed_memory_text("  redis epoll threading ", "redis", disputed_prof) is None
    assert memory_evidence.reviewed_memory_text("old io alias", "redis", disputed_prof) is None
    flagged = memory_evidence.reviewed_memory_text("Summary mentioning REDIS EPOLL THREADING", "redis", disputed_prof)
    assert flagged.startswith("[历史记录中有用户已标记不准确的判断")
