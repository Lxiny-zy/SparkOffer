"""Lossless archive tests for bounded weak-point history projections."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend import memory
from backend.memory_evidence import WeakVectorView
from backend.storage import database
from backend.storage import profile_history_archive as archive


def _entry(field, index):
    if field == "evidence":
        return {
            "operation_id": f"session-sync:s{index}:profile",
            "source": "training",
            "session_id": f"s{index}",
            "point": f"point-{index}",
            "topic": "python",
            "observed_at": f"2026-01-{(index % 28) + 1:02d}T00:00:00+00:00",
            "questions": [{"question_id": index, "score": index % 10}],
        }
    if field == "user_reviews":
        return {
            "source": "user_correction",
            "disputed": index == 0,
            "point": "legacy disputed alias" if index == 0 else f"review-{index}",
            "note": f"source note {index}",
            "at": f"2026-02-{(index % 28) + 1:02d}T00:00:{index % 60:02d}+00:00",
        }
    if field == "disputed_point_observations":
        return {
            "session_id": f"disputed-session-{index}",
            "questions": [{"question_id": f"q-{index}", "score": 2}],
            "observed_at": f"2026-04-{(index % 28) + 1:02d}T00:00:{index % 60:02d}+00:00",
        }
    return {
        "event": "reopened",
        "session_id": f"life-{index}",
        "at": f"2026-03-{(index % 28) + 1:02d}T00:00:{index % 60:02d}+00:00",
        "previous_sr": {"last_score": index % 10},
    }


@pytest.fixture
def profile_store(tmp_path, monkeypatch):
    """Isolate both editable JSON and the additive SQLite archive per test."""
    root = tmp_path / "case"
    monkeypatch.setattr(memory.settings, "base_dir", root)
    monkeypatch.setattr(memory.settings, "db_path", root / "data" / "interviews.db")
    monkeypatch.setattr(database, "DB_PATH", root / "data" / "interviews.db")
    monkeypatch.setattr(database._local, "conn", None, raising=False)
    return root


def test_legacy_json_migrates_losslessly_and_keeps_only_recent_projection(profile_store):
    user = "archive-migration"
    path = memory._profile_path(user)
    path.parent.mkdir(parents=True, exist_ok=True)
    original = {
        "weak_points": [{
            "id": "stable-point",
            "point": "current wording",
            "topic": "python",
            "review_status": "disputed",
            "improved": False,
            "evidence": [
                ({**_entry("evidence", i), "session_id": "baseline-before-projection",
                 "questions": [{"question_id": 991, "score": 2}]}
                 if i == 0 else {**_entry("evidence", i), "session_id": None})
                for i in range(33)
            ],
            "user_reviews": [_entry("user_reviews", i) for i in range(31)],
            "lifecycle_history": [_entry("lifecycle_history", i) for i in range(29)],
        }],
        # topic memories are a different, intentionally bounded data structure;
        # weak-point archive compaction must leave their ledger untouched.
        "topic_memories": {"python": {"items": [{"id": "dream", "user_reviews": [
            {"note": f"dream-review-{i}", "at": f"2026-04-{i + 1:02d}"} for i in range(20)
        ]}] }},
        "disputed_point_observations": {
            "stable-point": [_entry("disputed_point_observations", i) for i in range(33)]
            + [_entry("disputed_point_observations", 0)],
        },
    }
    path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

    # First RMW after an upgrade archives old full JSON before compacting it.
    with memory.profile_transaction(user) as profile:
        profile.setdefault("stats", {})["total_answers"] = 1

    stored = json.loads(path.read_text(encoding="utf-8"))
    point = stored["weak_points"][0]
    assert len(point["evidence"]) == archive.PROFILE_HISTORY_LIMIT
    assert len(point["user_reviews"]) == archive.PROFILE_HISTORY_LIMIT
    assert len(point["lifecycle_history"]) == archive.PROFILE_HISTORY_LIMIT
    assert len(stored["disputed_point_observations"]["stable-point"]) == archive.PROFILE_HISTORY_LIMIT
    assert point["evidence"] == original["weak_points"][0]["evidence"][-archive.PROFILE_HISTORY_LIMIT:]
    assert stored["topic_memories"] == original["topic_memories"]

    full = memory._load_profile_with_history(user)
    restored = full["weak_points"][0]
    for field in archive.HISTORY_FIELDS:
        assert restored[field] == original["weak_points"][0][field]
    assert full["disputed_point_observations"]["stable-point"] == original["disputed_point_observations"]["stable-point"]
    assert archive.load_profile_history(user)["stable-point"]["evidence"] == original["weak_points"][0]["evidence"]
    assert len(memory.get_profile(user)["weak_points"][0]["evidence"]) == archive.PROFILE_HISTORY_LIMIT

    # The dispute alias was older than the visible JSON window, but remains an
    # owner-bound historical alias in merge and vector consumers.
    assert memory._inactive_exact(full, "legacy disputed alias", "python") == [restored]
    view = WeakVectorView(full)
    assert view.history_text("a historical answer mentioned legacy disputed alias", "python").startswith("[历史记录")
    assert view.resolve("legacy disputed alias", "python", {}) is None

    # The latest operation/session identity remains complete for retry fencing.
    assert any(item["operation_id"] == "session-sync:s0:profile" for item in restored["evidence"])
    assert any(item["session_id"] == "life-0" for item in restored["lifecycle_history"])
    assert memory._PROFILE_HISTORY_BATCH_KEY not in memory.get_profile(user)

    # Practice baseline selection also reads the full archive: the only event
    # with a source session is older than the JSON's last-K projection.
    from backend.practice import resolve_target
    target = resolve_target(user, "stable-point", "python")
    assert target["baseline_session_id"] == "baseline-before-projection"
    assert target["baseline_question_ids"] == [991]


def test_disputed_observations_migrate_losslessly_and_session_retry_survives_hot_window(profile_store):
    user = "archive-disputed-session"
    path = memory._profile_path(user)
    path.parent.mkdir(parents=True, exist_ok=True)
    source_rows = [
        {"session_id": f"s{i}", "questions": [{"question_id": f"q{i}", "score": 3}],
         "observed_at": f"2026-06-{(i % 28) + 1:02d}T00:00:00+00:00"}
        for i in range(25)
    ]
    path.write_text(json.dumps({
        "weak_points": [{
            "id": "disputed-point", "point": "disputed label", "topic": "redis",
            "review_status": "disputed", "improved": False,
            "user_reviews": [{"disputed": True, "point": "disputed label", "at": "reviewed"}],
        }],
        "disputed_point_observations": {"disputed-point": source_rows},
    }), encoding="utf-8")

    # First write archives all 25 pre-existing rows; JSON keeps only the latest K.
    with memory.profile_transaction(user) as profile:
        profile["stats"] = {"total_answers": 1}
    hot = json.loads(path.read_text(encoding="utf-8"))
    assert hot["disputed_point_observations"]["disputed-point"] == source_rows[-archive.PROFILE_HISTORY_LIMIT:]

    with memory.profile_transaction(user) as profile:
        full_rows = profile["disputed_point_observations"]["disputed-point"]
        assert full_rows == source_rows
        # This session is outside K. The old source must still fence a retry.
        assert memory._handle_inactive_observation(
            profile, profile, "disputed label", "redis", "2026-12-02T00:00:00+00:00", "s0",
            [{"topic": "redis", "score": 3, "question_id": "new-q", "weak_point": "disputed label"}],
        ) is True
        assert profile["disputed_point_observations"]["disputed-point"] == source_rows
        # A genuinely new source appends, then the bounded projection advances.
        assert memory._handle_inactive_observation(
            profile, profile, "disputed label", "redis", "2026-12-02T00:00:01+00:00", "s25",
            [{"topic": "redis", "score": 3, "question_id": "new-q", "weak_point": "disputed label"}],
        ) is True
        assert len(profile["disputed_point_observations"]["disputed-point"]) == 26

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert [row["session_id"] for row in saved["disputed_point_observations"]["disputed-point"]] == [
        *(f"s{i}" for i in range(6, 25)), "s25",
    ]
    full = memory._load_profile_with_history(user)
    assert full["disputed_point_observations"]["disputed-point"] == [*source_rows, {
        "session_id": "s25", "questions": [{"question_id": "new-q", "score": 3}],
        "observed_at": "2026-12-02T00:00:01+00:00",
    }]


def test_manual_edit_of_hot_item_adds_archive_version_without_erasing_source(profile_store):
    user = "archive-edit"
    with memory.profile_transaction(user) as profile:
        profile["weak_points"] = [{
            "id": "p", "point": "current", "topic": "python",
            "evidence": [_entry("evidence", 0)],
        }]
    path = memory._profile_path(user)
    hot = json.loads(path.read_text(encoding="utf-8"))
    edited = hot["weak_points"][0]["evidence"][0]
    edited["point"] = "manually corrected source label"
    path.write_text(json.dumps(hot, ensure_ascii=False), encoding="utf-8")

    before_save = memory._load_profile_with_history(user)["weak_points"][0]["evidence"]
    assert [row["point"] for row in before_save] == ["point-0", "manually corrected source label"]
    with memory.profile_transaction(user) as profile:
        profile["preferences"] = {"response_style": "简洁"}

    after_save = memory._load_profile_with_history(user)["weak_points"][0]["evidence"]
    assert [row["point"] for row in after_save] == ["point-0", "manually corrected source label"]
    assert len(archive.load_profile_history(user)["p"]["evidence"]) == 2


def test_non_history_transactions_reuse_published_batch_without_growth(profile_store):
    user = "archive-noop-batches"
    with memory.profile_transaction(user) as profile:
        profile["weak_points"] = [{
            "id": "p", "point": "current", "topic": "python",
            "evidence": [_entry("evidence", 0)],
        }]
    path = memory._profile_path(user)
    initial = json.loads(path.read_text(encoding="utf-8"))
    initial_token = initial[memory._PROFILE_HISTORY_BATCH_KEY]
    conn = database._make_connection()
    try:
        before = conn.execute(
            "SELECT COUNT(*) FROM profile_history_archive_batches WHERE user_id = ?", (user,),
        ).fetchone()[0]
    finally:
        conn.close()

    for index in range(100):
        with memory.profile_transaction(user) as profile:
            profile.setdefault("stats", {})["total_answers"] = index

    current = json.loads(path.read_text(encoding="utf-8"))
    assert current[memory._PROFILE_HISTORY_BATCH_KEY] == initial_token
    conn = database._make_connection()
    try:
        after = conn.execute(
            "SELECT COUNT(*) FROM profile_history_archive_batches WHERE user_id = ?", (user,),
        ).fetchone()[0]
    finally:
        conn.close()
    assert before == after == 1


def test_archive_failure_never_truncates_existing_profile_json(profile_store, monkeypatch):
    user = "archive-failure"
    path = memory._profile_path(user)
    path.parent.mkdir(parents=True, exist_ok=True)
    profile = {"weak_points": [{
        "id": "p", "point": "x", "topic": "python",
        "evidence": [_entry("evidence", i) for i in range(35)],
    }]}
    original_bytes = json.dumps(profile, ensure_ascii=False).encode("utf-8")
    path.write_bytes(original_bytes)

    def fail_archive(_user, _profile, **_kwargs):
        raise sqlite3.OperationalError("injected archive failure")

    import sqlite3
    monkeypatch.setattr(memory, "archive_profile_history", fail_archive)
    with pytest.raises(sqlite3.OperationalError, match="injected archive failure"), memory.profile_transaction(user) as current:
        current["weak_points"][0]["evidence"].append(_entry("evidence", 99))
    assert path.read_bytes() == original_bytes
    assert len(json.loads(path.read_text(encoding="utf-8"))["weak_points"][0]["evidence"]) == 35


def test_failed_profile_replace_hides_staged_archive_batch(profile_store, monkeypatch):
    from backend.utils import files as file_utils

    user = "archive-replace-failure"
    path = memory._profile_path(user)
    with memory.profile_transaction(user) as profile:
        profile["weak_points"] = [{"id": "p", "point": "x", "topic": "python", "evidence": []}]
    before = path.read_bytes()
    real_replace = file_utils.os.replace

    def fail_replace(*_args, **_kwargs):
        raise OSError("injected profile replace failure")

    monkeypatch.setattr(file_utils.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected profile replace failure"), memory.profile_transaction(user) as profile:
        profile["weak_points"][0]["evidence"].append(_entry("evidence", 7))

    assert path.read_bytes() == before
    # A durable but uncommitted batch is invisible without the JSON token.
    assert archive.load_profile_history(user) == {}
    old = memory._load_profile_with_history(user)
    assert old["weak_points"][0]["evidence"] == []
    assert not WeakVectorView(old, operation_id="session-sync:s7:profile").committed
    assert memory._PROFILE_HISTORY_BATCH_KEY not in memory.get_profile(user)
    monkeypatch.setattr(file_utils.os, "replace", real_replace)


def test_profile_token_recovers_batch_if_process_stops_before_finalize(profile_store, monkeypatch):
    user = "archive-finalize-crash"
    with memory.profile_transaction(user) as profile:
        profile["weak_points"] = [{"id": "p", "point": "x", "topic": "python", "evidence": []}]

    real_publish = memory.publish_profile_history_batch
    calls = 0

    def fail_after_replace(uid, batch_id):
        nonlocal calls
        calls += 1
        # This transaction adds the first history row, so the first finalize
        # call happens only after its atomic JSON replacement.
        if calls == 1:
            raise sqlite3.OperationalError("injected finalize crash")
        return real_publish(uid, batch_id)

    import sqlite3
    monkeypatch.setattr(memory, "publish_profile_history_batch", fail_after_replace)
    with pytest.raises(sqlite3.OperationalError, match="injected finalize crash"), memory.profile_transaction(user) as profile:
        profile["weak_points"][0]["evidence"].append(_entry("evidence", 8))

    # Simulate a restarted process: the atomic file's generation token permits
    # its staged row, then the reader finalizes it for future generations.
    assert archive.load_profile_history(user) == {}
    monkeypatch.setattr(memory, "publish_profile_history_batch", real_publish)
    assert memory._load_profile_with_history(user)["weak_points"][0]["evidence"] == [_entry("evidence", 8)]
    assert archive.load_profile_history(user)["p"]["evidence"] == [_entry("evidence", 8)]
    assert memory._PROFILE_HISTORY_BATCH_KEY not in memory.get_profile(user)


def test_cross_process_profile_writers_preserve_both_archived_histories(profile_store):
    user = "archive-multiprocess"
    with memory.profile_transaction(user) as profile:
        profile["weak_points"] = [{"id": "p", "point": "current", "topic": "python", "evidence": []}]

    root = profile_store
    repository = Path(__file__).resolve().parents[1]
    script = r'''
import os
import time
from pathlib import Path
from backend.config import settings
root = Path(os.environ["PROFILE_ARCHIVE_ROOT"])
settings.base_dir = root
settings.db_path = root / "data" / "interviews.db"
from backend.storage import database
database.DB_PATH = settings.db_path
from backend import memory
user = os.environ["PROFILE_ARCHIVE_USER"]
sid = os.environ["PROFILE_ARCHIVE_SESSION"]
with memory.profile_transaction(user) as profile:
    point = profile["weak_points"][0]
    point.setdefault("evidence", []).append({
        "operation_id": f"session-sync:{sid}:profile", "source": "training",
        "session_id": sid, "observed_at": f"2026-05-{sid[-1]}T00:00:00+00:00",
        "point": point["point"], "topic": point["topic"], "questions": [],
    })
    profile.setdefault("stats", {})["total_answers"] = profile.get("stats", {}).get("total_answers", 0) + 1
    time.sleep(0.15)  # keep the cross-process profile lock contended
'''
    env = os.environ.copy()
    env["PROFILE_ARCHIVE_ROOT"] = str(root)
    env["PROFILE_ARCHIVE_USER"] = user
    env["PYTHONPATH"] = str(repository) + os.pathsep + env.get("PYTHONPATH", "")
    workers = []
    for session in ("s1", "s2"):
        child_env = env | {"PROFILE_ARCHIVE_SESSION": session}
        workers.append(subprocess.Popen(
            [sys.executable, "-c", script], cwd=repository, env=child_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ))
    outcomes = [worker.communicate(timeout=30) + (worker.returncode,) for worker in workers]
    assert all(code == 0 for _stdout, _stderr, code in outcomes), outcomes

    full = memory._load_profile_with_history(user)
    point = full["weak_points"][0]
    assert {row["session_id"] for row in point["evidence"]} == {"s1", "s2"}
    assert point["evidence"] == archive.load_profile_history(user)["p"]["evidence"]
    assert full["stats"]["total_answers"] == 2


def test_full_history_reader_lock_prevents_mixed_json_and_archive_generations(profile_store, monkeypatch):
    user = "archive-reader-race"
    with memory.profile_transaction(user) as profile:
        profile["weak_points"] = [{
            "id": "p", "point": "current", "topic": "python",
            "evidence": [_entry("evidence", 0)],
        }]

    loaded_json = __import__("threading").Event()
    release_reader = __import__("threading").Event()
    result = {}
    original_load = memory._load_profile_unlocked

    def pause_after_json_read(uid):
        profile = original_load(uid)
        if uid == user:
            loaded_json.set()
            assert release_reader.wait(10)
        return profile

    monkeypatch.setattr(memory, "_load_profile_unlocked", pause_after_json_read)
    reader = __import__("threading").Thread(
        target=lambda: result.setdefault("profile", memory._load_profile_with_history(user)),
        daemon=True,
    )
    reader.start()
    assert loaded_json.wait(10)

    script = r'''
import os, time
from pathlib import Path
root = Path(os.environ["PROFILE_ARCHIVE_ROOT"])
from backend.config import settings
settings.base_dir = root
settings.db_path = root / "data" / "interviews.db"
from backend.storage import database
database.DB_PATH = settings.db_path
from backend import memory
print("attempting", flush=True)
with memory.profile_transaction(os.environ["PROFILE_ARCHIVE_USER"]) as profile:
    profile["weak_points"][0]["evidence"].append({
        "operation_id": "session-sync:s1:profile", "source": "training", "session_id": "s1",
        "observed_at": "2026-07-01T00:00:00+00:00", "point": "current", "topic": "python", "questions": [],
    })
print("committed", flush=True)
'''
    env = os.environ.copy()
    env["PROFILE_ARCHIVE_ROOT"] = str(profile_store)
    env["PROFILE_ARCHIVE_USER"] = user
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1]) + os.pathsep + env.get("PYTHONPATH", "")
    writer = subprocess.Popen(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert writer.stdout.readline().strip() == "attempting"
        # The reader has the cross-process lock after reading JSON. The writer
        # must not publish its row until that reader has selected its archive.
        time.sleep(0.15)
        assert writer.poll() is None
    finally:
        release_reader.set()
        reader.join(timeout=10)
    assert not reader.is_alive()
    stdout, stderr = writer.communicate(timeout=30)
    assert writer.returncode == 0, (stdout, stderr)
    assert "committed" in stdout

    first = result["profile"]["weak_points"][0]["evidence"]
    assert [row["session_id"] for row in first] == ["s0"]
    latest = memory._load_profile_with_history(user)["weak_points"][0]["evidence"]
    assert [row["session_id"] for row in latest] == ["s0", "s1"]
