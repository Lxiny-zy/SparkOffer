from __future__ import annotations

import json
from datetime import date

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend import assistant, indexer, knowledge_evolution, knowledge_training as kt, resume_card_index as rci
from backend.auth import get_current_user
from backend.graphs import job_prep, resume_interview
from backend.routers import interview as interview_router
from backend.routers import knowledge as knowledge_router
from backend.routers import knowledge_training as kt_router
from backend.routers import profile as profile_router
from backend.routers import workspace as workspace_router


def _build_test_app() -> FastAPI:
    test_app = FastAPI()
    test_app.include_router(profile_router.router)
    test_app.include_router(knowledge_router.router)
    test_app.include_router(interview_router.router)
    test_app.include_router(kt_router.router)
    test_app.dependency_overrides[get_current_user] = lambda: "u1"
    return test_app


def _setup_user_topics(monkeypatch, tmp_path, topics_data: dict):
    user_root = tmp_path / "users" / "u1"
    kb_root = user_root / "knowledge"
    hf_root = user_root / "high_freq"
    cache_root = user_root / ".index_cache"
    kb_root.mkdir(parents=True, exist_ok=True)
    hf_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    topics_path = user_root / "topics.json"
    topics_path.write_text(json.dumps(topics_data, ensure_ascii=False, indent=2), encoding="utf-8")

    monkeypatch.setattr(type(indexer.settings), "user_topics_path", lambda _s, _uid: topics_path)
    monkeypatch.setattr(type(indexer.settings), "user_knowledge_path", lambda _s, _uid: kb_root)
    monkeypatch.setattr(type(indexer.settings), "user_high_freq_path", lambda _s, _uid: hf_root)
    monkeypatch.setattr(type(indexer.settings), "user_index_cache_path", lambda _s, _uid: cache_root)
    return kb_root, hf_root, topics_path


def _authed_client():
    return TestClient(_build_test_app())


def test_load_topics_defaults_enabled_and_filters_disabled(monkeypatch, tmp_path):
    _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python 核心", "icon": "Terminal", "dir": "python"},
        "java": {"name": "Java 后端", "icon": "Coffee", "dir": "java", "enabled": False},
    })

    loaded = indexer.load_topics("u1")
    assert loaded["python"]["enabled"] is True
    assert loaded["java"]["enabled"] is False

    enabled_only = indexer.filter_enabled_topics(loaded)
    assert list(enabled_only.keys()) == ["python"]
    assert indexer.is_topic_enabled(loaded["python"]) is True
    assert indexer.is_topic_enabled(loaded["java"]) is False
    assert indexer.is_topic_enabled(None) is False


def test_topic_patch_and_batch_enabled_routes(monkeypatch, tmp_path):
    kb_root, _, _ = _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python", "icon": "Terminal", "dir": "python", "enabled": True},
        "redis": {"name": "Redis", "icon": "Database", "dir": "redis", "enabled": True},
    })
    (kb_root / "python").mkdir()
    (kb_root / "redis").mkdir()

    try:
        with _authed_client() as client:
            res = client.patch("/api/topics/redis", json={"enabled": False})
            assert res.status_code == 200
            assert res.json()["topic"]["enabled"] is False

            topics = client.get("/api/topics").json()
            assert topics["python"]["enabled"] is True
            assert topics["redis"]["enabled"] is False

            # Empty name rejected, missing topic returns 404
            assert client.patch("/api/topics/redis", json={"name": "   "}).status_code == 400
            assert client.patch("/api/topics/missing", json={"enabled": False}).status_code == 404

            # Batch disable all, then enable only redis
            batch_off = client.put("/api/topics/enabled", json={"enabled": False})
            assert batch_off.status_code == 200
            assert all(v["enabled"] is False for v in batch_off.json()["topics"].values())

            batch_one = client.put("/api/topics/enabled", json={"enabled": True, "keys": ["redis"]})
            assert batch_one.status_code == 200
            assert batch_one.json()["topics"]["redis"]["enabled"] is True
            assert batch_one.json()["topics"]["python"]["enabled"] is False
    finally:
        pass


