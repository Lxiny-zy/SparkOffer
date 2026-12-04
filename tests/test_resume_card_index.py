"""Resume-anchored knowledge index (知识卡片·聚合模式)."""
import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import knowledge_training as kt
from backend import resume_card_index as rci
from backend import resume_index_jobs
from backend.auth import get_current_user
from backend.knowledge_training import KnowledgeSection
from backend.routers import knowledge_training as router_mod
from backend.storage import database
from backend.storage import knowledge_cards as cards_store
from backend.storage import resume_card_index as index_store

USER = "resume-user"
TOPICS = {
    "redis": {"dir": "redis", "name": "Redis"},
    "python": {"dir": "python", "name": "Python"},
}


def _long(text: str) -> str:
    return (text + "。") * 12


ANALYSIS = {
    "candidate_summary": "后端工程师，做过高并发排行榜。",
    "target_roles": ["后端开发"],
    "anchors": [
        {
            "title": "排行榜服务",
            "kind": "project",
            "evidence": "使用 Redis ZSet 实现实时排行榜",
            "points": [
                {"name": "Redis ZSet 跳表", "priority": "high", "why": "简历亮点",
                 "keywords": ["ZSet", "跳表", "skiplist"]},
                {"name": "缓存一致性", "priority": "medium", "why": "缓存必问",
                 "keywords": ["缓存一致性", "延迟双删"]},
                {"name": "Kafka 消费语义", "priority": "low", "why": "消息队列",
                 "keywords": ["Kafka", "exactly once"]},
            ],
        },
        {
            "title": "Python 工具链",
            "kind": "skill",
            "evidence": "熟悉 Python 并发",
            "points": [
                {"name": "GIL 与多线程", "priority": "weird", "why": "并发基础",
                 "keywords": ["GIL", "多线程"]},
                # duplicate point name under another anchor is dropped
                {"name": "Redis ZSet 跳表", "priority": "high", "why": "dup", "keywords": []},
            ],
        },
    ],
}


@pytest.fixture
def isolated_db(tmp_path):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "resume-index.db"
    database._local.conn = None
    database.init_all_tables()
    try:
        yield
    finally:
        temp_conn = getattr(database._local, "conn", None)
        if temp_conn is not None:
            temp_conn.close()
        database.DB_PATH = original_path
        database._local.conn = original_conn


@pytest.fixture
def knowledge(monkeypatch, tmp_path):
    monkeypatch.setattr(kt.settings, "base_dir", tmp_path)
    monkeypatch.setattr(kt, "load_topics", lambda _uid: TOPICS)
    monkeypatch.setattr(rci, "load_topics", lambda _uid: TOPICS)
    root = tmp_path / "data" / "users" / USER / "knowledge"
    (root / "redis").mkdir(parents=True)
    (root / "python").mkdir(parents=True)
    (root / "redis" / "README.md").write_text(
        f"## ZSet 与跳表\n\n{_long('Redis 的 ZSet 底层使用跳表 skiplist 和哈希表，范围查询复杂度为 O(logN)')}\n\n"
        f"## 缓存一致性\n\n{_long('缓存一致性常用 Cache Aside 与延迟双删策略，先更新数据库再删除缓存')}\n",
        encoding="utf-8",
    )
    (root / "python" / "README.md").write_text(
        f"## GIL\n\n{_long('GIL 是 CPython 的全局解释器锁，限制多线程同时执行字节码，IO 密集任务仍可受益')}\n",
        encoding="utf-8",
    )
    resume_dir = tmp_path / "data" / "users" / USER / "resume"
    resume_dir.mkdir(parents=True)
    (resume_dir / "cv.pdf").write_bytes(b"%PDF-1.4 fake")
    return tmp_path


# ── analysis normalization ─────────────────────────────────────────────────


def test_normalize_analysis_assigns_stable_ids_and_drops_duplicates():
    first = rci.normalize_analysis(json.dumps(ANALYSIS, ensure_ascii=False))
    second = rci.normalize_analysis("```json\n" + json.dumps(ANALYSIS, ensure_ascii=False) + "\n```")

    assert [a["id"] for a in first["anchors"]] == [a["id"] for a in second["anchors"]]
    names = [p["name"] for a in first["anchors"] for p in a["points"]]
    assert names.count("Redis ZSet 跳表") == 1
    gil = first["anchors"][1]["points"][0]
    assert gil["priority"] == "medium"  # unknown priority normalized


