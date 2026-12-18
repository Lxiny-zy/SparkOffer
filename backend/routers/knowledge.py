"""Knowledge base management routes."""
import asyncio
import codecs
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from collections import deque
from contextlib import nullcontext
from pathlib import Path
from typing import Annotated
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.auth import get_current_user
from backend.config import settings
from backend.embedding_tasks import (
    get_task_queue,
    schedule_index_rebuild,
    try_schedule_index_rebuild,
)
from backend.indexer import (
    _embedding_fingerprint_matches,
    _shared_seed_cache_dir,
    evict_topic_cache,
    is_topic_enabled,
    load_topics,
    topic_chunk_count,
    topic_index_exists,
)
from backend.knowledge_training import strip_leading_think
from backend.seed_knowledge import (
    SeedVersionConflict,
    _tombstone_path,
    delete_user_topic_file,
    ensure_user_overlay_file,
    is_seed_path,
    is_shared_seed_user,
    list_hidden_builtin_files,
    list_user_topic_files,
    list_user_topic_files_with_origin,
    remove_tombstone_entry,
    resolve_user_topic_file,
    restore_user_topic_file,
    seed_topic_dir,
    seed_topic_identity,
    user_overlay_topic_dir,
    user_seed_tombstones,
)
from backend.storage.database import get_db
from backend.utils.durable_task import finish_durable
from backend.utils.files import (
    atomic_write_text,
    cleanup_file_lock,
    exclusive_file_lock,
    file_mutation_lock_path,
)
from backend.utils.request_context import set_stage

router = APIRouter(prefix="/api")
_user_quota_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_user_quota_locks_guard = threading.Lock()
# Default None uses per-user sharded locks; tests that monkeypatch a single
# asyncio.Lock onto ``_upload_promote_lock`` still observe that lock acquired.
_upload_promote_lock: asyncio.Lock | None = None
logger = logging.getLogger("uvicorn")


def _get_user_knowledge_lock(user_id: str) -> asyncio.Lock:
    if _upload_promote_lock is not None:
        return _upload_promote_lock
    with _user_quota_locks_guard:
        lock = _user_quota_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            _user_quota_locks[user_id] = lock
        return lock


KNOWLEDGE_EXTS = (".md", ".txt", ".py")
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
MAX_UPLOAD_BYTES = 32 * 1024 * 1024  # 32 MiB per file
MAX_UPLOAD_FILES = 50
# The public ingress currently caps request bodies at 50 MiB. Keep the file
# payload below that ceiling with room for multipart framing instead of letting
# clients select the larger internal ASGI route allowance.
MAX_UPLOAD_BATCH_BYTES = 45 * 1024 * 1024
MAX_CORE_INLINE_BYTES = 256 * 1024
MAX_CORE_RESPONSE_BYTES = 2 * 1024 * 1024
# Align inline read and JSON save limits inside the 1 MiB request-body ceiling
# (leaving room for JSON framing/escaping) so any readable file can be saved.
MAX_SINGLE_CORE_READ_BYTES = 960 * 1024
MAX_INLINE_EDIT_BYTES = 768 * 1024
DEFAULT_PREVIEW_WINDOW_CHARS = 200_000
MAX_DOC_CHARS = MAX_SINGLE_CORE_READ_BYTES
FORCE_REBUILD_RATE_LIMIT = 6
FORCE_REBUILD_RATE_WINDOW_SECONDS = 60.0
REBUILD_ALL_RATE_LIMIT = 3
REBUILD_ALL_RATE_WINDOW_SECONDS = 60.0
_force_rebuild_history: dict[str, deque[float]] = {}
_rebuild_all_history: dict[str, deque[float]] = {}


def _enforce_rebuild_rate_limit(
    history: dict[str, deque[float]],
    user_id: str,
    *,
    limit: int,
    window_seconds: float,
    detail: str,
) -> None:
    now = time.monotonic()
    cutoff = now - window_seconds
    bucket = history.get(user_id)
    if bucket is None:
        bucket = deque()
        history[user_id] = bucket
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()
    if len(bucket) >= limit:
        retry_after = max(1, int(bucket[0] + window_seconds - now) + 1)
        raise HTTPException(429, detail, headers={"Retry-After": str(retry_after)})
    bucket.append(now)
    if len(history) > 1000:
        stale_users = [
            uid for uid, times in history.items()
            if not times or times[-1] <= cutoff
        ]
        for uid in stale_users:
            history.pop(uid, None)


class KnowledgeContentRequest(BaseModel):
    content: str = ""
    expected_version: str | None = Field(
        default=None, pattern=r"^[a-f0-9]{64}$",
    )


class KnowledgeCreateRequest(KnowledgeContentRequest):
    filename: str = Field(max_length=255)


def _check_doc_size(content: str) -> None:
    if not isinstance(content, str):
        raise HTTPException(422, "content must be a string")
    raw_bytes = len(content.encode("utf-8"))
    if raw_bytes > MAX_SINGLE_CORE_READ_BYTES:
        raise HTTPException(
            413,
            f"内容过大（>{MAX_SINGLE_CORE_READ_BYTES // 1024}KB），请拆分或改用文件上传后再保存",
        )
    wire_bytes = len(
        json.dumps(
            {"content": content, "expected_version": "0" * 64},
            ensure_ascii=False,
        ).encode("utf-8")
    )
    if wire_bytes > settings.max_request_body_bytes:
        raise HTTPException(
            413,
            f"内容经 JSON 编码后超过请求上限（建议在线编辑不超过 {MAX_INLINE_EDIT_BYTES // 1024}KB），请拆分或改用文件上传后再保存",
        )


def _body_value(body: BaseModel | dict, field: str, default=""):
    """Keep direct unit callers safe while FastAPI supplies validated models."""
    if isinstance(body, BaseModel):
        return getattr(body, field, default)
    if isinstance(body, dict):
        return body.get(field, default)
    raise HTTPException(422, "request body must be an object")


class _KnowledgeVersionConflict(RuntimeError):
    pass


