"""Regression and contract tests for R1-01..06, R1-16, R1-17, REL-07, MIG-07, and Contract A."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
import time
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient

from backend import auth, seed_knowledge
from backend.config import settings
from backend.embedding_tasks import TaskStatus
from backend.routers import knowledge as knowledge_router
from backend.routers import profile as profile_router
from backend.storage import database
from backend.utils.files import exclusive_file_lock


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    original_db = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "data" / "interviews.db"
    database.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    database._local.conn = None
    database.init_all_tables()

    seed = tmp_path / "data" / "knowledge" / "java"
    seed.mkdir(parents=True, exist_ok=True)
    (seed / "a.md").write_text("# A\nseed a", encoding="utf-8")
    (seed / "b.md").write_text("# B\nseed b", encoding="utf-8")
    (seed / "sub").mkdir(exist_ok=True)
    (seed / "sub" / "nested.md").write_text("# Nested\nseed nested", encoding="utf-8")

    (tmp_path / "data" / "topics.json").write_text(
        json.dumps({"java": {"name": "Java 核心", "icon": "Coffee", "dir": "java", "enabled": True}}),
        encoding="utf-8",
    )

    monkeypatch.setattr(knowledge_router, "evict_topic_cache", lambda *_a, **_kw: None)
    monkeypatch.setattr(knowledge_router, "schedule_index_rebuild", lambda *_a, **_kw: "rebuild:task-1")
    monkeypatch.setattr(knowledge_router, "topic_chunk_count", lambda *_a, **_kw: 5)
    monkeypatch.setattr(knowledge_router, "topic_index_exists", lambda *_a, **_kw: True)
    monkeypatch.setattr(knowledge_router, "_upload_promote_lock", None)

    try:
        yield tmp_path, seed
    finally:
        conn = getattr(database._local, "conn", None)
        if conn is not None:
            conn.close()
        database.DB_PATH = original_db
        database._local.conn = original_conn


def _client_for(user_id: str) -> TestClient:
    app = FastAPI()
    app.include_router(knowledge_router.router)
    app.include_router(profile_router.router)
    app.dependency_overrides[auth.get_current_user] = lambda: user_id
    app.dependency_overrides[knowledge_router.get_current_user] = lambda: user_id
    app.dependency_overrides[profile_router.get_current_user] = lambda: user_id
    return TestClient(app)


# ── R1-01 (KB-03): Serialized tombstone mutations ────────────────────────────


def test_r1_01_concurrent_cow_and_delete_preserve_both_tombstones(isolated_env):
    _tmp, _seed = isolated_env
    uid = "u-r1-01"
    auth._init_user_knowledge(uid)

    barrier = threading.Barrier(2, timeout=5)
    errors: list[BaseException] = []

    def do_cow() -> None:
        try:
            barrier.wait()
            seed_knowledge.ensure_user_overlay_file(uid, "java", "a.md")
        except (OSError, ValueError, RuntimeError, threading.BrokenBarrierError) as exc:
            errors.append(exc)

    def do_delete() -> None:
        try:
            barrier.wait()
            seed_knowledge.delete_user_topic_file(uid, "java", "b.md")
        except (OSError, ValueError, RuntimeError, threading.BrokenBarrierError) as exc:
            errors.append(exc)

    t1 = threading.Thread(target=do_cow)
    t2 = threading.Thread(target=do_delete)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert not errors
    assert seed_knowledge.user_seed_tombstones(uid, "java") == {"a.md", "b.md"}
    assert (seed_knowledge._tombstone_lock_path(uid, "java")).exists()


# ── R1-02 (KB-04): Locked If-Match check on shared-mode delete ───────────────


def test_r1_02_shared_delete_checks_if_match_inside_lock(isolated_env, monkeypatch):
    _tmp, seed = isolated_env
    uid = "u-r1-02"
    auth._init_user_knowledge(uid)

    v1 = hashlib.sha256((seed / "a.md").read_text(encoding="utf-8").encode("utf-8")).hexdigest()
    orig_delete = knowledge_router.delete_user_topic_file

    def save_before_delete(user_id, topic_dir_name, rel_filename, *, expected_version=None):
        overlay = seed_knowledge.ensure_user_overlay_file(user_id, topic_dir_name, rel_filename)
        overlay.write_text("# A\nconcurrent v2 edit", encoding="utf-8")
        return orig_delete(
            user_id,
            topic_dir_name,
            rel_filename,
            expected_version=expected_version,
        )

    monkeypatch.setattr(knowledge_router, "delete_user_topic_file", save_before_delete)

    client = _client_for(uid)
    res = client.delete("/api/knowledge/java/core/a.md", headers={"If-Match": v1})
    assert res.status_code == 409
    overlay_path = seed_knowledge.user_overlay_topic_dir(uid, "java") / "a.md"
    assert overlay_path.read_text(encoding="utf-8") == "# A\nconcurrent v2 edit"


# ── R1-03 (KB-05): Never create lock sidecars in data/knowledge ───────────────


def test_r1_03_reading_seed_files_never_writes_locks_in_seed_tree(isolated_env):
    tmp_path, seed = isolated_env
    uid = "u-r1-03"
    auth._init_user_knowledge(uid)

    before_entries = sorted(p.relative_to(seed).as_posix() for p in seed.rglob("*"))

    client = _client_for(uid)
    assert client.get("/api/knowledge/java/core").status_code == 200
    assert client.get("/api/knowledge/java/core/a.md").status_code == 200
    assert client.get("/api/knowledge/java/core/a.md?offset=0&limit=5").status_code == 200
    assert client.get("/api/knowledge/java/core/a.md/raw").status_code == 200

    after_entries = sorted(p.relative_to(seed).as_posix() for p in seed.rglob("*"))
    assert after_entries == before_entries
    assert not list(seed.rglob("*.lock"))

    with pytest.raises(PermissionError), exclusive_file_lock(seed / ".a.md.lock"):
        pass

    if os.name != "nt":
        seed_root = tmp_path / "data" / "knowledge"
        os.chmod(seed, 0o555)
        os.chmod(seed_root, 0o555)
        try:
            assert client.get("/api/knowledge/java/core/a.md").status_code == 200
        finally:
            os.chmod(seed, 0o755)
            os.chmod(seed_root, 0o755)


# ── R1-04 (KB-09) & R1-17 (OPS-09): Crash-consistent registration & no login conversion ──


def test_r1_04_and_r1_17_crash_consistent_registration_and_login_never_converts_legacy(
    isolated_env, monkeypatch,
):
    _tmp_path, _seed = isolated_env

    # R1-04: marker written before empty knowledge dir; partial state repaired on login/boot
    uid_new = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4"
    marker_seen_during_mkdir: list[bool] = []
    orig_mkdir = Path.mkdir

    def spy_mkdir(self, *args, **kwargs):
        if self == settings.user_knowledge_path(uid_new):
            marker_seen_during_mkdir.append(seed_knowledge._marker_path(uid_new).is_file())
            raise OSError("simulated crash before knowledge.mkdir")
        return orig_mkdir(self, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "mkdir", spy_mkdir)
        with pytest.raises(OSError, match="simulated crash"):
            seed_knowledge.enable_shared_seed_for_user(uid_new)

    assert marker_seen_during_mkdir == [True]
    assert seed_knowledge.is_shared_seed_user(uid_new)
    assert not settings.user_knowledge_path(uid_new).exists()

    auth._repair_existing_user_knowledge(uid_new)
    assert settings.user_knowledge_path(uid_new).is_dir()
    assert settings.user_topics_path(uid_new).is_file()

    # R1-17: existing legacy user with empty or missing knowledge/ stays legacy on login & startup
    conn = database.get_db()
    legacy_empty_id = "11112222333344441111222233334444"
    legacy_missing_id = "55556666777788885555666677778888"
    pw_hash = auth._hash_password("secret-pass")
    conn.execute(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        (legacy_empty_id, "empty@example.com", pw_hash, "Empty"),
    )
    conn.execute(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        (legacy_missing_id, "missing@example.com", pw_hash, "Missing"),
    )
    conn.commit()

    settings.user_knowledge_path(legacy_empty_id).mkdir(parents=True, exist_ok=True)
    settings.user_topics_path(legacy_empty_id).write_text("{}", encoding="utf-8")
    settings.user_data_dir(legacy_missing_id).mkdir(parents=True, exist_ok=True)
    settings.user_topics_path(legacy_missing_id).write_text("{}", encoding="utf-8")

    assert auth.authenticate_user("empty@example.com", "secret-pass") is not None
    assert auth.authenticate_user("missing@example.com", "secret-pass") is not None
    assert not seed_knowledge.is_shared_seed_user(legacy_empty_id)
    assert not seed_knowledge.is_shared_seed_user(legacy_missing_id)

    # ensure_default_user for an existing legacy owner also must NOT convert to shared-seed
    monkeypatch.setattr(auth.settings, "default_email", "owner-legacy@example.com")
    monkeypatch.setattr(auth.settings, "default_password", "owner-secret-pw")
    owner_uid = auth._default_user_id("owner-legacy@example.com")
    conn.execute(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        (owner_uid, "owner-legacy@example.com", auth._hash_password("owner-secret-pw"), "Owner"),
    )
    conn.commit()
    settings.user_knowledge_path(owner_uid).mkdir(parents=True, exist_ok=True)
    auth.ensure_default_user()
    assert not seed_knowledge.is_shared_seed_user(owner_uid)

    # Brand-new user creation DOES opt into shared-seed
    monkeypatch.setattr(auth.settings, "allow_registration", True)
    monkeypatch.setattr(auth.settings, "invite_code", "")
    created = auth.create_user("brandnew@example.com", "new-password-123")
    assert seed_knowledge.is_shared_seed_user(created["id"])


# ── R1-05 (KB-14): is_shared_seed_user fails closed on non-ENOENT errors ─────


def test_r1_05_is_shared_seed_user_fails_closed_except_file_not_found(isolated_env, monkeypatch):
    uid = "u-r1-05"
    assert seed_knowledge.is_shared_seed_user(uid) is False

    marker = seed_knowledge._marker_path(uid)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        seed_knowledge.is_shared_seed_user(uid)

    marker.write_text('{"mode":"legacy","version":99}', encoding="utf-8")
    with pytest.raises(ValueError, match="Corrupt or unsupported"):
        seed_knowledge.is_shared_seed_user(uid)

    def raise_perm(self, *args, **kwargs):
        raise PermissionError("EACCES")

    monkeypatch.setattr(Path, "read_text", raise_perm)
    with pytest.raises(PermissionError):
        seed_knowledge.is_shared_seed_user(uid)


# ── R1-06 (FE-08 / KB-11 / KB-15): CAS & quota before CoW + identical skip ────


def test_r1_06_cow_after_cas_and_quota_and_identical_skip(isolated_env, monkeypatch):
    _tmp, seed = isolated_env
    uid = "u-r1-06"
    auth._init_user_knowledge(uid)
    client = _client_for(uid)
    overlay_a = seed_knowledge.user_overlay_topic_dir(uid, "java") / "a.md"

    # 1. Stale expected_version -> 409 and NO overlay file / NO tombstone
    res_409 = client.put(
        "/api/knowledge/java/core/a.md",
        json={"content": "updated", "expected_version": "0" * 64},
    )
    assert res_409.status_code == 409
    assert not overlay_a.exists()
    assert seed_knowledge.user_seed_tombstones(uid, "java") == set()

    # 2. Quota exceeded -> 413 and NO overlay file / NO tombstone
    monkeypatch.setattr(settings, "knowledge_upload_quota_bytes", 3)
    res_413 = client.put(
        "/api/knowledge/java/core/a.md",
        json={"content": "too long content"},
    )
    assert res_413.status_code == 413
    assert not overlay_a.exists()
    assert seed_knowledge.user_seed_tombstones(uid, "java") == set()
    monkeypatch.setattr(settings, "knowledge_upload_quota_bytes", 10 * 1024 * 1024)

    # 3. Identical content -> 200 and NO overlay / NO tombstone
    res_same = client.put(
        "/api/knowledge/java/core/a.md",
        json={"content": "# A\nseed a"},
    )
    assert res_same.status_code == 200
    assert not overlay_a.exists()
    assert seed_knowledge.user_seed_tombstones(uid, "java") == set()

    # 4. generate_core_knowledge routes through ensure_user_overlay_file & tombstones seed README.md
    (seed / "README.md").write_text("# Seed README\n", encoding="utf-8")
    readme_overlay = seed_knowledge.user_overlay_topic_dir(uid, "java") / "README.md"
    knowledge_router._write_generated_readme(uid, "java", readme_overlay, "# Generated README\n")
    assert readme_overlay.read_text(encoding="utf-8") == "# Generated README\n"
    assert "README.md" in seed_knowledge.user_seed_tombstones(uid, "java")


# ── R1-16 (FE-07): Nested relative paths in /core for both legacy and shared ──


def test_r1_16_nested_relative_paths_round_trip_for_shared_and_legacy(isolated_env):
    _tmp, _seed = isolated_env
    shared_uid = "u-nested-shared"
    auth._init_user_knowledge(shared_uid)

    legacy_uid = "u-nested-legacy"
    legacy_dir = settings.user_knowledge_path(legacy_uid) / "java" / "sub"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "nested.md").write_text("# Legacy Nested\nv1", encoding="utf-8")
    settings.user_topics_path(legacy_uid).parent.mkdir(parents=True, exist_ok=True)
    settings.user_topics_path(legacy_uid).write_text(
        json.dumps({"java": {"name": "Java", "icon": "", "dir": "java", "enabled": True}}),
        encoding="utf-8",
    )

    for uid in (shared_uid, legacy_uid):
        client = _client_for(uid)
        listing = client.get("/api/knowledge/java/core").json()
        names = [item["filename"] for item in listing]
        assert "sub/nested.md" in names

        detail = client.get("/api/knowledge/java/core/sub/nested.md")
        assert detail.status_code == 200
        ver = detail.json()["version"]

        put_res = client.put(
            "/api/knowledge/java/core/sub/nested.md",
            json={"content": "# Nested Updated", "expected_version": ver},
        )
        assert put_res.status_code == 200
        new_ver = put_res.json()["version"]

        del_res = client.delete(
            "/api/knowledge/java/core/sub/nested.md",
            headers={"If-Match": new_ver},
        )
        assert del_res.status_code == 200
        assert client.get("/api/knowledge/java/core/sub/nested.md").status_code == 404


# ── REL-07 (OPS-15) & MIG-07: Delete topic clears tombstones & seed collision guard ──


def test_rel_07_and_mig_07_delete_topic_clears_tombstones_and_seed_collision(
    isolated_env, monkeypatch,
):
    _tmp, _seed = isolated_env
    uid = "u-rel-07"
    auth._init_user_knowledge(uid)
    seed_knowledge.delete_user_topic_file(uid, "java", "a.md")
    assert seed_knowledge._tombstone_path(uid, "java").exists()

    monkeypatch.setattr(profile_router, "invalidate_topic_index", lambda *_a, **_kw: None)
    monkeypatch.setattr(profile_router, "delete_topic_cards", lambda **_kw: 0)

    client = _client_for(uid)
    assert client.delete("/api/topics/java").status_code == 200
    assert not seed_knowledge._tombstone_path(uid, "java").exists()
    assert not seed_knowledge._tombstone_lock_path(uid, "java").exists()

    # Case-variant or sanitized collision against built-in seed dir is rejected (409)
    assert client.post("/api/topics", json={"name": "My Java", "key": "JAVA"}).status_code == 409
    assert client.post("/api/topics", json={"name": "My Java", "key": "java/"}).status_code == 409

    # Explicit exact built-in re-add still succeeds with clean (empty) tombstones
    readd = client.post("/api/topics", json={"name": "Java", "key": "java"})
    assert readd.status_code == 200
    assert seed_knowledge.user_seed_tombstones(uid, "java") == set()
    assert {"a.md", "b.md", "sub/nested.md"} <= {
        rel for rel, _ in seed_knowledge.list_user_topic_files(uid, "java")
    }


# ── Contract A: FE4-01, FE4-02, FE4-03, FE4-04, FE4-06, FE4-13 ───────────────


def test_contract_a_origins_hidden_builtins_and_restore(isolated_env):
    _tmp, _seed = isolated_env
    uid = "u-contract-core"
    auth._init_user_knowledge(uid)
    client = _client_for(uid)

    # Edit a.md -> modified, delete b.md -> hidden, create c.md -> custom
    assert client.put("/api/knowledge/java/core/a.md", json={"content": "# Modified A"}).status_code == 200
    assert client.delete("/api/knowledge/java/core/b.md").status_code == 200
    assert client.post("/api/knowledge/java/core", json={"filename": "c.md", "content": "# Custom C"}).status_code == 200

    listing = {item["filename"]: item for item in client.get("/api/knowledge/java/core").json()}
    assert listing["a.md"]["origin"] == "modified"
    assert listing["a.md"]["restorable"] is True
    assert listing["sub/nested.md"]["origin"] == "builtin"
    assert listing["sub/nested.md"]["restorable"] is False
    assert listing["c.md"]["origin"] == "custom"
    assert listing["c.md"]["restorable"] is False
    assert "b.md" not in listing

    # Hidden builtins lists only b.md (not modified a.md)
    hidden = client.get("/api/knowledge/java/hidden-builtins").json()
    assert hidden == {"items": [{"filename": "b.md", "size": (_seed / "b.md").stat().st_size}]}

    # Restore custom-only file returns 404
    assert client.post("/api/knowledge/java/core/c.md/restore").status_code == 404

    # Restore modified a.md with stale If-Match returns 409, valid If-Match succeeds
    assert client.post(
        "/api/knowledge/java/core/a.md/restore",
        headers={"If-Match": "0" * 64},
    ).status_code == 409
    res_restore_a = client.post(
        "/api/knowledge/java/core/a.md/restore",
        headers={"If-Match": listing["a.md"]["version"]},
    )
    assert res_restore_a.status_code == 200
    assert res_restore_a.json() == {"status": "ok", "filename": "a.md", "task_id": "rebuild:task-1"}

    # Restore hidden b.md
    res_restore_b = client.post("/api/knowledge/java/core/b.md/restore")
    assert res_restore_b.status_code == 200
    assert client.get("/api/knowledge/java/hidden-builtins").json() == {"items": []}

    after = {item["filename"]: item for item in client.get("/api/knowledge/java/core").json()}
    assert after["a.md"]["origin"] == "builtin"
    assert after["a.md"]["content"] == "# A\nseed a"
    assert after["b.md"]["origin"] == "builtin"

    # Legacy user returns origin=None and restorable=False
    legacy_uid = "u-contract-legacy"
    legacy_dir = settings.user_knowledge_path(legacy_uid) / "java"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "own.md").write_text("# Own", encoding="utf-8")
    settings.user_topics_path(legacy_uid).parent.mkdir(parents=True, exist_ok=True)
    settings.user_topics_path(legacy_uid).write_text(
        json.dumps({"java": {"name": "Java", "icon": "", "dir": "java", "enabled": True}}),
        encoding="utf-8",
    )
    legacy_items = _client_for(legacy_uid).get("/api/knowledge/java/core").json()
    assert legacy_items[0]["origin"] is None
    assert legacy_items[0]["restorable"] is False
    assert _client_for(legacy_uid).get("/api/knowledge/java/hidden-builtins").json() == {"items": []}


def test_contract_a_upload_saved_items_and_overview_and_rebuild_status(isolated_env, monkeypatch):
    _tmp, seed = isolated_env
    uid = "u-contract-meta"
    auth._init_user_knowledge(uid)

    # Touch seed file to a recent timestamp — shared overview last_updated must ignore it
    now_ts = time.time()
    os.utime(seed / "a.md", (now_ts, now_ts))

    class FakeQueue:
        def __init__(self):
            self._items = [
                TaskStatus(
                    task_id="rebuild:other:java",
                    user_id="other",
                    topic="java",
                    label="重建 Java",
                    state="pending",
                    submitted_at=100.0,
                    file_count=3,
                ),
                TaskStatus(
                    task_id=f"rebuild:{uid}:java",
                    user_id=uid,
                    topic="java",
                    label="重建 Java 核心",
                    state="pending",
                    submitted_at=200.0,
                    file_count=3,
                ),
            ]
            self._items[1].origin_request_id = "req-abc-123"
            self._items[1].max_retries = 2

        def list_statuses(self, user_id=None, task_id_prefix=None, limit=50):
            items = list(self._items)
            if user_id:
                items = [s for s in items if s.user_id == user_id]
            if task_id_prefix:
                items = [s for s in items if s.task_id.startswith(task_id_prefix)]
            items.sort(key=lambda s: s.submitted_at, reverse=True)
            return items[:limit]

        def get_status(self, task_id):
            return next((s for s in self._items if s.task_id == task_id), None)

    fake_queue = FakeQueue()
    monkeypatch.setattr(knowledge_router, "get_task_queue", lambda: fake_queue)

    client = _client_for(uid)
    overview = client.get("/api/knowledge/overview").json()
    assert overview["is_shared_seed"] is True
    java_ov = overview["topics"]["java"]
    assert java_ov["is_shared_seed"] is True
    assert java_ov["last_updated"] == 0
    assert java_ov["last_any_update_at"] == 0
    assert java_ov["builtin_updated_at"] > 0
    assert java_ov["index_state"] == "queued"
    assert java_ov["queue_position"] == 2
    assert java_ov["last_error_request_id"] is None

    status_res = client.get("/api/knowledge/rebuild-status").json()
    task = status_res["tasks"][0]
    assert task["topic_name"] == "Java 核心"
    assert task["queue_position"] == 2
    assert task["origin_request_id"] == "req-abc-123"
    assert task["max_retries"] == 2
    assert isinstance(task["is_initial_seed_build"], bool)

    # Failed state exposes last_error_request_id
    fake_queue._items[1].state = "failed"
    overview_failed = client.get("/api/knowledge/overview").json()["topics"]["java"]
    assert overview_failed["index_state"] == "failed"
    assert overview_failed["queue_position"] is None
    assert overview_failed["last_error_request_id"] == "req-abc-123"

    # Upload colliding with built-in a.md + fresh upload fresh.py
    up_res = asyncio.run(
        knowledge_router.upload_core_knowledge(
            "java",
            [
                UploadFile(filename="a.md", file=BytesIO(b"# Renamed")),
                UploadFile(filename="fresh.py", file=BytesIO(b"x = 1\n")),
            ],
            user_id=uid,
        )
    )
    assert up_res["saved"] == ["a (1).md", "fresh.py"]
    assert up_res["saved_items"] == [
        {"saved_as": "a (1).md", "original_name": "a.md", "renamed": True},
        {"saved_as": "fresh.py", "original_name": "fresh.py", "renamed": False},
    ]
