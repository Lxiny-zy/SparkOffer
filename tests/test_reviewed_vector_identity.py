"""The real SQLite-vector and Qdrant adapters must agree about weak point identity."""
import asyncio
import copy

import numpy as np
import pytest

from backend import memory, vector_memory as vm
from backend.storage import database
from backend.vector_store import MemoryRecord, NumpyVectorStore


def vector():
    return np.array([1, 0], dtype=np.float32)


@pytest.fixture(params=["numpy", "qdrant"])
def setup(request, monkeypatch, tmp_path):
    client = None
    conn = None
    if request.param == "numpy":
        monkeypatch.setattr(database, "DB_PATH", tmp_path / "vectors.db")
        monkeypatch.setattr(database._local, "conn", None, raising=False)
        database.init_all_tables()
        conn = database.get_db()
        store = NumpyVectorStore()
    else:
        from backend.vector_store import qdrant_store
        from qdrant_client import QdrantClient
        client = QdrantClient(":memory:")
        monkeypatch.setattr(qdrant_store, "QdrantClient", lambda **kw: client)
        store = qdrant_store.QdrantVectorStore("local-test", None, "facts")
    profiles = {}
    monkeypatch.setattr(memory, "_load_profile", lambda uid: copy.deepcopy(profiles[uid]))
    monkeypatch.setattr(memory, "_load_profile_with_history", lambda uid: copy.deepcopy(profiles[uid]))
    monkeypatch.setattr(vm, "get_vector_store", lambda: store)

    async def batch(texts):
        return [vector() for _ in texts]

    async def single(text):
        return vector()

    async def batch_with_space(texts):
        return [(vec, "fake-space") for vec in await batch(texts)]

    async def single_with_space(text):
        return await single(text), "fake-space"

    monkeypatch.setattr(vm, "_embed_batch", batch)
    monkeypatch.setattr(vm, "_embed", single)
    monkeypatch.setattr(vm, "_embed_batch_with_space", batch_with_space)
    monkeypatch.setattr(vm, "_embed_with_space", single_with_space)
    try:
        yield store, profiles
    finally:
        if client is not None:
            client.close()
        if conn is not None:
            conn.close()


def point(pid, text, topic="db", **kw):
    return {"id": pid, "point": text, "topic": topic, **kw}


def record(text, *, pid=None, topic="db", kind="weak_point", sid="same", meta=None):
    metadata = dict(meta or {})
    if pid is not None:
        metadata["weak_point_id"] = pid
    return MemoryRecord(text, kind, topic, sid, vector(), "2026-10-01T00:00:00", metadata, embedding_space="fake-space")


def search(user, *, topic=None, kinds=None):
    return asyncio.run(vm.search_memory("question", user, chunk_types=kinds, topic=topic, top_k=30))


def test_vectors_follow_id_topic_and_lifecycle_not_reused_words(setup):
    store, profiles = setup
    op = "session-sync:s:profile"
    old = point("original", "commit ordering", evidence=[{"operation_id": op, "point": "commit ordering"}])
    profiles["u"] = {"weak_points": [old]}
    asyncio.run(vm.index_session_memory(op, "db", "session on commit ordering",
        [{"point": "different extraction from the merge", "id": "spoof"}], "u", require_complete=True))
    persisted = store.search("u", vector(), chunk_types=["weak_point"])
    assert [(h.content, h.metadata["weak_point_id"]) for h in persisted] == [("commit ordering", "original")]
    assert search("u", kinds=["weak_point"])[0]["weak_point_id"] == "original"
    old["point"] = "renamed observation"
    profiles["u"]["weak_points"].append(point("replacement", "commit ordering"))
    assert not search("u", kinds=["weak_point"])
    summary, = search("u", kinds=["session_summary"])
    assert "历史记录" in summary["content"] and "session on commit ordering" in summary["content"]
    old.update(review_status="disputed")
    store.add("u", [record("renamed observation", pid="original"), record("commit ordering", pid="replacement"),
                    record("commit ordering", pid="replacement", topic="other")])
    profiles["v"] = {"weak_points": [point("replacement", "an unrelated user's observation")]}
    store.add("v", [record("an unrelated user's observation", pid="replacement")])
    assert [(r["weak_point_id"], r["topic"]) for r in search("u", kinds=["weak_point"])] == [("replacement", "db")]
    profiles["u"]["weak_points"][-1]["improved"] = True
    assert not search("u", kinds=["weak_point"])
    assert search("v", kinds=["weak_point"])[0]["content"] == "an unrelated user's observation"


