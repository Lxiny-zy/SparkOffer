"""Keep the default test state away from an existing developer's user data.

Set paths during collection, before modules derive DB/config paths. Individual
tests may still install narrower fixtures; unmocked reads see an empty store.
"""
import shutil
import tempfile
from pathlib import Path

import pytest

from backend.config import settings

_original_root = settings.base_dir
_test_root = Path(tempfile.mkdtemp(prefix="sparkoffer-tests-"))
settings.base_dir = _test_root
for _name, _relative in {
    "db_path": "interviews.db", "checkpoint_db_path": "checkpoints.db",
    "resume_path": "resume", "knowledge_path": "knowledge", "high_freq_path": "high_freq",
}.items():
    setattr(settings, _name, _test_root / "data" / _relative)

# Public frozen fixture only; never copy profiles, provider config or databases.
_queries = _original_root / "data" / "eval" / "rag_queries.json"
if _queries.is_file():
    _target = _test_root / "data" / "eval" / "rag_queries.json"
    _target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_queries, _target)


def pytest_sessionstart(session):
    from backend.storage.database import init_all_tables
    init_all_tables()


@pytest.fixture(autouse=True)
def isolate_profile_history_archive():
    """Profiles in tests often reuse a user id with a different temp JSON file.

    The production archive is keyed by user id; clear only this new test-only
    sidecar between tests so one fixture's synthetic user cannot hydrate a
    different fixture's profile. Each test still exercises durable behavior
    across all operations/processes within that test.
    """
    from backend.storage import database

    conn = database._make_connection()
    try:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )}
        with conn:
            if "profile_history_archive" in tables:
                conn.execute("DELETE FROM profile_history_archive")
            if "profile_history_archive_batches" in tables:
                conn.execute("DELETE FROM profile_history_archive_batches")
    finally:
        conn.close()