def test_knowledge_overview_returns_summary_and_enabled_flags(monkeypatch, tmp_path):
    kb_root, hf_root, _ = _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python", "icon": "Terminal", "dir": "python", "enabled": True},
        "java": {"name": "Java", "icon": "Coffee", "dir": "java", "enabled": False},
    })
    py_dir = kb_root / "python"
    java_dir = kb_root / "java"
    py_dir.mkdir()
    java_dir.mkdir()
    (py_dir / "README.md").write_text("# Python\n<!-- 自动沉淀 2026-12-01 10:00 -->\nGIL 机制", encoding="utf-8")
    (java_dir / "jvm.md").write_text("# JVM\nGC 基础", encoding="utf-8")
    (hf_root / "python.md").write_text("## 1. GIL", encoding="utf-8")

    monkeypatch.setattr(knowledge_router, "topic_chunk_count", lambda t, _u: 5 if t == "python" else 2)

    try:
        with _authed_client() as client:
            res = client.get("/api/knowledge/overview")
            assert res.status_code == 200
            data = res.json()
            assert data["summary"]["total_topics"] == 2
            assert data["summary"]["enabled_topics"] == 1
            assert data["summary"]["total_files"] == 2
            assert data["summary"]["total_chunks"] == 7
            assert data["summary"]["total_evolutions"] == 1
            assert data["topics"]["python"]["enabled"] is True
            assert data["topics"]["java"]["enabled"] is False
            assert data["topics"]["python"]["high_freq_size"] > 0

            # Disabled topic core files remain readable
            core = client.get("/api/knowledge/java/core")
            assert core.status_code == 200
            assert core.json()[0]["filename"] == "jvm.md"
    finally:
        pass


def test_training_retrieval_and_writeback_skip_disabled_topics(monkeypatch, tmp_path):
    kb_root, _, _ = _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python 核心", "icon": "Terminal", "dir": "python", "enabled": True},
        "java": {"name": "Java 后端", "icon": "Coffee", "dir": "java", "enabled": False},
    })
    (kb_root / "python").mkdir()
    (kb_root / "java").mkdir()
    (kb_root / "python" / "README.md").write_text("# Python\n" + ("协程与事件循环原理详解。" * 15), encoding="utf-8")
    (kb_root / "java" / "README.md").write_text("# Java\n" + ("Spring Bean 生命周期详解。" * 15), encoding="utf-8")

    # 1. Resume interview only retrieves enabled topics
    gathered = []
    monkeypatch.setattr(
        resume_interview,
        "gather_topic_contexts",
        lambda reqs, _uid, top_k=2: gathered.extend(reqs) or [["chunk"] for _ in reqs],
    )
    ctx = resume_interview._retrieve_all_topic_knowledge("u1")
    assert ctx == "chunk"
    assert [k for k, _ in gathered] == ["python"]

    # 2. Job prep only matches enabled topics (even when JD explicitly mentions Java)
    assert job_prep._match_jd_topics("熟悉 Java Spring 开发", "u1") == ["python"]

    # 3. Resume & JD writeback matchers exclude disabled topics
    assert interview_router._match_resume_to_topics(["讨论了 Java Spring 和 Python"], "u1") == ["python"]
    assert interview_router._match_jd_to_topics({"jd_excerpt": "熟悉 Java 和 Python", "position": "后端"}, "u1") == ["python"]

    # 4. Knowledge training availability marks disabled topic unavailable, but keeps count
    monkeypatch.setattr(kt, "topic_chunk_count", lambda _t, _u: 3)
    avail = kt.topic_availability("u1")["topics"]
    assert avail["python"]["enabled"] is True
    assert avail["python"]["available"] is True
    assert avail["java"]["enabled"] is False
    assert avail["java"]["available"] is False
    assert avail["java"]["file_count"] == 1

    # 5. Resume card index excludes disabled topic sections and changes signature
    sig_one_disabled = rci.knowledge_signature("u1")
    sections = rci.collect_all_sections("u1")
    assert {s.topic for s in sections} == {"python"}

    profile_router.update_topic("java", profile_router.TopicUpdateRequest(enabled=True), user_id="u1")
    sig_both_enabled = rci.knowledge_signature("u1")
    assert sig_both_enabled != sig_one_disabled


