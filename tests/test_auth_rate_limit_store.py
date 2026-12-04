import importlib
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from backend.storage import auth_rate_limit_store as store
from backend.storage import database


@pytest.fixture
def isolated_rate_limit_db(monkeypatch, tmp_path):
    path = tmp_path / "auth-limit.sqlite3"
    path.touch()
    monkeypatch.setattr(database, "DB_PATH", path)
    return path


def test_limit_survives_store_reload_and_expires_by_wall_clock(
    isolated_rate_limit_db, monkeypatch,
):
    now = [1_800_000_000.0]
    monkeypatch.setattr(store, "_utc_epoch_now", lambda: now[0])
    key = "login-ip:203.0.113.17:private@example.invalid"

    assert store.check_and_record(key, 2, 60) is True
    assert store.check_and_record(key, 2, 60) is True
    assert store.check_and_record(key, 2, 60) is False

    # The new connection per operation and a module reload model process state
    # being discarded while the database remains on disk.
    reloaded = importlib.reload(store)
    assert reloaded.check_and_record(key, 2, 60) is False

    monkeypatch.setattr(reloaded, "_utc_epoch_now", lambda: now[0] + 61)
    assert reloaded.check_and_record(key, 2, 60) is True
    with sqlite3.connect(str(isolated_rate_limit_db)) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM auth_rate_limit_events WHERE expires_at < ?",
            (now[0] + 61,),
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT active_events FROM auth_rate_limit_state WHERE singleton_id = 1"
        ).fetchone()[0] == 1


def test_limit_survives_a_separate_python_process(isolated_rate_limit_db):
    key = "login-ip:203.0.113.18:cross-process@example.invalid"
    assert store.check_and_record(key, 1, 60) is True

    script = (
        "import sys; from pathlib import Path; "
        "from backend.storage import database, auth_rate_limit_store as store; "
        "database.DB_PATH = Path(sys.argv[1]); "
        f"print(store.check_and_record({key!r}, 1, 60))"
    )
    repo_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_root) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-c", script, str(isolated_rate_limit_db)],
        cwd=repo_root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.stdout.strip() == "False"


def test_rate_limit_keys_are_hashed_and_expiry_index_exists(isolated_rate_limit_db):
    private_key = "reg:198.51.100.77:person@example.invalid"

    assert store.check_and_record(private_key, 5, 3600) is True

    with sqlite3.connect(str(isolated_rate_limit_db)) as conn:
        stored_hash = conn.execute(
            "SELECT bucket_hash FROM auth_rate_limit_events"
        ).fetchone()[0]
        index_names = {
            row[1] for row in conn.execute("PRAGMA index_list(auth_rate_limit_events)")
        }
    assert private_key not in stored_hash
    assert stored_hash == store._bucket_digest(private_key)
    assert "idx_auth_rate_limit_events_expiry" in index_names


def test_concurrent_attempt_admission_never_exceeds_bucket_limit(
    isolated_rate_limit_db,
):
    def attempt(_):
        return store.check_and_record("reg:203.0.113.41", 7, 60)

    with ThreadPoolExecutor(max_workers=24) as pool:
        results = list(pool.map(attempt, range(40)))

    assert sum(results) == 7


def test_concurrent_multi_bucket_reservations_are_atomic(isolated_rate_limit_db):
    limits = [
        ("login:203.0.113.55:account-hash", 20, 60),
        ("login-ip:203.0.113.55", 5, 60),
    ]

    def attempt(_):
        return store.reserve_many(limits)

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(attempt, range(20)))

    admitted = [(ok, token) for ok, token in results if ok]
    assert len(admitted) == 5
    assert len({token for _, token in admitted}) == 5
    with sqlite3.connect(str(isolated_rate_limit_db)) as conn:
        counts = dict(conn.execute(
            "SELECT bucket_hash, COUNT(*) FROM auth_rate_limit_events GROUP BY bucket_hash"
        ))
    assert counts == {
        store._bucket_digest(limits[0][0]): 5,
        store._bucket_digest(limits[1][0]): 5,
    }


