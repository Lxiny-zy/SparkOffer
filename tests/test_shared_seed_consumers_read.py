"""Shared-seed users must see seed + overlay - tombstones in every read consumer.

Their private ``user_knowledge_path`` exists but stays empty, so any consumer
that globbed it directly saw nothing. Legacy users keep their private tree.
"""
from __future__ import annotations

import json
from contextlib import contextmanager

import pytest

from backend import knowledge_training, seed_knowledge
from backend.config import settings
from backend.routers import profile

_BODY_TEXT = (
    "这是一段足够长的知识点正文，用来保证小节可以被训练采样使用。"
    "它介绍了垃圾回收的分代假设、标记清除与复制算法的取舍，以及停顿时间的来源。"
)


def _body(tag: str) -> str:
    # Distinct bodies: identical section text is deduplicated by content hash.
    return f"{tag}：{_BODY_TEXT * 4}\n"


def _seed_corpus(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    seed = tmp_path / "data" / "knowledge" / "java"
    seed.mkdir(parents=True)
    (seed / "gc.md").write_text(f"# GC\n\n## 分代\n\n{_body('gc')}", encoding="utf-8")
    (seed / "jit.md").write_text(f"# JIT\n\n## 编译\n\n{_body('jit')}", encoding="utf-8")
    (seed / "drop.md").write_text(f"# Drop\n\n## 删除\n\n{_body('drop')}", encoding="utf-8")
    (tmp_path / "data" / "topics.json").write_text(
        json.dumps({"java": {"name": "Java", "icon": "", "dir": "java"}}),
        encoding="utf-8",
    )
    return seed


def _shared_user(tmp_path, monkeypatch, uid="shared"):
    seed = _seed_corpus(tmp_path, monkeypatch)
    from backend.auth import _init_user_knowledge

    _init_user_knowledge(uid)
    assert seed_knowledge.is_shared_seed_user(uid)
    assert not any(settings.user_knowledge_path(uid).rglob("*"))
    # Overlay override of gc.md + tombstoned deletion of drop.md.
    override = seed_knowledge.ensure_user_overlay_file(uid, "java", "gc.md")
    override.write_text(f"# GC\n\n## 租户改写\n\n{_body('override')}", encoding="utf-8")
    assert seed_knowledge.delete_user_topic_file(uid, "java", "drop.md")
    return seed


def _legacy_user(tmp_path, monkeypatch, uid="legacy"):
    seed = _seed_corpus(tmp_path, monkeypatch)
    private = settings.user_knowledge_path(uid) / "java"
    private.mkdir(parents=True)
    (private / "own.md").write_text(f"# Own\n\n## 私有\n\n{_body('own')}", encoding="utf-8")
    topics = settings.user_topics_path(uid)
    topics.parent.mkdir(parents=True, exist_ok=True)
    topics.write_text(
        json.dumps({"java": {"name": "Java", "icon": "", "dir": "java"}}),
        encoding="utf-8",
    )
    assert not seed_knowledge.is_shared_seed_user(uid)
    return seed, private


# ── knowledge_training ──────────────────────────────────────────────────────

def test_shared_user_sections_use_seed_overlay_and_tombstones(tmp_path, monkeypatch):
    seed = _shared_user(tmp_path, monkeypatch)

    sections = knowledge_training.collect_topic_sections("shared", "java")

    by_file = {}
    for section in sections:
        by_file.setdefault(section.filename, []).append(section.header_path)
    assert set(by_file) == {"gc.md", "jit.md"}  # drop.md is tombstoned
    assert any("租户改写" in path for path in by_file["gc.md"])  # overlay wins
    assert not any("分代" in path for path in by_file["gc.md"])
    assert all(section.topic == "java" for section in sections)
    # The shared corpus itself is untouched.
    assert (seed / "drop.md").is_file()
    assert "分代" in (seed / "gc.md").read_text(encoding="utf-8")

    sampled, _mode = knowledge_training.sample_topic_sections("shared", "java", 2, seed="s")
    assert sampled and {s.filename for s in sampled} <= {"gc.md", "jit.md"}


def test_shared_user_topic_availability_counts_effective_files(tmp_path, monkeypatch):
    _shared_user(tmp_path, monkeypatch)
    monkeypatch.setattr(knowledge_training, "topic_chunk_count", lambda *_a, **_k: 0)

    info = knowledge_training.topic_availability("shared")["topics"]["java"]

    assert info["file_count"] == 2
    assert info["available"] is True


def test_legacy_user_training_reads_only_private_tree(tmp_path, monkeypatch):
    _legacy_user(tmp_path, monkeypatch)
    monkeypatch.setattr(knowledge_training, "topic_chunk_count", lambda *_a, **_k: 0)

    sections = knowledge_training.collect_topic_sections("legacy", "java")

    assert {s.filename for s in sections} == {"own.md"}
    assert knowledge_training.topic_availability("legacy")["topics"]["java"]["file_count"] == 1


# ── profile router: topic create / delete / quota ──────────────────────────

def _plain_transaction(monkeypatch, topics: dict):
    @contextmanager
    def transaction(_user_id):
        yield topics

    monkeypatch.setattr(profile, "topics_transaction", transaction)
    monkeypatch.setattr(profile, "invalidate_topic_index", lambda *a, **k: None)
    monkeypatch.setattr(profile, "delete_topic_cards", lambda **k: 0)


def test_shared_user_created_topic_is_written_to_overlay(tmp_path, monkeypatch):
    _shared_user(tmp_path, monkeypatch)
    topics: dict = {}
    _plain_transaction(monkeypatch, topics)

    profile.create_topic({"key": "redis", "name": "Redis", "icon": ""}, user_id="shared")

    overlay_readme = seed_knowledge.user_overlay_topic_dir("shared", "redis") / "README.md"
    assert overlay_readme.read_text(encoding="utf-8") == "# Redis\n"
    assert not (settings.user_knowledge_path("shared") / "redis").exists()
    assert seed_knowledge.topic_read_files("shared", "redis") == [("README.md", overlay_readme)]
    assert topics["redis"]["dir"] == "redis"


def test_shared_user_recreated_seed_topic_does_not_shadow_seed_readme(tmp_path, monkeypatch):
    seed = _shared_user(tmp_path, monkeypatch)
    (seed / "README.md").write_text("# seed readme\n", encoding="utf-8")
    _plain_transaction(monkeypatch, {})

    profile.create_topic({"key": "java", "name": "Java 2", "icon": ""}, user_id="shared")

    assert not (seed_knowledge.user_overlay_topic_dir("shared", "java") / "README.md").exists()
    assert seed_knowledge.resolve_user_topic_file("shared", "java", "README.md") == seed / "README.md"


def test_shared_user_delete_topic_removes_overlay_never_seed(tmp_path, monkeypatch):
    seed = _shared_user(tmp_path, monkeypatch)
    overlay_dir = seed_knowledge.user_overlay_topic_dir("shared", "java")
    assert (overlay_dir / "gc.md").is_file()
    topics = {"java": {"name": "Java", "icon": "", "dir": "java"}}
    _plain_transaction(monkeypatch, topics)

    assert profile.delete_topic("java", user_id="shared") == {"ok": True}

    assert "java" not in topics
    assert not overlay_dir.exists()
    assert sorted(p.name for p in seed.iterdir()) == ["drop.md", "gc.md", "jit.md"]
    assert list(overlay_dir.parent.glob(".topic-delete-*")) == []


def test_shared_user_quota_counts_overlay_not_seed(tmp_path, monkeypatch):
    _shared_user(tmp_path, monkeypatch)
    # Overlay holds exactly one file (gc.md); the three seed files are shared.
    monkeypatch.setattr(settings, "knowledge_upload_max_files_per_user", 2)
    profile._enforce_topic_creation_quota("shared", 1, delta_files=1)
    monkeypatch.setattr(settings, "knowledge_upload_max_files_per_user", 1)
    with pytest.raises(profile.HTTPException) as exc:
        profile._enforce_topic_creation_quota("shared", 1, delta_files=1)
    assert exc.value.status_code == 413


def test_legacy_user_topic_create_and_delete_unchanged(tmp_path, monkeypatch):
    seed, private = _legacy_user(tmp_path, monkeypatch)
    topics = {"java": {"name": "Java", "icon": "", "dir": "java"}}
    _plain_transaction(monkeypatch, topics)

    profile.create_topic({"key": "redis", "name": "Redis", "icon": ""}, user_id="legacy")
    legacy_readme = settings.user_knowledge_path("legacy") / "redis" / "README.md"
    assert legacy_readme.read_text(encoding="utf-8") == "# Redis\n"
    assert not (settings.user_data_dir("legacy") / "knowledge_overlay").exists()

    assert profile.delete_topic("java", user_id="legacy") == {"ok": True}
    assert not private.exists()
    assert (seed / "gc.md").is_file()


# ── offline eval consumers ──────────────────────────────────────────────────

def test_shared_user_corpus_hash_matches_equivalent_legacy_copy(tmp_path, monkeypatch):
    from backend.eval.rag_manifest import hash_topic_corpus

    _shared_user(tmp_path, monkeypatch)
    # A legacy user holding the same effective files must hash identically.
    twin = settings.user_knowledge_path("twin") / "java"
    twin.mkdir(parents=True)
    for rel, path in seed_knowledge.topic_read_files("shared", "java"):
        (twin / rel).write_bytes(path.read_bytes())
    settings.user_topics_path("twin").write_text(
        json.dumps({"java": {"name": "Java", "dir": "java"}}), encoding="utf-8",
    )

    shared_hash, shared_count = hash_topic_corpus("java", "shared")
    assert shared_count == 2
    assert (shared_hash, shared_count) == hash_topic_corpus("java", "twin")


def test_rag_eval_loads_shared_effective_nodes(tmp_path, monkeypatch):
    pytest.importorskip("llama_index.core")
    from backend.rag_eval import _load_topic_nodes

    _shared_user(tmp_path, monkeypatch)

    nodes = _load_topic_nodes("java", "shared")

    names = {node.metadata.get("file_name") for node in nodes}
    assert names == {"gc.md", "jit.md"}
    text = "\n".join(node.get_content() for node in nodes)
    assert "租户改写" in text and "Drop" not in text


def test_rag_recall_discovers_shared_user(tmp_path, monkeypatch):
    from backend.eval.rag_recall import _discover_user

    _shared_user(tmp_path, monkeypatch)

    assert _discover_user() == "shared"