def test_disabled_topic_rejected_on_drill_card_workspace_and_assistant(monkeypatch, tmp_path):
    kb_root, _, _ = _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python 核心", "icon": "Terminal", "dir": "python", "enabled": True},
        "java": {"name": "Java 后端", "icon": "Coffee", "dir": "java", "enabled": False},
    })
    (kb_root / "python").mkdir()
    (kb_root / "java").mkdir()

    try:
        with _authed_client() as client:
            # Topic drill start / start-stream reject disabled topic
            r1 = client.post("/api/interview/start", json={"mode": "topic_drill", "topic": "java"})
            assert r1.status_code == 400
            assert "未启用训练" in r1.json()["detail"]

            r2 = client.post("/api/interview/start-stream", json={"mode": "topic_drill", "topic": "java"})
            assert r2.status_code == 400
            assert "未启用训练" in r2.json()["detail"]

            # Scattered knowledge cards SSE returns error for disabled topic
            r3 = client.post("/api/knowledge-training/cards", json={
                "topic": "java", "count": 5, "mode": "random", "depth": "basic",
            })
            assert r3.status_code == 200
            assert "未启用训练" in r3.text
    finally:
        pass

    # Workspace plan excludes disabled topic; starting an existing disabled task returns 409
    monkeypatch.setattr(workspace_router, "get_profile", lambda _uid: {"weak_points": [], "topic_mastery": {}})
    monkeypatch.setattr(workspace_router.store, "list_targets", lambda _uid: [])
    monkeypatch.setattr(workspace_router.store, "get_plan", lambda *_args, **_kwargs: None)
    captured = {}
    monkeypatch.setattr(
        workspace_router.store,
        "create_plan",
        lambda _uid, _day, _scope, _mins, candidates: captured.setdefault("candidates", candidates) or {"items": candidates},
    )
    workspace_router.plan(
        workspace_router.PlanInput(day=date(2026, 12, 5), minutes=30),
        user_id="u1",
    )
    assert [c["topic"] for c in captured["candidates"]] == ["python"]

    monkeypatch.setattr(
        workspace_router.store,
        "get_task",
        lambda _uid, _tid, private=False: {"id": "t1", "kind": "topic_drill", "topic": "java", "session_id": None, "status": "pending"},
    )
    with pytest.raises(HTTPException) as exc_info:
        import asyncio
        asyncio.run(workspace_router.start_task("t1", user_id="u1"))
    assert exc_info.value.status_code == 409
    assert "停用" in exc_info.value.detail


@pytest.mark.asyncio
async def test_assistant_and_qa_ingest_respect_enabled_topics(monkeypatch, tmp_path):
    _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python 核心", "icon": "Terminal", "dir": "python", "enabled": True},
        "java": {"name": "Java 后端", "icon": "Coffee", "dir": "java", "enabled": False},
    })

    # Assistant start_interview blocks disabled topic; list_topics distinguishes disabled
    err = await assistant._execute_tool("start_interview", {"mode": "topic_drill", "topic": "java"}, "u1")
    assert err["error"] == "topic_disabled"

    listed = await assistant._execute_tool("list_topics", {}, "u1")
    assert "Python 核心" in listed["data"]
    assert "已停用（未参与训练）: Java 后端" in listed["data"]

    # QA ingest rejects when all topics are disabled
    profile_router.batch_update_topics_enabled(
        profile_router.TopicBatchEnabledRequest(enabled=False), user_id="u1",
    )
    res = await knowledge_evolution.ingest_qa_card_to_knowledge(
        "这是一段超过二十个字的完整知识点总结内容，用于验证全停用时拒绝自动收录。",
        "u1",
    )
    assert res["ok"] is False
    assert "已启用" in res["reason"]


