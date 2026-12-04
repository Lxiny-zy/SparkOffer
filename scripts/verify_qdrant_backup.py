"""Verify all local Qdrant snapshot files listed in a backup manifest."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path


def verify_backup(directory: Path) -> list[str]:
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format_version") != 1:
        raise ValueError("unsupported Qdrant backup manifest format")
    entries = manifest.get("collections")
    if not isinstance(entries, list) or not entries:
        raise ValueError("manifest contains no collection snapshots")
    errors = []
    seen_collections = set()
    seen_files = set()
    for entry in entries:
        collection = str(entry.get("collection") or "")
        filename = str(entry.get("file") or "")
        if not collection or not filename or Path(filename).name != filename:
            errors.append(f"invalid collection/file entry: {entry!r}")
            continue
        if collection in seen_collections:
            errors.append(f"duplicate collection entry: {collection}")
        if filename in seen_files:
            errors.append(f"duplicate snapshot file entry: {filename}")
        seen_collections.add(collection)
        seen_files.add(filename)
        path = directory / filename
        if not path.is_file():
            errors.append(f"missing snapshot file: {filename}")
            continue
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
        if size != entry.get("size_bytes"):
            errors.append(f"size mismatch: {filename}")
        if digest.hexdigest() != entry.get("sha256"):
            errors.append(f"sha256 mismatch: {filename}")
    if not errors:
        extra_files = {
            path.name for path in directory.iterdir()
            if path.is_file() and path.name not in seen_files | {"manifest.json"}
        }
        if extra_files:
            errors.append(f"unlisted files in backup directory: {', '.join(sorted(extra_files))}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup_dir", type=Path)
    args = parser.parse_args(argv)
    try:
        errors = verify_backup(args.backup_dir)
    except Exception as exc:
        print(f"Backup verification failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    manifest = json.loads((args.backup_dir / "manifest.json").read_text(encoding="utf-8"))
    print(f"Verified {len(manifest['collections'])} Qdrant collection snapshots")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
