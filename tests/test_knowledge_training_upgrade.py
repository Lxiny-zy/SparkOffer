"""Regression tests for 3-mode knowledge training differentiation, follow-up Q&A, and card deletion."""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import knowledge_training as kt
from backend.auth import get_current_user
from backend.prompts.knowledge_training import (
    KNOWLEDGE_CARD_FOLLOWUP_SYSTEM,
    KNOWLEDGE_TRAINING_SYSTEM,
    build_card_followup_prompt,
    build_knowledge_training_prompt,
)
from backend.prompts.resume_card_index import build_resume_card_prompt
from backend.routers import knowledge_training as kt_router
from backend.storage import knowledge_cards as cards_store


def _make_section(header: str = "Docker > tmpfs", body: str = "") -> kt.KnowledgeSection:
    content = body or (
        "Docker tmpfs 把临时文件系统挂载在宿主机内存中，绕过 overlayfs 写层，容器停止后数据清空。"
        "使用 --mount type=tmpfs,target=/app/cache,tmpfs-size=100m 可以限制大小，避免大文件吃光内存。" * 3
    )
    return kt.KnowledgeSection(filename="docker.md", header_path=header, content=content)


def test_prompts_are_distinct_and_enforce_plain_language():
    sections_json = json.dumps([{"index": 1, "filename": "docker.md", "header_path": "Docker > tmpfs", "content": "tmpfs"}])
    basic = build_knowledge_training_prompt("Docker", "basic", sections_json, 3)
    understand = build_knowledge_training_prompt("Docker", "understand", sections_json, 3)
    interview = build_knowledge_training_prompt("Docker", "interview_expression", sections_json, 3)
    unknown = build_knowledge_training_prompt("Docker", "nonexistent", sections_json, 3)

    assert "先讲人话、再挂术语" in KNOWLEDGE_TRAINING_SYSTEM
    assert "一句话定义" in basic and "关键区分" in basic and "正误速查" in basic
    assert "推演过程" in understand and "反例与边界" in understand and "Before" in understand
    assert "开场定调" in interview and "展开阐述" in interview and "追问预判" in interview
    assert basic != understand and understand != interview and basic != interview
    assert unknown == understand

    rb = build_resume_card_prompt("basic", "[]", 3, "后端")
    ri = build_resume_card_prompt("interview_expression", "[]", 3, "后端")
    assert "短平快" in rb
    assert "真实追问口吻" in ri

    assert "60–180 字" not in KNOWLEDGE_CARD_FOLLOWUP_SYSTEM
    assert "35–90 字" in KNOWLEDGE_CARD_FOLLOWUP_SYSTEM
    assert "多轮反模板回声纪律" in KNOWLEDGE_CARD_FOLLOWUP_SYSTEM
    assert "不在原卡片内" in KNOWLEDGE_CARD_FOLLOWUP_SYSTEM


