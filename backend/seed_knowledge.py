"""Copy-on-write views for immutable built-in knowledge files.

Only users carrying an explicit sidecar marker use the shared corpus. Existing
accounts continue to use their original per-user knowledge tree, preserving any
historical edits. The seed corpus is always read-only from tenant-facing code;
all tenant mutations go to ``knowledge_overlay`` and deletions are recorded as
tombstones.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from threading import RLock

from backend.config import settings
from backend.utils.files import (
    atomic_write_text,
    cleanup_file_lock,
    exclusive_file_lock,
    file_mutation_lock_path,
)

_SHARED_MARKER = ".seed_knowledge.json"
_SHARED_VERSION = 1
_STATE_DIR = ".seed_knowledge_state"
_IDENTITY_LOCK = RLock()
_IDENTITY_CACHE: dict[str, tuple[tuple[tuple[str, int, int], ...], str]] = {}
_INDEXABLE_SUFFIXES = frozenset({".md", ".txt", ".py"})
_RACY_WINDOW_NS = 2_000_000_000


class SeedVersionConflict(RuntimeError):
    """Raised when an optimistic If-Match version check fails on a shared file."""


def _safe_dir_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name.strip()
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or Path(name).is_absolute()
    ):
        raise ValueError("Invalid knowledge topic directory")
    return name


def _safe_relative_path(value: str) -> str | None:
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} or part.startswith(".") for part in path.parts):
        return None
    return path.as_posix()


def _marker_path(user_id: str) -> Path:
    return settings.user_data_dir(user_id) / _SHARED_MARKER


def is_seed_path(path: Path) -> bool:
    """Return True if ``path`` resides under the read-only global seed tree."""
    seed_root = (settings.base_dir / "data" / "knowledge").resolve(strict=False)
    resolved = Path(path).resolve(strict=False)
    return resolved == seed_root or seed_root in resolved.parents


def list_seed_dir_names() -> set[str]:
    """Return all top-level directory names under ``data/knowledge``."""
    seed_root = settings.base_dir / "data" / "knowledge"
    if not seed_root.is_dir():
        return set()
    return {
        entry.name
        for entry in seed_root.iterdir()
        if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith(".")
    }


def _stream_text_version(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("r", encoding="utf-8", newline=None) as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def enable_shared_seed_for_user(user_id: str) -> bool:
    """Opt in an empty/new account; never convert an existing populated library.

    Crash-consistent order: write ``.seed_knowledge.json`` first (commit point),
    then create the empty ``knowledge/`` placeholder directory.
    """
    user_root = settings.user_data_dir(user_id)
    knowledge = settings.user_knowledge_path(user_id)
    if knowledge.exists() and any(path.is_file() for path in knowledge.rglob("*")):
        # A legacy user's copy is authoritative, even if its files happen to be
        # byte-identical today. Do not guess away independent edits.
        return False
    if not (settings.base_dir / "data" / "knowledge").is_dir():
        return False
    user_root.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        _marker_path(user_id),
        json.dumps({"mode": "shared-seed", "version": _SHARED_VERSION}, separators=(",", ":")) + "\n",
    )
    knowledge.mkdir(parents=True, exist_ok=True)
    return True


def is_shared_seed_user(user_id: str) -> bool:
    """Return True for shared-seed users, False ONLY when the marker is absent.

    Corrupt JSON, unreadable permissions, or I/O errors fail closed by raising
    so callers never silently route shared-user writes into the dead legacy dir.
    """
    marker = _marker_path(user_id)
    try:
        raw = marker.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    state = json.loads(raw)
    expected = {"mode": "shared-seed", "version": _SHARED_VERSION}
    if state != expected:
        raise ValueError(f"Corrupt or unsupported shared-seed marker: {marker}")
    return True


def seed_topic_dir(topic_dir_name: str) -> Path | None:
    root = settings.base_dir / "data" / "knowledge" / _safe_dir_name(topic_dir_name)
    return root if root.is_dir() else None


def user_overlay_topic_dir(user_id: str, topic_dir_name: str) -> Path:
    return (
        settings.user_data_dir(user_id)
        / "knowledge_overlay"
        / _safe_dir_name(topic_dir_name)
    )


def _tombstone_path(user_id: str, topic_dir_name: str) -> Path:
    name = _safe_dir_name(topic_dir_name)
    return settings.user_data_dir(user_id) / _STATE_DIR / f"{name}.json"


def _tombstone_lock_path(user_id: str, topic_dir_name: str) -> Path:
    name = _safe_dir_name(topic_dir_name)
    return settings.user_data_dir(user_id) / _STATE_DIR / f".{name}.lock"


def _read_tombstones_unlocked(path: Path) -> set[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return set()
    if not isinstance(data, list):
        return set()
    return {relative for item in data if (relative := _safe_relative_path(item)) is not None}


def _write_tombstones_unlocked(path: Path, values: set[str]) -> None:
    if values:
        atomic_write_text(path, json.dumps(sorted(values), ensure_ascii=False) + "\n")
    else:
        path.unlink(missing_ok=True)


def _mutate_tombstones(
    user_id: str,
    topic_dir_name: str,
    fn: Callable[[set[str]], None],
) -> set[str]:
    """Serialize read-modify-write on ``.seed_knowledge_state/<dir>.json``."""
    path = _tombstone_path(user_id, topic_dir_name)
    lock_path = _tombstone_lock_path(user_id, topic_dir_name)
    with exclusive_file_lock(lock_path):
        current = _read_tombstones_unlocked(path)
        updated = set(current)
        fn(updated)
        if updated != current:
            _write_tombstones_unlocked(path, updated)
        return updated


def user_seed_tombstones(user_id: str, topic_dir_name: str) -> set[str]:
    path = _tombstone_path(user_id, topic_dir_name)
    if not path.exists():
        return set()
    return _read_tombstones_unlocked(path)


def _write_tombstones(user_id: str, topic_dir_name: str, values: set[str]) -> None:
    desired = set(values)

    def _replace(current: set[str]) -> None:
        current.clear()
        current.update(desired)

    _mutate_tombstones(user_id, topic_dir_name, _replace)


def remove_tombstone_entry(user_id: str, topic_dir_name: str, relative_path: str) -> None:
    relative = _safe_relative_path(relative_path)
    if relative is None:
        return
    if not _tombstone_path(user_id, topic_dir_name).exists():
        return
    _mutate_tombstones(user_id, topic_dir_name, lambda current: current.discard(relative))


def clear_topic_tombstones(user_id: str, topic_dir_name: str) -> None:
    """Remove a topic's tombstone JSON and lock sidecar when deleting the topic."""
    path = _tombstone_path(user_id, topic_dir_name)
    lock_path = _tombstone_lock_path(user_id, topic_dir_name)
    legacy_lock = file_mutation_lock_path(path)
    for target in (path, lock_path, legacy_lock):
        try:
            if target.exists() or target.is_symlink():
                target.unlink()
        except OSError:
            pass


