"""Create a verified local snapshot set for every collection in Qdrant.

This utility does not run automatically. It creates one temporary server-side
snapshot at a time, streams the artifact to a new local directory, records its
SHA-256 and size, then removes that temporary server-side snapshot by default.
The Qdrant collections themselves are read-only throughout.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from qdrant_client import QdrantClient


def _safe_stem(value: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")
    return stem[:120] or "collection"


def _write_snapshot(client: httpx.Client, base_url: str, api_key: str, collection: str,
                    snapshot_name: str, destination: Path) -> dict:
    url = (
        f"{base_url}/collections/{quote(collection, safe='')}/snapshots/"
        f"{quote(snapshot_name, safe='')}"
    )
    digest = hashlib.sha256()
    size = 0
    partial = destination.with_name(destination.name + ".part")
    created_partial = False
    created_destination = False
    try:
        with client.stream("GET", url, headers={"api-key": api_key}, timeout=300.0) as response:
            response.raise_for_status()
            with partial.open("xb") as output:
                created_partial = True
                for chunk in response.iter_bytes():
                    if not chunk:
                        continue
                    output.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                output.flush()
                os.fsync(output.fileno())
        if size <= 0:
            raise RuntimeError(f"Qdrant returned an empty snapshot for {collection}")
        # A hard link publishes the fsynced file atomically without replacing
        # an existing destination if another writer raced this output path.
        os.link(partial, destination)
        created_destination = True
        partial.unlink()
    except BaseException as primary_error:
        if created_partial:
            try:
                partial.unlink(missing_ok=True)
            except OSError as cleanup_error:
                # A failed cleanup is useful to report, but must not replace
                # the original transport/write error.
                primary_error.add_note(
                    f"partial snapshot {partial.name!r} could not be removed: {cleanup_error}"
                )
        if created_destination:
            try:
                destination.unlink(missing_ok=True)
            except OSError as cleanup_error:
                primary_error.add_note(
                    f"incomplete snapshot destination {destination.name!r} "
                    f"could not be removed: {cleanup_error}"
                )
        raise

    return {
        "collection": collection,
        "snapshot_name": snapshot_name,
        "file": destination.name,
        "size_bytes": size,
        "sha256": digest.hexdigest(),
    }


@contextmanager
def _exclusive_output_directory(output_dir: Path):
    """Fail fast if another backup uses this output directory concurrently."""
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / ".qdrant-backup.lock"
    try:
        lock_stream = lock_path.open("xb")
    except FileExistsError as exc:
        raise FileExistsError(
            f"backup output directory is locked or has a stale lock: {output_dir}"
        ) from exc
    try:
        with lock_stream:
            unexpected = [path.name for path in output_dir.iterdir() if path != lock_path]
            if unexpected:
                raise FileExistsError(
                    f"backup output directory is not empty: {output_dir} "
                    f"({', '.join(sorted(unexpected))})"
                )
            yield
    except BaseException as primary_error:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError as cleanup_error:
            primary_error.add_note(
                f"backup lock {lock_path.name!r} could not be removed: {cleanup_error}"
            )
        raise
    else:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError as cleanup_error:
            raise OSError(
                f"backup finished but lock {lock_path.name!r} could not be removed; "
                "the output directory may require manual lock cleanup"
            ) from cleanup_error


def backup_all_collections(
    *,
    qdrant_url: str,
    api_key: str,
    output_dir: Path,
    keep_server_snapshots: bool = False,
) -> Path:
    parsed = urlsplit(qdrant_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("QDRANT_URL must be an http(s) URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("QDRANT_URL must not include credentials, query, or fragment")
    base_url = qdrant_url.rstrip("/")

    with _exclusive_output_directory(output_dir):
        return _backup_all_collections_locked(
            base_url=base_url,
            parsed=parsed,
            api_key=api_key,
            output_dir=output_dir,
            keep_server_snapshots=keep_server_snapshots,
        )


def _backup_all_collections_locked(
    *,
    base_url: str,
    parsed,
    api_key: str,
    output_dir: Path,
    keep_server_snapshots: bool,
) -> Path:

    qdrant = QdrantClient(url=base_url, api_key=api_key, timeout=30.0)
    http = httpx.Client(follow_redirects=False)
    entries = []
    created_files: list[Path] = []
    try:
        names = sorted(item.name for item in qdrant.get_collections().collections)
        if not names:
            raise RuntimeError("Qdrant contains no collections; refusing to write an empty backup")

        for collection in names:
            snapshot = qdrant.create_snapshot(collection_name=collection, wait=True)
            if snapshot is None or not getattr(snapshot, "name", None):
                raise RuntimeError(f"Qdrant did not return a completed snapshot for {collection}")
            snapshot_name = str(snapshot.name)
            collection_hash = hashlib.sha256(collection.encode("utf-8")).hexdigest()[:8]
            filename = (
                f"{_safe_stem(collection)[:80]}-{collection_hash}-"
                f"{_safe_stem(snapshot_name)}.snapshot"
            )
            destination = output_dir / filename
            try:
                entry = _write_snapshot(
                    http, base_url, api_key, collection, snapshot_name, destination,
                )
                # _write_snapshot returns only after atomically creating the
                # destination; before then the only possible file is its own
                # exclusive ``.part`` path, which that helper cleans.
                created_files.append(destination)
                reported_size = getattr(snapshot, "size", None)
                if reported_size not in (None, 0) and int(reported_size) != entry["size_bytes"]:
                    destination.unlink(missing_ok=True)
                    raise RuntimeError(
                        f"snapshot size mismatch for {collection}: "
                        f"Qdrant={reported_size}, downloaded={entry['size_bytes']}"
                    )
                entries.append(entry)
            except BaseException as primary_error:
                if not keep_server_snapshots:
                    try:
                        # This only deletes the temporary snapshot created by
                        # this invocation, never a collection or older snapshot.
                        qdrant.delete_snapshot(
                            collection_name=collection, snapshot_name=snapshot_name, wait=True,
                        )
                    except BaseException as cleanup_error:
                        primary_error.add_note(
                            f"Additionally, temporary Qdrant snapshot {snapshot_name!r} "
                            f"could not be deleted: {type(cleanup_error).__name__}: {cleanup_error}"
                        )
                raise
            else:
                if not keep_server_snapshots:
                    try:
                        qdrant.delete_snapshot(
                            collection_name=collection, snapshot_name=snapshot_name, wait=True,
                        )
                    except BaseException as cleanup_error:
                        cleanup_error.add_note(
                            f"This invocation will remove its partial local output for {collection!r}; "
                            f"temporary Qdrant snapshot {snapshot_name!r} may still remain."
                        )
                        raise

        manifest = {
            "format_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "qdrant_url_host": parsed.hostname,
            "collections": entries,
        }
        manifest_path = output_dir / "manifest.json"
        temporary_manifest = output_dir / "manifest.json.part"
        with temporary_manifest.open("x", encoding="utf-8", newline="\n") as stream:
            created_files.append(temporary_manifest)
            json.dump(manifest, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Same-directory hard-link publication is atomic and refuses to
        # overwrite a manifest created by another process.
        os.link(temporary_manifest, manifest_path)
        created_files.append(manifest_path)
        temporary_manifest.unlink()
        created_files.remove(temporary_manifest)
        return manifest_path
    except BaseException as primary_error:
        # The caller deliberately supplies a new/empty directory. If this run
        # fails after downloading one or more snapshots, remove only paths this
        # invocation created so the directory can be retried and no partial set
        # can be mistaken for a complete backup.
        cleanup_errors = []
        for path in created_files:
            try:
                path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                cleanup_errors.append(f"{path.name}: {cleanup_error}")
        if cleanup_errors:
            primary_error.add_note(
                "Partial backup cleanup failed; inspect these invocation-owned paths: "
                + "; ".join(cleanup_errors)
            )
        raise
    finally:
        # A transport close error must not hide the snapshot/download/manifest
        # failure that caused control to leave the function.
        try:
            http.close()
        except Exception:
            pass
        try:
            qdrant.close()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, help="new or empty local backup directory")
    parser.add_argument(
        "--keep-server-snapshots", action="store_true",
        help="retain temporary server-side snapshots after their local copies verify",
    )
    args = parser.parse_args(argv)
    url = os.getenv("QDRANT_URL", "").strip()
    api_key = os.getenv("QDRANT_API_KEY", "")
    if not url or not api_key:
        parser.error("QDRANT_URL and QDRANT_API_KEY must be set in the environment")
    try:
        manifest = backup_all_collections(
            qdrant_url=url,
            api_key=api_key,
            output_dir=args.output_dir,
            keep_server_snapshots=args.keep_server_snapshots,
        )
    except Exception as exc:
        print(f"Qdrant backup failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        for note in getattr(exc, "__notes__", ()):
            print(f"NOTE: {note}", file=sys.stderr)
        return 1
    print(f"Backup manifest: {manifest}")
    print(f"Collections backed up: {len(json.loads(manifest.read_text(encoding='utf-8'))['collections'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
