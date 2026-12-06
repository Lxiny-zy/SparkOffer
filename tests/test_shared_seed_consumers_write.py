"""Shared-seed consumers: auto-deposit and resume-gap writes land in the tenant
overlay, read paths see seed + overlay, and the read-only seed is never touched.
Legacy users (no marker) keep their private knowledge tree unchanged."""
import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from backend import embedding_tasks, indexer, knowledge_evolution, seed_knowledge
from backend import resume_card_index as rci
from backend.config import settings
from backend.knowledge_training import KNOWLEDGE_EXTS

SEED_DOC = (
    "# Python basics\n\n"
    "## GIL 与线程\n\n"
    "CPython 的全局解释器锁保证同一时刻只有一个线程执行字节码，"
    "IO 密集任务仍可从多线程获益，CPU 密集任务应使用多进程或原生扩展。\n\n"
    "## 生成器与协程\n\n"
    "生成器通过 yield 暂停与恢复执行帧，asyncio 协程在事件循环中协作式调度，"
    "await 只能挂起在可等待对象上。\n"
)
EXTRACTED = "## Durable insight\nThis extraction is long enough to persist into the KB."


def _snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _write_topics(user_id: str) -> None:
    path = settings.user_topics_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"python": {"name": "Python", "dir": "python", "enabled": True}}),
        encoding="utf-8",
    )