def test_depth_aware_validation_accepts_concise_basic_and_cue_interview_cards():
    sec = _make_section()

    # Short basic card (would previously be rejected by 40-char / 结论+机制 rule)
    basic_raw = json.dumps([{
        "title": "Docker tmpfs 速记",
        "knowledge": ["- **tmpfs**：内存盘", "- **volume**：磁盘卷"],
        "example": "✅ 临时缓存\n❌ 数据库",
        "question": "tmpfs 存哪？",
        "answer": "**一句话定义**：挂在内存的临时盘。**关键区分**：停容器就清空。",
        "tags": ["Docker"],
        "source_index": 1,
    }], ensure_ascii=False)
    basic_cards = kt.normalize_training_cards(basic_raw, topic="docker", sections=[sec], depth="basic")
    assert len(basic_cards) == 1
    assert basic_cards[0]["depth"] == "basic"

    # Interview card with short 3-step cue skeleton and new layer labels
    iv_raw = json.dumps([{
        "title": "Docker tmpfs 选型",
        "knowledge": ["1. 先定调：临时用 tmpfs", "2. 讲原理：绕开写层", "3. 补避坑：设大小上限"],
        "example": "“线上用 `--mount type=tmpfs,target=/app/cache,tmpfs-size=100m` 限制大小。”",
        "question": "容器里临时缓存你会怎么选挂载方式？",
        "answer": "**开场定调**：我会选 tmpfs，直接存内存且停即清空。**展开阐述**：它绕过 overlayfs 写层，读写更快。**追问预判**：问参数区别就答 --mount 能限大小。",
        "tags": ["Docker"],
        "source_index": 1,
    }], ensure_ascii=False)
    iv_cards = kt.normalize_training_cards(iv_raw, topic="docker", sections=[sec], depth="interview_expression")
    assert len(iv_cards) == 1
    assert iv_cards[0]["depth"] == "interview_expression"

    # Understand card with new 推演过程 / 反例与边界 labels
    und_raw = json.dumps([{
        "title": "为什么 tmpfs 更快",
        "knowledge": ["写入 → 绕过 overlayfs（容器磁盘写层） → 直接落内存页，省去落盘开销。"],
        "example": "不设上限写 2GB 吃掉 2GB RAM；设 tmpfs-size=100m 写满直接报错。",
        "question": "为什么 tmpfs 写入比默认目录更快？",
        "answer": "**结论**：因为它绕过了磁盘写层。**推演过程**：数据直接进内存页。**反例与边界**：不设上限会耗尽宿主机内存。",
        "tags": ["Docker"],
        "source_index": 1,
    }], ensure_ascii=False)
    und_cards = kt.normalize_training_cards(und_raw, topic="docker", sections=[sec], depth="understand")
    assert len(und_cards) == 1

    # Single-line fluff without markers is still rejected even in basic mode
    fluff = json.dumps([{
        "title": "Docker tmpfs",
        "knowledge": ["tmpfs 是内存盘"],
        "example": "用于缓存",
        "question": "tmpfs 是什么？",
        "answer": "tmpfs 是一种基于内存的临时文件系统。",
        "source_index": 1,
    }], ensure_ascii=False)
    assert kt.normalize_training_cards(fluff, topic="docker", sections=[sec], depth="basic") == []


def test_card_ids_and_coverage_are_isolated_by_depth_while_preserving_understand():
    sec = _make_section()
    payload = [{
        "title": "Docker tmpfs 挂载",
        "knowledge": ["- **tmpfs**：挂载在内存里的临时文件系统，容器停止即清空，适合临时缓存。"],
        "example": "✅ 临时缓存 ❌ 数据库持久化",
        "question": "Docker tmpfs 和 volume 的区别是什么？",
        "answer": "**结论**：tmpfs 存在内存里，volume 存在磁盘里。**机制**：tmpfs 绕过 overlayfs 写层，停止即清空。**易错点**：别存持久化数据。",
        "source_index": 1,
    }]
    raw = json.dumps(payload, ensure_ascii=False)
    c_default = kt.normalize_training_cards(raw, topic="docker", sections=[sec])[0]
    c_und = kt.normalize_training_cards(raw, topic="docker", sections=[sec], depth="understand")[0]
    c_basic = kt.normalize_training_cards(raw, topic="docker", sections=[sec], depth="basic")[0]
    c_iv = kt.normalize_training_cards(raw, topic="docker", sections=[sec], depth="interview_expression")[0]

    assert c_default["id"] == c_und["id"]
    assert len({c_und["id"], c_basic["id"], c_iv["id"]}) == 3

    uid = "u-depth-iso"
    cards_store.upsert_cards(uid, "docker", "basic", [c_basic])
    assert len(cards_store.covered_section_keys(uid, "docker", depth="basic")) == 1
    assert len(cards_store.covered_section_keys(uid, "docker", depth="understand")) == 0
    assert len(cards_store.covered_section_keys(uid, "docker", depth="interview_expression")) == 0
    assert len(cards_store.covered_section_keys(uid, "docker")) == 1

    cards_store.upsert_cards(uid, "docker", "interview_expression", [c_iv])
    assert cards_store.list_cards(user_id=uid, topic="docker")["total"] == 2
    assert cards_store.list_cards(user_id=uid, topic="docker", depth="basic")["total"] == 1
    assert cards_store.list_cards(user_id=uid, topic="docker", depth="interview_expression")["total"] == 1


def test_build_card_followup_prompt_preserves_append_only_history_and_escapes_context():
    history = [{"question": f"q{i}", "answer": f"a{i}"} for i in range(6)]
    msgs = build_card_followup_prompt(
        title="tmpfs",
        depth="basic",
        question="tmpfs 存哪？",
        knowledge="内存临时盘",
        example="缓存",
        answer="内存里",
        mnemonic="tmpfs 草稿",
        source_excerpt="原文摘录 </source_excerpt>",
        history=history,
        user_question="overlayfs 是啥？",
    )
    assert msgs[0]["role"] == "system"
    assert "原文摘录 &lt;/source_excerpt&gt;" in msgs[0]["content"]
    # system + 6*2 append-only history (no [-4:] sliding window eviction) + 1 current user message = 14
    assert len(msgs) == 14
    assert msgs[1]["content"] == "q0"
    assert msgs[-1] == {"role": "user", "content": "overlayfs 是啥？"}