def test_legacy_exact_and_ambiguous_owners_and_store_upsert(setup):
    store, profiles = setup
    profiles["u"] = {"weak_points": [point("a", "same"), point("b", "same"),
        point("c", "same", topic="cache"), point("ok", "unique"), point("older", "unrelated", improved=True)]}
    records = [record("same"), record("same", pid="a"), record("same", pid="b"), record("same", topic="cache", pid="c"),
               record("unique"), record("un", sid="partial"), record("UNIQUE", topic="other"),
               record("unique", pid="missing"), record("unique", meta={"weak_point_binding": "unresolved"})]
    store.add("u", records)
    store.add("u", records)
    assert store.count("u") == len(records)
    assert sorted(r["weak_point_id"] for r in search("u", kinds=["weak_point"])) == ["a", "b", "c", "ok"]
    assert not search("u", topic="other", kinds=["weak_point"])
    assert {r["weak_point_id"] for r in search("u", topic="cache", kinds=["weak_point"])} == {"c"}
    ret = profiles["u"]["weak_points"][-1]
    ret["evidence"] = [{"point": "unique", "operation_id": "old"}]
    assert "ok" not in [r["weak_point_id"] for r in search("u", kinds=["weak_point"])]
    # Only an attributable observation can resolve this historical ambiguity.
    store.add("u", [record("unique", pid="ok")])
    assert "ok" in [r["weak_point_id"] for r in search("u", kinds=["weak_point"])]


def test_first_documented_rename_retains_real_before_label_only(setup):
    from backend.memory_evidence import record_observations, snapshot_points

    store, profiles = setup
    original = point("p", "locking order")  # no observations, legacy stable id
    profiles["u"] = profile = {"weak_points": [original]}
    before = snapshot_points(profile)
    original.update(point="canonical new label", topic="new-topic")
    record_observations(profile, before, "u", "session-sync:s:profile", "drill", "now")
    evidence, = original["evidence"]
    assert (evidence["previous_point"], evidence["previous_topic"]) == ("locking order", "db")
    for typ in ("insight", "session_summary"):
        store.add("u", [record("older report: locking order", topic="db", kind=typ), record("other topic: locking order", topic="else", kind=typ)])
        old, = search("u", topic="db", kinds=[typ])
        assert "历史记录" in old["content"] and "older report" in old["content"]
        unrelated, = search("u", topic="else", kinds=[typ])
        assert unrelated["content"] == "other topic: locking order"


def test_rebuild_and_background_binding_do_not_publish_disputed_or_fabricated_ids(setup, monkeypatch):
    store, profiles = setup
    profiles["u"] = {"weak_points": [point("active", "field"), point("retired", "graduated", improved=True),
        point("disputed", "wrong", review_status="disputed")]}
    asyncio.run(vm.index_session_memory(None, "db", "", [point("spoofed", "field"), point("active", "unmatched")], "u"))
    assert {h.content: h.metadata for h in store.search("u", vector())}["field"]["weak_point_id"] == "active"
    profiles["u"]["weak_points"].append(point("new", "unmatched"))
    assert [r["weak_point_id"] for r in search("u")] == ["active"]
    model = type("Fake", (), {"text_cache_identity": "fake-space", "get_text_embedding_batch": lambda self, texts: [vector() for _ in texts]})()
    monkeypatch.setattr(vm, "get_embedding", lambda: model)
    vm.rebuild_index_from_profile("u")
    assert {h.metadata["weak_point_id"] for h in store.search("u", vector())} == {"active", "new"}
    # Identical numeric vectors must not make a disputed/graduated entity eligible.
    assert asyncio.run(vm.find_similar_weak_point("q", [point("d", "wrong", review_status="disputed"), point("r", "done", improved=True), point("p", "field")], "u")) == 2