@pytest.fixture
def seed_root(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    seed = tmp_path / "data" / "knowledge" / "python"
    seed.mkdir(parents=True)
    (seed / "basics.md").write_text(SEED_DOC, encoding="utf-8")
    return tmp_path / "data" / "knowledge"


@pytest.fixture
def shared_user(seed_root):
    assert seed_knowledge.enable_shared_seed_for_user("shared")
    _write_topics("shared")
    return "shared"


@pytest.fixture
def legacy_user(seed_root):
    private = settings.user_knowledge_path("legacy") / "python"
    private.mkdir(parents=True)
    (private / "basics.md").write_text(SEED_DOC, encoding="utf-8")
    _write_topics("legacy")
    assert not seed_knowledge.is_shared_seed_user("legacy")
    return "legacy"


@pytest.fixture
def index_calls(monkeypatch):
    calls = {"insert": [], "rebuild": [], "dirty": [], "evict": []}

    class FakeLLM:
        async def ainvoke(self, _messages):
            return SimpleNamespace(content=EXTRACTED)

    monkeypatch.setattr(knowledge_evolution, "get_langchain_llm", lambda: FakeLLM())
    monkeypatch.setattr(
        embedding_tasks, "schedule_incremental_insert",
        lambda *args, **kwargs: calls["insert"].append((args, kwargs)),
    )
    monkeypatch.setattr(
        embedding_tasks, "schedule_index_rebuild",
        lambda *args, **kwargs: calls["rebuild"].append(args),
    )
    monkeypatch.setattr(indexer, "mark_topic_index_dirty", lambda *args: calls["dirty"].append(args))
    monkeypatch.setattr(indexer, "evict_topic_cache", lambda *args: calls["evict"].append(args))
    return calls


def _writeback(user_id: str, operation: str) -> bool:
    return asyncio.run(knowledge_evolution.extract_and_writeback(
        "python", [{"question": "Q"}], [{"answer": "A"}], [{"score": 8}],
        user_id, operation_id=operation,
    ))


def test_shared_user_auto_deposit_lands_in_overlay_and_dedups(shared_user, seed_root, index_calls):
    before = _snapshot(seed_root)

    assert _writeback(shared_user, "op-1") is True
    assert _writeback(shared_user, "op-1") is True  # replay: marker found in overlay shard

    overlay = seed_knowledge.user_overlay_topic_dir(shared_user, "python")
    deposit = overlay / "自动沉淀.md"
    assert deposit.read_text(encoding="utf-8").count("session-sync-operation:") == 1
    assert _snapshot(seed_root) == before  # no content change, no lock sidecars
    assert not any(settings.user_knowledge_path(shared_user).rglob("*"))
    assert len(index_calls["insert"]) == 1 and not index_calls["rebuild"]
    assert len(index_calls["dirty"]) == 1
    assert dict(seed_knowledge.topic_read_files(shared_user, "python")) == {
        "basics.md": seed_root / "python" / "basics.md",
        "自动沉淀.md": deposit,
    }


def test_shared_user_appending_to_seed_shard_copies_on_write(shared_user, seed_root, index_calls):
    seed_shard = seed_root / "python" / "自动沉淀.md"
    seed_shard.write_text("seed deposit body\n", encoding="utf-8")
    before = _snapshot(seed_root)

    assert _writeback(shared_user, "op-cow") is True

    overlay_shard = seed_knowledge.user_overlay_topic_dir(shared_user, "python") / "自动沉淀.md"
    text = overlay_shard.read_text(encoding="utf-8")
    assert text.startswith("seed deposit body\n") and EXTRACTED in text
    assert _snapshot(seed_root) == before
    assert seed_knowledge.user_seed_tombstones(shared_user, "python") == {"自动沉淀.md"}
    assert seed_knowledge.resolve_user_topic_file(shared_user, "python", "自动沉淀.md") == overlay_shard
    # The copied seed text is new to this tenant's index: reconcile the file.
    assert index_calls["rebuild"] == [("python", shared_user)]
    assert index_calls["evict"] == [("python", shared_user)]
    assert not index_calls["insert"]

    # Another tenant still sees the untouched seed shard.
    assert seed_knowledge.enable_shared_seed_for_user("other")
    assert seed_knowledge.resolve_user_topic_file("other", "python", "自动沉淀.md") == seed_shard


def test_shared_user_dedup_hit_in_seed_shard_writes_nothing(shared_user, seed_root):
    (seed_root / "python" / "用户沉淀_qa.md").write_text("already curated text\n", encoding="utf-8")
    before = _snapshot(seed_root)
    topic_dir = knowledge_evolution._get_topic_dir("python", shared_user)

    appended, target, copied = knowledge_evolution._append_sharded_deposit_sync(
        topic_dir, "用户沉淀_qa", "\nalready curated text\n",
        user_id=shared_user, dedup_text="already curated text",
    )

    assert (appended, copied) == (False, False)
    assert target == seed_root / "python" / "用户沉淀_qa.md"
    assert _snapshot(seed_root) == before
    assert not topic_dir.exists() or not any(topic_dir.rglob("*.md"))
    assert seed_knowledge.user_seed_tombstones(shared_user, "python") == set()


def test_legacy_user_auto_deposit_unchanged(legacy_user, seed_root, index_calls):
    before = _snapshot(seed_root)
    topic_dir = knowledge_evolution._get_topic_dir("python", legacy_user)
    assert topic_dir == settings.user_knowledge_path(legacy_user) / "python"

    assert _writeback(legacy_user, "op-legacy") is True

    assert (topic_dir / "自动沉淀.md").read_text(encoding="utf-8").count("session-sync-operation:") == 1
    assert not (settings.user_data_dir(legacy_user) / "knowledge_overlay").exists()
    assert _snapshot(seed_root) == before
    assert len(index_calls["insert"]) == 1 and not index_calls["rebuild"]


def _gap_note(user_id: str):
    topic_dir = rci.ensure_supplement_topic(user_id)
    point = {"id": "p-0123456789", "name": "事件循环", "why": "简历提到 asyncio"}
    body = "## 原理\n\n" + "事件循环调度协程。" * 30 + "\n\n## 实践\n\n" + "避免阻塞调用。" * 30
    filename = rci.write_gap_note(topic_dir, {"title": "异步服务"}, point, body)
    return topic_dir, filename


def test_shared_user_gap_supplement_lands_in_overlay(shared_user, seed_root):
    before = _snapshot(seed_root)
    topic_dir, filename = _gap_note(shared_user)

    overlay = seed_knowledge.user_overlay_topic_dir(shared_user, rci.SUPPLEMENT_TOPIC_KEY)
    assert topic_dir == overlay
    assert (overlay / filename).is_file() and (overlay / "README.md").is_file()
    assert rci._infer_user_id_from_topic_dir(overlay) == shared_user
    assert not any(settings.user_knowledge_path(shared_user).rglob("*"))
    assert _snapshot(seed_root) == before
    sections = rci.collect_all_sections(shared_user, [rci.SUPPLEMENT_TOPIC_KEY])
    assert {s.filename for s in sections} >= {filename}


def test_shared_user_resume_recall_sees_seed_and_signature_tracks_effective_view(
    shared_user, seed_root,
):
    sections = rci.collect_all_sections(shared_user)
    assert {s.filename for s in sections} == {"basics.md"}
    assert all(s.topic == "python" for s in sections)

    signature = rci.knowledge_signature(shared_user)
    seed_knowledge.delete_user_topic_file(shared_user, "python", "basics.md")
    assert rci.knowledge_signature(shared_user) != signature
    assert rci.collect_all_sections(shared_user) == []
    assert (seed_root / "python" / "basics.md").read_text(encoding="utf-8") == SEED_DOC


def test_legacy_user_resume_paths_unchanged(legacy_user):
    topic_dir, filename = _gap_note(legacy_user)
    assert topic_dir == settings.user_knowledge_path(legacy_user) / rci.SUPPLEMENT_TOPIC_KEY
    assert (topic_dir / filename).is_file()
    assert rci._infer_user_id_from_topic_dir(topic_dir) == legacy_user
    assert not (settings.user_data_dir(legacy_user) / "knowledge_overlay").exists()

    # Signature is the pre-shared-seed algorithm, byte for byte.
    digest = hashlib.sha256()
    root = settings.user_knowledge_path(legacy_user)
    for key, info in sorted(indexer.filter_enabled_topics(indexer.load_topics(legacy_user)).items()):
        digest.update(f"topic:{key}\n".encode())
        topic = root / info.get("dir", key)
        for path in sorted(topic.rglob("*")):
            if path.is_file() and path.suffix.lower() in KNOWLEDGE_EXTS:
                stat = path.stat()
                rel = path.relative_to(topic).as_posix()
                digest.update(f"{rel}|{stat.st_size}|{stat.st_mtime_ns}\n".encode())
    assert rci.knowledge_signature(legacy_user) == digest.hexdigest()