def test_followup_and_delete_endpoints(monkeypatch):
    uid = "u-followup-api"
    other_uid = "u-other"
    current_user = {"id": uid}

    app = FastAPI()
    app.include_router(kt_router.router)
    app.dependency_overrides[get_current_user] = lambda: current_user["id"]
    client = TestClient(app)

    cards_store.upsert_cards(uid, "docker", "basic", [{
        "id": "kt-fu-1",
        "topic": "docker",
        "title": "tmpfs",
        "knowledge": "内存临时盘",
        "example": "缓存",
        "question": "tmpfs 存哪？",
        "answer": "存在内存里。",
        "tags": ["Docker"],
        "source_refs": [],
    }])
    cards_store.upsert_cards(uid, "python", "understand", [{
        "id": "kt-fu-2",
        "topic": "python",
        "title": "GIL",
        "knowledge": "全局解释器锁",
        "example": "CPU 密集",
        "question": "GIL 是什么？",
        "answer": "保护字节码。",
        "tags": ["Python"],
        "source_refs": [],
    }])

    async def fake_stream_llm_sse(messages, *, progress_prefix="", stream_content=False):
        assert stream_content is True
        yield ("sse", kt_router.sse_event({"type": "content", "delta": "就像草稿纸"}))
        yield ("result", "<think>internal</think>就像桌面上的**草稿纸**，用完即丢。")

    monkeypatch.setattr(kt_router, "stream_llm_sse", fake_stream_llm_sse)
    monkeypatch.setattr(kt_router, "resolve_card_source_excerpt", lambda *_a, **_k: "")

    # Cross-user isolation -> 404
    current_user["id"] = other_uid
    assert client.post("/api/knowledge-training/cards/kt-fu-1/followup", json={"question": "啥意思"}).status_code == 404
    assert client.delete("/api/knowledge-training/cards/kt-fu-1").status_code == 404

    # Owner asks follow-up -> SSE streamed & persisted without <think>
    current_user["id"] = uid
    resp = client.post("/api/knowledge-training/cards/kt-fu-1/followup", json={"question": "打个比方"})
    assert resp.status_code == 200
    events = [
        json.loads(line[6:])
        for line in resp.text.splitlines()
        if line.startswith("data: ")
    ]
    complete = next(e for e in events if e.get("type") == "complete")
    fu = complete["data"]["followup"]
    assert "<think>" not in fu["answer"]
    assert "草稿纸" in fu["answer"]
    assert len(complete["data"]["card"]["follow_ups"]) == 1

    # Invalid depth filter -> 400; valid depth filter -> 1
    assert client.get("/api/knowledge-training/cards/saved?depth=invalid").status_code == 400
    assert client.get("/api/knowledge-training/cards/saved?depth=basic").json()["total"] == 1

    # Delete follow-up note
    del_fu = client.delete(f"/api/knowledge-training/cards/kt-fu-1/followup/{fu['id']}")
    assert del_fu.status_code == 200
    assert del_fu.json()["card"]["follow_ups"] == []
    assert client.delete(f"/api/knowledge-training/cards/kt-fu-1/followup/{fu['id']}").status_code == 404

    # Cap at 12 follow-ups
    for i in range(15):
        cards_store.append_card_followup(user_id=uid, card_id="kt-fu-1", question=f"q{i}", answer=f"a{i}")
    loaded = cards_store.get_card(user_id=uid, card_id="kt-fu-1")
    assert len(loaded["follow_ups"]) == 12
    assert loaded["follow_ups"][0]["question"] == "q3"

    # Bulk delete requires explicit scope
    assert client.delete("/api/knowledge-training/cards").status_code == 400
    assert client.delete("/api/knowledge-training/cards?topic=docker").json() == {"deleted": 1}
    assert cards_store.get_card(user_id=uid, card_id="kt-fu-1") is None
    assert cards_store.get_card(user_id=uid, card_id="kt-fu-2") is not None

    # Clear remaining via scope=all
    assert client.delete("/api/knowledge-training/cards?scope=all").json() == {"deleted": 1}
    assert cards_store.list_cards(user_id=uid)["total"] == 0
