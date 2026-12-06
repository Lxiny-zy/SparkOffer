"""Offline tests for scripts/migrate_shared_seed.py (MIG-01..04, REL-04)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from llama_index.core.embeddings import MockEmbedding

from backend import indexer, seed_knowledge
from backend.config import settings
from backend.eval.rag_manifest import hash_topic_corpus
from backend.storage import database, rebuild_queue
from scripts import migrate_shared_seed as mig


@pytest.fixture
def migration_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    original_db = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "data" / "interviews.db"
    database.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    database._local.conn = None
    database.init_all_tables()
    rebuild_queue.ensure_tables()

    # Build a small git-tracked seed tree with v1 -> v2 history for historical blob matching.
    seed_root = tmp_path / "data" / "knowledge"
    java_seed = seed_root / "java"
    java_seed.mkdir(parents=True, exist_ok=True)
    (java_seed / "same.md").write_text("# Same\nunchanged seed\n", encoding="utf-8")
    (java_seed / "hist.md").write_text("# Hist\nv1 seed\n", encoding="utf-8")
    (java_seed / "mod.md").write_text("# Mod\nseed version\n", encoding="utf-8")
    (java_seed / "deleted.md").write_text("# Deleted\nseed only\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(tmp_path), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.name", "Tester"],
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "-C", str(tmp_path), "add", "data/knowledge"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "seed v1"], check=True, capture_output=True)

    # Update hist.md to v2 in git history
    (java_seed / "hist.md").write_text("# Hist\nv2 current seed\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "data/knowledge"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "seed v2"], check=True, capture_output=True)

    (tmp_path / "data" / "topics.json").write_text(
        json.dumps({"java": {"name": "Java", "icon": "", "dir": "java", "enabled": True}}),
        encoding="utf-8",
    )

    try:
        yield tmp_path, seed_root
    finally:
        indexer.clear_index_cache()
        conn = getattr(database._local, "conn", None)
        if conn is not None:
            conn.close()
        database.DB_PATH = original_db
        database._local.conn = original_conn


def _seed_legacy_user(tmp_path: Path, uid: str) -> Path:
    user_knowledge = settings.user_knowledge_path(uid)
    java_dir = user_knowledge / "java"
    java_dir.mkdir(parents=True, exist_ok=True)
    # CRLF identical file should still classify as identical after newline normalization
    (java_dir / "same.md").write_bytes(b"# Same\r\nunchanged seed\r\n")
    # Historical v1 seed file
    (java_dir / "hist.md").write_text("# Hist\nv1 seed\n", encoding="utf-8")
    # Modified seed file
    (java_dir / "mod.md").write_text("# Mod\nuser edited content\n", encoding="utf-8")
    # Extra private deposit file
    (java_dir / "自动沉淀.md").write_text("# Deposit\nprivate note\n", encoding="utf-8")
    # deleted.md intentionally omitted -> deleted_seed tombstone

    # Custom topic (no seed dir)
    custom_dir = user_knowledge / "redis_notes"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "cluster.md").write_text("# Redis Cluster\nslots\n", encoding="utf-8")

    topics_path = settings.user_topics_path(uid)
    topics_path.parent.mkdir(parents=True, exist_ok=True)
    topics_path.write_text(
        json.dumps({
            "java": {"name": "Java", "icon": "", "dir": "java", "enabled": True},
            "redis_notes": {"name": "Redis", "icon": "", "dir": "redis_notes", "enabled": True},
        }),
        encoding="utf-8",
    )
    return user_knowledge


def test_dry_run_classification_and_git_fallback(migration_env, monkeypatch):
    tmp_path, _seed = migration_env
    uid = "legacy-dry"
    user_knowledge = _seed_legacy_user(tmp_path, uid)

    history = mig.collect_historical_seed_hashes(tmp_path)
    assert len(history.get("java/hist.md", set())) == 2

    before_tree = {
        p.relative_to(settings.user_data_dir(uid)).as_posix(): p.read_bytes()
        for p in sorted(settings.user_data_dir(uid).rglob("*"))
        if p.is_file()
    }

    plan = mig.plan_user_migration(uid, historical_hashes=history)
    assert plan.status == "ready"
    by_dir = {t.dir_name: t for t in plan.topics}
    assert by_dir["java"].identical == ["same.md"]
    assert by_dir["java"].historical == ["hist.md"]
    assert by_dir["java"].modified == ["mod.md"]
    assert by_dir["java"].extra == ["自动沉淀.md"]
    assert by_dir["java"].deleted_seed == ["deleted.md"]
    assert by_dir["redis_notes"].custom_files == ["cluster.md"]
    assert plan.bytes_reclaimed > 0

    # Dry-run writes nothing
    after_tree = {
        p.relative_to(settings.user_data_dir(uid)).as_posix(): p.read_bytes()
        for p in sorted(settings.user_data_dir(uid).rglob("*"))
        if p.is_file()
    }
    assert after_tree == before_tree
    assert not seed_knowledge.is_shared_seed_user(uid)
    assert rebuild_queue.list_pending() == []
    assert user_knowledge.is_dir()

    # Graceful fallback when git fails
    monkeypatch.setattr(
        mig.subprocess,
        "run",
        lambda *_a, **_kw: (_ for _ in ()).throw(FileNotFoundError("git missing")),
    )
    assert mig.collect_historical_seed_hashes(tmp_path) == {}


def test_apply_no_backup_crash_safety_and_rollback(migration_env):
    tmp_path, _seed = migration_env
    uid = "legacy-apply"
    _seed_legacy_user(tmp_path, uid)
    history = mig.collect_historical_seed_hashes(tmp_path)

    # Simulate crash before marker: user remains completely legacy and readable
    with pytest.raises(RuntimeError, match="Simulated crash"):
        mig.apply_user_migration(
            uid,
            backup=False,
            historical_hashes=history,
            _fail_before_marker=True,
        )
    assert not seed_knowledge.is_shared_seed_user(uid)
    assert not (settings.user_data_dir(uid) / "knowledge_overlay").exists()
    assert not (settings.user_data_dir(uid) / seed_knowledge._STATE_DIR).exists()
    assert (settings.user_knowledge_path(uid) / "mod.md" if False else settings.user_knowledge_path(uid) / "java" / "mod.md").is_file()

    # Real apply with --no-backup
    res = mig.apply_user_migration(uid, backup=False, historical_hashes=history)
    assert res["applied"] is True
    assert res["backup_tar"] is None
    assert not list(settings.user_data_dir(uid).glob(".migration_backup_*.tar"))
    assert seed_knowledge.is_shared_seed_user(uid)
    assert seed_knowledge.user_seed_tombstones(uid, "java") == {"mod.md", "deleted.md"}

    # Effective view matches: hist.md upgraded to v2, same.md from seed, mod.md & 自动沉淀.md from overlay
    effective_java = dict(seed_knowledge.topic_read_files(uid, "java"))
    assert set(effective_java) == {"same.md", "hist.md", "mod.md", "自动沉淀.md"}
    assert "v2 current seed" in effective_java["hist.md"].read_text(encoding="utf-8")
    assert "user edited content" in effective_java["mod.md"].read_text(encoding="utf-8")
    assert dict(seed_knowledge.topic_read_files(uid, "redis_notes")).keys() == {"cluster.md"}

    # Rebuild queue has pending entries with force_invalidate=1 for both topics
    pending = {(row["user_id"], row["topic"]): row for row in rebuild_queue.list_pending()}
    assert (uid, "java") in pending and pending[(uid, "java")]["force_invalidate"] == 1
    assert (uid, "redis_notes") in pending

    # Rollback restores legacy tree byte-identically
    rb = mig.rollback_user_migration(uid)
    assert rb["status"] == "rolled_back"
    assert not seed_knowledge.is_shared_seed_user(uid)
    assert (settings.user_knowledge_path(uid) / "java" / "hist.md").read_text(encoding="utf-8") == "# Hist\nv1 seed\n"
    assert (settings.user_knowledge_path(uid) / "java" / "same.md").read_bytes() == b"# Same\r\nunchanged seed\r\n"
    assert not (settings.user_data_dir(uid) / "knowledge_overlay").exists()


def test_materialize_converts_shared_user_to_equivalent_legacy_copy(migration_env):
    _tmp_path, _seed = migration_env
    uid = "shared-mat"
    assert seed_knowledge.enable_shared_seed_for_user(uid)
    settings.user_topics_path(uid).parent.mkdir(parents=True, exist_ok=True)
    settings.user_topics_path(uid).write_text(
        json.dumps({"java": {"name": "Java", "icon": "", "dir": "java", "enabled": True}}),
        encoding="utf-8",
    )
    mod = seed_knowledge.ensure_user_overlay_file(uid, "java", "mod.md")
    mod.write_text("# Mod\ncustomized\n", encoding="utf-8")
    assert seed_knowledge.delete_user_topic_file(uid, "java", "deleted.md")

    before_hash = hash_topic_corpus("java", uid)
    out = mig.materialize_shared_user(uid)
    assert out["materialized"] is True
    assert not seed_knowledge.is_shared_seed_user(uid)
    assert not (settings.user_data_dir(uid) / "knowledge_overlay").exists()
    assert not (settings.user_data_dir(uid) / seed_knowledge._STATE_DIR).exists()
    assert hash_topic_corpus("java", uid) == before_hash


def test_qdrant_migration_invalidates_stale_legacy_collection_and_rebuilds_overlay(
    migration_env, monkeypatch,
):
    from qdrant_client import QdrantClient

    tmp_path, seed_root = migration_env
    uid = "legacy-qdrant"
    same_text = "# Same\n" + ("Java shared seed paragraph. " * 20)
    (seed_root / "java" / "same.md").write_text(same_text, encoding="utf-8")
    user_knowledge = settings.user_knowledge_path(uid)
    java_dir = user_knowledge / "java"
    java_dir.mkdir(parents=True, exist_ok=True)
    (java_dir / "same.md").write_text(same_text, encoding="utf-8")
    (java_dir / "custom.md").write_text("# Custom\n" + ("Tenant unique Redis note. " * 20), encoding="utf-8")
    settings.user_topics_path(uid).parent.mkdir(parents=True, exist_ok=True)
    settings.user_topics_path(uid).write_text(
        json.dumps({"java": {"name": "Java", "icon": "", "dir": "java", "enabled": True}}),
        encoding="utf-8",
    )

    qdrant = QdrantClient(":memory:")
    model = MockEmbedding(embed_dim=8)
    monkeypatch.setattr(indexer.LlamaSettings, "_embed_model", model)
    monkeypatch.setattr(indexer, "get_embedding", lambda: model)
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: model)
    monkeypatch.setattr(indexer, "_init_llama_settings", lambda: None)
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "mock-dim8")
    monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: True)
    monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: qdrant)

    # Build legacy collection holding both same.md and custom.md
    indexer.build_topic_index("java", uid, force_rebuild=True)
    legacy_col = indexer._kb_collection_name(uid, "java")
    legacy_points = qdrant.count(legacy_col, exact=True).count
    assert legacy_points >= 2

    # Migrate with CLI main()
    rc = mig.main([
        "--user", uid,
        "--apply",
        "--no-backup",
        "--repo-root", str(tmp_path),
    ])
    assert rc == 0
    assert not qdrant.collection_exists(legacy_col)

    # Rebuild overlay index: overlay collection holds only custom.md points (< legacy_points)
    indexer.build_topic_index("java", uid, force_rebuild=True)
    overlay_points = qdrant.count(legacy_col, exact=True).count
    assert 0 < overlay_points < legacy_points