def test_rebuild_inherits_point_id_for_unique_small_wording_change():
    old = rci.normalize_analysis(json.dumps({
        "anchors": [{"title": "支付服务", "points": [{
            "name": "Redis 缓存击穿防护机制", "keywords": ["Redis", "缓存击穿", "互斥锁"],
        }]}],
    }, ensure_ascii=False))
    new = rci.normalize_analysis(json.dumps({
        "anchors": [{"title": "支付服务", "points": [{
            "name": "Redis 缓存击穿防护策略", "keywords": ["Redis", "缓存击穿", "互斥锁"],
        }]}],
    }, ensure_ascii=False))
    old_id = old["anchors"][0]["points"][0]["id"]
    assert new["anchors"][0]["points"][0]["id"] != old_id

    inherited = rci.inherit_point_ids(new, old)
    assert inherited["anchors"][0]["points"][0]["id"] == old_id


def test_rebuild_does_not_inherit_point_id_for_ambiguous_or_different_anchor():
    old = rci.normalize_analysis(json.dumps({
        "anchors": [{"title": "payments", "points": [
            {"name": "Redis cache eviction policy A", "keywords": ["Redis", "eviction"]},
            {"name": "Redis cache eviction policy B", "keywords": ["Redis", "eviction"]},
        ]}],
    }, ensure_ascii=False))
    new = rci.normalize_analysis(json.dumps({
        "anchors": [{"title": "payments", "points": [
            {"name": "Redis cache eviction policy X", "keywords": ["Redis", "eviction"]},
        ]}],
    }, ensure_ascii=False))
    new_id = new["anchors"][0]["points"][0]["id"]

    assert rci.inherit_point_ids(new, old)["anchors"][0]["points"][0]["id"] == new_id

    changed_anchor = rci.normalize_analysis(json.dumps({
        "anchors": [{"title": "new payments", "points": [
            {"name": "Redis 缓存击穿防护策略", "keywords": ["Redis", "缓存击穿", "互斥锁"]},
        ]}],
    }, ensure_ascii=False))
    changed_id = changed_anchor["anchors"][0]["points"][0]["id"]
    assert rci.inherit_point_ids(changed_anchor, old)["anchors"][0]["points"][0]["id"] == changed_id


def test_normalize_analysis_rejects_output_without_points():
    with pytest.raises(rci.ResumeIndexError):
        rci.normalize_analysis('{"anchors": [{"title": "x", "points": []}]}')
    with pytest.raises(rci.ResumeIndexError):
        rci.normalize_analysis("not json at all")


# ── recall / verification / assembly ───────────────────────────────────────


def _sections():
    return [
        KnowledgeSection("README.md", "ZSet 与跳表", _long("ZSet 底层是 skiplist 跳表"), topic="redis"),
        KnowledgeSection("README.md", "缓存一致性", _long("延迟双删 与 Cache Aside"), topic="redis"),
        KnowledgeSection("README.md", "GIL", _long("GIL 限制多线程"), topic="python"),
        KnowledgeSection("notes.md", "杂项", _long("这里只提了一句 ZSet"), topic="redis"),
    ]


def test_rank_candidates_prefers_header_matches_and_skips_unrelated():
    analysis = rci.normalize_analysis(json.dumps(ANALYSIS, ensure_ascii=False))
    ranked = rci.rank_candidates(analysis["anchors"], _sections(), {"redis": "Redis", "python": "Python"})
    zset_id = analysis["anchors"][0]["points"][0]["id"]
    kafka_id = analysis["anchors"][0]["points"][2]["id"]

    assert ranked[zset_id][0][0] == 0  # header hit outranks a passing body mention
    assert ranked[kafka_id] == []      # knowledge-base gap


def test_parse_verification_only_accepts_the_points_own_candidates():
    candidates = {"p1": [(0, 9.0), (3, 2.5)], "p2": [(2, 6.0)]}
    raw = json.dumps([
        {"point_id": "p1", "section_ids": ["s3", "s2", "s99", "s3"]},
        {"point_id": "ghost", "section_ids": ["s0"]},
    ])
    assert rci.parse_verification(raw, candidates) == {"p1": [3]}


def test_assemble_index_marks_methods_and_gaps():
    analysis = rci.normalize_analysis(json.dumps(ANALYSIS, ensure_ascii=False))
    sections = _sections()
    names = {"redis": "Redis", "python": "Python"}
    candidates = rci.rank_candidates(analysis["anchors"], sections, names)
    zset_id = analysis["anchors"][0]["points"][0]["id"]
    resume = rci.ResumeSource("cv.pdf", "abc", "text")

    index = rci.assemble_index(
        analysis, sections=sections, names=names, candidates=candidates,
        verified={zset_id: [0]}, resume=resume, warnings=[],
    )
    points = {p["id"]: p for _, p in rci.iter_points(index)}
    assert points[zset_id]["binding_method"] == "verified"
    assert [b["header_path"] for b in points[zset_id]["bindings"]] == ["ZSet 与跳表"]
    assert points[zset_id]["bindings"][0]["section_id"] == sections[0].section_id
    kafka = next(p for p in points.values() if p["name"] == "Kafka 消费语义")
    assert kafka["bindings"] == [] and kafka["binding_method"] == "none"
    assert index["stats"]["gap_points"] >= 1
    assert index["binding_method"] in {"mixed", "verified"}
    assert set(index["stats"]["topics"]) <= {"redis", "python"}


