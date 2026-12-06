from pathlib import Path

from backend import indexer


def _write(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def _corpus_text(chunks):
    return "\n".join(chunk.content for chunk in chunks)


class _Node:
    def __init__(self, text, score, path):
        self.score = score
        self.metadata = {"file_path": str(path), "file_name": Path(path).name}
        self._text = text

    def get_content(self):
        return self._text


class _Retriever:
    def __init__(self, rows, top_k):
        self.rows = rows
        self.top_k = top_k

    def retrieve(self, _query):
        return self.rows[:self.top_k]


class _RetrievalIndex:
    def __init__(self, rows):
        self.rows = rows
        self.writes = []
        self.storage_context = object()

    def as_retriever(self, similarity_top_k):
        return _Retriever(self.rows, similarity_top_k)

    def insert_nodes(self, nodes, **_kwargs):
        self.writes.extend(nodes)


def test_shared_retriever_hides_tombstoned_seed_but_keeps_same_path_overlay(tmp_path):
    seed_dir = tmp_path / "seed"
    masked_path = seed_dir / "replace.md"
    base_path = seed_dir / "base.md"
    seed_index = _RetrievalIndex([
        _Node("seed original", 0.99, masked_path),
        _Node("shared base", 0.70, base_path),
    ])
    overlay_index = _RetrievalIndex([
        _Node("tenant replacement", 0.95, tmp_path / "overlay" / "replace.md"),
    ])
    index = indexer._SharedSeedOverlayIndex(
        seed_index, overlay_index, seed_dir=seed_dir,
        tombstones={"replace.md"},
    )

    rows = index.as_retriever(similarity_top_k=3).retrieve("replace")
    assert [node.get_content() for node in rows] == [
        "tenant replacement", "shared base",
    ]


def test_shared_corpus_applies_tombstones_and_keeps_tenant_overlays_isolated(
    tmp_path, monkeypatch,
):
    seed = tmp_path / "global" / "python"
    overlay_one = tmp_path / "users" / "one" / "python"
    overlay_two = tmp_path / "users" / "two" / "python"
    _write(seed / "base.md", "# Shared\nseed base content")
    _write(seed / "replace.md", "# Replace\nseed original content")
    _write(seed / "deleted.md", "# Deleted\nseed deleted content")
    _write(overlay_one / "replace.md", "# Replace\ntenant one replacement")
    _write(overlay_one / "one.md", "# Private\ntenant one private content")
    _write(overlay_two / "two.md", "# Private\ntenant two private content")

    topics_one = {"python": {"dir": "python", "enabled": True}}
    topics_two = {"python": {"dir": "python", "enabled": True}}
    indexer.save_topics(topics_one, "shared-one")
    indexer.save_topics(topics_two, "shared-two")
    monkeypatch.setattr(indexer, "_shared_seed_identity", lambda *_a: "test-seed-v1")
    monkeypatch.setattr(
        indexer,
        "_user_topic_sources",
        lambda user, _topic, _dir: (
            seed,
            overlay_one if user == "shared-one" else overlay_two,
            {"replace.md", "deleted.md"} if user == "shared-one" else set(),
        ),
    )

    with indexer._CORPUS_CACHE_LOCK:
        indexer._CORPUS_CACHE.clear()
        indexer._CORPUS_CACHE_BYTES = 0

    one = _corpus_text(indexer.load_topic_corpus("python", "shared-one"))
    two = _corpus_text(indexer.load_topic_corpus("python", "shared-two"))

    assert "seed base content" in one
    assert "tenant one replacement" in one
    assert "seed original content" not in one
    assert "seed deleted content" not in one
    assert "tenant one private content" in one
    assert "tenant two private content" not in one

    assert "seed original content" in two
    assert "seed deleted content" in two
    assert "tenant two private content" in two
    assert "tenant one private content" not in two


def test_shared_index_build_writes_only_to_tenant_overlay_and_reuses_seed(
    tmp_path, monkeypatch,
):
    seed = tmp_path / "global" / "python"
    overlay_one = tmp_path / "users" / "one" / "python"
    overlay_two = tmp_path / "users" / "two" / "python"
    _write(seed / "seed.md", "# Seed\nshared source")
    _write(overlay_one / "one.md", "# One\ntenant one")
    _write(overlay_two / "two.md", "# Two\ntenant two")
    indexer.save_topics({"python": {"dir": "python", "enabled": True}}, "shared-one")
    indexer.save_topics({"python": {"dir": "python", "enabled": True}}, "shared-two")
    monkeypatch.setattr(indexer, "_init_llama_settings", lambda: None)
    monkeypatch.setattr(indexer, "_shared_seed_identity", lambda *_a: "test-seed-v1")
    monkeypatch.setattr(
        indexer,
        "_user_topic_sources",
        lambda user, _topic, _dir: (
            seed,
            overlay_one if user == "shared-one" else overlay_two,
            set(),
        ),
    )

    calls = []

    class FakeIndex:
        def __init__(self, collection, source):
            self.collection = collection
            self.source = source
            self.writes = []
            self.storage_context = object()

        def as_retriever(self, similarity_top_k):
            raise AssertionError("retrieval should not be called in this test")

        def insert_nodes(self, nodes, **kwargs):
            self.writes.extend(nodes)

    def fake_build_source_index(**kwargs):
        calls.append(kwargs)
        return FakeIndex(kwargs["collection"], kwargs["source_dir"])

    monkeypatch.setattr(indexer, "_build_source_index", fake_build_source_index)
    monkeypatch.setattr(indexer, "_load_embedding_fingerprint", lambda _path: "test-fp")
    fake_cache = {}
    monkeypatch.setattr(indexer, "_cache_get", lambda key: fake_cache.get(key))
    monkeypatch.setattr(indexer, "_cache_set", lambda key, value, _fp: fake_cache.__setitem__(key, value) is None)

    first = indexer.build_topic_index("python", "shared-one")
    assert len(calls) == 2
    seed_call, tenant_call = calls
    assert seed_call["source_dir"] == seed
    assert tenant_call["source_dir"] == overlay_one
    assert "shared-one" not in seed_call["collection"]
    assert "shared-one" in tenant_call["collection"]

    first.insert_nodes(["tenant-write"])
    assert first.overlay_index.writes == ["tenant-write"]
    assert first.seed_index.writes == []

    indexer.build_topic_index("python", "shared-two")
    assert len(calls) == 4
    assert calls[2]["collection"] == seed_call["collection"]
    assert calls[3]["source_dir"] == overlay_two
    assert calls[3]["collection"] != tenant_call["collection"]


def test_shared_cache_revision_changes_when_tombstones_change(tmp_path, monkeypatch):
    seed = tmp_path / "global" / "python"
    overlay = tmp_path / "users" / "one" / "python"
    _write(seed / "seed.md", "# Seed\nshared source")
    indexer.save_topics({"python": {"dir": "python", "enabled": True}}, "shared-one")
    tombstones = set()
    monkeypatch.setattr(indexer, "_shared_seed_identity", lambda *_a: "test-seed-v1")
    monkeypatch.setattr(
        indexer,
        "_user_topic_sources",
        lambda *_args: (seed, overlay, tombstones),
    )

    before = indexer.topic_corpus_revision("python", "shared-one")
    tombstones.add("seed.md")
    after = indexer.topic_corpus_revision("python", "shared-one")
    assert before != after
