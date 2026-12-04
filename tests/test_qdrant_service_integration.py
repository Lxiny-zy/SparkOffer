"""Small integration contract against an actual Qdrant HTTP service.

The ordinary unit suite uses in-process Qdrant mode for speed. CI runs this
module with ``QDRANT_INTEGRATION_URL`` set so the REST client, API-key handling,
collection creation and payload filtering are exercised against the pinned
production-compatible service version.
"""
from __future__ import annotations

import ipaddress
import json
import os
import uuid
from contextlib import ExitStack
from urllib.parse import urlsplit

import httpx
import numpy as np
import pytest
from qdrant_client import QdrantClient

from backend.vector_store.base import MemoryRecord
from backend.vector_store.qdrant_store import QdrantVectorStore
from scripts.backup_qdrant import backup_all_collections
from scripts.verify_qdrant_backup import verify_backup


def _isolated_service_url(url: str) -> str:
    # This test snapshots *every* collection. A typo in the integration URL
    # must not turn a local test into a backup of a live service.
    endpoint = urlsplit(url)
    try:
        loopback = ipaddress.ip_address(endpoint.hostname or "").is_loopback
    except ValueError:
        loopback = False
    if (not loopback or endpoint.scheme not in {"http", "https"}
            or endpoint.username is not None or endpoint.password is not None
            or endpoint.path not in {"", "/"} or endpoint.query or endpoint.fragment):
        raise ValueError("QDRANT_INTEGRATION_URL must be an isolated loopback HTTP endpoint")
    return url.rstrip("/")


@pytest.mark.parametrize("url", ["https://example.com:6333", "http://127.0.0.1:6333/shared"])
def test_qdrant_integration_rejects_nonisolated_urls(url):
    with pytest.raises(ValueError, match="isolated loopback"):
        _isolated_service_url(url)


@pytest.mark.skipif(
    not os.getenv("QDRANT_INTEGRATION_URL"),
    reason="requires QDRANT_INTEGRATION_URL and an isolated Qdrant service",
)
def test_qdrant_http_roundtrip_isolates_tenants_spaces_and_backup_restore(tmp_path, monkeypatch):
    url = _isolated_service_url(os.environ["QDRANT_INTEGRATION_URL"])
    # Keep even loopback requests local when run behind a configured HTTP proxy.
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    api_key = os.getenv("QDRANT_API_KEY") or None
    collection = f"ci_memory_{uuid.uuid4().hex}"
    restored_collection = f"ci_restored_{uuid.uuid4().hex}"

    def record(content: str, vector: list[float], space: str) -> MemoryRecord:
        return MemoryRecord(
            content=content,
            chunk_type="insight",
            topic="integration",
            session_id=f"session-{content}",
            embedding=np.asarray(vector, dtype=np.float32),
            created_at="2026-12-02T00:00:00+00:00",
            embedding_space=space,
        )

    with ExitStack() as cleanup:
        control = QdrantClient(url=url, api_key=api_key, timeout=10.0)
        cleanup.callback(control.close)
        assert not control.get_collections().collections, "Qdrant service must be empty before this test"

        def delete_if_created(name):
            if control.collection_exists(name):
                control.delete_collection(name)

        cleanup.callback(delete_if_created, collection)
        store = QdrantVectorStore(url=url, api_key=api_key, collection_name=collection)
        cleanup.callback(store.client.close)
        store.add("tenant-a", [
            record("a-space-one", [1.0, 0.0, 0.0], "space-a"),
            record("a-space-two", [0.8, 0.2, 0.0], "space-a"),
            record("a-space-old", [0.0, 1.0, 0.0], "space-b"),
        ])
        store.add("tenant-b", [record("b-private", [1.0, 0.0, 0.0], "space-a")])

        hits = store.search(
            "tenant-a",
            np.asarray([1.0, 0.0, 0.0], dtype=np.float32),
            chunk_types=["insight"],
            topic="integration",
            embedding_space="space-a",
        )
        assert [hit.content for hit in hits] == ["a-space-one", "a-space-two"]
        assert store.count("tenant-a") == 3
        assert store.count("tenant-b") == 1
        assert store.iter_embeddings(
            "tenant-a", "insight", embedding_space="space-b",
        ).keys() == {"a-space-old"}

        backup = backup_all_collections(
            qdrant_url=url, api_key=api_key or "", output_dir=tmp_path / "qdrant-backup",
        )
        assert verify_backup(backup.parent) == []
        manifest = json.loads(backup.read_text(encoding="utf-8"))
        entry, = manifest["collections"]
        assert entry["collection"] == collection
        assert not control.list_snapshots(collection), "temporary server snapshot was not removed"
        snapshot_path = backup.parent / entry["file"]
        # Register cleanup before uploading: the server can create the target
        # even if the request times out or constructing the store below fails.
        cleanup.callback(delete_if_created, restored_collection)
        with snapshot_path.open("rb") as snapshot_file:
            response = httpx.post(
                f"{url}/collections/{restored_collection}/snapshots/upload",
                params={"wait": "true"},
                headers={"api-key": api_key} if api_key else {},
                files={"snapshot": (snapshot_path.name, snapshot_file, "application/octet-stream")},
                timeout=300.0,
            )
        response.raise_for_status()
        restored_store = QdrantVectorStore(
            url=url, api_key=api_key, collection_name=restored_collection,
        )
        cleanup.callback(restored_store.client.close)
        restored_hits = restored_store.search(
            "tenant-a", np.asarray([1.0, 0.0, 0.0], dtype=np.float32),
            chunk_types=["insight"], topic="integration", embedding_space="space-a",
        )
        assert [hit.content for hit in restored_hits] == ["a-space-one", "a-space-two"]
        assert restored_store.count("tenant-a") == 3
        assert restored_store.count("tenant-b") == 1
        assert restored_store.iter_embeddings(
            "tenant-a", "insight", embedding_space="space-b",
        ).keys() == {"a-space-old"}