def test_duplicate_heading_bindings_resolve_by_section_id_and_legacy_only_when_unique(monkeypatch):
    duplicate_a = KnowledgeSection(
        "README.md", "Redis 缓存", _long("Cache Aside 先更新数据库再删除缓存，避免缓存长期保留旧值"), topic="redis",
    )
    duplicate_b = KnowledgeSection(
        "README.md", "Redis 缓存", _long("Write Through 由缓存层同步写入数据库，适合一致性要求明确的场景"), topic="redis",
    )
    unique = KnowledgeSection(
        "other.md", "Redis 持久化", _long("AOF 追加写命令日志，重放日志可以恢复 Redis 数据"), topic="redis",
    )
    monkeypatch.setattr(rci, "collect_all_sections", lambda _uid, _topics: [duplicate_a, duplicate_b, unique])

    def pick(pid, title, binding):
        return rci.PointPick(
            anchor={"id": f"a-{pid}", "title": title},
            point={"id": pid, "name": title, "priority": "high"},
            bindings=[binding],
        )

    exact_a = {
        "topic": "redis", "filename": "README.md", "header_path": "Redis 缓存",
        "section_id": duplicate_a.section_id,
    }
    exact_b = {**exact_a, "section_id": duplicate_b.section_id}
    legacy_duplicate = {"topic": "redis", "filename": "README.md", "header_path": "Redis 缓存"}
    legacy_unique = {"topic": "redis", "filename": "other.md", "header_path": "Redis 持久化"}
    picks = [
        pick("p-a", "A", exact_a),
        pick("p-b", "B", exact_b),
        pick("p-ambiguous", "Ambiguous", legacy_duplicate),
        pick("p-legacy", "Legacy unique", legacy_unique),
    ]
    index = {"anchors": [{"id": "a", "title": "A", "points": [
        {"id": f"p{i}", "bindings": [binding]}
        for i, binding in enumerate([exact_a, exact_b, legacy_duplicate, legacy_unique])
    ]}]}
    live_keys = rci.live_section_keys(USER, index)
    assert ("redis", "README.md", "Redis 缓存") not in live_keys
    assert ("redis", "other.md", "Redis 持久化") in live_keys
    assert rci._binding_is_live(legacy_duplicate, live_keys) is False
    assert rci._binding_is_live(legacy_unique, live_keys) is True

    prepared, ambiguous = rci.prepare_index_for_live_sections(index, [duplicate_a, duplicate_b, unique])
    assert ambiguous == 1
    prepared_bindings = [point["bindings"][0] for point in prepared["anchors"][0]["points"]]
    assert prepared_bindings[0]["section_id"] == duplicate_a.section_id
    assert prepared_bindings[1]["section_id"] == duplicate_b.section_id
    assert "section_id" not in prepared_bindings[2]
    assert prepared_bindings[3]["section_id"] == unique.section_id

    sections, owner = rci.resolve_batch_sections(USER, picks)
    assert {section.section_id for section in sections} == {
        duplicate_a.section_id, duplicate_b.section_id, unique.section_id,
    }
    assert set(owner) == {
        rci.section_key(duplicate_a), rci.section_key(duplicate_b), rci.section_key(unique),
    }
    cards = [
        {"topic": "redis", "source_refs": [{
            "filename": section.filename, "header_path": section.header_path,
            "section_id": section.section_id,
        }]}
        for section in (duplicate_a, duplicate_b)
    ]
    linked = rci.attach_resume_links(cards, owner)
    assert [card["resume_link"]["point_id"] for card in linked] == ["p-a", "p-b"]