def _content_version(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _stream_content_version(path: Path) -> str:
    """Hash decoded text without loading the complete file into memory."""
    digest = hashlib.sha256()
    # Text mode intentionally mirrors Path.read_text(): universal-newline
    # translation keeps this token identical to _content_version(content).
    with path.open("r", encoding="utf-8", newline=None) as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def _read_versioned_summary(
    path: Path,
    *,
    inline_limit: int,
    topic_dir: Path | None = None,
    rel_name: str | None = None,
    lock: bool = True,
) -> dict:
    """Return one stable list snapshot, streaming the hash when not inlining."""
    resolved_rel_name = (
        rel_name
        if rel_name is not None
        else (path.relative_to(topic_dir).as_posix() if topic_dir is not None else path.name)
    )
    lock_ctx = (
        exclusive_file_lock(file_mutation_lock_path(path))
        if (lock and not is_seed_path(path))
        else nullcontext()
    )
    with lock_ctx:
        if not path.exists():
            raise FileNotFoundError(path)
        stat = path.stat()
        if stat.st_size <= inline_limit:
            content = path.read_text(encoding="utf-8")
            version = _content_version(content)
            loaded = True
        else:
            content = ""
            version = _stream_content_version(path)
            loaded = False
        return {
            "filename": resolved_rel_name,
            "content": content,
            "mtime": int(stat.st_mtime * 1000),
            "size": stat.st_size,
            "content_loaded": loaded,
            "version": version,
        }


def _read_versioned_window(
    path: Path,
    *,
    offset: int = 0,
    limit: int = DEFAULT_PREVIEW_WINDOW_CHARS,
    allow_missing: bool = False,
    lock: bool = True,
) -> dict:
    """Stream one UTF-8 character window while hashing the full file version."""
    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(int(limit), MAX_SINGLE_CORE_READ_BYTES))
    lock_ctx = (
        exclusive_file_lock(file_mutation_lock_path(path))
        if (lock and not is_seed_path(path))
        else nullcontext()
    )
    with lock_ctx:
        if not path.exists():
            if allow_missing:
                return {
                    "content": "",
                    "version": _content_version(""),
                    "mtime": 0,
                    "size": 0,
                    "truncated": False,
                    "offset": safe_offset,
                    "limit": safe_limit,
                    "total_chars": 0,
                }
            raise FileNotFoundError(path)
        stat = path.stat()
        if stat.st_size > MAX_UPLOAD_BYTES:
            raise OverflowError(path)
        digest = hashlib.sha256()
        pieces: list[str] = []
        collected_chars = 0
        collected_bytes = 0
        total_chars = 0
        with path.open("r", encoding="utf-8", newline=None) as handle:
            while chunk := handle.read(64 * 1024):
                digest.update(chunk.encode("utf-8"))
                chunk_start = total_chars
                chunk_end = chunk_start + len(chunk)
                total_chars = chunk_end
                if (
                    collected_chars < safe_limit
                    and collected_bytes < MAX_SINGLE_CORE_READ_BYTES
                    and chunk_end > safe_offset
                ):
                    slice_start = max(0, safe_offset - chunk_start)
                    remaining_chars = safe_limit - collected_chars
                    sub = chunk[slice_start : slice_start + remaining_chars]
                    if sub:
                        sub_bytes = len(sub.encode("utf-8"))
                        if collected_bytes + sub_bytes > MAX_SINGLE_CORE_READ_BYTES:
                            budget = MAX_SINGLE_CORE_READ_BYTES - collected_bytes
                            trimmed: list[str] = []
                            used = 0
                            for ch in sub:
                                cb = len(ch.encode("utf-8"))
                                if used + cb > budget:
                                    break
                                trimmed.append(ch)
                                used += cb
                            sub = "".join(trimmed)
                            sub_bytes = used
                        if sub:
                            pieces.append(sub)
                            collected_chars += len(sub)
                            collected_bytes += sub_bytes
        window_text = "".join(pieces)
        truncated = (safe_offset > 0) or (total_chars > safe_offset + len(window_text))
        return {
            "content": window_text,
            "version": digest.hexdigest(),
            "mtime": int(stat.st_mtime * 1000),
            "size": stat.st_size,
            "truncated": truncated,
            "offset": safe_offset,
            "limit": safe_limit,
            "total_chars": total_chars,
        }


def _read_versioned_text(
    path: Path,
    *,
    allow_missing: bool = False,
    max_bytes: int | None = None,
    lock: bool = True,
) -> dict:
    lock_ctx = (
        exclusive_file_lock(file_mutation_lock_path(path))
        if (lock and not is_seed_path(path))
        else nullcontext()
    )
    with lock_ctx:
        if not path.exists():
            if allow_missing:
                content = ""
                return {
                    "content": content,
                    "version": _content_version(content),
                    "mtime": 0,
                    "size": 0,
                }
            raise FileNotFoundError(path)
        stat = path.stat()
        if max_bytes is not None and stat.st_size > max_bytes:
            raise OverflowError(path)
        content = path.read_text(encoding="utf-8")
        return {
            "content": content,
            "version": _content_version(content),
            "mtime": int(stat.st_mtime * 1000),
            "size": stat.st_size,
        }


def _write_versioned_text(
    path: Path,
    content: str,
    *,
    expected_version: str | None = None,
    create_only: bool = False,
    require_exists: bool = False,
    quota_user_id: str | None = None,
) -> dict:
    with exclusive_file_lock(file_mutation_lock_path(path)):
        exists = path.exists()
        if create_only and exists:
            raise FileExistsError(path)
        if require_exists and not exists:
            raise FileNotFoundError(path)
        if not create_only and expected_version is not None:
            current_version = (
                _stream_content_version(path)
                if exists
                else _content_version("")
            )
            if current_version != expected_version:
                raise _KnowledgeVersionConflict(path.name)
        if quota_user_id is not None:
            old_bytes = path.stat().st_size if exists else 0
            new_bytes = len(content.encode("utf-8"))
            _check_knowledge_quota(
                quota_user_id,
                delta_bytes=new_bytes - old_bytes,
                delta_files=0 if exists else 1,
            )
        atomic_write_text(path, content)
        stat = path.stat()
        return {
            "version": _content_version(content),
            "mtime": int(stat.st_mtime * 1000),
            "size": stat.st_size,
        }


def _delete_versioned_file(path: Path, expected_version: str | None = None) -> None:
    with exclusive_file_lock(file_mutation_lock_path(path)):
        if not path.exists():
            raise FileNotFoundError(path)
        if expected_version is not None and _stream_content_version(path) != expected_version:
            raise _KnowledgeVersionConflict(path.name)
        path.unlink()
    cleanup_file_lock(path)


def _validate_filename(filename: object) -> str:
    """Reject path-traversal / separators in a user-supplied filename.

    The file endpoints join `filename` under a per-user topic dir; without this
    a value like '../../../ai_config.json' would escape the user's knowledge
    root and let an authenticated user read/write/delete arbitrary files.
    """
    if not isinstance(filename, str):
        raise HTTPException(422, "filename must be a string")
    name = filename.strip()
    stem = Path(name).stem.upper()
    if (
        not name
        or len(name) > 255
        or name.startswith(".")
        or name in (".", "..")
        or name != Path(name).name
        or name.rstrip(" .") != name
        or any(ord(char) < 32 for char in name)
        or stem in _WINDOWS_RESERVED_NAMES
    ):
        raise HTTPException(400, f"Invalid filename: {filename}")
    return name


def _validate_rel_filename(filename: object, topic_dir: Path | None = None) -> str:
    """Validate a flat or nested relative POSIX filename under ``topic_dir``."""
    if not isinstance(filename, str):
        raise HTTPException(422, "filename must be a string")
    raw = filename.strip()
    if not raw or "\\" in raw or raw.startswith("/") or raw.endswith("/") or len(raw) > 512:
        raise HTTPException(400, f"Invalid filename: {filename}")
    segments = raw.split("/")
    validated: list[str] = []
    for seg in segments:
        clean_seg = _validate_filename(seg)
        if clean_seg.startswith("."):
            raise HTTPException(400, f"Invalid filename: {filename}")
        validated.append(clean_seg)
    rel = "/".join(validated)
    if topic_dir is not None:
        resolved_root = topic_dir.resolve(strict=False)
        candidate = topic_dir.joinpath(*validated)
        if candidate.is_symlink():
            raise HTTPException(400, f"Invalid filename: {filename}")
        try:
            candidate.resolve(strict=False).relative_to(resolved_root)
        except ValueError as exc:
            raise HTTPException(400, f"Invalid filename: {filename}") from exc
    return rel


def _dedupe_filename(
    topic_dir: Path,
    filename: str,
    reserved_names: set[str] | None = None,
) -> str:
    """Return a non-colliding filename within topic_dir.

    If `filename` already exists, append ' (1)', ' (2)', ... to the stem until a
    free name is found, so uploads never overwrite existing knowledge files.
    """
    reserved = {name.casefold() for name in (reserved_names or set())}
    if not (topic_dir / filename).exists() and filename.casefold() not in reserved:
        return filename
    stem, suffix = Path(filename).stem, Path(filename).suffix
    i = 1
    while True:
        candidate = f"{stem} ({i}){suffix}"
        if not (topic_dir / candidate).exists() and candidate.casefold() not in reserved:
            return candidate
        i += 1


