"""Store-level vector-space identity for long-term memory (bug N3).

Same-dimension embedding models must not be compared with each other: records
carry `embedding_space`, filtered search/iter only score the matching space, and
stale_records / users_with_stale_records surface what the re-embed job rewrites.
Numpy runs on the temp SQLite DB set up by conftest; qdrant on an in-process
`QdrantClient(":memory:")`.
"""
import json
import uuid

import numpy as np
import pytest
from qdrant_client import QdrantClient

from backend.storage.database import get_db
from backend.vector_store import qdrant_store as qdrant_store_module
from backend.vector_store.base import EMBEDDING_SPACE_KEY, RESERVED_METADATA_KEYS, MemoryRecord
from backend.vector_store.numpy_store import NumpyVectorStore
from backend.vector_store.qdrant_store import QdrantVectorStore


def _qdrant_store(monkeypatch, client=None):
    client = client or QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store_module, "QdrantClient", lambda **_kw: client)
    return QdrantVectorStore(url="http://unused", api_key=None, collection_name="mem_test")


@pytest.fixture(params=["numpy", "qdrant"])
def store(request, monkeypatch):
    if request.param == "numpy":
        return NumpyVectorStore()
    return _qdrant_store(monkeypatch)


@pytest.fixture
def user_id():
    # The numpy DB is shared across the test session; unique ids keep tests apart.
    return f"u-{uuid.uuid4().hex[:12]}"


def _rec(content, vec, space, *, created_at="2026-12-01T00:00:00+00:00", **meta):
    return MemoryRecord(
        content=content, chunk_type="weak_point", topic="python", session_id="s1",
        embedding=np.array(vec, dtype=np.float32), created_at=created_at,
        metadata=meta, embedding_space=space,
    )


def test_filtered_search_only_scores_matching_space(store, user_id):
    store.add(user_id, [_rec("in A", [1, 0, 0], "A"), _rec("in B", [1, 0, 0], "B")])
    query = np.array([1, 0, 0], dtype=np.float32)

    assert [h.content for h in store.search(user_id, query, embedding_space="A")] == ["in A"]
    assert {h.content for h in store.search(user_id, query)} == {"in A", "in B"}


def test_legacy_record_is_stale_and_excluded_from_filtered_search(store, user_id):
    other = f"{user_id}-fresh"
    store.add(user_id, [_rec("legacy", [0, 1, 0], None), _rec("current", [0, 1, 0], "A")])
    store.add(other, [_rec("current", [0, 1, 0], "A")])
    query = np.array([0, 1, 0], dtype=np.float32)

    assert [h.content for h in store.search(user_id, query, embedding_space="A")] == ["current"]
    stale = store.stale_records(user_id, "A")
    assert [(r.content, r.embedding_space) for r in stale] == [("legacy", None)]
    assert stale[0].embedding.shape == (0,)
    users = store.users_with_stale_records("A")
    assert user_id in users and other not in users
    assert users == sorted(users)


def test_readding_stale_record_replaces_it(store, user_id):
    created = "2026-01-02T03:04:05+00:00"
    store.add(user_id, [_rec("note", [1, 0, 0], "B", created_at=created, times_seen=3)])
    [stale] = store.stale_records(user_id, "A")
    assert stale.embedding_space == "B"

    stale.embedding = np.array([0, 0, 1], dtype=np.float32)
    stale.embedding_space = "A"
    store.add(user_id, [stale])

    assert store.count(user_id) == 1
    assert store.stale_records(user_id, "A") == []
    assert user_id not in store.users_with_stale_records("A")
    [hit] = store.search(user_id, np.array([0, 0, 1], dtype=np.float32), embedding_space="A")
    assert hit.content == "note"
    assert hit.created_at == created
    assert hit.score == pytest.approx(1.0)


def test_iter_embeddings_filters_by_space(store, user_id):
    store.add(user_id, [
        _rec("a", [1, 0, 0], "A"), _rec("b", [0, 1, 0], "B"), _rec("legacy", [0, 0, 1], None),
    ])

    assert set(store.iter_embeddings(user_id, "weak_point", embedding_space="A")) == {"a"}
    assert set(store.iter_embeddings(user_id, "weak_point")) == {"a", "b", "legacy"}


def test_stale_records_metadata_has_no_reserved_keys(store, user_id):
    # Callers may hand in metadata that collides with core/space keys; it must
    # neither override the stored space nor come back as user metadata.
    store.add(user_id, [
        _rec("late", [1, 0, 0], None, created_at="2026-02-01T00:00:00+00:00",
             times_seen=2, embedding_space="spoofed", topic="spoofed", user_id="spoofed"),
        _rec("early", [0, 1, 0], "B", created_at="2026-01-01T00:00:00+00:00", times_seen=1),
    ])

    stale = store.stale_records(user_id, "A")
    assert [r.content for r in stale] == ["early", "late"]  # created_at ascending
    assert [r.embedding_space for r in stale] == ["B", None]
    for r in stale:
        assert not RESERVED_METADATA_KEYS & r.metadata.keys()
    assert [r.metadata for r in stale] == [{"times_seen": 1}, {"times_seen": 2}]
    assert (stale[1].topic, stale[1].session_id, stale[1].chunk_type) == ("python", "s1", "weak_point")


def test_numpy_invalid_metadata_counts_as_no_space(user_id):
    conn = get_db()
    conn.execute(
        "INSERT INTO memory_vectors (chunk_type, content, topic, session_id, metadata, "
        "embedding, user_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("weak_point", "broken", None, None, "{not json",
         np.array([1, 0, 0], dtype=np.float32).tobytes(), user_id, "2026-01-01T00:00:00+00:00"),
    )
    conn.commit()
    store = NumpyVectorStore()

    query = np.array([1, 0, 0], dtype=np.float32)
    assert store.search(user_id, query, embedding_space="A") == []
    [stale] = store.stale_records(user_id, "A")
    assert (stale.content, stale.embedding_space, stale.metadata) == ("broken", None, {})


def test_numpy_space_lives_in_metadata_json(user_id):
    NumpyVectorStore().add(user_id, [_rec("x", [1, 0, 0], "A", times_seen=1)])
    raw = get_db().execute(
        "SELECT metadata FROM memory_vectors WHERE user_id = ?", (user_id,),
    ).fetchone()["metadata"]
    assert json.loads(raw) == {"times_seen": 1, EMBEDDING_SPACE_KEY: "A"}


def test_qdrant_existing_collection_gets_space_index_once(monkeypatch, user_id):
    client = QdrantClient(":memory:")
    _qdrant_store(monkeypatch, client).add(user_id, [_rec("x", [1, 0, 0], None)])

    calls = []
    real = client.create_payload_index
    monkeypatch.setattr(
        client, "create_payload_index",
        lambda collection, field, *a, **kw: (calls.append(field), real(collection, field, *a, **kw)),
    )
    fresh = _qdrant_store(monkeypatch, client)  # a new process over an existing collection
    fresh.count(user_id)
    fresh.search(user_id, np.array([1, 0, 0], dtype=np.float32), embedding_space="A")
    assert calls == [EMBEDDING_SPACE_KEY]