def test_card_coverage_keeps_new_section_ids_and_legacy_paths(isolated_db):
    duplicate_sections = [
        KnowledgeSection("README.md", "Redis 缓存", _long("Cache Aside 更新数据库后删除缓存"), topic="redis"),
        KnowledgeSection("README.md", "Redis 缓存", _long("Write Through 同步写库保持缓存一致"), topic="redis"),
    ]
    cards_store.upsert_cards(USER, "redis", "understand", [
        {
            "id": "new-a", "topic": "redis", "title": "A", "source_refs": [{
                "filename": "README.md", "header_path": "Redis 缓存", "section_id": duplicate_sections[0].section_id,
            }],
        },
        {
            "id": "new-b", "topic": "redis", "title": "B", "source_refs": [{
                "filename": "README.md", "header_path": "Redis 缓存", "section_id": duplicate_sections[1].section_id,
            }],
        },
        {
            "id": "legacy", "topic": "redis", "title": "Legacy", "source_refs": [{
                "filename": "README.md", "header_path": "Redis 缓存",
            }],
        },
    ])

    assert cards_store.covered_section_keys(USER, "redis") == {
        ("README.md", "Redis 缓存", duplicate_sections[0].section_id),
        ("README.md", "Redis 缓存", duplicate_sections[1].section_id),
        ("README.md", "Redis 缓存"),
    }
    assert cards_store.covered_section_keys_all(USER) == {
        ("redis", "README.md", "Redis 缓存", duplicate_sections[0].section_id),
        ("redis", "README.md", "Redis 缓存", duplicate_sections[1].section_id),
        ("redis", "README.md", "Redis 缓存"),
    }
    assert rci.normalize_coverage_keys(cards_store.covered_section_keys_all(USER), duplicate_sections) == {
        rci.section_key(duplicate_sections[0]), rci.section_key(duplicate_sections[1]),
    }
    assert rci.normalize_coverage_keys(
        {("redis", "README.md", "Redis 缓存")}, duplicate_sections,
    ) == set()  # a legacy card cannot be assigned to either repeated section
    assert rci.normalize_coverage_keys(
        {("redis", "other.md", "唯一章节")},
        [KnowledgeSection("other.md", "唯一章节", _long("这是一个唯一的 Redis 原理章节"), topic="redis")],
    ) == {rci.section_key(KnowledgeSection(
        "other.md", "唯一章节", _long("这是一个唯一的 Redis 原理章节"), topic="redis",
    ))}


def test_plan_batch_walks_least_covered_points_first():
    index = {"anchors": [{
        "id": "a1", "title": "A", "points": [
            {"id": "p-hi", "name": "hi", "priority": "high",
             "bindings": [{"topic": "t", "filename": "f", "header_path": "h1"}]},
            {"id": "p-lo", "name": "lo", "priority": "low",
             "bindings": [{"topic": "t", "filename": "f", "header_path": "h2"}]},
            {"id": "p-gap", "name": "gap", "priority": "high", "bindings": []},
        ],
    }]}
    picks, _ = rci.plan_batch(index, count=1, point_stats={"p-hi": {"cards": 3}}, covered=set(), seed="s")
    assert [p.point["id"] for p in picks][0] == "p-lo"
    assert all(p.point["id"] != "p-gap" for p in picks)

    only, _ = rci.plan_batch(index, count=5, point_stats={}, covered=set(), point_id="p-hi", seed="s")
    assert [p.point["id"] for p in only] == ["p-hi"]


def test_plan_batch_filters_dead_bindings_before_spending_budget():
    index = {"anchors": [{
        "id": "a1", "title": "A", "points": [
            {"id": "dead-1", "name": "dead one", "priority": "high", "bindings": [
                {"topic": "t", "filename": "gone.md", "header_path": "gone"},
            ]},
            {"id": "dead-2", "name": "dead two", "priority": "high", "bindings": [
                {"topic": "t", "filename": "gone2.md", "header_path": "gone"},
            ]},
            {"id": "live", "name": "live", "priority": "low", "bindings": [
                {"topic": "t", "filename": "live.md", "header_path": "live"},
            ]},
        ],
    }]}

    picks, _ = rci.plan_batch(
        index, count=1, point_stats={}, covered=set(), seed="s",
        live_section_keys={("t", "live.md", "live")},
    )

    assert [pick.point["id"] for pick in picks] == ["live"]
    assert picks[0].bindings == [{"topic": "t", "filename": "live.md", "header_path": "live"}]


def test_knowledge_signature_ignores_automatic_training_notes(knowledge):
    root = knowledge / "data" / "users" / USER / "knowledge" / "redis"
    automatic = root / "自动沉淀.md"
    high_freq = knowledge / "data" / "users" / USER / "high_freq" / "redis.md"
    high_freq.parent.mkdir(parents=True, exist_ok=True)
    automatic.write_text("generated note one", encoding="utf-8")
    high_freq.write_text("generated question one", encoding="utf-8")
    before = rci.knowledge_signature(USER)

    automatic.write_text("generated note two with a different length", encoding="utf-8")
    high_freq.write_text("generated question two", encoding="utf-8")
    assert rci.knowledge_signature(USER) == before

    curated = root / "README.md"
    curated.write_text(curated.read_text(encoding="utf-8") + "\n## 用户维护的新知识\n" + _long("新的 Redis 知识原理"), encoding="utf-8")
    assert rci.knowledge_signature(USER) != before


# ── persistence ────────────────────────────────────────────────────────────