@pytest.mark.asyncio
async def test_resume_card_index_live_keys_and_supplement_after_disabling_bound_topic(monkeypatch, tmp_path):
    kb_root, _, _ = _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python 核心", "icon": "Terminal", "dir": "python", "enabled": True},
        "java": {"name": "Java 后端", "icon": "Coffee", "dir": "java", "enabled": True},
        rci.SUPPLEMENT_TOPIC_KEY: {
            "name": rci.SUPPLEMENT_TOPIC_NAME,
            "icon": rci.SUPPLEMENT_TOPIC_ICON,
            "dir": rci.SUPPLEMENT_TOPIC_KEY,
            "enabled": False,
        },
    })
    (kb_root / "python").mkdir()
    (kb_root / "java").mkdir()
    (kb_root / "python" / "README.md").write_text(
        "# Python\n\n## GIL 与协程调度\n\n" + ("事件循环与协程上下文切换机制详解。" * 12),
        encoding="utf-8",
    )
    (kb_root / "java" / "README.md").write_text(
        "# Java\n\n## Spring Bean 生命周期\n\n" + ("Bean 实例化、属性注入与后置处理器完整流程详解。" * 12),
        encoding="utf-8",
    )

    py_sec = kt.collect_topic_sections("u1", "python", mode="high_freq")[0]
    java_sec = kt.collect_topic_sections("u1", "java", mode="high_freq")[0]

    stored_index = {
        "version": 1,
        "candidate_summary": "后端工程师",
        "target_roles": ["后端开发"],
        "anchors": [{
            "id": "a-1234567890",
            "title": "微服务网关项目",
            "kind": "project",
            "evidence": "负责核心服务开发",
            "points": [
                {
                    "id": "p-abcdef1234",
                    "name": "Spring Bean 生命周期",
                    "priority": "high",
                    "why": "简历提及 Spring",
                    "keywords": ["Spring", "Bean"],
                    "binding_method": "verified",
                    "bindings": [{
                        "topic": "java",
                        "topic_name": "Java 后端",
                        "filename": java_sec.filename,
                        "header_path": java_sec.header_path,
                        "section_id": java_sec.section_id,
                        "score": 5.0,
                    }],
                },
                {
                    "id": "p-1111111111",
                    "name": "Python 协程调度",
                    "priority": "medium",
                    "why": "异步服务",
                    "keywords": ["asyncio"],
                    "binding_method": "verified",
                    "bindings": [{
                        "topic": "python",
                        "topic_name": "Python 核心",
                        "filename": py_sec.filename,
                        "header_path": py_sec.header_path,
                        "section_id": py_sec.section_id,
                        "score": 5.0,
                    }],
                },
            ],
        }],
    }

    # While java is enabled, both points have live bindings and zero gaps exist
    live_before = rci.live_section_keys("u1", stored_index)
    assert rci.section_key(java_sec) in live_before
    assert rci.select_gap_points(stored_index, live_keys=live_before) == []

    # Disable java: explicit-topics collect_all_sections and live_section_keys must exclude java
    profile_router.update_topic("java", profile_router.TopicUpdateRequest(enabled=False), user_id="u1")
    explicit_sections = rci.collect_all_sections("u1", ["java", "python"])
    assert {s.topic for s in explicit_sections} == {"python"}

    live_after = rci.live_section_keys("u1", stored_index)
    assert rci.section_key(java_sec) not in live_after
    assert rci.section_key(py_sec) in live_after

    gaps = rci.select_gap_points(stored_index, live_keys=live_after)
    assert [pt["id"] for _, pt in gaps] == ["p-abcdef1234"]

    # Router preflight for /resume-index/supplement recognizes disabled-topic binding as a gap
    monkeypatch.setattr(
        kt_router.index_store,
        "get_index_row",
        lambda _uid: {"index": stored_index, "build_status": "idle"},
    )
    monkeypatch.setattr(kt_router.resume_index_jobs, "reconcile_status", lambda _uid, row: row)
    monkeypatch.setattr(kt_router.resume_index_jobs, "current_job", lambda _uid: None)

    class _DummyJob:
        async def follow(self):
            yield {"type": "complete", "data": {"written": ["p-abcdef1234"]}}

    started_point_ids = []

    async def _fake_start_supplement(_uid, pids):
        started_point_ids.append(pids)
        return _DummyJob()

    monkeypatch.setattr(kt_router.resume_index_jobs, "start_supplement", _fake_start_supplement)
    resp = await kt_router.supplement_resume_gaps(
        kt_router.SupplementRequest(point_ids=["p-abcdef1234"]),
        user_id="u1",
    )
    assert resp.status_code == 200
    assert started_point_ids == [["p-abcdef1234"]]

    # supplement_gaps prunes disabled java binding, re-enables resume_gaps, and binds new note
    note_body = (
        "## 核心流程\n\n"
        + ("Spring 容器通过 BeanDefinition 解析、实例化、依赖注入、BeanPostProcessor 前置与后置钩子完成初始化。" * 5)
        + "\n\n## 常见追问与陷阱\n\n"
        + ("三级缓存解决循环依赖时需要注意代理对象提前暴露与构造器注入无法闭环的边界条件。" * 5)
    )

    async def _fake_llm_text(_messages, _emit, _label):
        return f'<note id="p-abcdef1234">\n{note_body}\n</note>'

    async def _noop_emit(_msg: str) -> None:
        return None

    monkeypatch.setattr(rci, "_llm_text", _fake_llm_text)
    updated_index, report = await rci.supplement_gaps("u1", stored_index, _noop_emit)
    assert report == {"written": ["p-abcdef1234"], "failed": []}
    assert indexer.load_topics("u1")[rci.SUPPLEMENT_TOPIC_KEY]["enabled"] is True

    points_by_id = {p["id"]: p for _, p in rci.iter_points(updated_index)}
    assert points_by_id["p-abcdef1234"]["binding_method"] == "ai_supplement"
    assert {b["topic"] for b in points_by_id["p-abcdef1234"]["bindings"]} == {rci.SUPPLEMENT_TOPIC_KEY}
    assert {b["topic"] for b in points_by_id["p-1111111111"]["bindings"]} == {"python"}


