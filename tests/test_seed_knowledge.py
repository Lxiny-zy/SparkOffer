from backend import seed_knowledge
from backend.config import settings


def test_new_shared_user_reads_seed_without_copy_and_keeps_tenant_overlay(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    seed = tmp_path / "data" / "knowledge" / "java"
    seed.mkdir(parents=True)
    (seed / "gc.md").write_text("seed content", encoding="utf-8")
    (tmp_path / "data" / "topics.json").write_text(
        '{"java":{"name":"Java","dir":"java"}}', encoding="utf-8",
    )

    from backend.auth import _init_user_knowledge
    _init_user_knowledge("u1")
    assert seed_knowledge.is_shared_seed_user("u1")
    assert settings.user_knowledge_path("u1").is_dir()
    assert not (settings.user_knowledge_path("u1") / "java" / "gc.md").exists()
    assert seed_knowledge.resolve_user_topic_file("u1", "java", "gc.md") == seed / "gc.md"

    replacement = seed_knowledge.ensure_user_overlay_file("u1", "java", "gc.md")
    assert replacement.read_text(encoding="utf-8") == "seed content"
    replacement.write_text("tenant edit", encoding="utf-8")
    assert seed_knowledge.user_seed_tombstones("u1", "java") == {"gc.md"}
    assert seed_knowledge.resolve_user_topic_file("u1", "java", "gc.md") == replacement
    assert seed_knowledge.list_user_topic_files("u1", "java") == [("gc.md", replacement)]

    # Another tenant sees the immutable source, not this user's overlay or mask.
    assert seed_knowledge.enable_shared_seed_for_user("u2")
    assert seed_knowledge.resolve_user_topic_file("u2", "java", "gc.md") == seed / "gc.md"
    assert not seed_knowledge.user_seed_tombstones("u2", "java")


def test_deleting_seed_file_creates_tombstone_without_touching_global_source(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    seed = tmp_path / "data" / "knowledge" / "python"
    seed.mkdir(parents=True)
    original = seed / "guide.md"
    original.write_text("shared", encoding="utf-8")
    assert seed_knowledge.enable_shared_seed_for_user("u1")

    assert seed_knowledge.delete_user_topic_file("u1", "python", "guide.md")
    assert original.read_text(encoding="utf-8") == "shared"
    assert seed_knowledge.resolve_user_topic_file("u1", "python", "guide.md") is None
    assert seed_knowledge.list_user_topic_files("u1", "python") == []
    assert seed_knowledge.user_seed_tombstones("u1", "python") == {"guide.md"}


def test_legacy_populated_user_is_not_opted_in(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "data" / "knowledge" / "python").mkdir(parents=True)
    private = settings.user_knowledge_path("legacy") / "python"
    private.mkdir(parents=True)
    (private / "edited.md").write_text("legacy source", encoding="utf-8")

    assert not seed_knowledge.enable_shared_seed_for_user("legacy")
    assert not seed_knowledge.is_shared_seed_user("legacy")
    assert seed_knowledge.user_topic_sources("legacy", "python", "python") is None


def test_shared_seed_identity_changes_when_corpus_content_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    seed = tmp_path / "data" / "knowledge" / "agent"
    seed.mkdir(parents=True)
    document = seed / "rag.md"
    document.write_text("version 1", encoding="utf-8")
    first = seed_knowledge.seed_index_identity()
    document.write_text("version 2", encoding="utf-8")

    assert seed_knowledge.seed_index_identity() != first


def test_seed_topic_identity_is_scoped_to_one_topic(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    java = tmp_path / "data" / "knowledge" / "java"
    python = tmp_path / "data" / "knowledge" / "python"
    java.mkdir(parents=True)
    python.mkdir(parents=True)
    (java / "gc.md").write_text("java v1", encoding="utf-8")
    (python / "gil.md").write_text("python v1", encoding="utf-8")
    java_before = seed_knowledge.seed_topic_identity("java")
    python_before = seed_knowledge.seed_topic_identity("python")

    (python / "gil.md").write_text("python v2!", encoding="utf-8")

    assert seed_knowledge.seed_topic_identity("java") == java_before
    assert seed_knowledge.seed_topic_identity("python") != python_before
    assert seed_knowledge.seed_topic_identity("absent") == "missing"


def test_seed_identity_ignores_hidden_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    topic = tmp_path / "data" / "knowledge" / "java"
    topic.mkdir(parents=True)
    (topic / "gc.md").write_text("seed", encoding="utf-8")
    before = seed_knowledge.seed_topic_identity("java")
    (topic / ".draft.md").write_text("hidden", encoding="utf-8")

    assert seed_knowledge.seed_topic_identity("java") == before