def _promote_staged_uploads(
    topic_dir: Path,
    staged: list[tuple[str, Path]],
    reserved_names: set[str] | None = None,
) -> list[Path]:
    """Promote a batch and roll every promoted file back on any failure."""
    promoted: list[Path] = []
    try:
        for name, temp_path in staged:
            while True:
                final_name = _dedupe_filename(topic_dir, name, reserved_names or set())
                filepath = topic_dir / final_name
                with exclusive_file_lock(file_mutation_lock_path(filepath)):
                    if filepath.exists():
                        continue
                    os.replace(temp_path, filepath)
                    break
            promoted.append(filepath)
            if reserved_names is not None:
                reserved_names.add(final_name)
    except Exception:
        _rollback_promoted_uploads(promoted)
        raise
    return promoted


def _rollback_promoted_uploads(promoted: list[Path]) -> None:
    for filepath in reversed(promoted):
        try:
            with exclusive_file_lock(file_mutation_lock_path(filepath)):
                filepath.unlink(missing_ok=True)
        except OSError as rollback_exc:
            logger.error(
                "Unable to roll back promoted knowledge file %s: %s",
                filepath,
                rollback_exc,
            )


def _check_knowledge_quota(
    user_id: str,
    *,
    delta_bytes: int,
    delta_files: int = 0,
    detail: str = "操作将超过个人知识库的容量或文件数上限",
) -> None:
    """Count this tenant's knowledge sources, not sidecars, vectors or staging.

    Called under ``_get_user_knowledge_lock(user_id)`` before publishing changes.
    Existing or over-budget libraries remain readable and shrinkable; nothing is
    evicted.
    """
    if delta_bytes <= 0 and delta_files <= 0:
        return
    byte_limit = settings.knowledge_upload_quota_bytes
    file_limit = settings.knowledge_upload_max_files_per_user
    size = delta_bytes
    count = delta_files

    def check(*, final: bool = False) -> None:
        over_bytes = size > byte_limit if (final or delta_bytes >= 0) else False
        over_files = count > file_limit if delta_files > 0 else False
        if over_bytes or over_files:
            raise HTTPException(413, detail)

    knowledge_root = (
        settings.user_data_dir(user_id) / "knowledge_overlay"
        if is_shared_seed_user(user_id)
        else settings.user_knowledge_path(user_id)
    )
    high_freq_root = settings.user_high_freq_path(user_id)
    roots = [knowledge_root]
    if high_freq_root != knowledge_root:
        roots.append(high_freq_root)

    check()
    for scan_root in roots:
        if not scan_root.exists():
            continue

        def fail_scan(exc, _root=scan_root):
            if isinstance(exc, FileNotFoundError) and Path(getattr(exc, "filename", "")) == _root:
                return
            raise exc  # do not approve a write based on an incomplete directory scan

        for directory, _, files in os.walk(scan_root, onerror=fail_scan):
            for filename in files:
                path = Path(directory) / filename
                if path.suffix.lower() not in KNOWLEDGE_EXTS or path.is_symlink():
                    continue
                try:
                    size += path.stat().st_size
                except FileNotFoundError:
                    continue  # deleted by a concurrent user edit
                count += 1
                check()
    check(final=True)


def _check_upload_quota(user_id: str, staged: list[tuple[str, Path]]) -> None:
    """Validate upload batch size and count against the per-user knowledge quota."""
    size = sum(path.stat().st_size for _, path in staged)
    _check_knowledge_quota(
        user_id,
        delta_bytes=size,
        delta_files=len(staged),
        detail="本次上传将超过个人知识库的容量或文件数上限，未保存任何文件",
    )


async def _commit_upload_transaction(
    topic_dir: Path,
    staged: list[tuple[str, Path]],
    topic: str,
    user_id: str,
) -> list[str]:
    await asyncio.to_thread(_check_upload_quota, user_id, staged)
    reserved = {
        Path(relative).name.casefold()
        for relative, _path in (list_user_topic_files(user_id, topic_dir.name) or [])
    } if is_shared_seed_user(user_id) else set()
    promoted = await asyncio.to_thread(
        _promote_staged_uploads, topic_dir, staged, reserved,
    )
    try:
        # Queue submission owns asyncio state and must run on the event-loop
        # thread. It is still part of the transaction: failure rolls every
        # newly-visible source file back.
        evict_topic_cache(topic, user_id)
        schedule_index_rebuild(topic, user_id)
    except Exception:
        await asyncio.to_thread(_rollback_promoted_uploads, promoted)
        try:
            evict_topic_cache(topic, user_id)
        except Exception as cache_exc:
            logger.warning("Unable to evict topic cache during upload rollback: %s", cache_exc)
        raise
    return [path.name for path in promoted]


def _glob_knowledge_files(topic_dir: Path) -> list[Path]:
    """Return all knowledge files sorted by relative POSIX path, matching KNOWLEDGE_EXTS."""
    if not topic_dir.exists():
        return []
    allowed = {ext.lower() for ext in KNOWLEDGE_EXTS}
    found: list[tuple[str, Path]] = []
    for f in topic_dir.rglob("*"):
        if f.is_symlink() or not f.is_file() or f.suffix.lower() not in allowed:
            continue
        try:
            rel_parts = f.relative_to(topic_dir).parts
        except ValueError:
            continue
        if any(part.startswith(".") for part in rel_parts):
            continue
        found.append(("/".join(rel_parts), f))
    found.sort(key=lambda item: item[0])
    return [f for _, f in found]


def _topic_dir_for_user(user_id: str, topic_dir_name: str) -> Path:
    """Mutation root: the tenant overlay for shared users, legacy tree otherwise."""
    if is_shared_seed_user(user_id):
        return user_overlay_topic_dir(user_id, topic_dir_name)
    return settings.user_knowledge_path(user_id) / topic_dir_name


def _effective_topic_files_with_origin(
    user_id: str,
    topic_dir_name: str,
) -> list[tuple[str, Path, str | None, bool]]:
    """List visible files with ``(rel, path, origin, restorable)``."""
    shared = list_user_topic_files_with_origin(user_id, topic_dir_name)
    if shared is not None:
        return shared
    topic_dir = settings.user_knowledge_path(user_id) / topic_dir_name
    return [
        (path.relative_to(topic_dir).as_posix(), path, None, False)
        for path in _glob_knowledge_files(topic_dir)
    ]


def _effective_topic_files(user_id: str, topic_dir_name: str) -> list[tuple[str, Path]]:
    """List visible seed+overlay files, retaining virtual names separately."""
    shared = list_user_topic_files(user_id, topic_dir_name)
    if shared is not None:
        return shared
    topic_dir = settings.user_knowledge_path(user_id) / topic_dir_name
    return [(path.relative_to(topic_dir).as_posix(), path) for path in _glob_knowledge_files(topic_dir)]


def _effective_topic_file(user_id: str, topic_dir_name: str, relative: str) -> Path | None:
    shared = resolve_user_topic_file(user_id, topic_dir_name, relative)
    if shared is not None:
        return shared
    if is_shared_seed_user(user_id):
        return None
    path = settings.user_knowledge_path(user_id) / topic_dir_name / Path(relative)
    return path if path.is_file() and not path.is_symlink() else None


def _count_files(user_id: str, topic_dir_name: str) -> int:
    return len(_effective_topic_files(user_id, topic_dir_name))


def _compute_queue_context(queue) -> tuple[dict[str, int], dict[str, object]]:
    all_statuses = queue.list_statuses(limit=500)
    pending = sorted(
        (s for s in all_statuses if s.state == "pending"),
        key=lambda s: (s.submitted_at, s.task_id),
    )
    pending_positions = {s.task_id: idx for idx, s in enumerate(pending, start=1)}
    by_task_id = {s.task_id: s for s in all_statuses}
    return pending_positions, by_task_id