@pytest.mark.asyncio
async def test_warmup_skips_disabled_topics(monkeypatch, tmp_path):
    kb_root, _, _ = _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python 核心", "icon": "Terminal", "dir": "python", "enabled": True},
        "java": {"name": "Java 后端", "icon": "Coffee", "dir": "java", "enabled": False},
    })
    (kb_root / "python").mkdir()
    (kb_root / "java").mkdir()

    attempted: list[str] = []
    rebuilt: list[str] = []

    def _fake_build(topic, _uid, force_rebuild=False, progress_cb=None, build_if_missing=True):
        attempted.append(topic)
        raise indexer.IndexNotReady("missing")

    monkeypatch.setattr(indexer, "build_topic_index", _fake_build)
    monkeypatch.setattr(indexer, "_schedule_topic_rebuild", lambda topic, _uid: rebuilt.append(topic))

    await indexer.warmup_user_indices("u1")
    assert attempted == ["python"]
    assert rebuilt == ["python"]


@pytest.mark.asyncio
async def test_due_reviews_welcome_back_and_assistant_tools_filter_disabled_topics(monkeypatch, tmp_path):
    _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python 核心", "icon": "Terminal", "dir": "python", "enabled": True},
        "java": {"name": "Java 后端", "icon": "Coffee", "dir": "java", "enabled": False},
    })
    sample_due = [
        {"id": "wp-java", "point": "JVM GC", "topic": "java", "times_seen": 2, "sr": {"ease_factor": 2.1, "repetitions": 0}},
        {"id": "wp-py", "point": "Python GIL", "topic": "python", "times_seen": 1, "sr": {"ease_factor": 2.3, "repetitions": 1}},
    ]
    monkeypatch.setattr(
        "backend.spaced_repetition.get_due_reviews",
        lambda _uid, topic=None: [w for w in sample_due if not topic or w["topic"] == topic],
    )
    monkeypatch.setattr(
        assistant,
        "get_due_reviews",
        lambda _uid, topic=None: [w for w in sample_due if not topic or w["topic"] == topic],
    )
    monkeypatch.setattr(
        assistant,
        "_load_profile",
        lambda _uid: {"stats": {"total_sessions": 2, "score_history": []}},
    )
    monkeypatch.setattr(
        assistant,
        "list_sessions",
        lambda **_kw: {"items": [{"topic": "python", "avg_score": 8, "created_at": "2026-12-01"}]},
    )

    with _authed_client() as client:
        all_due = client.get("/api/profile/due-reviews").json()
        assert [item["topic"] for item in all_due] == ["python"]

        explicit_java = client.get("/api/profile/due-reviews?topic=java").json()
        assert [item["topic"] for item in explicit_java] == ["java"]

    welcome = assistant.generate_welcome_back("u1")
    assert welcome is not None
    assert "1 个知识点" in welcome

    # Tool: get_due_reviews without topic filters disabled; explicit disabled topic keeps items + note
    tool_all = await assistant._execute_tool("get_due_reviews", {}, "u1")
    assert "Python GIL" in tool_all["data"]
    assert "JVM GC" not in tool_all["data"]

    tool_java = await assistant._execute_tool("get_due_reviews", {"topic": "java"}, "u1")
    assert "JVM GC" in tool_java["data"]
    assert "（该领域当前已停用训练）" in tool_java["data"]

    # Tool: query_knowledge_base rejects unknown topic with non-retryable invalid_topic
    bad_kb = await assistant._execute_tool("query_knowledge_base", {"topic": "unknown_topic", "query": "GIL"}, "u1")
    assert bad_kb["ok"] is False
    assert bad_kb["error"] == "invalid_topic"
    assert bad_kb["retryable"] is False