def seed_index_identity() -> str:
    """Content identity for shared collections, stable across process restarts."""
    return _tree_identity(settings.base_dir / "data" / "knowledge")


def seed_topic_identity(topic_dir_name: str) -> str:
    """Content identity of one topic's seed directory ("missing" if absent).

    Shared collections are named per topic with this identity, so editing one
    seed topic re-embeds only that topic instead of the whole corpus.
    """
    return _tree_identity(settings.base_dir / "data" / "knowledge" / _safe_dir_name(topic_dir_name))


def _tree_identity(root: Path) -> str:
    if not root.is_dir():
        return "missing"
    files = sorted(
        path for path in root.rglob("*")
        if path.is_file()
        and not path.is_symlink()
        and path.suffix.lower() in _INDEXABLE_SUFFIXES
        # Hidden paths are not part of the tenant-visible seed view.
        and _safe_relative_path(path.relative_to(root).as_posix()) is not None
    )
    fingerprint: list[tuple[str, int, int]] = []
    for path in files:
        stat = path.stat()
        fingerprint.append((path.relative_to(root).as_posix(), stat.st_size, stat.st_mtime_ns))
    stat_key = tuple(fingerprint)
    # A same-size rewrite inside the filesystem's mtime granularity leaves the
    # stat key unchanged ("racily clean" in git terms). Only trust the cache
    # when every file is older than that window.
    newest_ns = max((mtime for _rel, _size, mtime in stat_key), default=0)
    stat_trusted = time.time_ns() - newest_ns > _RACY_WINDOW_NS
    cache_key = str(root)
    with _IDENTITY_LOCK:
        cached = _IDENTITY_CACHE.get(cache_key)
        if stat_trusted and cached is not None and cached[0] == stat_key:
            return cached[1]
        digest = hashlib.sha256()
        for relative, _size, _mtime_ns in stat_key:
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update((root / Path(relative)).read_bytes())
            digest.update(b"\0")
        identity = digest.hexdigest()[:20]
        _IDENTITY_CACHE[cache_key] = (stat_key, identity)
        return identity


