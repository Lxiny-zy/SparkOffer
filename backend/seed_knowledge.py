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
from pathlib import Path, PurePosixPath
from threading import RLock

from backend.config import settings
from backend.utils.files import atomic_write_text

_SHARED_MARKER = ".seed_knowledge.json"
_SHARED_VERSION = 1
_STATE_DIR = ".seed_knowledge_state"
_IDENTITY_LOCK = RLock()
_IDENTITY_CACHE: dict[str, tuple[tuple[tuple[str, int, int], ...], str]] = {}
_INDEXABLE_SUFFIXES = frozenset({".md", ".txt", ".py"})
_RACY_WINDOW_NS = 2_000_000_000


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


def enable_shared_seed_for_user(user_id: str) -> bool:
    """Opt in an empty/new account; never convert an existing populated library."""
    user_root = settings.user_data_dir(user_id)
    knowledge = settings.user_knowledge_path(user_id)
    if knowledge.exists():
        # A legacy user's copy is authoritative, even if its files happen to be
        # byte-identical today. Do not guess away independent edits.
        if any(path.is_file() for path in knowledge.rglob("*")):
            return False
    if not (settings.base_dir / "data" / "knowledge").is_dir():
        return False
    user_root.mkdir(parents=True, exist_ok=True)
    knowledge.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        _marker_path(user_id),
        json.dumps({"mode": "shared-seed", "version": _SHARED_VERSION}, separators=(",", ":")) + "\n",
    )
    return True


def is_shared_seed_user(user_id: str) -> bool:
    try:
        state = json.loads(_marker_path(user_id).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    return state == {"mode": "shared-seed", "version": _SHARED_VERSION}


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


def user_seed_tombstones(user_id: str, topic_dir_name: str) -> set[str]:
    try:
        data = json.loads(_tombstone_path(user_id, topic_dir_name).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return set()
    if not isinstance(data, list):
        return set()
    return {relative for item in data if (relative := _safe_relative_path(item)) is not None}


def _write_tombstones(user_id: str, topic_dir_name: str, values: set[str]) -> None:
    path = _tombstone_path(user_id, topic_dir_name)
    if values:
        atomic_write_text(path, json.dumps(sorted(values), ensure_ascii=False) + "\n")
    else:
        path.unlink(missing_ok=True)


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


def list_user_topic_files(
    user_id: str,
    topic_dir_name: str,
) -> list[tuple[str, Path]] | None:
    """Effective virtual directory listing as (relative name, physical read path)."""
    sources = user_topic_sources(user_id, "", topic_dir_name)
    if sources is None:
        return None
    seed_dir, overlay_dir, tombstones = sources
    effective: dict[str, Path] = {}
    for path_root in (seed_dir,):
        root = path_root
        if root is None or not root.is_dir():
            continue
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
            if relative is not None and relative not in tombstones:
                effective[relative] = path
    root = overlay_dir
    if root.is_dir():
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
                effective[relative] = path
    return sorted(effective.items())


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
    if not root.is_dir():
        return []
    out: list[tuple[str, Path]] = []
    for path in root.rglob("*"):
        if (
            not path.is_file()
            or path.is_symlink()
            or path.suffix.lower() not in _INDEXABLE_SUFFIXES
        ):
            continue
        relative = _safe_relative_path(path.relative_to(root).as_posix())
        if relative is not None:
            out.append((relative, path))
    return sorted(out)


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
    for root in (overlay_dir,):
        if root is None:
            continue
        path = root.joinpath(*relative.split("/"))
        try:
            path.resolve(strict=False).relative_to(root.resolve(strict=False))
        except ValueError:
            continue
        if path.is_symlink():
            return None
        if path.is_file():
            return path
    if relative in tombstones:
        return None
    if seed_dir is not None:
        path = seed_dir.joinpath(*relative.split("/"))
        try:
            path.resolve(strict=False).relative_to(seed_dir.resolve(strict=False))
        except ValueError:
            return None
        if not path.is_symlink() and path.is_file():
            return path
    return None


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
    seed_dir, overlay_dir, tombstones = sources
    target = overlay_dir.joinpath(*relative.split("/"))
    try:
        target.resolve(strict=False).relative_to(overlay_dir.resolve(strict=False))
    except ValueError as exc:
        raise ValueError("Invalid knowledge file path") from exc
    if target.is_symlink():
        raise ValueError("Symlink knowledge files are not allowed")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() and seed_dir is not None:
        source = seed_dir.joinpath(*relative.split("/"))
        if source.is_symlink():
            raise ValueError("Symlink seed files are not allowed")
        if source.is_file():
            fd, temporary = tempfile.mkstemp(prefix=".seed-copy-", dir=str(target.parent))
            os.close(fd)
            try:
                shutil.copy2(source, temporary)
                os.replace(temporary, target)
            finally:
                Path(temporary).unlink(missing_ok=True)
    source = seed_dir.joinpath(*relative.split("/")) if seed_dir is not None else None
    if source is not None and source.is_file() and not source.is_symlink():
        # A copy-on-write replacement must mask the original seed hit too; this
        # tombstone is removed from the shared result set while the overlay copy
        # remains the tenant-visible source.
        tombstones.add(relative)
        _write_tombstones(user_id, topic_dir_name, tombstones)
    return target


def delete_user_topic_file(
    user_id: str,
    topic_dir_name: str,
    relative_path: str,
) -> bool | None:
    """Delete from an overlay and mask the seed; None means legacy user."""
    relative = _safe_relative_path(relative_path)
    if relative is None:
        raise ValueError("Invalid knowledge file path")
    sources = user_topic_sources(user_id, "", topic_dir_name)
    if sources is None:
        return None
    seed_dir, overlay_dir, tombstones = sources
    seed_path = seed_dir.joinpath(*relative.split("/")) if seed_dir is not None else None
    overlay_path = overlay_dir.joinpath(*relative.split("/"))
    has_seed = bool(seed_path and seed_path.is_file() and not seed_path.is_symlink())
    if overlay_path.is_symlink():
        raise ValueError("Symlink knowledge files are not allowed")
    has_overlay = overlay_path.is_file()
    if not has_seed and not has_overlay:
        return False
    previous = set(tombstones)
    if has_seed:
        tombstones.add(relative)
        _write_tombstones(user_id, topic_dir_name, tombstones)
    try:
        if has_overlay:
            overlay_path.unlink()
    except OSError:
        if has_seed:
            _write_tombstones(user_id, topic_dir_name, previous)
        raise
    return True