def _is_initial_seed_build(user_id: str, topic_dir_name: str) -> bool:
    if not is_shared_seed_user(user_id) or seed_topic_dir(topic_dir_name) is None:
        return False
    try:
        seed_identity = seed_topic_identity(topic_dir_name)
        seed_cache = _shared_seed_cache_dir(topic_dir_name, seed_identity)
        return not _embedding_fingerprint_matches(seed_cache)
    except (OSError, ValueError):
        return False


def _durable_rebuild_statuses(user_id: str) -> dict[str, str]:
    try:
        conn = get_db()
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'pending_index_rebuilds'"
        ).fetchone()
        if not has_tbl:
            return {}
        rows = conn.execute(
            "SELECT topic, status FROM pending_index_rebuilds WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        return {str(row[0]): str(row[1]) for row in rows}
    except (sqlite3.Error, OSError):
        return {}


def _status_to_dict(
    st,
    *,
    topic_name: str | None = None,
    queue_position: int | None = None,
    is_initial_seed_build: bool = False,
) -> dict:
    return {
        "task_id": st.task_id,
        "user_id": st.user_id,
        "topic": st.topic,
        "topic_name": topic_name or st.topic,
        "label": st.label,
        "state": st.state,
        "submitted_at": st.submitted_at,
        "started_at": st.started_at,
        "finished_at": st.finished_at,
        "file_count": st.file_count,
        "retry_count": st.retry_count,
        "max_retries": getattr(st, "max_retries", 2),
        "error": st.error,
        "message": st.message,
        "progress_done": st.progress_done,
        "progress_total": st.progress_total,
        "queue_position": queue_position,
        "is_initial_seed_build": is_initial_seed_build,
        "origin_request_id": getattr(st, "origin_request_id", None) or None,
    }


_AUTO_DEPOSIT_MARKER_RE = re.compile(r"<!--\s*自动沉淀\s+[\d\-:\s]+(?:UTC\s*)?-->")


def _resolve_topic_index_state(
    topic: str,
    topic_dir_name: str,
    user_id: str,
    *,
    shared_mode: bool,
    file_count: int,
    chunk_count: int,
    pending_positions: dict[str, int],
    by_task_id: dict[str, object],
    durable_statuses: dict[str, str],
) -> tuple[str, int | None, str | None]:
    st = by_task_id.get(f"rebuild:{user_id}:{topic}")
    if st is not None:
        state = getattr(st, "state", "")
        if state == "running":
            return "building", None, None
        if state == "pending":
            return "queued", pending_positions.get(getattr(st, "task_id", "")), None
        if state == "failed":
            req_id = getattr(st, "origin_request_id", None) or None
            return "failed", None, req_id

    durable_state = durable_statuses.get(topic)
    if durable_state == "failed":
        return "failed", None, None
    if durable_state == "pending":
        return "queued", None, None

    if chunk_count > 0 or file_count == 0 or topic_index_exists(topic, user_id):
        return "ready", None, None

    if shared_mode and seed_topic_dir(topic_dir_name) is not None:
        shared_st = by_task_id.get(f"shared_seed:{topic_dir_name}")
        if shared_st is not None:
            shared_state = getattr(shared_st, "state", "")
            if shared_state == "running":
                return "building", None, None
            if shared_state == "pending":
                return "queued", pending_positions.get(getattr(shared_st, "task_id", "")), None

    return "queued", None, None


def _compute_topic_stats(
    topic: str,
    topic_info: dict,
    user_id: str,
    *,
    shared_mode: bool | None = None,
    pending_positions: dict[str, int] | None = None,
    by_task_id: dict[str, object] | None = None,
    durable_statuses: dict[str, str] | None = None,
) -> dict:
    """Compute file, char, chunk, auto-evolution and high-freq stats for one topic."""
    topic_dir_name = topic_info["dir"]
    hf_path = settings.user_high_freq_path(user_id) / f"{topic}.md"
    if shared_mode is None:
        shared_mode = is_shared_seed_user(user_id)

    last_evolved_at = 0
    evolution_count = 0
    last_evolved_file = ""
    last_user_update_at = 0
    builtin_updated_at = 0
    file_count = 0
    total_chars = 0

    for relative_name, f, origin, _restorable in _effective_topic_files_with_origin(
        user_id, topic_dir_name,
    ):
        file_count += 1
        try:
            mtime = int(f.stat().st_mtime * 1000)
        except OSError:
            mtime = 0
        if shared_mode and origin == "builtin":
            builtin_updated_at = max(builtin_updated_at, mtime)
        else:
            last_user_update_at = max(last_user_update_at, mtime)

        try:
            content = f.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        total_chars += len(content)
        hits = _AUTO_DEPOSIT_MARKER_RE.findall(content)
        if hits:
            evolution_count += len(hits)
            if mtime > last_evolved_at:
                last_evolved_at = mtime
                last_evolved_file = relative_name

    if shared_mode:
        tombstone_file = _tombstone_path(user_id, topic_dir_name)
        if tombstone_file.exists():
            try:
                last_user_update_at = max(
                    last_user_update_at, int(tombstone_file.stat().st_mtime * 1000),
                )
            except OSError:
                pass

    last_high_freq_at = 0
    high_freq_size = 0
    if hf_path.exists():
        try:
            hf_stat = hf_path.stat()
            last_high_freq_at = int(hf_stat.st_mtime * 1000)
            high_freq_size = hf_stat.st_size
        except OSError:
            pass

    last_any_update_at = max(last_user_update_at, last_high_freq_at)
    chunk_count = topic_chunk_count(topic, user_id)

    if pending_positions is None or by_task_id is None:
        pending_positions, by_task_id = _compute_queue_context(get_task_queue())
    if durable_statuses is None:
        durable_statuses = _durable_rebuild_statuses(user_id)

    index_state, queue_position, last_error_request_id = _resolve_topic_index_state(
        topic,
        topic_dir_name,
        user_id,
        shared_mode=shared_mode,
        file_count=file_count,
        chunk_count=chunk_count,
        pending_positions=pending_positions,
        by_task_id=by_task_id,
        durable_statuses=durable_statuses,
    )

    return {
        "topic": topic,
        "name": topic_info.get("name", topic),
        "icon": topic_info.get("icon", ""),
        "enabled": is_topic_enabled(topic_info),
        "file_count": file_count,
        "total_chars": total_chars,
        "chunk_count": chunk_count,
        "last_any_update_at": last_any_update_at,
        "last_updated": last_any_update_at,
        "builtin_updated_at": builtin_updated_at,
        "last_evolved_at": last_evolved_at,
        "last_evolved_file": last_evolved_file,
        "evolution_count": evolution_count,
        "last_high_freq_at": last_high_freq_at,
        "high_freq_size": high_freq_size,
        "index_state": index_state,
        "is_shared_seed": shared_mode,
        "queue_position": queue_position,
        "last_error_request_id": last_error_request_id,
    }


@router.get("/knowledge/overview")
async def get_knowledge_overview(user_id: str = Depends(get_current_user)):
    """Return aggregated per-topic stats and summary counts for the Knowledge Base overview."""
    def _compute() -> dict:
        topics = load_topics(user_id)
        shared_mode = is_shared_seed_user(user_id)
        pending_positions, by_task_id = _compute_queue_context(get_task_queue())
        durable_statuses = _durable_rebuild_statuses(user_id)
        per_topic = {
            key: _compute_topic_stats(
                key,
                info,
                user_id,
                shared_mode=shared_mode,
                pending_positions=pending_positions,
                by_task_id=by_task_id,
                durable_statuses=durable_statuses,
            )
            for key, info in topics.items()
            if isinstance(info, dict) and "dir" in info
        }
        return {
            "is_shared_seed": shared_mode,
            "topics": per_topic,
            "summary": {
                "total_topics": len(per_topic),
                "enabled_topics": sum(1 for item in per_topic.values() if item["enabled"]),
                "total_files": sum(item["file_count"] for item in per_topic.values()),
                "total_chars": sum(item["total_chars"] for item in per_topic.values()),
                "total_chunks": sum(item["chunk_count"] for item in per_topic.values()),
                "total_evolutions": sum(item["evolution_count"] for item in per_topic.values()),
            },
        }

    return await asyncio.to_thread(_compute)


@router.get("/knowledge/{topic}/core")
async def get_core_knowledge(topic: str, user_id: str = Depends(get_current_user)):
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    topic_dir_name = topics[topic]["dir"]

    def _read_all() -> list[dict]:
        # Synchronous full-text reads of every file — pushed to a worker thread so
        # a topic with many 30万字 files can't stall the event loop while it reads.
        out = []
        budget = MAX_CORE_RESPONSE_BYTES
        for rel_name, f, origin, restorable in _effective_topic_files_with_origin(
            user_id, topic_dir_name,
        ):
            try:
                snapshot = _read_versioned_summary(
                    f,
                    inline_limit=min(MAX_CORE_INLINE_BYTES, max(0, budget)),
                    rel_name=rel_name,
                    lock=not is_seed_path(f),
                )
            except (OSError, UnicodeError):
                try:
                    stat = f.stat()
                    mtime = int(stat.st_mtime * 1000)
                    size = stat.st_size
                except OSError:
                    mtime = 0
                    size = 0
                snapshot = {
                    "filename": rel_name,
                    "content": "",
                    "mtime": mtime,
                    "size": size,
                    "content_loaded": False,
                    "version": None,
                }
            snapshot["origin"] = origin
            snapshot["restorable"] = restorable
            if snapshot["content_loaded"]:
                budget -= len(snapshot["content"].encode("utf-8"))
            out.append(snapshot)
        return out

    return await asyncio.to_thread(_read_all)


@router.get("/knowledge/{topic}/hidden-builtins")
async def get_hidden_builtins(topic: str, user_id: str = Depends(get_current_user)):
    """List tombstoned built-in seed files that can be restored."""
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    topic_dir_name = topics[topic]["dir"]
    items = await asyncio.to_thread(list_hidden_builtin_files, user_id, topic_dir_name)
    return {
        "items": [{"filename": filename, "size": size} for filename, size in items],
    }


def _core_media_type(filename: str) -> str:
    low = filename.lower()
    if low.endswith(".md"):
        return "text/markdown; charset=utf-8"
    if low.endswith(".py"):
        return "text/x-python; charset=utf-8"
    return "text/plain; charset=utf-8"


@router.get("/knowledge/{topic}/core/{filename:path}/raw")
async def download_core_file_raw(
    topic: str,
    filename: str,
    user_id: str = Depends(get_current_user),
):
    """Stream raw UTF-8 source file up to MAX_UPLOAD_BYTES so large files never 413."""
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    topic_dir_name = topics[topic]["dir"]
    topic_dir = _topic_dir_for_user(user_id, topic_dir_name)
    rel_filename = _validate_rel_filename(filename, topic_dir)
    filepath = _effective_topic_file(user_id, topic_dir_name, rel_filename)
    if filepath is None:
        raise HTTPException(404, f"File not found: {rel_filename}")
    try:
        stat = await asyncio.to_thread(filepath.stat)
    except OSError as exc:
        raise HTTPException(500, "Unable to stat file") from exc
    if stat.st_size > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File exceeds maximum downloadable size")
    return FileResponse(
        path=filepath,
        media_type=_core_media_type(rel_filename),
        filename=Path(rel_filename).name,
    )


@router.get("/knowledge/{topic}/core/{filename:path}")
async def get_core_file(
    topic: str,
    filename: str,
    user_id: str = Depends(get_current_user),
    offset: Annotated[int | None, Query(ge=0)] = None,
    limit: Annotated[int | None, Query(ge=1, le=MAX_SINGLE_CORE_READ_BYTES)] = None,
):
    """Read one file on demand, with optional ?offset=&limit= preview for >960KB files."""
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    topic_dir_name = topics[topic]["dir"]
    topic_dir = _topic_dir_for_user(user_id, topic_dir_name)
    rel_filename = _validate_rel_filename(filename, topic_dir)
    filepath = _effective_topic_file(user_id, topic_dir_name, rel_filename)
    if filepath is None:
        raise HTTPException(404, f"File not found: {rel_filename}")
    use_lock = not is_seed_path(filepath)
    if offset is not None or limit is not None:
        try:
            window = await asyncio.to_thread(
                _read_versioned_window,
                filepath,
                offset=offset or 0,
                limit=limit or DEFAULT_PREVIEW_WINDOW_CHARS,
                lock=use_lock,
            )
        except FileNotFoundError:
            raise HTTPException(404, f"File not found: {rel_filename}")
        except OverflowError:
            raise HTTPException(413, "File exceeds maximum previewable size")
        except UnicodeError as exc:
            raise HTTPException(422, "File is not valid UTF-8") from exc
        except OSError as exc:
            raise HTTPException(500, "Unable to read file") from exc
        return {
            "filename": rel_filename,
            **window,
            "content_loaded": not window["truncated"],
            "max_inline_edit_bytes": MAX_INLINE_EDIT_BYTES,
        }
    try:
        snapshot = await asyncio.to_thread(
            _read_versioned_text,
            filepath,
            max_bytes=MAX_SINGLE_CORE_READ_BYTES,
            lock=use_lock,
        )
    except FileNotFoundError:
        raise HTTPException(404, f"File not found: {rel_filename}")
    except OverflowError:
        raise HTTPException(413, "File is too large for inline reading")
    except UnicodeError as exc:
        raise HTTPException(422, "File is not valid UTF-8") from exc
    except OSError as exc:
        raise HTTPException(500, "Unable to read file") from exc
    return {
        "filename": rel_filename,
        **snapshot,
        "content_loaded": True,
        "truncated": False,
        "max_inline_edit_bytes": MAX_INLINE_EDIT_BYTES,
    }


def _cow_and_write_shared_file(
    user_id: str,
    topic_dir_name: str,
    rel_filename: str,
    content: str,
    expected_version: str | None,
) -> tuple[bool, dict]:
    """Perform CAS + quota check before copy-on-write, rolling back on write failure."""
    overlay_dir = user_overlay_topic_dir(user_id, topic_dir_name)
    overlay_path = overlay_dir.joinpath(*rel_filename.split("/"))
    if overlay_path.is_file():
        written = _write_versioned_text(
            overlay_path,
            content,
            expected_version=expected_version,
            require_exists=True,
            quota_user_id=user_id,
        )
        return True, written

    seed_dir = seed_topic_dir(topic_dir_name)
    tombstones = user_seed_tombstones(user_id, topic_dir_name)
    seed_path = seed_dir.joinpath(*rel_filename.split("/")) if seed_dir is not None else None
    if (
        seed_path is None
        or not seed_path.is_file()
        or seed_path.is_symlink()
        or rel_filename in tombstones
    ):
        raise FileNotFoundError(rel_filename)

    seed_version = _stream_content_version(seed_path)
    if expected_version is not None and seed_version != expected_version:
        raise _KnowledgeVersionConflict(rel_filename)

    if _content_version(content) == seed_version:
        stat = seed_path.stat()
        return False, {
            "version": seed_version,
            "mtime": int(stat.st_mtime * 1000),
            "size": stat.st_size,
        }

    _check_knowledge_quota(
        user_id,
        delta_bytes=len(content.encode("utf-8")),
        delta_files=1,
    )
    created_overlay = ensure_user_overlay_file(user_id, topic_dir_name, rel_filename)
    try:
        written = _write_versioned_text(
            created_overlay,
            content,
            expected_version=expected_version,
            require_exists=True,
            quota_user_id=user_id,
        )
    except Exception:
        created_overlay.unlink(missing_ok=True)
        cleanup_file_lock(created_overlay)
        remove_tombstone_entry(user_id, topic_dir_name, rel_filename)
        raise
    return True, written


@router.put("/knowledge/{topic}/core/{filename:path}")
async def update_core_knowledge(topic: str, filename: str, body: KnowledgeContentRequest,
                                user_id: str = Depends(get_current_user)):
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    topic_dir_name = topics[topic]["dir"]
    topic_dir = _topic_dir_for_user(user_id, topic_dir_name)
    rel_filename = _validate_rel_filename(filename, topic_dir)
    source_filepath = _effective_topic_file(user_id, topic_dir_name, rel_filename)
    if source_filepath is None:
        raise HTTPException(404, f"File not found: {rel_filename}")
    content = _body_value(body, "content")
    _check_doc_size(content)
    expected_version = _body_value(body, "expected_version", None)
    user_lock = _get_user_knowledge_lock(user_id)
    changed = True
    try:
        async with user_lock:
            if is_shared_seed_user(user_id):
                changed, written = await asyncio.to_thread(
                    _cow_and_write_shared_file,
                    user_id,
                    topic_dir_name,
                    rel_filename,
                    content,
                    expected_version,
                )
            else:
                written = await asyncio.to_thread(
                    _write_versioned_text,
                    source_filepath,
                    content,
                    expected_version=expected_version,
                    require_exists=True,
                    quota_user_id=user_id,
                )
    except _KnowledgeVersionConflict as exc:
        raise HTTPException(
            409, "File changed since it was loaded; reload before saving."
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, f"File not found: {rel_filename}") from exc
    if changed:
        evict_topic_cache(topic, user_id)
        schedule_index_rebuild(topic, user_id)
    return {"ok": True, **written}


@router.post("/knowledge/{topic}/core/{filename:path}/restore")
async def restore_core_knowledge(
    topic: str,
    filename: str,
    user_id: str = Depends(get_current_user),
    expected_version: Annotated[
        str | None,
        Header(alias="If-Match", pattern=r"^[a-f0-9]{64}$"),
    ] = None,
):
    """Restore a modified or hidden built-in file back to the shared seed version."""
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    if not is_shared_seed_user(user_id):
        raise HTTPException(400, "Built-in restore is only supported for shared-seed users")
    topic_dir_name = topics[topic]["dir"]
    topic_dir = _topic_dir_for_user(user_id, topic_dir_name)
    rel_filename = _validate_rel_filename(filename, topic_dir)
    user_lock = _get_user_knowledge_lock(user_id)
    try:
        async with user_lock:
            changed = await asyncio.to_thread(
                restore_user_topic_file,
                user_id,
                topic_dir_name,
                rel_filename,
                expected_version=expected_version,
            )
    except SeedVersionConflict as exc:
        raise HTTPException(
            409, "File changed since it was loaded; reload before restoring."
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, f"Built-in file not found: {rel_filename}") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    task_id: str | None = None
    if changed:
        evict_topic_cache(topic, user_id)
        task_id = schedule_index_rebuild(topic, user_id)
    return {"status": "ok", "filename": rel_filename, "task_id": task_id}


@router.delete("/knowledge/{topic}/core/{filename:path}")
async def delete_core_knowledge(topic: str, filename: str,
                                user_id: str = Depends(get_current_user),
                                expected_version: Annotated[
                                    str | None,
                                    Header(
                                        alias="If-Match",
                                        pattern=r"^[a-f0-9]{64}$",
                                    ),
                                ] = None):
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    topic_dir_name = topics[topic]["dir"]
    topic_dir = _topic_dir_for_user(user_id, topic_dir_name)
    rel_filename = _validate_rel_filename(filename, topic_dir)
    filepath = _effective_topic_file(user_id, topic_dir_name, rel_filename)
    if filepath is None:
        raise HTTPException(404, f"File not found: {rel_filename}")
    try:
        if is_shared_seed_user(user_id):
            async with _get_user_knowledge_lock(user_id):
                deleted = await asyncio.to_thread(
                    delete_user_topic_file,
                    user_id,
                    topic_dir_name,
                    rel_filename,
                    expected_version=expected_version,
                )
            if not deleted:
                raise FileNotFoundError(filepath)
        else:
            await asyncio.to_thread(
                _delete_versioned_file, filepath, expected_version,
            )
    except (SeedVersionConflict, _KnowledgeVersionConflict) as exc:
        raise HTTPException(
            409, "File changed since it was loaded; reload before deleting."
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, f"File not found: {rel_filename}") from exc
    evict_topic_cache(topic, user_id)
    schedule_index_rebuild(topic, user_id)
    return {"ok": True}


@router.post("/knowledge/{topic}/core")
async def create_core_knowledge(topic: str, body: KnowledgeCreateRequest,
                                user_id: str = Depends(get_current_user)):
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    filename = _validate_filename(_body_value(body, "filename", None))
    if not any(filename.lower().endswith(ext) for ext in KNOWLEDGE_EXTS):
        raise HTTPException(400, f"Filename must end with one of {', '.join(KNOWLEDGE_EXTS)}")
    topic_dir_name = topics[topic]["dir"]
    topic_dir = _topic_dir_for_user(user_id, topic_dir_name)
    await asyncio.to_thread(topic_dir.mkdir, parents=True, exist_ok=True)
    filepath = topic_dir / filename
    if is_shared_seed_user(user_id) and _effective_topic_file(
        user_id, topic_dir_name, filename,
    ) is not None:
        raise HTTPException(409, f"File already exists: {filename}")
    content = _body_value(body, "content")
    _check_doc_size(content)
    user_lock = _get_user_knowledge_lock(user_id)
    try:
        async with user_lock:
            written = await asyncio.to_thread(
                _write_versioned_text,
                filepath,
                content,
                create_only=True,
                quota_user_id=user_id,
            )
    except FileExistsError as exc:
        raise HTTPException(409, f"File already exists: {filename}") from exc
    evict_topic_cache(topic, user_id)
    schedule_index_rebuild(topic, user_id)
    return {"ok": True, "filename": filename, **written}


@router.post("/knowledge/{topic}/upload")
async def upload_core_knowledge(topic: str, files: list[UploadFile] = File(...),
                                user_id: str = Depends(get_current_user)):
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    topic_dir = _topic_dir_for_user(user_id, topics[topic]["dir"])
    await asyncio.to_thread(topic_dir.mkdir, parents=True, exist_ok=True)
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(413, f"Upload at most {MAX_UPLOAD_FILES} files per request")

    saved, skipped, rejected = [], [], []
    staged: list[tuple[str, Path]] = []
    temp_paths: list[Path] = []
    batch_total = 0
    try:
        for file in files:
            try:
                name = _validate_filename(file.filename)
            except HTTPException:
                rejected.append(file.filename)
                continue
            if not any(name.lower().endswith(ext) for ext in KNOWLEDGE_EXTS):
                skipped.append(name)
                continue
            temp_path = topic_dir / f".{uuid.uuid4().hex}.upload"
            temp_paths.append(temp_path)
            total = 0
            too_large = False
            invalid_utf8 = False
            decoder = codecs.getincrementaldecoder("utf-8")()
            with temp_path.open("xb") as out:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    batch_total += len(chunk)
                    if batch_total > MAX_UPLOAD_BATCH_BYTES:
                        raise HTTPException(
                            413,
                            "Combined upload size exceeds "
                            f"{MAX_UPLOAD_BATCH_BYTES // (1024 * 1024)}MB",
                        )
                    if total > MAX_UPLOAD_BYTES:
                        too_large = True
                        break
                    try:
                        decoder.decode(chunk)
                    except UnicodeDecodeError:
                        invalid_utf8 = True
                        break
                    out.write(chunk)
                if not too_large and not invalid_utf8:
                    try:
                        decoder.decode(b"", final=True)
                    except UnicodeDecodeError:
                        invalid_utf8 = True
            if too_large or invalid_utf8:
                rejected.append(name)
                continue
            staged.append((name, temp_path))

        if staged:
            user_lock = _get_user_knowledge_lock(user_id)
            async with user_lock:
                saved = await finish_durable(
                    _commit_upload_transaction(topic_dir, staged, topic, user_id),
                )
    finally:
        for temp_path in temp_paths:
            temp_path.unlink(missing_ok=True)

    payload: dict = {"ok": True, "saved": saved, "skipped": skipped, "rejected": rejected}
    if saved:
        payload["saved_items"] = [
            {
                "saved_as": saved_as,
                "original_name": original_name,
                "renamed": saved_as != original_name,
            }
            for (original_name, _temp_path), saved_as in zip(staged, saved)
        ]
    return payload


def _write_generated_readme(
    user_id: str,
    topic_dir_name: str,
    readme_path: Path,
    content: str,
) -> None:
    if not is_shared_seed_user(user_id):
        _write_versioned_text(readme_path, content, quota_user_id=user_id)
        return

    existed_before = readme_path.exists()
    old_bytes = readme_path.stat().st_size if existed_before else 0
    new_bytes = len(content.encode("utf-8"))
    _check_knowledge_quota(
        user_id,
        delta_bytes=new_bytes - old_bytes,
        delta_files=0 if existed_before else 1,
    )
    target = ensure_user_overlay_file(user_id, topic_dir_name, "README.md")
    try:
        _write_versioned_text(target, content, quota_user_id=user_id)
    except Exception:
        if not existed_before:
            target.unlink(missing_ok=True)
            cleanup_file_lock(target)
            remove_tombstone_entry(user_id, topic_dir_name, "README.md")
        raise


_OUTER_MD_FENCE_RE = re.compile(
    r"\A(`{3,})(?:markdown|md)?[ \t]*\r?\n([\s\S]*?)\r?\n\1\s*\Z",
    re.IGNORECASE,
)


def _strip_generated_core_markdown(raw: str) -> str:
    """Strip leading ``<think>...</think>`` reasoning and any outer Markdown fence wrapper."""
    text = strip_leading_think(raw)
    if text.lower().startswith("<think>"):
        return ""
    fence_match = _OUTER_MD_FENCE_RE.match(text)
    if fence_match:
        text = strip_leading_think(fence_match.group(2))
        if text.lower().startswith("<think>"):
            return ""
    return text.strip()


@router.post("/knowledge/{topic}/generate")
async def generate_core_knowledge(topic: str, user_id: str = Depends(get_current_user)):
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    topic_dir_name = topics[topic]["dir"]
    topic_dir = _topic_dir_for_user(user_id, topic_dir_name)
    readme_path = topic_dir / "README.md"
    if not await asyncio.to_thread(readme_path.exists):
        user_lock = _get_user_knowledge_lock(user_id)
        async with user_lock:
            if not await asyncio.to_thread(readme_path.exists):
                await asyncio.to_thread(
                    _check_knowledge_quota,
                    user_id,
                    delta_bytes=1,
                    delta_files=1,
                )
    from langchain_core.messages import HumanMessage, SystemMessage

    from backend.prompts.core_knowledge import (
        CORE_KNOWLEDGE_SYSTEM,
        build_core_knowledge_prompt,
    )
    from backend.utils.sse_helpers import sse_event, stream_llm_sse, streaming_response

    topic_name = topics[topic].get("name", topic)
    lc_messages = [
        SystemMessage(content=CORE_KNOWLEDGE_SYSTEM),
        HumanMessage(content=build_core_knowledge_prompt(topic_name)),
    ]

    async def _gen():
        set_stage("knowledge:generate_core")
        try:
            content = ""
            async for kind, value in stream_llm_sse(lc_messages, progress_prefix="正在生成知识库"):
                if kind == "sse":
                    yield value
                elif kind == "error":
                    return  # LLM failed — keep the existing README.md untouched
                else:
                    content = _strip_generated_core_markdown(value)

            if not content:
                yield sse_event({"type": "error", "message": "生成内容为空，已保留原有知识库。"})
                return

            user_lock = _get_user_knowledge_lock(user_id)
            try:
                async with user_lock:
                    _check_doc_size(content)
                    await asyncio.to_thread(
                        _write_generated_readme,
                        user_id,
                        topic_dir_name,
                        readme_path,
                        content,
                    )
            except HTTPException as exc:
                yield sse_event({"type": "error", "message": str(exc.detail)})
                return
            evict_topic_cache(topic, user_id)
            schedule_index_rebuild(topic, user_id)

            yield sse_event({"type": "complete", "data": {"ok": True, "content": content}})
            yield sse_event({"type": "done"})
        finally:
            set_stage("")

    return streaming_response(_gen())


@router.get("/knowledge/{topic}/high_freq")
async def get_high_freq(
    topic: str,
    user_id: str = Depends(get_current_user),
    offset: Annotated[int | None, Query(ge=0)] = None,
    limit: Annotated[int | None, Query(ge=1, le=MAX_SINGLE_CORE_READ_BYTES)] = None,
):
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    filepath = settings.user_high_freq_path(user_id) / f"{topic}.md"
    if offset is not None or limit is not None:
        try:
            return await asyncio.to_thread(
                _read_versioned_window,
                filepath,
                offset=offset or 0,
                limit=limit or DEFAULT_PREVIEW_WINDOW_CHARS,
                allow_missing=True,
            )
        except OverflowError:
            raise HTTPException(413, "High-frequency file exceeds maximum previewable size")
        except UnicodeError as exc:
            raise HTTPException(422, "High-frequency file is not valid UTF-8") from exc
        except OSError as exc:
            raise HTTPException(500, "Unable to read high-frequency file") from exc
    try:
        return await asyncio.to_thread(
            _read_versioned_text,
            filepath,
            allow_missing=True,
            max_bytes=MAX_SINGLE_CORE_READ_BYTES,
        )
    except OverflowError:
        raise HTTPException(413, "High-frequency file is too large for inline reading")
    except UnicodeError as exc:
        raise HTTPException(422, "High-frequency file is not valid UTF-8") from exc
    except OSError as exc:
        raise HTTPException(500, "Unable to read high-frequency file") from exc


@router.put("/knowledge/{topic}/high_freq")
async def update_high_freq(
    topic: str, body: KnowledgeContentRequest,
    user_id: str = Depends(get_current_user),
):
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    content = _body_value(body, "content")
    _check_doc_size(content)
    filepath = settings.user_high_freq_path(user_id) / f"{topic}.md"
    expected_version = _body_value(body, "expected_version", None)
    user_lock = _get_user_knowledge_lock(user_id)
    try:
        async with user_lock:
            written = await asyncio.to_thread(
                _write_versioned_text,
                filepath,
                content,
                expected_version=expected_version,
                quota_user_id=user_id,
            )
    except _KnowledgeVersionConflict as exc:
        raise HTTPException(
            409, "High-frequency file changed; reload before saving."
        ) from exc
    return {"ok": True, **written}


async def _submit_rebuild(topic: str, topic_info: dict, user_id: str,
                          force: bool = False) -> dict:
    """Submit a rebuild task and report whether it actually entered the queue.

    Force rebuild used to invalidate the persisted index before enqueueing. If
    the queue was full or the task was deduplicated, Docker/Qdrant deployments
    could be left with an empty retriever while the API still returned success.
    Force invalidation is now deferred to the worker and only happens after a
    task has been accepted by the queue.
    """
    file_count = await asyncio.to_thread(_count_files, user_id, topic_info["dir"])
    label = f"重建 {topic_info.get('name', topic)} 向量索引"
    if not force:
        evict_topic_cache(topic, user_id)
    # Run try_schedule_index_rebuild on the event-loop thread: _task_queue.submit()
    # touches asyncio.PriorityQueue / asyncio.create_task and is not thread-safe.
    result = try_schedule_index_rebuild(
        topic, user_id, file_count=file_count, label=label,
        force_invalidate=force,
    )
    return {
        "task_id": result.task_id,
        "topic": topic,
        "file_count": file_count,
        "submitted": result.submitted,
        "reason": result.reason,
    }

@router.post("/knowledge/{topic}/rebuild")
async def rebuild_topic_index(topic: str, force: bool = False,
                              user_id: str = Depends(get_current_user)):
    """Submit a single-topic rebuild to the background queue. Returns immediately.

    Incremental by default (manifest diff, only changed files re-embed);
    ``?force=true`` wipes the collection + manifest for a full re-embed. The
    actual embedding work runs in EmbeddingTaskQueue workers. Poll
    /knowledge/rebuild-status to track progress. Submitting an in-flight
    rebuild for the same (user, topic) is a no-op (deduplicated by task_id).
    """
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")
    if force:
        _enforce_rebuild_rate_limit(
            _force_rebuild_history,
            user_id,
            limit=FORCE_REBUILD_RATE_LIMIT,
            window_seconds=FORCE_REBUILD_RATE_WINDOW_SECONDS,
            detail="强制重建过于频繁，请稍后重试",
        )

    manifest = await _submit_rebuild(topic, topics[topic], user_id, force=force)
    if not manifest["submitted"] and manifest.get("reason") == "queue_full":
        raise HTTPException(503, {
            "message": "Embedding rebuild queue is full; index was not invalidated.",
            **manifest,
        })
    mode = "full" if force else "incremental"
    status_text = "already queued" if not manifest["submitted"] else "submitted"
    return {
        "ok": True,
        **manifest,
        "status": manifest.get("reason") if not manifest["submitted"] else "submitted",
        "message": f"Index {mode} rebuild for {topic} {status_text} ({manifest['file_count']} files). Poll rebuild-status for progress.",
    }


@router.post("/knowledge/rebuild-all")
async def rebuild_all_topics(user_id: str = Depends(get_current_user)):
    """Submit all topics' rebuild tasks (always full: wipe + re-embed everything,
    matching the 「全量重建」 button). Returns the list of submitted task_ids."""
    topics = await asyncio.to_thread(load_topics, user_id)
    if not topics:
        raise HTTPException(400, "No topics configured")
    _enforce_rebuild_rate_limit(
        _rebuild_all_history,
        user_id,
        limit=REBUILD_ALL_RATE_LIMIT,
        window_seconds=REBUILD_ALL_RATE_WINDOW_SECONDS,
        detail="全量重建过于频繁，请稍后重试",
    )

    submitted = [
        await _submit_rebuild(key, info, user_id, force=True)
        for key, info in topics.items()
    ]
    queue_full = [t for t in submitted if not t["submitted"] and t.get("reason") == "queue_full"]
    if queue_full:
        raise HTTPException(503, {
            "message": "Embedding rebuild queue is full; affected indexes were not invalidated.",
            "total": len(submitted),
            "tasks": submitted,
        })
    submitted_count = sum(1 for t in submitted if t["submitted"])
    deduplicated_count = len(submitted) - submitted_count
    return {
        "ok": True,
        "total": len(submitted),
        "submitted_count": submitted_count,
        "deduplicated_count": deduplicated_count,
        "tasks": submitted,
        "message": f"Submitted {submitted_count} rebuild tasks; {deduplicated_count} were already queued. Poll rebuild-status for progress.",
    }


@router.get("/knowledge/rebuild-status")
async def get_rebuild_status(user_id: str = Depends(get_current_user)):
    """Return all rebuild task statuses for the current user (newest first)."""
    queue = get_task_queue()
    topics = await asyncio.to_thread(load_topics, user_id)

    def _serialize() -> list[dict]:
        pending_positions, _ = _compute_queue_context(queue)
        statuses = queue.list_statuses(user_id=user_id, task_id_prefix=f"rebuild:{user_id}:")
        out = []
        for st in statuses:
            info = topics.get(st.topic) if isinstance(topics, dict) else None
            topic_name = info.get("name", st.topic) if isinstance(info, dict) else st.topic
            dir_name = info.get("dir", st.topic) if isinstance(info, dict) else st.topic
            q_pos = pending_positions.get(st.task_id) if st.state == "pending" else None
            initial = (
                _is_initial_seed_build(user_id, dir_name)
                if st.state in {"pending", "running"}
                else False
            )
            out.append(
                _status_to_dict(
                    st,
                    topic_name=topic_name,
                    queue_position=q_pos,
                    is_initial_seed_build=initial,
                )
            )
        return out

    return {"tasks": await asyncio.to_thread(_serialize)}


@router.get("/knowledge/rebuild-status/{task_id:path}")
async def get_rebuild_task_status(task_id: str, user_id: str = Depends(get_current_user)):
    """Return a single rebuild task's status. 404 if unknown or not yours."""
    queue = get_task_queue()
    st = queue.get_status(task_id)
    if not st or st.user_id != user_id:
        raise HTTPException(404, "Task not found")
    topics = await asyncio.to_thread(load_topics, user_id)

    def _serialize() -> dict:
        pending_positions, _ = _compute_queue_context(queue)
        info = topics.get(st.topic) if isinstance(topics, dict) else None
        topic_name = info.get("name", st.topic) if isinstance(info, dict) else st.topic
        dir_name = info.get("dir", st.topic) if isinstance(info, dict) else st.topic
        q_pos = pending_positions.get(st.task_id) if st.state == "pending" else None
        initial = (
            _is_initial_seed_build(user_id, dir_name)
            if st.state in {"pending", "running"}
            else False
        )
        return _status_to_dict(
            st,
            topic_name=topic_name,
            queue_position=q_pos,
            is_initial_seed_build=initial,
        )

    return await asyncio.to_thread(_serialize)


@router.get("/knowledge/{topic}/stats")
async def get_knowledge_stats(topic: str, user_id: str = Depends(get_current_user)):
    """Return knowledge-base evolution stats for a topic.

    Surfaces (a) the most recent automatic write-back time, (b) total number of
    auto-deposits across the corpus, and (c) high-freq collection freshness —
    so users can verify the self-evolution loop is actually running.
    """
    topics = await asyncio.to_thread(load_topics, user_id)
    if topic not in topics:
        raise HTTPException(400, f"Unknown topic: {topic}")

    return await asyncio.to_thread(_compute_topic_stats, topic, topics[topic], user_id)


@router.get("/knowledge/chunk-counts")
async def get_chunk_counts(user_id: str = Depends(get_current_user)):
    """每个 topic 的已索引 chunk 数 + 全库总数。Qdrant 后端每个 topic O(1)，很快。"""
    topics = await asyncio.to_thread(load_topics, user_id)

    def _compute() -> dict:
        counts = {key: topic_chunk_count(key, user_id) for key in topics}
        return {"counts": counts, "total": sum(counts.values())}

    return await asyncio.to_thread(_compute)