def user_topic_sources(
    user_id: str,
    topic: str,
    topic_dir_name: str,
) -> tuple[Path | None, Path, set[str]] | None:
    """Return (shared seed, tenant overlay, deleted seed paths), or None for legacy users."""
    del topic  # the directory name is the actual source identity in topics.json
    if not is_shared_seed_user(user_id):
        return None
    return (
        seed_topic_dir(topic_dir_name),
        user_overlay_topic_dir(user_id, topic_dir_name),
        user_seed_tombstones(user_id, topic_dir_name),
    )


def _scan_indexable_files(root: Path | None) -> dict[str, Path]:
    if root is None or not root.is_dir():
        return {}
    found: dict[str, Path] = {}
    for path in root.rglob("*"):
        if (
            not path.is_file()
            or path.is_symlink()
            or path.suffix.lower() not in _INDEXABLE_SUFFIXES
        ):
            continue
        try:
            relative = _safe_relative_path(path.relative_to(root).as_posix())
        except ValueError:
            continue
        if relative is not None:
            found[relative] = path
    return found


def list_user_topic_files_with_origin(
    user_id: str,
    topic_dir_name: str,
) -> list[tuple[str, Path, str, bool]] | None:
    """Return ``[(rel, path, origin, restorable)]`` for shared users, or None for legacy.

    ``origin`` is ``"builtin"``, ``"modified"``, or ``"custom"``; ``restorable``
    is ``True`` only when ``origin == "modified"`` and the seed still has ``rel``.
    """
    sources = user_topic_sources(user_id, "", topic_dir_name)
    if sources is None:
        return None
    seed_dir, overlay_dir, tombstones = sources
    seed_files = _scan_indexable_files(seed_dir)
    overlay_files = _scan_indexable_files(overlay_dir)

    effective: dict[str, tuple[Path, str, bool]] = {}
    for relative, path in seed_files.items():
        if relative not in tombstones:
            effective[relative] = (path, "builtin", False)
    for relative, path in overlay_files.items():
        if relative in seed_files:
            effective[relative] = (path, "modified", True)
        else:
            effective[relative] = (path, "custom", False)
    return [
        (relative, path, origin, restorable)
        for relative, (path, origin, restorable) in sorted(effective.items())
    ]


def list_user_topic_files(
    user_id: str,
    topic_dir_name: str,
) -> list[tuple[str, Path]] | None:
    """Effective virtual directory listing as (relative name, physical read path)."""
    with_origin = list_user_topic_files_with_origin(user_id, topic_dir_name)
    if with_origin is None:
        return None
    return [(relative, path) for relative, path, _origin, _restorable in with_origin]


def list_hidden_builtin_files(
    user_id: str,
    topic_dir_name: str,
) -> list[tuple[str, int]]:
    """Return ``[(filename, size)]`` for tombstoned seed files absent from overlay."""
    sources = user_topic_sources(user_id, "", topic_dir_name)
    if sources is None:
        return []
    seed_dir, overlay_dir, tombstones = sources
    if seed_dir is None or not tombstones:
        return []
    seed_files = _scan_indexable_files(seed_dir)
    overlay_files = _scan_indexable_files(overlay_dir)
    hidden: list[tuple[str, int]] = []
    for relative in sorted(tombstones):
        if relative in overlay_files:
            continue
        seed_path = seed_files.get(relative)
        if seed_path is None:
            continue
        try:
            size = seed_path.stat().st_size
        except OSError:
            continue
        hidden.append((relative, size))
    return hidden