def test_resume_card_links_existing_scattered_card_without_losing_review(isolated_db):
    card = {
        "id": "kt-1", "topic": "redis", "title": "ZSet", "knowledge": "- k", "example": "e",
        "question": "q", "answer": "a", "tags": [], "source_refs": [{"filename": "f", "header_path": "h"}],
    }
    cards_store.upsert_cards(USER, "redis", "understand", [card])
    cards_store.record_review(user_id=USER, card_id="kt-1", familiarity="known")

    link = {"anchor_id": "a1", "anchor_title": "A", "point_id": "p1", "point_name": "P", "priority": "high"}
    stored = cards_store.upsert_cards(USER, "", "understand", [{**card, "title": "changed", "resume_link": link}])

    assert stored[0]["title"] == "ZSet"
    assert stored[0]["familiarity"] == "known"
    assert stored[0]["resume_link"]["point_id"] == "p1"
    assert cards_store.resume_point_stats(USER)["p1"]["known"] == 1
    assert cards_store.list_cards(user_id=USER, origin="resume")["total"] == 1


def test_failed_rebuild_keeps_previous_index(isolated_db):
    index_store.mark_build_started(USER)
    index_store.save_index(USER, index={"anchors": []}, resume_sha256="s", resume_filename="cv.pdf", kb_signature="k")
    index_store.mark_build_started(USER)
    index_store.mark_build_failed(USER, "boom")

    row = index_store.get_index_row(USER)
    assert row["build_status"] == "failed"
    assert row["index"] == {"anchors": []}


def test_orphaned_building_row_is_reported_interrupted(isolated_db):
    index_store.mark_build_started(USER)
    row = resume_index_jobs.reconcile_status(USER, index_store.get_index_row(USER))
    assert row["build_status"] == "failed"
    assert row["build_error"] == resume_index_jobs.INTERRUPTED_MESSAGE


# ── end to end ─────────────────────────────────────────────────────────────


def _fake_llm(monkeypatch, responses):
    calls = []

    async def fake(messages, emit, label):
        calls.append(label)
        await emit(label)
        return responses[len(calls) - 1](messages)

    monkeypatch.setattr(rci, "_llm_text", fake)
    return calls


def _verify_all(messages):
    payload = messages[1]["content"].split("知识点及其候选章节 id：", 1)[1].split("候选章节目录", 1)[0]
    points = json.loads(payload)
    return json.dumps([{"point_id": p["point_id"], "section_ids": p["candidates"][:1]} for p in points])


def test_build_job_persists_index_and_reports_gaps(isolated_db, knowledge, monkeypatch):
    monkeypatch.setattr(rci, "extract_resume_text", lambda uid: rci.ResumeSource("cv.pdf", "sha-1", "简历全文"))
    calls = _fake_llm(monkeypatch, [lambda m: json.dumps(ANALYSIS, ensure_ascii=False), _verify_all])

    async def run():
        job = await resume_index_jobs.start_build(USER)
        return [event async for event in job.follow()]

    events = asyncio.run(run())

    assert events[-1]["type"] == "complete", events
    assert calls == ["正在深度分析简历", "正在校验知识绑定"]
    row = index_store.get_index_row(USER)
    assert row["build_status"] == "succeeded" and row["resume_sha256"] == "sha-1"
    stats = row["index"]["stats"]
    assert stats["points"] == 4 and stats["gap_points"] == 1  # Kafka is not in the KB
    assert row["index"]["binding_method"] == "verified"


def test_build_failure_is_recorded_with_user_message(isolated_db, knowledge, monkeypatch):
    def scanned(uid):
        raise rci.ResumeIndexError("简历 PDF 没有可提取的文字（可能是扫描件），请上传文字版 PDF")

    monkeypatch.setattr(rci, "extract_resume_text", scanned)

    async def run():
        job = await resume_index_jobs.start_build(USER)
        return [event async for event in job.follow()]

    events = asyncio.run(run())
    assert events[-1] == {"type": "error", "message": "简历 PDF 没有可提取的文字（可能是扫描件），请上传文字版 PDF"}
    assert index_store.get_index_row(USER)["build_status"] == "failed"