def test_independent_processes_cannot_over_admit_account_and_ip_buckets(
    isolated_rate_limit_db,
):
    account = "login:203.0.113.58:cross-process-account"
    ip = "login-ip:203.0.113.58"
    script = (
        "import sys; from pathlib import Path; "
        "from backend.storage import database, auth_rate_limit_store as store; "
        "database.DB_PATH = Path(sys.argv[1]); "
        "allowed, token = store.reserve_many([(sys.argv[2], 10, 60), (sys.argv[3], 2, 60)]); "
        "print('true' if allowed and token else 'false')"
    )
    repo_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_root) + os.pathsep + env.get("PYTHONPATH", "")
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(isolated_rate_limit_db), account, ip],
            cwd=repo_root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(8)
    ]
    outcomes = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=30)
        assert process.returncode == 0, stderr
        outcomes.append(stdout.strip())

    assert outcomes.count("true") == 2
    assert outcomes.count("false") == 6
    with sqlite3.connect(str(isolated_rate_limit_db)) as conn:
        bucket_counts = dict(conn.execute(
            "SELECT bucket_hash, COUNT(*) FROM auth_rate_limit_events GROUP BY bucket_hash"
        ))
        active_count = conn.execute(
            "SELECT active_events FROM auth_rate_limit_state WHERE singleton_id = 1"
        ).fetchone()[0]
    assert bucket_counts == {
        store._bucket_digest(account): 2,
        store._bucket_digest(ip): 2,
    }
    assert active_count == 4


def test_multi_bucket_reservation_does_not_partially_admit(isolated_rate_limit_db):
    account = "login:203.0.113.56:account-hash"
    ip = "login-ip:203.0.113.56"
    assert store.check_and_record(ip, 1, 60) is True

    assert store.reserve_many([(account, 5, 60), (ip, 1, 60)]) == (False, None)
    # The available account bucket must remain untouched when the IP bucket is
    # already full; otherwise a failed multi-key reservation leaks a slot.
    assert store.check_and_record(account, 1, 60) is True


def test_release_token_removes_only_its_request_across_its_buckets(
    isolated_rate_limit_db,
):
    account = "login:203.0.113.57:account-hash"
    ip = "login-ip:203.0.113.57"
    limits = [(account, 2, 60), (ip, 2, 60)]

    ok_a, token_a = store.reserve_many(limits)
    ok_b, token_b = store.reserve_many(limits)
    assert ok_a and ok_b and token_a != token_b
    assert store.release_many(["unrelated-bucket"], token_a) == 0
    # A foreign/mismatched bucket key cannot release either reservation row.
    assert store.reserve_many(limits) == (False, None)

    assert store.release_many([account, ip], token_a) == 2
    ok_c, token_c = store.reserve_many(limits)
    assert ok_c and token_c
    assert store.reserve_many(limits) == (False, None)

    with sqlite3.connect(str(isolated_rate_limit_db)) as conn:
        rows = conn.execute(
            "SELECT bucket_hash, event_id FROM auth_rate_limit_events ORDER BY bucket_hash"
        ).fetchall()
    assert len(rows) == 4
    assert {event_id for _bucket_hash, event_id in rows} == {token_b, token_c}


def test_storage_lock_failure_raises_closed(isolated_rate_limit_db, monkeypatch):
    holder = sqlite3.connect(str(isolated_rate_limit_db), timeout=1)
    holder.execute("BEGIN IMMEDIATE")
    monkeypatch.setattr(store, "_BUSY_TIMEOUT_SECONDS", 0.02)
    try:
        with pytest.raises(store.RateLimitStoreUnavailable):
            store.check_and_record("login-ip:198.51.100.2", 5, 60)
    finally:
        holder.rollback()
        holder.close()


def test_unavailable_database_path_is_wrapped_as_rate_limit_failure(
    monkeypatch, tmp_path,
):
    parent_file = tmp_path / "not-a-directory"
    parent_file.write_text("fixture", encoding="utf-8")
    monkeypatch.setattr(database, "DB_PATH", parent_file / "auth-limit.sqlite3")

    with pytest.raises(store.RateLimitStoreUnavailable):
        store.check_and_record("login-ip:198.51.100.3", 5, 60)


def test_active_event_cap_fails_closed_without_evicting_existing_attempts(
    isolated_rate_limit_db, monkeypatch,
):
    monkeypatch.setattr(store, "_MAX_ACTIVE_EVENTS", 1)
    assert store.check_and_record("first", 2, 60) is True
    assert store.check_and_record("first", 1, 60) is False
    with pytest.raises(store.RateLimitCapacityExceeded):
        store.check_and_record("second", 2, 60)

    with sqlite3.connect(str(isolated_rate_limit_db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM auth_rate_limit_events").fetchone()[0] == 1
        assert conn.execute(
            "SELECT active_events FROM auth_rate_limit_state WHERE singleton_id = 1"
        ).fetchone()[0] == 1