def topic_write_dir(user_id: str, topic_dir_name: str) -> Path:
    """Directory where tenant-authored files for a topic must be written.

    Shared-seed users write to their overlay (the indexer reads seed + overlay);
    legacy users write to their private knowledge tree.
    """
    if is_shared_seed_user(user_id):
        return user_overlay_topic_dir(user_id, topic_dir_name)
    return settings.user_knowledge_path(user_id) / _safe_dir_name(topic_dir_name)


def topic_read_files(user_id: str, topic_dir_name: str) -> list[tuple[str, Path]]:
    """Effective (relative POSIX name, physical path) list for either storage mode."""
    shared = list_user_topic_files(user_id, topic_dir_name)
    if shared is not None:
        return shared
    root = settings.user_knowledge_path(user_id) / _safe_dir_name(topic_dir_name)
    return sorted(_scan_indexable_files(root).items())


def resolve_user_topic_file(
    user_id: str,
    topic_dir_name: str,
    relative_path: str,
) -> Path | None:
    """Resolve one effective source without exposing another tenant's paths."""
    relative = _safe_relative_path(relative_path)
    if relative is None:
        return None
    sources = user_topic_sources(user_id, "", topic_dir_name)
    if sources is None:
        return None
    seed_dir, overlay_dir, tombstones = sources
    path = overlay_dir.joinpath(*relative.split("/"))
    try:
        path.resolve(strict=False).relative_to(overlay_dir.resolve(strict=False))
    except ValueError:
        return None
    if path.is_symlink():
        return None
    if path.is_file():
        return path
    if relative in tombstones:
        return None
    if seed_dir is not None:
        seed_path = seed_dir.joinpath(*relative.split("/"))
        try:
            seed_path.resolve(strict=False).relative_to(seed_dir.resolve(strict=False))
        except ValueError:
            return None
        if not seed_path.is_symlink() and seed_path.is_file():
            return seed_path
    return None


def _validated_overlay_and_seed_paths(
    overlay_dir: Path,
    seed_dir: Path | None,
    relative: str,
) -> tuple[Path, Path | None]:
    target = overlay_dir.joinpath(*relative.split("/"))
    try:
        target.resolve(strict=False).relative_to(overlay_dir.resolve(strict=False))
    except ValueError as exc:
        raise ValueError("Invalid knowledge file path") from exc
    if target.is_symlink():
        raise ValueError("Symlink knowledge files are not allowed")
    source: Path | None = None
    if seed_dir is not None:
        candidate = seed_dir.joinpath(*relative.split("/"))
        try:
            candidate.resolve(strict=False).relative_to(seed_dir.resolve(strict=False))
        except ValueError as exc:
            raise ValueError("Invalid knowledge file path") from exc
        if candidate.is_symlink():
            raise ValueError("Symlink seed files are not allowed")
        if candidate.is_file():
            source = candidate
    return target, source