def _sse_events(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def test_resume_cards_endpoint_generates_linked_cards(isolated_db, knowledge, monkeypatch):
    monkeypatch.setattr(rci, "extract_resume_text", lambda uid: rci.ResumeSource("cv.pdf", "sha-1", "简历全文"))
    _fake_llm(monkeypatch, [lambda m: json.dumps(ANALYSIS, ensure_ascii=False), _verify_all])

    async def build():
        job = await resume_index_jobs.start_build(USER)
        return [event async for event in job.follow()]

    asyncio.run(build())
    seen = {}

    async def fake_stream(messages, progress_prefix=""):
        prompt = messages[1]["content"]
        seen["prompt"] = prompt
        sections = json.loads(prompt.rsplit("知识库片段：", 1)[1])
        cards = [{
            "title": f"{s['header_path']} 的原理与边界",
            "knowledge": "- 第一条完整知识要点，说明机制。\n- 第二条完整知识要点，说明场景。\n- 第三条完整知识要点，说明边界。",
            "example": "`ZADD rank 100 alice` 写入排行榜",
            "question": f"你在排行榜服务里为什么用到 {s['header_path']}？",
            "answer": "**结论**：它在原理上保证了有序与一致。**机制**：底层结构维护索引，复杂度 O(logN)，并发下按策略处理。**易错点**：边界场景下需要注意缓存与数据库的先后顺序，否则出现脏数据。",
            "tags": ["Redis"],
            "source_index": s["index"],
            "source_refs": [{"filename": s["filename"], "header_path": s["header_path"]}],
        } for s in sections]
        yield ("result", json.dumps(cards, ensure_ascii=False))

    monkeypatch.setattr(router_mod, "stream_llm_sse", fake_stream)
    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[get_current_user] = lambda: USER
    client = TestClient(app)

    state = client.get("/api/knowledge-training/resume-index").json()
    assert state["build"]["status"] == "succeeded"
    assert state["resume"] == {"filename": "cv.pdf"}

    collect = rci.collect_all_sections
    live_reads = []

    def counted_collect(uid, topics=None):
        live_reads.append((uid, topics))
        return collect(uid, topics)

    monkeypatch.setattr(rci, "collect_all_sections", counted_collect)
    response = client.post("/api/knowledge-training/resume-cards", json={"count": 3, "depth": "understand"})
    events = _sse_events(response)
    complete = next(e for e in events if e["type"] == "complete")["data"]

    assert "resume_link" in seen["prompt"] and "排行榜服务" in seen["prompt"]
    assert complete["total"] >= 2
    assert {c["topic"] for c in complete["cards"]} == {"redis", "python"}
    assert all(c["resume_link"]["point_id"] for c in complete["cards"])
    assert len(live_reads) == 1  # same snapshot was used for filtering and resolution

    after = client.get("/api/knowledge-training/resume-index").json()
    assert after["index"]["card_totals"]["cards"] == complete["total"]
    saved = client.get("/api/knowledge-training/cards/saved?origin=resume").json()
    assert saved["total"] == complete["total"]
    assert client.get("/api/knowledge-training/cards/saved?origin=bogus").status_code == 400


# ── gap supplement ─────────────────────────────────────────────────────────


def _note(title: str) -> str:
    return (
        f"## 核心概念\n\n{_long(title + ' 的核心概念是消息投递语义，至少一次、至多一次与恰好一次的区别在于重试与去重')}\n\n"
        f"## 原理与机制\n\n{_long(title + ' 依赖幂等生产者与事务协调器实现，消费端需要配合提交位点')}\n"
    )


def test_parse_gap_notes_rejects_unknown_ids_and_thin_notes():
    raw = (
        f'<note id="p-0123456789">\n# 多余标题\n{_note("Kafka")}</note>'
        '<note id="p-aaaaaaaaaa">## 只有一节\n太短</note>'
        f'<note id="p-ffffffffff">{_note("Ghost")}</note>'
    )
    notes = rci.parse_gap_notes(raw, {"p-0123456789", "p-aaaaaaaaaa"})
    assert list(notes) == ["p-0123456789"]
    assert not notes["p-0123456789"].startswith("#  多余") and "# 多余标题" not in notes["p-0123456789"]


@pytest.fixture
def real_topics(knowledge, monkeypatch):
    """Use the real topics.json so a newly created supplement topic is visible."""
    from backend import indexer

    topics_path = knowledge / "data" / "users" / USER / "topics.json"
    topics_path.write_text(json.dumps(TOPICS, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(kt, "load_topics", indexer.load_topics)
    monkeypatch.setattr(rci, "load_topics", indexer.load_topics)
    scheduled = []
    import backend.embedding_tasks as embedding_tasks
    monkeypatch.setattr(embedding_tasks, "schedule_index_rebuild",
                        lambda topic, user_id, **kw: scheduled.append(topic) or "task")
    return scheduled


def test_supplement_writes_notes_binds_gaps_and_feeds_cards(isolated_db, real_topics, monkeypatch, knowledge):
    monkeypatch.setattr(rci, "extract_resume_text", lambda uid: rci.ResumeSource("cv.pdf", "sha-1", "简历全文"))

    def notes_for_gaps(messages):
        payload = json.loads(messages[1]["content"].split("知识点列表：", 1)[1])
        return "".join(f'<note id="{p["id"]}">{_note(p["name"])}</note>' for p in payload)

    calls = _fake_llm(monkeypatch, [
        lambda m: json.dumps(ANALYSIS, ensure_ascii=False), _verify_all, notes_for_gaps,
    ])

    async def run(start):
        job = await start()
        return [event async for event in job.follow()]

    asyncio.run(run(lambda: resume_index_jobs.start_build(USER)))
    assert index_store.get_index_row(USER)["index"]["stats"]["gap_points"] == 1

    events = asyncio.run(run(lambda: resume_index_jobs.start_supplement(USER, None)))
    complete = events[-1]
    assert complete["type"] == "complete", events
    assert calls[-1] == "正在补写知识笔记"
    assert len(complete["data"]["written"]) == 1 and complete["data"]["failed"] == []
    assert real_topics == [rci.SUPPLEMENT_TOPIC_KEY]

    row = index_store.get_index_row(USER)
    kafka = next(p for _, p in rci.iter_points(row["index"]) if p["name"] == "Kafka 消费语义")
    assert kafka["binding_method"] == "ai_supplement"
    assert {b["topic"] for b in kafka["bindings"]} == {rci.SUPPLEMENT_TOPIC_KEY}
    assert row["index"]["stats"]["gap_points"] == 0
    assert row["kb_signature"] == rci.knowledge_signature(USER)  # own writes don't read as stale
    note_file = knowledge / "data" / "users" / USER / "knowledge" / rci.SUPPLEMENT_TOPIC_KEY / f"{kafka['id']}.md"
    assert note_file.read_text(encoding="utf-8").startswith("# Kafka 消费语义")

    # The supplemented point can now be carded, and the card is flagged as AI-sourced.
    picks, _ = rci.plan_batch(row["index"], count=3, point_stats={}, covered=set(), point_id=kafka["id"], seed="s")
    sections, owner = rci.resolve_batch_sections(USER, picks)
    assert sections and all(s.topic == rci.SUPPLEMENT_TOPIC_KEY for s in sections)
    assert rci.resume_link_for(picks[0])["ai_supplement"] is True


def test_supplement_endpoint_rejects_when_no_gaps(isolated_db, knowledge):
    index_store.mark_build_started(USER)
    index_store.save_index(USER, index={"anchors": [{"id": "a", "title": "A", "points": [
        {"id": "p-1", "name": "x", "priority": "high",
         "bindings": [{"topic": "redis", "filename": "f", "header_path": "h"}]}]}]},
        resume_sha256="s", resume_filename="cv.pdf", kb_signature="k")
    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[get_current_user] = lambda: USER
    response = TestClient(app).post("/api/knowledge-training/resume-index/supplement", json={})
    assert response.status_code == 400
    assert "缺口" in response.json()["detail"]


def test_resume_cards_without_index_fails_cleanly(isolated_db, knowledge):
    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[get_current_user] = lambda: USER
    events = _sse_events(TestClient(app).post("/api/knowledge-training/resume-cards", json={}))
    assert events[0]["type"] == "error"
    assert events[-1]["terminal"] == "error"


def test_resume_cards_distinguishes_never_bound_from_stale_bindings(isolated_db, knowledge):
    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[get_current_user] = lambda: USER
    client = TestClient(app)

    def save(bindings):
        index_store.mark_build_started(USER)
        index_store.save_index(
            USER,
            index={"anchors": [{"id": "a1", "title": "A", "points": [{
                "id": "p1", "name": "point", "priority": "high", "bindings": bindings,
            }]}]},
            resume_sha256="sha", resume_filename="cv.pdf", kb_signature="kb",
        )

    save([])
    never_bound = _sse_events(client.post("/api/knowledge-training/resume-cards", json={"count": 1}))
    never_bound_error = next(event for event in never_bound if event["type"] == "error")
    assert "还没有对应的知识库内容" in never_bound_error["message"]

    save([{"topic": "redis", "filename": "deleted.md", "header_path": "gone"}])
    stale = _sse_events(client.post("/api/knowledge-training/resume-cards", json={"count": 1}))
    stale_error = next(event for event in stale if event["type"] == "error")
    assert "已变化或无法唯一识别" in stale_error["message"]


def test_extract_resume_text_caps_pages_and_char_expansion(knowledge, monkeypatch):
    import pypdf

    extracted_pages = []

    class FakePage:
        def __init__(self, idx: int):
            self.idx = idx

        def extract_text(self):
            extracted_pages.append(self.idx)
            return f"Page-{self.idx} " + ("简历项目技术内容" * 4000)

    class FakeReader:
        is_encrypted = False

        def __init__(self, _path):
            self.pages = [FakePage(i) for i in range(120)]

    monkeypatch.setattr(pypdf, "PdfReader", FakeReader)
    source = rci.extract_resume_text(USER)

    assert len(source.text) <= rci.MAX_RESUME_CHARS
    # Stops well before 120 pages once cumulative chars hit MAX_RESUME_CHARS * 2
    assert len(extracted_pages) <= rci.MAX_RESUME_PAGES
    assert len(extracted_pages) < 10

    # Also verify page cap when each page is short
    extracted_pages.clear()

    class ShortPage:
        def __init__(self, idx: int):
            self.idx = idx

        def extract_text(self):
            extracted_pages.append(self.idx)
            return f"第 {self.idx} 页后端工程简历内容。"

    class ManyShortPagesReader:
        is_encrypted = False

        def __init__(self, _path):
            self.pages = [ShortPage(i) for i in range(65)]

    monkeypatch.setattr(pypdf, "PdfReader", ManyShortPagesReader)
    short_source = rci.extract_resume_text(USER)
    assert len(extracted_pages) == rci.MAX_RESUME_PAGES
    assert f"第 {rci.MAX_RESUME_PAGES} 页" not in short_source.text


def test_score_section_enforces_word_boundaries_for_short_ascii_terms():
    point = {"name": "IO 多路复用", "keywords": ["IO", "go"]}
    false_positive = KnowledgeSection(
        "session.md",
        "Session Management",
        "HTTP session validation in function call and category lookup.",
        topic="web",
    )
    true_positive = KnowledgeSection(
        "net.md",
        "网络并发",
        "Linux下使用IO多路复用与Go协程处理高并发连接。",
        topic="net",
    )

    assert rci.score_section(point, false_positive, "Web") == 0.0
    assert rci.score_section(point, true_positive, "Network") >= 2.0


def test_parse_verification_distinguishes_explicit_empty_from_format_drift():
    candidates = {
        "p_valid": [(0, 6.0), (1, 5.0)],
        "p_empty": [(0, 6.0)],
        "p_drift_list": [(1, 6.0)],
        "p_non_list": [(1, 6.0)],
    }
    raw = json.dumps([
        {"point_id": "p_valid", "section_ids": [" S1 ", "S0"]},
        {"point_id": "p_empty", "section_ids": []},
        {"point_id": "p_drift_list", "section_ids": ["section-1", 1, "s99"]},
        {"point_id": "p_non_list", "section_ids": "s1"},
    ])
    verified = rci.parse_verification(raw, candidates)

    assert verified == {
        "p_valid": [1, 0],
        "p_empty": [],
    }
    assert "p_drift_list" not in verified
    assert "p_non_list" not in verified


def test_select_gap_points_and_supplement_recover_deleted_source_files(
    isolated_db, real_topics, monkeypatch, knowledge,
):
    monkeypatch.setattr(rci, "extract_resume_text", lambda uid: rci.ResumeSource("cv.pdf", "sha-1", "简历全文"))

    def notes_for_gaps(messages):
        payload = json.loads(messages[1]["content"].split("知识点列表：", 1)[1])
        return "".join(f'<note id="{p["id"]}">{_note(p["name"])}</note>' for p in payload)

    _fake_llm(monkeypatch, [
        lambda m: json.dumps(ANALYSIS, ensure_ascii=False),
        _verify_all,
        notes_for_gaps,
    ])

    async def run(start):
        job = await start()
        return [event async for event in job.follow()]

    asyncio.run(run(lambda: resume_index_jobs.start_build(USER)))
    row = index_store.get_index_row(USER)
    gil = next(p for _, p in rci.iter_points(row["index"]) if p["name"] == "GIL 与多线程")
    assert gil["bindings"]

    # Delete python/README.md so GIL's bound file no longer exists on disk.
    (knowledge / "data" / "users" / USER / "knowledge" / "python" / "README.md").unlink()

    live_keys = rci.live_section_keys(USER, row["index"])
    gap_ids = {p["id"] for _, p in rci.select_gap_points(row["index"], live_keys=live_keys)}
    assert gil["id"] in gap_ids
    # Tuple (topic, filename) form is also accepted by select_gap_points.
    pair_gaps = {
        p["id"]
        for _, p in rci.select_gap_points(
            row["index"], live_keys={("redis", "README.md")},
        )
    }
    assert gil["id"] in pair_gaps

    # Supplementing specifically GIL cleans stale bindings and writes resume_gaps note.
    events = asyncio.run(run(lambda: resume_index_jobs.start_supplement(USER, [gil["id"]])))
    assert events[-1]["type"] == "complete", events

    updated = index_store.get_index_row(USER)["index"]
    updated_gil = next(p for _, p in rci.iter_points(updated) if p["id"] == gil["id"])
    assert updated_gil["binding_method"] == "ai_supplement"
    assert all(b["topic"] == rci.SUPPLEMENT_TOPIC_KEY for b in updated_gil["bindings"])

    picks, _ = rci.plan_batch(updated, count=2, point_stats={}, covered=set(), point_id=gil["id"], seed="s")
    sections, _ = rci.resolve_batch_sections(USER, picks)
    assert sections and sections[0].topic == rci.SUPPLEMENT_TOPIC_KEY
