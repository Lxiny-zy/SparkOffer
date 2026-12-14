"""Tests for progressive-disclosure coach skills, ledger, storage migration, and assistant wiring."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest
from langchain_core.messages import AIMessageChunk

from backend import assistant, context_assembler as ca
from backend.assistant_skills_loader import (
    DEFAULT_SKILLS_ROOT,
    RESOURCE_CHAR_LIMIT,
    TURN_RESOURCE_CHAR_BUDGET,
    SkillGuideError,
    TurnContextLedger,
    clear_skill_cache,
    discover_skills,
    read_coach_guide,
    render_skill_catalog,
)
from backend.storage import assistant_turns, database


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "skills_test.db")
    database._local.conn = None
    database.init_all_tables()
    yield database.get_db()
    if getattr(database._local, "conn", None) is not None:
        database._local.conn.close()
    database._local.conn = old_conn


@pytest.fixture
def isolated_assistant(isolated_db, monkeypatch):
    saved = []
    monkeypatch.setattr(assistant, "SYSTEM_PROMPT", "Base assistant prompt.")
    monkeypatch.setattr(assistant, "get_profile_summary", lambda _: "暂无训练记录")
    monkeypatch.setattr("backend.storage.assistant_chats.load_history", lambda *a, **k: [])
    monkeypatch.setattr(assistant, "save_message", lambda *a: saved.append(a))
    monkeypatch.setattr(assistant, "_extract_and_update_preferences", lambda *a: None)
    monkeypatch.setattr(assistant, "resolve_input_budget", lambda: 32000)
    monkeypatch.setattr(ca, "count_tokens", len)
    return saved


class _FakeModel:
    def __init__(self, rounds):
        self.rounds = rounds
        self.inputs = []
        self.bound_tools = []

    def bind_tools(self, tools):
        self.bound_tools.append(tools)
        return self

    async def astream(self, messages):
        self.inputs.append(messages)
        yield self.rounds[len(self.inputs) - 1]


def test_discover_builtin_skills_and_render_catalog():
    clear_skill_cache()
    skills = discover_skills()
    assert set(skills.keys()) == {
        "study-plan",
        "weak-point-diagnosis",
        "resume-drill-prep",
        "resume-claim-grill",
        "jd-evidence-match",
        "resume-evidence-audit",
        "offer-decision",
    }

    expected_refs = {
        "study-plan": ("references/schedule-heuristics.md",),
        "weak-point-diagnosis": ("references/root-cause-checklist.md",),
        "resume-drill-prep": ("references/gap-priority.md",),
        "resume-claim-grill": ("references/claim-question-contract.md",),
        "jd-evidence-match": ("references/evidence-matrix.md",),
        "resume-evidence-audit": ("references/delivery-evidence-chain.md",),
        "offer-decision": ("references/offer-comparison-rubric.md",),
    }

    for name, refs in expected_refs.items():
        meta = skills[name]
        assert meta.name == name
        assert meta.description
        assert meta.resources == refs
        assert len(meta.revision) == 16
        raw = meta.path.read_bytes()
        assert b"\r\n" not in raw
        assert meta.revision == hashlib.sha256(raw).hexdigest()[:16]
        for ref_rel in refs:
            ref_raw = (meta.path.parent / ref_rel).read_bytes()
            assert b"\r\n" not in ref_raw

    catalog = render_skill_catalog()
    assert "read_coach_guide" in catalog
    for name, meta in skills.items():
        assert f"`{name}`: {meta.description}" in catalog


def test_discover_skills_ignores_invalid_entries(tmp_path):
    valid = tmp_path / "good-skill"
    valid.mkdir()
    (valid / "SKILL.md").write_text(
        "---\nname: good-skill\ndescription: Valid test skill.\n---\n# Good\n",
        encoding="utf-8",
    )
    # Missing description
    missing_desc = tmp_path / "no-desc"
    missing_desc.mkdir()
    (missing_desc / "SKILL.md").write_text(
        "---\nname: no-desc\n---\n# Missing\n",
        encoding="utf-8",
    )
    # Name mismatch with folder
    mismatch = tmp_path / "folder-name"
    mismatch.mkdir()
    (mismatch / "SKILL.md").write_text(
        "---\nname: other-name\ndescription: Mismatch.\n---\n# Mismatch\n",
        encoding="utf-8",
    )
    # Invalid directory name
    bad_dir = tmp_path / "Bad_Name"
    bad_dir.mkdir()
    (bad_dir / "SKILL.md").write_text(
        "---\nname: Bad_Name\ndescription: Bad dir.\n---\n# Bad\n",
        encoding="utf-8",
    )

    skills = discover_skills(tmp_path, force_reload=True)
    assert list(skills.keys()) == ["good-skill"]


@pytest.mark.parametrize(
    "skill,resource,expected_code",
    [
        ("nonexistent-skill", None, "unknown_skill"),
        ("../study-plan", None, "invalid_skill"),
        ("Study_Plan", None, "invalid_skill"),
        ("study-plan", "../SKILL.md", "invalid_resource"),
        ("study-plan", "references/../../assistant.py", "invalid_resource"),
        ("study-plan", "/etc/passwd", "invalid_resource"),
        ("study-plan", "C:/Windows/win.ini", "invalid_resource"),
        ("study-plan", "references\\schedule-heuristics.md", "invalid_resource"),
        ("study-plan", "references/schedule-heuristics.txt", "invalid_resource"),
        ("study-plan", "references/notes.py", "invalid_resource"),
        ("study-plan", "references/does-not-exist.md", "resource_not_found"),
    ],
)
def test_read_coach_guide_rejects_traversal_and_invalid_targets(skill, resource, expected_code):
    with pytest.raises(SkillGuideError) as exc_info:
        read_coach_guide(skill=skill, resource=resource)
    assert exc_info.value.code == expected_code


def test_read_coach_guide_rejects_symlink_escape(tmp_path):
    outside = tmp_path / "secret.md"
    outside.write_text("# TOP SECRET\nDO NOT LEAK\n", encoding="utf-8")

    root = tmp_path / "skills"
    refs = root / "demo-skill" / "references"
    refs.mkdir(parents=True)
    (root / "demo-skill" / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo skill.\n---\n# Demo\n",
        encoding="utf-8",
    )
    link_path = refs / "escape.md"
    try:
        link_path.symlink_to(outside)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable in this environment: {exc}")

    # Discovery must exclude escaping symlinks.
    skills = discover_skills(root, force_reload=True)
    assert skills["demo-skill"].resources == ()

    # Direct read must reject the symlink escape.
    with pytest.raises(SkillGuideError) as exc_info:
        read_coach_guide("demo-skill", "references/escape.md", root=root)
    assert exc_info.value.code == "invalid_resource"


def test_read_coach_guide_pagination_and_revision_sha256(tmp_path):
    root = tmp_path / "skills"
    refs = root / "paged-skill" / "references"
    refs.mkdir(parents=True)
    (root / "paged-skill" / "SKILL.md").write_text(
        "---\nname: paged-skill\ndescription: Paged test skill.\n---\n# Paged\n",
        encoding="utf-8",
    )
    body = "".join(f"Line-{i:04d}-abcdefghij\n" for i in range(600))
    ref_file = refs / "long-guide.md"
    ref_file.write_bytes(body.encode("utf-8"))
    expected_rev = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]

    # Requesting limit > RESOURCE_CHAR_LIMIT is hard-capped to RESOURCE_CHAR_LIMIT.
    page1 = read_coach_guide(
        "paged-skill",
        "references/long-guide.md",
        offset=0,
        limit=RESOURCE_CHAR_LIMIT + 5000,
        root=root,
    )
    assert page1["skill"] == "paged-skill"
    assert page1["resource"] == "references/long-guide.md"
    assert page1["revision"] == expected_rev
    assert page1["offset"] == 0
    assert page1["total_chars"] == len(body)
    assert len(page1["content"]) == RESOURCE_CHAR_LIMIT
    assert page1["truncated"] is True
    assert page1["next_offset"] == RESOURCE_CHAR_LIMIT
    assert page1["available_resources"] == ["references/long-guide.md"]

    # Second page completes the document.
    page2 = read_coach_guide(
        "paged-skill",
        "long-guide.md",
        offset=page1["next_offset"],
        limit=RESOURCE_CHAR_LIMIT,
        root=root,
    )
    assert page2["truncated"] is False
    assert page2["next_offset"] is None
    assert page1["content"] + page2["content"] == body

    # Past-end offset returns empty slice cleanly.
    past_end = read_coach_guide(
        "paged-skill",
        "references/long-guide.md",
        offset=len(body) + 100,
        root=root,
    )
    assert past_end["content"] == ""
    assert past_end["truncated"] is False
    assert past_end["next_offset"] is None

    # Updating file bytes changes revision hash.
    updated_body = body + "tail\n"
    ref_file.write_bytes(updated_body.encode("utf-8"))
    page_updated = read_coach_guide("paged-skill", "references/long-guide.md", limit=50, root=root)
    assert page_updated["revision"] == hashlib.sha256(updated_body.encode("utf-8")).hexdigest()[:16]
    assert page_updated["revision"] != expected_rev


def test_turn_context_ledger_metadata_only_and_budget_enforcement():
    ledger = TurnContextLedger(char_budget=500)
    assert ledger.remaining_budget() == 500
    assert ledger.is_budget_exhausted() is False

    assert ledger.try_record("skill", "study-plan", 200, path="SKILL.md", call_id="1:c1") is True
    assert ledger.try_record("reference", "study-plan", 250, path="references/schedule-heuristics.md", call_id="2:c2") is True
    assert ledger.remaining_budget() == 50
    assert ledger.budget_exceeded is False

    # Exceeding budget is rejected atomically without mutating totals.
    assert ledger.try_record("skill", "weak-point-diagnosis", 100, path="SKILL.md", call_id="2:c3") is False
    assert ledger.budget_exceeded is True
    assert ledger.is_budget_exhausted() is True

    summary = ledger.summary()
    assert summary["total_loads"] == 2
    assert summary["total_characters"] == 450
    assert summary["char_budget"] == 500
    assert summary["budget_exceeded"] is True
    assert summary["by_kind"] == {
        "skill": {"loads": 1, "characters": 200},
        "reference": {"loads": 1, "characters": 250},
    }
    assert summary["by_name"] == {
        "study-plan": {"loads": 2, "characters": 450},
    }
    # Pure metadata keys only: never raw content or query text.
    for entry in summary["loads"]:
        assert set(entry.keys()) == {"kind", "name", "path", "characters", "call_id"}


def test_assistant_turns_migration_and_context_loads_aggregation(tmp_path, monkeypatch):
    # Create a legacy database where assistant_turns lacks the context_loads column.
    db_path = tmp_path / "legacy.db"
    raw_conn = sqlite3.connect(str(db_path))
    raw_conn.executescript("""
    CREATE TABLE assistant_turns (
      turn_id TEXT PRIMARY KEY,
      user_id TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'running',
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      finished_at TEXT
    );
    INSERT INTO assistant_turns (turn_id, user_id, status) VALUES ('legacy-turn', 'u1', 'completed');
    """)
    raw_conn.commit()
    raw_conn.close()

    old_conn = getattr(database._local, "conn", None)
    monkeypatch.setattr(database, "DB_PATH", db_path)
    database._local.conn = None
    try:
        database.init_all_tables()
        # Running ensure_tables a second time must remain idempotent.
        assistant_turns.ensure_tables()

        cols = {
            row["name"]
            for row in database.get_db().execute("PRAGMA table_info(assistant_turns)").fetchall()
        }
        assert "context_loads" in cols

        # Legacy row has parsed empty dict and all original fields intact.
        legacy_detail = assistant_turns.detail("legacy-turn", "u1")
        assert legacy_detail is not None
        assert legacy_detail["turn_id"] == "legacy-turn"
        assert legacy_detail["status"] == "completed"
        assert legacy_detail["context_loads"] == {}

        # Record metadata on two turns across users.
        t1 = assistant_turns.create("u1")
        ledger1 = TurnContextLedger()
        ledger1.try_record("skill", "study-plan", 1200, path="SKILL.md", call_id="1:a")
        ledger1.try_record("reference", "study-plan", 1800, path="references/schedule-heuristics.md", call_id="2:b")
        assistant_turns.record_context_loads(t1, "u1", ledger1.summary())
        # Cross-user write must be ignored.
        assistant_turns.record_context_loads(t1, "other-user", {"total_loads": 999, "total_characters": 999999})
        assistant_turns.finish(t1, "u1", "completed")

        t2 = assistant_turns.create("u2")
        ledger2 = TurnContextLedger(char_budget=1500)
        ledger2.try_record("skill", "weak-point-diagnosis", 1000, path="SKILL.md", call_id="1:c")
        ledger2.try_record("reference", "weak-point-diagnosis", 800, path="references/root-cause-checklist.md", call_id="1:d")
        assistant_turns.record_context_loads(t2, "u2", ledger2.summary())
        assistant_turns.finish(t2, "u2", "completed")

        # Insert an old turn outside the 7-day window.
        with database.write_tx(database.get_db()) as conn:
            conn.execute(
                """INSERT INTO assistant_turns (turn_id, user_id, status, created_at, context_loads)
                   VALUES ('old-turn', 'u1', 'completed', datetime('now', '-30 days'), ?)""",
                (json.dumps({
                    "total_loads": 5,
                    "total_characters": 9999,
                    "by_kind": {"skill": {"loads": 5, "characters": 9999}},
                    "by_name": {"resume-drill-prep": {"loads": 5, "characters": 9999}},
                }),),
            )

        d1 = assistant_turns.detail(t1, "u1")
        assert d1["context_loads"]["total_loads"] == 2
        assert d1["context_loads"]["total_characters"] == 3000
        assert d1["steps"] == []
        assert d1["attempts"] == []

        agg = assistant_turns.summarize_context_loads(days=7)
        assert agg["window_days"] == 7
        assert agg["turns_total"] == 3  # legacy-turn, t1, t2 (excludes old-turn)
        assert agg["turns_with_loads"] == 2
        assert agg["budget_exceeded_turns"] == 1
        assert agg["total_loads"] == 3
        assert agg["total_characters"] == 4000
        assert agg["by_kind"] == {
            "skill": {"loads": 2, "characters": 2200},
            "reference": {"loads": 1, "characters": 1800},
        }
        assert agg["by_skill"] == {
            "study-plan": {"loads": 2, "characters": 3000},
            "weak-point-diagnosis": {"loads": 1, "characters": 1000},
        }
    finally:
        if getattr(database._local, "conn", None) is not None:
            database._local.conn.close()
        database._local.conn = old_conn


def test_stream_assistant_chat_calls_read_coach_guide_and_records_context_loads(
    monkeypatch, isolated_assistant,
):
    model = _FakeModel([
        AIMessageChunk(content="", tool_call_chunks=[
            {
                "name": "read_coach_guide",
                "args": json.dumps({"skill": "study-plan"}),
                "id": "call-skill",
                "index": 0,
            },
        ]),
        AIMessageChunk(content="", tool_call_chunks=[
            {
                "name": "read_coach_guide",
                "args": json.dumps({
                    "skill": "study-plan",
                    "resource": "references/schedule-heuristics.md",
                    "offset": "0",
                }),
                "id": "call-ref",
                "index": 0,
            },
        ]),
        AIMessageChunk(content="已根据学习与冲刺计划指南为你起草7天复习安排。"),
    ])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    async def collect():
        return [
            json.loads(e[6:])
            async for e in assistant.stream_assistant_chat("帮我制定7天复习计划", "u1")
        ]

    events = asyncio.run(collect())

    # Bound tool context includes compact catalog without modifying static or pinned system prompts.
    system_msg = model.inputs[0][0]["content"]
    assert "Base assistant prompt." in system_msg
    assert len(model.bound_tools) == 1
    guide_tool = next(
        t for t in model.bound_tools[0] if t["function"]["name"] == "read_coach_guide"
    )
    guide_desc = guide_tool["function"]["description"]
    assert "`study-plan`:" in guide_desc
    assert "`weak-point-diagnosis`:" in guide_desc
    assert "`resume-drill-prep`:" in guide_desc
    assert "`resume-claim-grill`:" in guide_desc
    assert "`jd-evidence-match`:" in guide_desc
    assert "`resume-evidence-audit`:" in guide_desc
    assert "`offer-decision`:" in guide_desc

    # Tool responses passed back to the model contain the guide content and metadata.
    tool_msgs = [m for m in model.inputs[2] if m.get("role") == "tool"]
    assert len(tool_msgs) == 2
    first_payload = json.loads(tool_msgs[0]["content"])
    second_payload = json.loads(tool_msgs[1]["content"])
    assert first_payload["ok"] is True
    assert first_payload["skill"] == "study-plan"
    assert first_payload["resource"] == "SKILL.md"
    assert "学习与冲刺计划指南" in first_payload["data"]
    assert second_payload["ok"] is True
    assert second_payload["resource"] == "references/schedule-heuristics.md"
    assert "复习排期与冲刺启发式细则" in second_payload["data"]

    # Turn finishes cleanly and persists pure-metadata context_loads.
    turn_id = next(e["turn_id"] for e in events if e.get("type") == "turn")
    assert events[-1]["type"] == "done"
    assert events[-1]["terminal"] == "success"
    assert events[-1]["status"] == "completed"

    detail = assistant_turns.detail(turn_id, "u1")
    assert detail is not None
    cl = detail["context_loads"]
    assert cl["total_loads"] == 2
    assert cl["total_characters"] == len(first_payload["data"]) + len(second_payload["data"])
    assert cl["budget_exceeded"] is False
    assert cl["by_kind"]["skill"]["loads"] == 1
    assert cl["by_kind"]["reference"]["loads"] == 1
    assert cl["by_name"]["study-plan"]["loads"] == 2

    # Metadata persisted in context_loads must never contain raw guide text.
    serialized_cl = json.dumps(cl, ensure_ascii=False)
    assert "学习与冲刺计划指南" not in serialized_cl
    assert "复习排期与冲刺启发式细则" not in serialized_cl


def test_stream_assistant_chat_enforces_soft_resource_budget_and_invalid_offset(
    monkeypatch, isolated_assistant,
):
    # Set a tight budget that allows SKILL.md (~600-800 chars) but blocks the second guide.
    skill_len = len(read_coach_guide("study-plan")["content"])
    monkeypatch.setattr(assistant, "TURN_RESOURCE_CHAR_BUDGET", skill_len + 10)

    model = _FakeModel([
        AIMessageChunk(content="", tool_call_chunks=[
            {"name": "read_coach_guide", "args": json.dumps({"skill": "study-plan"}), "id": "c1", "index": 0},
        ]),
        AIMessageChunk(content="", tool_call_chunks=[
            {
                "name": "read_coach_guide",
                "args": json.dumps({"skill": "study-plan", "resource": "references/schedule-heuristics.md"}),
                "id": "c2",
                "index": 0,
            },
            {
                "name": "read_coach_guide",
                "args": json.dumps({"skill": "study-plan", "offset": "-5"}),
                "id": "c3",
                "index": 1,
            },
        ]),
        AIMessageChunk(content="基于已读取的指南内容，为你整理如下计划。"),
    ])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    async def collect():
        return [
            json.loads(e[6:])
            async for e in assistant.stream_assistant_chat("做个计划", "u1")
        ]

    events = asyncio.run(collect())
    tool_msgs = [json.loads(m["content"]) for m in model.inputs[2] if m.get("role") == "tool"]
    assert tool_msgs[0]["ok"] is True

    # c2 hits soft budget limit with structured guided error.
    assert tool_msgs[1]["ok"] is False
    assert tool_msgs[1]["applied"] is False
    assert tool_msgs[1]["error"] == "RESOURCE_BUDGET_EXCEEDED"
    assert tool_msgs[1]["retryable"] is False

    # c3 rejects negative offset string safely.
    assert tool_msgs[2]["ok"] is False
    assert tool_msgs[2]["applied"] is False
    assert tool_msgs[2]["error"] == "invalid_offset"

    turn_id = next(e["turn_id"] for e in events if e.get("type") == "turn")
    detail = assistant_turns.detail(turn_id, "u1")
    assert detail["context_loads"]["budget_exceeded"] is True
    assert detail["context_loads"]["total_loads"] == 1


def test_stream_assistant_chat_isolates_context_loads_telemetry_failure(
    monkeypatch, isolated_assistant,
):
    model = _FakeModel([
        AIMessageChunk(content="", tool_call_chunks=[
            {"name": "read_coach_guide", "args": json.dumps({"skill": "weak-point-diagnosis"}), "id": "c1", "index": 0},
        ]),
        AIMessageChunk(content="已完成薄弱点根因分析。"),
    ])
    monkeypatch.setattr(assistant, "get_langchain_llm", lambda: model)

    def broken_record(*args, **kwargs):
        raise RuntimeError("simulated telemetry disk error")

    monkeypatch.setattr(assistant_turns, "record_context_loads", broken_record)

    async def collect():
        return [
            json.loads(e[6:])
            async for e in assistant.stream_assistant_chat("分析我的薄弱点", "u1")
        ]

    events = asyncio.run(collect())
    assert events[-1]["type"] == "done"
    assert events[-1]["terminal"] == "success"
    assert events[-1]["status"] == "completed"