def ensure_user_overlay_file(
    user_id: str,
    topic_dir_name: str,
    relative_path: str,
) -> Path:
    """Copy a seed file to its tenant overlay before mutation (copy-on-write)."""
    relative = _safe_relative_path(relative_path)
    if relative is None:
        raise ValueError("Invalid knowledge file path")
    sources = user_topic_sources(user_id, "", topic_dir_name)
    if sources is None:
        raise ValueError("User does not use shared seed knowledge")
    seed_dir, overlay_dir, _ = sources
    target, source = _validated_overlay_and_seed_paths(overlay_dir, seed_dir, relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(file_mutation_lock_path(target)):
        copied = False
        if not target.exists() and source is not None:
            fd, temporary = tempfile.mkstemp(prefix=".seed-copy-", dir=str(target.parent))
            os.close(fd)
            try:
                shutil.copy2(source, temporary)
                os.replace(temporary, target)
                copied = True
            finally:
                Path(temporary).unlink(missing_ok=True)
        if source is not None:
            # A copy-on-write replacement must mask the original seed hit too; this
            # tombstone is removed from the shared result set while the overlay copy
            # remains the tenant-visible source.
            try:
                _mutate_tombstones(user_id, topic_dir_name, lambda s: s.add(relative))
            except Exception:
                if copied:
                    target.unlink(missing_ok=True)
                raise
    return target


def delete_user_topic_file(
    user_id: str,
    topic_dir_name: str,
    relative_path: str,
    *,
    expected_version: str | None = None,
) -> bool | None:
    """Delete from an overlay and mask the seed; None means legacy user."""
    relative = _safe_relative_path(relative_path)
    if relative is None:
        raise ValueError("Invalid knowledge file path")
    sources = user_topic_sources(user_id, "", topic_dir_name)
    if sources is None:
        return None
    seed_dir, overlay_dir, _ = sources
    overlay_path, seed_path = _validated_overlay_and_seed_paths(overlay_dir, seed_dir, relative)
    tombstone_path = _tombstone_path(user_id, topic_dir_name)
    tombstone_lock = _tombstone_lock_path(user_id, topic_dir_name)
    has_overlay = False
    with (
        exclusive_file_lock(file_mutation_lock_path(overlay_path)),
        exclusive_file_lock(tombstone_lock),
    ):
        tombstones = _read_tombstones_unlocked(tombstone_path)
        has_overlay = overlay_path.is_file()
        has_seed = seed_path is not None
        if not has_overlay and (not has_seed or relative in tombstones):
            return False
        if expected_version is not None:
            effective = overlay_path if has_overlay else seed_path
            if effective is None or _stream_text_version(effective) != expected_version:
                raise SeedVersionConflict(relative)
        tombstone_changed = has_seed and relative not in tombstones
        if tombstone_changed:
            updated = set(tombstones)
            updated.add(relative)
            _write_tombstones_unlocked(tombstone_path, updated)
        try:
            if has_overlay:
                overlay_path.unlink()
        except OSError:
            if tombstone_changed:
                _write_tombstones_unlocked(tombstone_path, tombstones)
            raise
    if has_overlay:
        cleanup_file_lock(overlay_path)
    return True


def restore_user_topic_file(
    user_id: str,
    topic_dir_name: str,
    relative_path: str,
    *,
    expected_version: str | None = None,
) -> bool:
    """Restore a modified or hidden built-in seed file to its original shared state.

    Returns True if an overlay copy or tombstone was removed, False if already clean.
    Raises FileNotFoundError when the seed has no file at ``relative_path``, and
    SeedVersionConflict when ``expected_version`` mismatches the current effective file.
    """
    relative = _safe_relative_path(relative_path)
    if relative is None:
        raise ValueError("Invalid knowledge file path")
    sources = user_topic_sources(user_id, "", topic_dir_name)
    if sources is None:
        raise ValueError("User does not use shared seed knowledge")
    seed_dir, overlay_dir, _ = sources
    overlay_path, seed_path = _validated_overlay_and_seed_paths(overlay_dir, seed_dir, relative)
    if seed_path is None:
        raise FileNotFoundError(relative)

    tombstone_path = _tombstone_path(user_id, topic_dir_name)
    tombstone_lock = _tombstone_lock_path(user_id, topic_dir_name)
    has_overlay = False
    changed = False
    with (
        exclusive_file_lock(file_mutation_lock_path(overlay_path)),
        exclusive_file_lock(tombstone_lock),
    ):
        tombstones = _read_tombstones_unlocked(tombstone_path)
        has_overlay = overlay_path.is_file()
        was_tombstoned = relative in tombstones
        if expected_version is not None:
            effective = overlay_path if has_overlay else seed_path
            if _stream_text_version(effective) != expected_version:
                raise SeedVersionConflict(relative)
        if not has_overlay and not was_tombstoned:
            return False
        if was_tombstoned:
            updated = set(tombstones)
            updated.discard(relative)
            _write_tombstones_unlocked(tombstone_path, updated)
            changed = True
        try:
            if has_overlay:
                overlay_path.unlink()
                changed = True
        except OSError:
            if was_tombstoned:
                _write_tombstones_unlocked(tombstone_path, tombstones)
            raise
    if has_overlay:
        cleanup_file_lock(overlay_path)
    return changed