def test_topic_validation_noop_writes_revision_bump_stats_utf8_and_workspace_reskip(monkeypatch, tmp_path):
    kb_root, hf_root, _ = _setup_user_topics(monkeypatch, tmp_path, {
        "python": {"name": "Python", "icon": "Terminal", "dir": "python", "enabled": True},
    })
    py_dir = kb_root / "python"
    py_dir.mkdir()
    (py_dir / "valid.md").write_text("# Python\n正常 UTF-8 内容", encoding="utf-8")
    # Invalid UTF-8 bytes on disk must not crash _compute_topic_stats
    (py_dir / "corrupt.md").write_bytes(b"\xff\xfe\xfa\xfb invalid utf8")
    hf_file = hf_root / "python.md"
    hf_file.write_text("## 高频题", encoding="utf-8")
    import os
    future_ts = (py_dir / "valid.md").stat().st_mtime + 120
    os.utime(hf_file, (future_ts, future_ts))

    monkeypatch.setattr(knowledge_router, "topic_chunk_count", lambda _t, _u: 1)
    stats = knowledge_router._compute_topic_stats(
        "python", {"name": "Python", "icon": "Terminal", "dir": "python", "enabled": True}, "u1",
    )
    assert stats["file_count"] == 2
    assert stats["total_chars"] == len("# Python\n正常 UTF-8 内容")
    assert stats["last_any_update_at"] == stats["last_high_freq_at"]

    # Track save_topics calls and context revision across no-op vs real rename
    save_calls = []
    orig_save = indexer.save_topics
    monkeypatch.setattr(indexer, "save_topics", lambda topics, uid: (save_calls.append(uid), orig_save(topics, uid)))

    rev_before = indexer.topic_context_revision("python", "u1")
    with _authed_client() as client:
        # strict=True on TopicCreateRequest.enabled & max_length=500 on TopicBatchEnabledRequest.keys
        assert client.post("/api/topics", json={"name": "Go", "enabled": "true"}).status_code == 422
        assert client.put("/api/topics/enabled", json={"enabled": True, "keys": [f"k{i}" for i in range(501)]}).status_code == 422

        # No-op PATCH {} and PUT {"enabled": true, "keys": []} avoid disk writes
        assert client.patch("/api/topics/python", json={}).status_code == 200
        assert client.put("/api/topics/enabled", json={"enabled": True, "keys": []}).status_code == 200
        assert save_calls == []
        assert indexer.topic_context_revision("python", "u1") == rev_before

        # Renaming bumps context revision and writes once
        assert client.patch("/api/topics/python", json={"name": "Python 进阶"}).status_code == 200
        assert len(save_calls) == 1
        assert indexer.topic_context_revision("python", "u1") != rev_before

    # Workspace plan regenerates when all tasks in existing plan are skipped
    from backend.storage import database
    old_db_path = database.DB_PATH
    old_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "ws_reskip.db"
    database._local.conn = None
    database.init_all_tables()
    try:
        monkeypatch.setattr(workspace_router, "get_profile", lambda _uid: {"weak_points": [], "topic_mastery": {}})
        first_plan = workspace_router.plan(
            workspace_router.PlanInput(day=date(2026, 12, 6), minutes=30),
            user_id="u1",
        )
        assert len(first_plan["tasks"]) == 1
        for task in first_plan["tasks"]:
            workspace_router.update_task(
                task["id"], workspace_router.TaskInput(status="skipped"), user_id="u1",
            )
        second_plan = workspace_router.plan(
            workspace_router.PlanInput(day=date(2026, 12, 6), minutes=30),
            user_id="u1",
        )
        assert second_plan["id"] != first_plan["id"]
        assert all(t["status"] == "planned" for t in second_plan["tasks"])
    finally:
        if getattr(database._local, "conn", None) is not None:
            database._local.conn.close()
        database.DB_PATH = old_db_path
        database._local.conn = old_conn
