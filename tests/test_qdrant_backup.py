import hashlib
import json
from types import SimpleNamespace

import pytest

from scripts import backup_qdrant
from scripts.verify_qdrant_backup import verify_backup


class _Response:
    def __init__(self, chunks):
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def raise_for_status(self):
        return None

    def iter_bytes(self):
        yield from self.chunks


class _HTTPClient:
    def __init__(self, **_kwargs):
        self.closed = False

    def stream(self, _method, url, **kwargs):
        assert "/collections/" in url and "/snapshots/" in url
        assert kwargs["headers"]["api-key"] == "test-key"
        return _Response([b"snapshot-", url.rsplit("/", 1)[-1].encode()])

    def close(self):
        self.closed = True


def test_backup_exports_every_collection_and_writes_hash_manifest(monkeypatch, tmp_path):
    created = []
    deleted = []

    class FakeQdrant:
        def __init__(self, **kwargs):
            assert kwargs["url"] == "http://qdrant.internal:6333"
            assert kwargs["api_key"] == "test-key"

        def get_collections(self):
            return SimpleNamespace(collections=[SimpleNamespace(name="kb_user_python"), SimpleNamespace(name="sparkoffer_memory")])

        def create_snapshot(self, *, collection_name, wait):
            assert wait is True
            created.append(collection_name)
            name = f"{collection_name}-snapshot"
            # The fake stream content is deterministic from the snapshot name.
            payload = b"snapshot-" + name.encode()
            return SimpleNamespace(name=name, size=len(payload))

        def delete_snapshot(self, *, collection_name, snapshot_name, wait):
            assert wait is True
            deleted.append((collection_name, snapshot_name))

        def close(self):
            pass

    monkeypatch.setattr(backup_qdrant, "QdrantClient", FakeQdrant)
    monkeypatch.setattr(backup_qdrant.httpx, "Client", _HTTPClient)
    manifest_path = backup_qdrant.backup_all_collections(
        qdrant_url="http://qdrant.internal:6333",
        api_key="test-key",
        output_dir=tmp_path / "qdrant-backup",
    )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert created == ["kb_user_python", "sparkoffer_memory"]
    assert len(deleted) == 2
    assert [entry["collection"] for entry in manifest["collections"]] == created
    for entry in manifest["collections"]:
        payload = (manifest_path.parent / entry["file"]).read_bytes()
        assert len(payload) == entry["size_bytes"]
        assert hashlib.sha256(payload).hexdigest() == entry["sha256"]
    assert verify_backup(manifest_path.parent) == []

    first_snapshot = manifest_path.parent / manifest["collections"][0]["file"]
    first_snapshot.write_bytes(b"tampered")
    assert any("mismatch" in error for error in verify_backup(manifest_path.parent))


def test_backup_refuses_nonempty_output_and_invalid_endpoint(tmp_path):
    output = tmp_path / "existing"
    output.mkdir()
    (output / "important.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        backup_qdrant.backup_all_collections(
            qdrant_url="http://qdrant.internal:6333", api_key="test-key", output_dir=output,
        )
    with pytest.raises(ValueError, match=r"http\(s\)"):
        backup_qdrant.backup_all_collections(
            qdrant_url="file:///tmp/qdrant", api_key="test-key", output_dir=tmp_path / "new",
        )


def test_backup_output_directory_lock_rejects_a_concurrent_writer_without_unlocking_owner(tmp_path):
    output = tmp_path / "locked"
    with backup_qdrant._exclusive_output_directory(output):
        lock = output / ".qdrant-backup.lock"
        assert lock.exists()
        with pytest.raises(FileExistsError, match="locked or has a stale lock"):
            with backup_qdrant._exclusive_output_directory(output):
                pytest.fail("a second writer entered a locked backup directory")
        assert lock.exists(), "a rejected writer must not remove the owner's lock"
    assert not lock.exists()


def test_backup_failure_cleans_partial_local_files_without_masking_download_error(monkeypatch, tmp_path):
    deleted = []
    streams = 0

    class FakeQdrant:
        def __init__(self, **_kwargs):
            pass

        def get_collections(self):
            return SimpleNamespace(collections=[
                SimpleNamespace(name="first"), SimpleNamespace(name="second"),
            ])

        def create_snapshot(self, *, collection_name, wait):
            assert wait is True
            return SimpleNamespace(name=f"{collection_name}-snapshot", size=0)

        def delete_snapshot(self, *, collection_name, snapshot_name, wait):
            assert wait is True
            deleted.append((collection_name, snapshot_name))
            if collection_name == "second":
                raise RuntimeError("cleanup failed")

        def close(self):
            pass

    class FailingHTTPClient:
        def __init__(self, **_kwargs):
            pass

        def stream(self, *_args, **_kwargs):
            nonlocal streams
            streams += 1
            if streams == 2:
                class InterruptedResponse(_Response):
                    def iter_bytes(self):
                        yield b"first-partial-chunk"
                        raise OSError("download failed")

                return InterruptedResponse([])
            return _Response([b"snapshot-first"])

        def close(self):
            pass

    monkeypatch.setattr(backup_qdrant, "QdrantClient", FakeQdrant)
    monkeypatch.setattr(backup_qdrant.httpx, "Client", FailingHTTPClient)
    output = tmp_path / "partial-backup"
    with pytest.raises(OSError, match="download failed") as raised:
        backup_qdrant.backup_all_collections(
            qdrant_url="http://127.0.0.1:6333",
            api_key="test-key",
            output_dir=output,
        )

    assert len(raised.value.__notes__) == 1
    assert "cleanup failed" in raised.value.__notes__[0]
    assert {collection for collection, _ in deleted} == {"first", "second"}
    assert list(output.iterdir()) == []


def test_backup_cleans_local_output_when_remote_snapshot_delete_fails(monkeypatch, tmp_path):
    class FakeQdrant:
        def __init__(self, **_kwargs):
            pass

        def get_collections(self):
            return SimpleNamespace(collections=[SimpleNamespace(name="one")])

        def create_snapshot(self, *, collection_name, wait):
            assert wait is True
            return SimpleNamespace(name="one-snapshot", size=0)

        def delete_snapshot(self, *, collection_name, snapshot_name, wait):
            assert (collection_name, snapshot_name, wait) == ("one", "one-snapshot", True)
            raise RuntimeError("remote snapshot could not be deleted")

        def close(self):
            pass

    monkeypatch.setattr(backup_qdrant, "QdrantClient", FakeQdrant)
    monkeypatch.setattr(backup_qdrant.httpx, "Client", _HTTPClient)
    output = tmp_path / "delete-failure"
    with pytest.raises(RuntimeError, match="remote snapshot could not be deleted") as raised:
        backup_qdrant.backup_all_collections(
            qdrant_url="http://127.0.0.1:6333",
            api_key="test-key",
            output_dir=output,
        )

    assert any("partial local output" in note for note in raised.value.__notes__)
    assert list(output.iterdir()) == []
