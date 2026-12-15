"""LlamaIndex indexing for resume and interview knowledge base."""
import asyncio
import contextvars
import copy
import hashlib
import json
import logging
import math
import re
import shutil
import tempfile
import threading
import time
import uuid
import weakref
from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from llama_index.core import (
    Document,
    SimpleDirectoryReader,
    StorageContext,
    VectorStoreIndex,
    load_index_from_storage,
)
from llama_index.core import (
    Settings as LlamaSettings,
)
from llama_index.core.node_parser import MarkdownNodeParser, SentenceSplitter
from llama_index.core.schema import (
    MetadataMode,
    NodeRelationship,
    QueryBundle,
    RelatedNodeInfo,
    TextNode,
)

from backend.ai_config import get_effective
from backend.channel_manager import get_embedding_epoch
from backend.config import settings
from backend.llm_provider import (
    _EMBED_BATCH_SIZE,
    _EMBED_NUM_WORKERS,
    get_embedding,
    get_embedding_for_index,
    get_llama_llm,
)
from backend.utils.files import atomic_write_text

logger = logging.getLogger("uvicorn")


class IndexNotReady(Exception):
    """请求路径请求加载某 topic 索引，但磁盘/向量库中尚无已建索引，且调用方
    禁止现场重建（build_if_missing=False）。

    抛出它表示「该 topic 的初始向量化还没成功落盘过」——出题等请求路径应捕获后
    降级为空知识库上下文，并把（重）建委派给后台队列（schedule_index_rebuild），
    绝不在 100s 请求预算内同步全量重嵌入。
    """


class IndexBusy(IndexNotReady):
    """Another writer already owns this topic; no additional rebuild is owed."""


class IndexSnapshotChanged(RuntimeError):
    """The source files or embedding configuration changed during a build."""

# In-memory index cache keyed by (user_id, topic_or_resume)
# Entries expire after the configured TTL to prevent unbounded memory growth.
# Both bounds are deployment-shaped rather than algorithmic: every resident index
# keeps its docstore in this process's heap, so on a memory-constrained host they
# are the difference between a predictable RSS and an OOM kill. Tune via
# INDEX_CACHE_MAX_SIZE / INDEX_CACHE_TTL_SECONDS.
_INDEX_CACHE_TTL = settings.index_cache_ttl_seconds
_INDEX_CACHE_MAX_SIZE = settings.index_cache_max_size
_RESUME_INDEX_ID = "__resume__"
_TOPIC_INDEX_ESCAPE_PREFIX = "__topic_index__"

_index_cache: dict[
    tuple[str, str], tuple[float, "VectorStoreIndex", str]
] = {}  # key -> (expire_time, index, embedding_fingerprint)

# _index_cache is read/written from asyncio.to_thread workers AND from
# gather_topic_contexts' ThreadPoolExecutor, so it is genuinely shared across
# threads. Guard every access — an unlocked eviction scan racing a pop() raised
# "dict changed size during iteration" / KeyError mid-retrieval.
_index_cache_lock = threading.Lock()

# A queue-full fallback can mark an index dirty while a direct/request-path
# build is still finishing.  The generation closes the race where that older
# build would otherwise publish a fresh fingerprint after the dirty marker was
# removed.  The persisted fingerprint deletion remains the restart-safe marker;
# this process-local generation only orders concurrent writers.
_index_dirty_lock = threading.Lock()
_index_dirty_generation = 0
_index_dirty_generations: dict[Path, int] = {}


def _topic_index_id(topic: str) -> str:
    """Map public topic keys into an index namespace disjoint from resume.

    Most existing topic keys retain their historical storage id.  Keys that
    collide with the internal resume id (or with this escape namespace) are
    encoded injectively, preserving compatibility without exposing resume data.
    """
    folded = topic.casefold()
    if (
        folded == _RESUME_INDEX_ID.casefold()
        or folded.startswith(_TOPIC_INDEX_ESCAPE_PREFIX.casefold())
    ):
        encoded = topic.encode("utf-8").hex()
        return f"{_TOPIC_INDEX_ESCAPE_PREFIX}{encoded}"
    return topic


def _dirty_cache_key(cache_dir: Path) -> Path:
    return cache_dir.resolve(strict=False)


def _get_index_dirty_generation(cache_dir: Path) -> int:
    with _index_dirty_lock:
        return _index_dirty_generations.get(_dirty_cache_key(cache_dir), 0)


def clear_index_cache() -> int:
    """Drop all in-memory indexes without touching persisted stores."""
    with _SHARED_SEED_LOCAL_CACHE_LOCK:
        _SHARED_SEED_LOCAL_INDEX_CACHE.clear()
    with _index_cache_lock:
        count = len(_index_cache)
        _index_cache.clear()
        return count


class SharedSeedIndex:
    """Process-wide read-only handle around a local shared-seed index."""

    def __init__(self, index: "VectorStoreIndex", *, seed_dir: str, identity: str):
        self._index = index
        self.seed_dir = seed_dir
        self.identity = identity

    @property
    def docstore(self):
        return self._index.docstore

    @property
    def storage_context(self):
        return self._index.storage_context

    def as_retriever(self, *args, **kwargs):
        return self._index.as_retriever(*args, **kwargs)

    def as_query_engine(self, *args, **kwargs):
        return self._index.as_query_engine(*args, **kwargs)

    def insert_nodes(self, *_args, **_kwargs):
        raise RuntimeError("SharedSeedIndex is read-only")


_SHARED_SEED_LOCAL_CACHE_MAX_SIZE = max(1, settings.index_cache_max_size)
_SHARED_SEED_LOCAL_CACHE_TTL = _INDEX_CACHE_TTL
_SHARED_SEED_LOCAL_CACHE_LOCK = threading.Lock()
_SHARED_SEED_LOCAL_INDEX_CACHE: OrderedDict[tuple[str, str], tuple[float, SharedSeedIndex]] = OrderedDict()


def _shared_seed_local_cache_get(key: tuple[str, str]) -> SharedSeedIndex | None:
    now = time.monotonic()
    with _SHARED_SEED_LOCAL_CACHE_LOCK:
        entry = _SHARED_SEED_LOCAL_INDEX_CACHE.get(key)
        if entry is None:
            return None
        expires_at, wrapped = entry
        if now > expires_at:
            _SHARED_SEED_LOCAL_INDEX_CACHE.pop(key, None)
            return None
        _SHARED_SEED_LOCAL_INDEX_CACHE[key] = (now + _SHARED_SEED_LOCAL_CACHE_TTL, wrapped)
        _SHARED_SEED_LOCAL_INDEX_CACHE.move_to_end(key)
        return wrapped


def _shared_seed_local_cache_set(key: tuple[str, str], wrapped: SharedSeedIndex) -> None:
    now = time.monotonic()
    with _SHARED_SEED_LOCAL_CACHE_LOCK:
        _SHARED_SEED_LOCAL_INDEX_CACHE[key] = (now + _SHARED_SEED_LOCAL_CACHE_TTL, wrapped)
        _SHARED_SEED_LOCAL_INDEX_CACHE.move_to_end(key)
        expired = [k for k, (exp, _) in _SHARED_SEED_LOCAL_INDEX_CACHE.items() if now > exp]
        for k in expired:
            _SHARED_SEED_LOCAL_INDEX_CACHE.pop(k, None)
        while len(_SHARED_SEED_LOCAL_INDEX_CACHE) > _SHARED_SEED_LOCAL_CACHE_MAX_SIZE:
            _SHARED_SEED_LOCAL_INDEX_CACHE.popitem(last=False)

# Background rebuild lock — prevent concurrent rebuilds for the same (user, topic).
# WeakValueDictionary so idle locks (no in-flight rebuild holding a reference) are
# GC'd instead of accumulating one entry per (user, topic) forever.
_rebuild_locks: "weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock]" = weakref.WeakValueDictionary()

# Thread-level write lock serializes builds, inserts, invalidations, and source
# mutations for one index. It is reentrant because a source mutation may call
# invalidate_topic_index while already holding the same lock.
_build_locks: "weakref.WeakValueDictionary[tuple[str, str], threading.RLock]" = weakref.WeakValueDictionary()
_build_locks_guard = threading.Lock()

# topics.json is a per-user read/modify/write document. Keep the lock process
# local (SQLite remains the source of cross-process coordination) and pair it
# with atomic_write_text so a crash cannot leave truncated JSON.
_topics_locks: "weakref.WeakValueDictionary[str, threading.RLock]" = weakref.WeakValueDictionary()
_topics_locks_guard = threading.Lock()


def _get_topics_lock(user_id: str) -> threading.RLock:
    with _topics_locks_guard:
        lock = _topics_locks.get(user_id)
        if lock is None:
            lock = threading.RLock()
            _topics_locks[user_id] = lock
        return lock


@contextmanager
def topics_transaction(user_id: str):
    """Yield a topic mapping and atomically persist it on successful exit if modified."""
    lock = _get_topics_lock(user_id)
    with lock:
        topics = load_topics(user_id)
        before = copy.deepcopy(topics)
        yield topics
        if topics != before:
            save_topics(topics, user_id)


_reader_lock_guard = threading.Lock()
_reader_lock_cond = threading.Condition(_reader_lock_guard)
_reader_lock_holders: dict[int, int] = {}
_reader_lock_owner_thread: dict[int, int] = {}
_reader_lock_waiters: dict[int, int] = {}
_writer_lock_holders: dict[int, int] = {}
_writer_lock_owner_thread: dict[int, int] = {}
_writer_lock_waiters: dict[int, int] = {}


def _get_build_lock(cache_key: tuple[str, str]) -> threading.RLock:
    with _build_locks_guard:
        lock = _build_locks.get(cache_key)
        if lock is None:
            lock = threading.RLock()
            _build_locks[cache_key] = lock
        return lock


@contextmanager
def _acquire_index_lock(
    lock: threading.RLock, *, blocking: bool, busy_msg: str,
):
    lock_id = id(lock)
    tid = threading.get_ident()
    if blocking:
        with _reader_lock_cond:
            if (
                _writer_lock_holders.get(lock_id, 0) > 0
                and _writer_lock_owner_thread.get(lock_id) == tid
            ):
                lock.acquire()
                _writer_lock_holders[lock_id] += 1
            else:
                _writer_lock_waiters[lock_id] = _writer_lock_waiters.get(lock_id, 0) + 1
                _reader_lock_cond.notify_all()
                try:
                    while True:
                        while (
                            _writer_lock_holders.get(lock_id, 0) > 0
                            or _reader_lock_holders.get(lock_id, 0) > 0
                        ):
                            _reader_lock_cond.wait()
                        if lock.acquire(blocking=False):
                            break
                        _reader_lock_cond.release()
                        try:
                            lock.acquire()
                        finally:
                            _reader_lock_cond.acquire()
                        if (
                            _writer_lock_holders.get(lock_id, 0) == 0
                            and _reader_lock_holders.get(lock_id, 0) == 0
                        ):
                            break
                        lock.release()
                    _writer_lock_holders[lock_id] = _writer_lock_holders.get(lock_id, 0) + 1
                    _writer_lock_owner_thread[lock_id] = tid
                finally:
                    rem_w = _writer_lock_waiters.get(lock_id, 1) - 1
                    if rem_w <= 0:
                        _writer_lock_waiters.pop(lock_id, None)
                    else:
                        _writer_lock_waiters[lock_id] = rem_w
                    _reader_lock_cond.notify_all()
        try:
            yield
        finally:
            with _reader_lock_cond:
                rem = _writer_lock_holders.get(lock_id, 1) - 1
                if rem <= 0:
                    _writer_lock_holders.pop(lock_id, None)
                    _writer_lock_owner_thread.pop(lock_id, None)
                else:
                    _writer_lock_holders[lock_id] = rem
                lock.release()
                _reader_lock_cond.notify_all()
        return

    reentrant_writer = False
    deadline = time.monotonic() + 15.0
    with _reader_lock_cond:
        if _writer_lock_holders.get(lock_id, 0) > 0:
            if tid == _writer_lock_owner_thread.get(lock_id):
                reentrant_writer = True
            else:
                raise IndexBusy(busy_msg)
        elif _writer_lock_waiters.get(lock_id, 0) > 0 or _reader_lock_waiters.get(lock_id, 0) > 0:
            raise IndexBusy(busy_msg)
        elif (
            _reader_lock_holders.get(lock_id, 0) > 0
            and _reader_lock_owner_thread.get(lock_id) == tid
        ):
            lock.acquire()
            _reader_lock_holders[lock_id] = _reader_lock_holders.get(lock_id, 0) + 1
        else:
            while True:
                if (
                    _writer_lock_holders.get(lock_id, 0) > 0
                    or _writer_lock_waiters.get(lock_id, 0) > 0
                    or _reader_lock_waiters.get(lock_id, 0) > 0
                ):
                    raise IndexBusy(busy_msg)
                if _reader_lock_holders.get(lock_id, 0) == 0:
                    if lock.acquire(blocking=False):
                        _reader_lock_holders[lock_id] = 1
                        _reader_lock_owner_thread[lock_id] = tid
                        break
                    raise IndexBusy(busy_msg)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise IndexBusy(busy_msg)
                _reader_lock_cond.wait(timeout=remaining)

    if reentrant_writer:
        yield
        return

    try:
        yield
    finally:
        with _reader_lock_cond:
            rem_h = _reader_lock_holders.get(lock_id, 1) - 1
            if rem_h <= 0:
                _reader_lock_holders.pop(lock_id, None)
                _reader_lock_owner_thread.pop(lock_id, None)
            else:
                _reader_lock_holders[lock_id] = rem_h
            lock.release()
            _reader_lock_cond.notify_all()


@contextmanager
def index_mutation_lock(topic: str, user_id: str):
    """Serialize a topic's source mutation with all index writes."""
    with _acquire_index_lock(
        _get_build_lock((user_id, _topic_index_id(topic))),
        blocking=True,
        busy_msg=f"index mutation in progress: {topic}",
    ):
        yield


@contextmanager
def resume_index_mutation_lock(user_id: str):
    """Serialize resume source replacement with resume index writes."""
    with _acquire_index_lock(
        _get_build_lock((user_id, _RESUME_INDEX_ID)),
        blocking=True,
        busy_msg="resume index mutation in progress",
    ):
        yield


def _cache_get(key: tuple[str, str]) -> "VectorStoreIndex | None":
    """Get an index only while its embedding identity is still current."""
    with _index_cache_lock:
        entry = _index_cache.get(key)
        if entry is None:
            return None
        expire_time, index, fingerprint = entry
        if time.time() > expire_time or fingerprint != _embedding_fingerprint():
            _index_cache.pop(key, None)
            return None
        # Refresh TTL on access so a frequently-used index isn't evicted as the
        # "oldest" entry by _cache_set — makes TTL time-since-last-use (true LRU).
        _index_cache[key] = (time.time() + _INDEX_CACHE_TTL, index, fingerprint)
        return index


def _cache_set(
    key: tuple[str, str], index: "VectorStoreIndex",
    expected_fingerprint: str | None = None,
) -> bool:
    """Cache an index only if the configuration used to build it is current."""
    with _index_cache_lock:
        current_fingerprint = _embedding_fingerprint()
        fingerprint = expected_fingerprint or current_fingerprint
        if fingerprint != current_fingerprint or _dirty_path(settings.user_index_cache_path(key[0]) / key[1]).exists():
            return False
        _index_cache[key] = (
            time.time() + _INDEX_CACHE_TTL, index, fingerprint,
        )
        if len(_index_cache) > _INDEX_CACHE_MAX_SIZE:
            # Evict expired first
            now = time.time()
            expired = [
                k for k, (exp, _, _) in _index_cache.items() if now > exp
            ]
            for k in expired:
                del _index_cache[k]
            # If still over, evict oldest
            if len(_index_cache) > _INDEX_CACHE_MAX_SIZE:
                oldest = min(_index_cache, key=lambda k: _index_cache[k][0])
                del _index_cache[oldest]
        return True


# ── File hash manifest for incremental index rebuilds ──
# Tracks MD5 hashes of source files so we can diff and only re-embed changed files.

# Shared-seed sources (read-only seed + tenant overlay) are scanned with the
# same view as ``seed_knowledge``: hidden path components and symlinks are not
# part of the tenant-visible corpus, so they can never be listed, deleted or
# masked and must not be indexed either. Legacy per-user trees keep their
# historical scan. A contextvar rather than a parameter threaded through every
# manifest/snapshot/parse helper; it is only set by plain (non-generator) code.
_SHARED_SOURCE_VIEW: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "indexer_shared_source_view", default=False,
)


@contextmanager
def _shared_source_view():
    token = _SHARED_SOURCE_VIEW.set(True)
    try:
        yield
    finally:
        _SHARED_SOURCE_VIEW.reset(token)


def _scan_skips(path: Path, root: Path) -> bool:
    """True when the active source view excludes ``path`` (a file under ``root``)."""
    if not _SHARED_SOURCE_VIEW.get():
        return False
    if path.is_symlink():
        return True
    return any(part.startswith(".") for part in path.relative_to(root).parts)


def _compute_file_hashes(
    source_dir: Path, required_exts: list[str] | None = None,
) -> dict[str, str]:
    """Compute MD5 hashes for all knowledge files in a directory.

    Returns ``{relative_posix_path: md5_hex}``.
    Mirrors ``_load_nodes_streaming``'s recursive scan + extension filter.
    """
    hashes: dict[str, str] = {}
    allowed_exts = {e.lower() for e in required_exts} if required_exts else None
    if not source_dir.exists():
        return hashes
    for f in sorted(source_dir.rglob("*")):
        if not f.is_file() or _scan_skips(f, source_dir):
            continue
        if allowed_exts and f.suffix.lower() not in allowed_exts:
            continue
        rel = f.relative_to(source_dir).as_posix()
        hashes[rel] = hashlib.md5(f.read_bytes()).hexdigest()
    return hashes


@contextmanager
def _source_snapshot(
    source_dir: Path, required_exts: list[str] | None = None,
):
    """Copy source files once so parsing and manifest hashes share exact bytes."""
    allowed_exts = {e.lower() for e in required_exts} if required_exts else None
    with tempfile.TemporaryDirectory(prefix="sparkoffer-index-") as tmp:
        snapshot_dir = Path(tmp)
        if source_dir.exists():
            for source in sorted(source_dir.rglob("*")):
                if not source.is_file() or _scan_skips(source, source_dir):
                    continue
                if allowed_exts and source.suffix.lower() not in allowed_exts:
                    continue
                relative = source.relative_to(source_dir)
                target = snapshot_dir / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(source, target)
                except FileNotFoundError as exc:
                    raise IndexSnapshotChanged(
                        f"Source changed while taking index snapshot: {relative}"
                    ) from exc
        yield snapshot_dir, _compute_file_hashes(snapshot_dir, required_exts)


def _manifest_path(cache_dir: Path) -> Path:
    return cache_dir / "_file_hashes.json"


_EMPTY_NODES_MARKER = "_empty_nodes"


def _empty_nodes_path(cache_dir: Path) -> Path:
    return cache_dir / _EMPTY_NODES_MARKER


def _mark_empty_nodes(cache_dir: Path | None) -> None:
    if cache_dir is None:
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    _empty_nodes_path(cache_dir).write_text("0", encoding="utf-8")


def _clear_empty_nodes(cache_dir: Path | None) -> None:
    if cache_dir is None:
        return
    try:
        _empty_nodes_path(cache_dir).unlink(missing_ok=True)
    except OSError:
        pass


def _floating_sources_path(cache_dir: Path) -> Path:
    return cache_dir / "_floating_sources.json"


def _load_floating_sources(cache_dir: Path) -> tuple[set[str], set[str]]:
    """Return ``(sources, file_names)`` of unreconciled incremental inserts."""
    p = _floating_sources_path(cache_dir)
    if not p.exists():
        return set(), set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return set(), set()
        sources = {
            str(s) for s in (data.get("sources") or []) if isinstance(s, str) and s
        }
        file_names = {
            str(f) for f in (data.get("file_names") or []) if isinstance(f, str) and f
        }
        return sources, file_names
    except (OSError, UnicodeError, json.JSONDecodeError):
        return set(), set()


def _record_floating_source(cache_dir: Path, source: str, file_name: str) -> None:
    _clear_empty_nodes(cache_dir)
    sources, file_names = _load_floating_sources(cache_dir)
    if source:
        sources.add(source)
    if file_name:
        file_names.add(file_name)
    cache_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        _floating_sources_path(cache_dir),
        json.dumps(
            {"sources": sorted(sources), "file_names": sorted(file_names)},
            ensure_ascii=False,
            indent=2,
        ) + "\n",
    )


def _clear_floating_sources(cache_dir: Path) -> None:
    try:
        _floating_sources_path(cache_dir).unlink(missing_ok=True)
    except OSError:
        pass


def _embedding_fingerprint() -> str:
    """Stable, secret-free identity for the active embedding configuration."""
    from backend.channel_manager import get_all_channels
    from backend.embedding_space import EmbeddingSpace
    primary = next((c for c in get_all_channels("embedding") if c.get("enabled", True)), None)
    if primary is not None:
        space = EmbeddingSpace.for_channel(primary)
        if space is not None:
            return space.fingerprint()
        data = {"channels": [{"backend": "local", "priority": 1,
                              "local_model": str(primary.get("local_model") or "").strip(),
                              "local_path": str(primary.get("local_path") or "").strip()}]}
    else:
        backend = str(get_effective("embedding", "backend") or "").strip().lower()
        api_base = str(get_effective("embedding", "api_base") or "").strip()
        api_key_present = bool(get_effective("embedding", "api_key"))
        if backend == "api" or (not backend and (api_base or api_key_present)):
            data = {
                "backend": "api",
                "api_model": str(
                    get_effective("embedding", "api_model")
                    or settings.embedding_api_model_name()
                ).strip(),
                "api_base": api_base,
            }
        else:
            local_path = (
                get_effective("embedding", "local_path")
                or settings.local_embedding_model_path()
                or ""
            )
            data = {
                "backend": "local",
                "local_model": str(
                    get_effective("embedding", "local_model")
                    or settings.local_embedding_model_name()
                ).strip(),
                "local_path": str(local_path).strip(),
            }
    raw = json.dumps(data, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _user_topic_sources(user_id: str, topic: str, dir_name: str):
    """Return the explicitly shared seed/tenant overlay source tuple, if enabled.

    Sharing is opt-in and owned by ``seed_knowledge``. A missing helper or an
    unmarked legacy account deliberately preserves the historical per-user
    source tree and vector collection.
    """
    try:
        from backend.seed_knowledge import user_topic_sources
    except ImportError:
        return None
    return user_topic_sources(user_id, topic, dir_name)


def _shared_seed_identity(dir_name: str) -> str:
    """Content identity of ONE topic's seed directory (``"missing"`` if absent).

    Per-topic rather than corpus-wide: editing one seed topic must not rename,
    re-embed and orphan every other topic's shared collection.
    """
    from backend.seed_knowledge import seed_topic_identity
    return str(seed_topic_identity(dir_name) or "")


def _shared_seed_namespace(dir_name: str) -> str:
    """Injective, Qdrant-safe tag for one seed directory's shared artefacts.

    The readable part is sanitized/truncated, so the hash keeps two directories
    that sanitize alike (``c++`` / ``c__``) from ever sharing a namespace.
    """
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", dir_name)[:32]
    digest = hashlib.sha256(dir_name.encode("utf-8")).hexdigest()[:12]
    return f"{safe}_{digest}"


# Exact-shape matchers for retiring superseded shared-seed artefacts. Matching
# the full name (fixed-length hex tail) keeps one directory's namespace from
# ever matching another's, and tenant ``kb_{user}_*`` collections cannot match:
# user ids are hex and ``seed`` is not.
_SHARED_SEED_COLLECTION_TAIL = re.compile(r"[0-9a-f]{32}")
_SHARED_SEED_CACHE_DIR_NAME = re.compile(r"[0-9a-f]{24}")


def _shared_seed_collection_prefix(dir_name: str) -> str:
    return f"kb_seed_{_shared_seed_namespace(dir_name)}_"


def _shared_seed_collection(dir_name: str, seed_identity: str) -> str:
    """Return a version- and vector-space-scoped global Qdrant collection name."""
    raw_identity = f"{seed_identity}\0{_embedding_fingerprint()}"
    suffix = hashlib.sha256(raw_identity.encode("utf-8")).hexdigest()[:32]
    return f"{_shared_seed_collection_prefix(dir_name)}{suffix}"


def _shared_seed_cache_root(dir_name: str) -> Path:
    return (
        settings.base_dir / "data" / ".index_cache" / "_shared_seed"
        / _shared_seed_namespace(dir_name)
    )


def _shared_seed_cache_dir(dir_name: str, seed_identity: str) -> Path:
    """Shared index metadata is outside per-user data and never contains user data."""
    identity = hashlib.sha256(seed_identity.encode("utf-8")).hexdigest()[:24]
    return _shared_seed_cache_root(dir_name) / identity


class _SharedSeedSnapshotRetired(IndexSnapshotChanged):
    """Pinned shared-seed snapshot was already retired before retrieval entered guard."""


# namespace -> collection whose superseded siblings were already retired in this
# process. Retirement runs once per published snapshot (and again after a
# restart), not on every cache miss.
_SHARED_SEED_RETIRED: dict[str, str] = {}
_SHARED_SEED_RETIRED_LOCK = threading.Lock()

# Active-reader refcounts for shared-seed collections / cache dirs so
# superseded snapshots are not deleted out from under in-flight retrievals.
_SHARED_SEED_READERS_LOCK = threading.Lock()
_SHARED_SEED_READERS_COND = threading.Condition(_SHARED_SEED_READERS_LOCK)
_SHARED_SEED_ACTIVE_READERS: dict[str, int] = {}
_PENDING_RETIRE_COLLECTIONS: set[str] = set()
_PENDING_RETIRE_DIRS: dict[str, Path] = {}
_RETIRED_SHARED_SNAPSHOTS: OrderedDict[str, float] = OrderedDict()
_RETIRED_SHARED_SNAPSHOTS_MAX = 256


def _mark_retired_snapshot_locked(key: str) -> None:
    """Record a retired snapshot key under ``_SHARED_SEED_READERS_COND``."""
    if not key:
        return
    _RETIRED_SHARED_SNAPSHOTS[key] = time.monotonic()
    _RETIRED_SHARED_SNAPSHOTS.move_to_end(key)
    while len(_RETIRED_SHARED_SNAPSHOTS) > _RETIRED_SHARED_SNAPSHOTS_MAX:
        _RETIRED_SHARED_SNAPSHOTS.popitem(last=False)


def _unmark_active_snapshot_locked(
    collection: str = "", cache_dir: Path | None = None,
) -> None:
    """Clear active snapshot keys from pending/retired sets under ``_SHARED_SEED_READERS_COND``."""
    if collection:
        _PENDING_RETIRE_COLLECTIONS.discard(collection)
        _RETIRED_SHARED_SNAPSHOTS.pop(collection, None)
    if cache_dir is not None:
        dir_key = f"dir:{cache_dir.resolve(strict=False)}"
        _PENDING_RETIRE_DIRS.pop(dir_key, None)
        _RETIRED_SHARED_SNAPSHOTS.pop(dir_key, None)


def _retire_collection_now(collection: str) -> None:
    try:
        if _use_qdrant_kb():
            client = _get_qdrant_client()
            if client.collection_exists(collection):
                logger.info("Retiring deferred shared seed collection %s", collection)
                client.delete_collection(collection)
    except Exception as exc:
        logger.warning("Deferred retirement of shared seed collection %s failed: %s", collection, exc)


def _retire_dir_now(path: Path) -> None:
    try:
        _clear_embed_stage(path)
        if path.exists():
            logger.info("Retiring deferred shared seed cache %s", path)
            shutil.rmtree(path)
    except OSError as exc:
        logger.warning("Deferred retirement of shared seed cache %s failed: %s", path, exc)


def _wait_for_collection_readers(collection: str, timeout: float = 5.0) -> None:
    """Wait briefly for active readers of ``collection`` before in-place delete."""
    key = f"col:{collection}"
    deadline = time.monotonic() + max(0.0, timeout)
    with _SHARED_SEED_READERS_COND:
        while _SHARED_SEED_ACTIVE_READERS.get(key, 0) > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(
                    "Timed out waiting for %d active readers on %s before forced delete",
                    _SHARED_SEED_ACTIVE_READERS.get(key, 0), collection,
                )
                break
            _SHARED_SEED_READERS_COND.wait(timeout=remaining)


@contextmanager
def _shared_seed_read_guard(
    seed_collection: str = "",
    seed_cache_dir: Path | None = None,
    *,
    seed_namespace: str = "",
):
    """Pin active shared-seed snapshot resources while a retrieval is in flight."""
    col_key = f"col:{seed_collection}" if seed_collection else ""
    dir_key = f"dir:{seed_cache_dir.resolve(strict=False)}" if seed_cache_dir is not None else ""
    if not col_key and not dir_key:
        yield
        return

    with _SHARED_SEED_READERS_COND:
        if (seed_collection and seed_collection in _RETIRED_SHARED_SNAPSHOTS) or (
            dir_key and dir_key in _RETIRED_SHARED_SNAPSHOTS
        ):
            raise _SharedSeedSnapshotRetired(
                f"Shared seed snapshot already retired: {seed_collection or dir_key}"
            )
        if col_key:
            _SHARED_SEED_ACTIVE_READERS[col_key] = _SHARED_SEED_ACTIVE_READERS.get(col_key, 0) + 1
        if dir_key:
            _SHARED_SEED_ACTIVE_READERS[dir_key] = _SHARED_SEED_ACTIVE_READERS.get(dir_key, 0) + 1

    try:
        yield
    finally:
        pending_col: str | None = None
        pending_dir_key: str | None = None
        with _SHARED_SEED_READERS_COND:
            if col_key:
                rem = _SHARED_SEED_ACTIVE_READERS.get(col_key, 1) - 1
                if rem <= 0:
                    _SHARED_SEED_ACTIVE_READERS.pop(col_key, None)
                    if seed_collection in _PENDING_RETIRE_COLLECTIONS:
                        pending_col = seed_collection
                    _SHARED_SEED_READERS_COND.notify_all()
                else:
                    _SHARED_SEED_ACTIVE_READERS[col_key] = rem
            if dir_key:
                rem = _SHARED_SEED_ACTIVE_READERS.get(dir_key, 1) - 1
                if rem <= 0:
                    _SHARED_SEED_ACTIVE_READERS.pop(dir_key, None)
                    if dir_key in _PENDING_RETIRE_DIRS:
                        pending_dir_key = dir_key
                    _SHARED_SEED_READERS_COND.notify_all()
                else:
                    _SHARED_SEED_ACTIVE_READERS[dir_key] = rem

        if pending_col is not None or pending_dir_key is not None:
            retire_col: str | None = None
            retire_dir: Path | None = None
            seed_lock = (
                _get_build_lock(("__shared_seed__", seed_namespace))
                if seed_namespace
                else None
            )
            if seed_lock is None or seed_lock.acquire(blocking=False):
                try:
                    with _SHARED_SEED_READERS_COND:
                        with _SHARED_SEED_RETIRED_LOCK:
                            active_col = (
                                _SHARED_SEED_RETIRED.get(seed_namespace)
                                if seed_namespace
                                else None
                            )
                        if (
                            pending_col is not None
                            and _SHARED_SEED_ACTIVE_READERS.get(col_key, 0) == 0
                            and pending_col in _PENDING_RETIRE_COLLECTIONS
                            and pending_col != active_col
                        ):
                            _PENDING_RETIRE_COLLECTIONS.discard(pending_col)
                            _mark_retired_snapshot_locked(pending_col)
                            retire_col = pending_col
                        if (
                            pending_dir_key is not None
                            and _SHARED_SEED_ACTIVE_READERS.get(dir_key, 0) == 0
                            and pending_dir_key in _PENDING_RETIRE_DIRS
                        ):
                            retire_dir = _PENDING_RETIRE_DIRS.pop(pending_dir_key, None)
                            _mark_retired_snapshot_locked(pending_dir_key)
                finally:
                    if seed_lock is not None:
                        seed_lock.release()
                if retire_col is not None:
                    _retire_collection_now(retire_col)
                if retire_dir is not None:
                    _retire_dir_now(retire_dir)


@dataclass
class _BuildTelemetry:
    scope: str
    topic: str
    embed_called: bool = False
    chunks: int = 0
    batches: int = 0
    batch_size: int = 0
    workers: int = 1
    elapsed_ms: float = 0.0
    retries: int = 0
    rate_limited_429: int = 0
    channel: str = ""


_ACTIVE_BUILD_TELEMETRY: contextvars.ContextVar[_BuildTelemetry | None] = (
    contextvars.ContextVar("active_build_telemetry", default=None)
)


def _redact_build_error(text: str) -> str:
    value = str(text or "")
    value = re.sub(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@", r"\1[redacted]@", value)
    value = re.sub(
        r"([?&](?:api[-_]?key|key|access[-_]?token|auth[-_]?token|token|secret|password|passwd|sig|signature)=)([^&#\s\"']+)",
        r"\1[redacted]",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"(Bearer\s+)[^\s,;\"')\]]+", r"\1[redacted]", value, flags=re.IGNORECASE)
    value = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "[redacted]", value)
    return value[:300]


def _write_index_build_log(
    *,
    scope: str,
    topic: str,
    status: str,
    chunks: int,
    batches: int,
    batch_size: int,
    workers: int,
    elapsed_ms: float,
    retries: int,
    rate_limited_429: int,
    channel: str,
    error: str = "",
) -> None:
    try:
        from backend.storage.index_build_logs import record_index_build

        record_index_build(
            scope=scope,
            topic=topic,
            status=status,
            chunks=chunks,
            batches=batches,
            batch_size=batch_size,
            workers=workers,
            elapsed_ms=elapsed_ms,
            retries=retries,
            rate_limited_429=rate_limited_429,
            channel=channel,
            error=_redact_build_error(error) if error else "",
        )
    except (ImportError, OSError, RuntimeError) as exc:
        logger.warning("Index build telemetry write skipped: %s", exc)


@contextmanager
def _build_telemetry_scope(scope: str, topic: str):
    state = _BuildTelemetry(scope=scope, topic=topic)
    token = _ACTIVE_BUILD_TELEMETRY.set(state)
    started = time.perf_counter()
    err_msg = ""
    failed = False
    try:
        yield state
    except (IndexNotReady, IndexBusy):
        raise
    except Exception as exc:
        failed = True
        err_msg = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        _ACTIVE_BUILD_TELEMETRY.reset(token)
        if state.embed_called or failed:
            elapsed = state.elapsed_ms if state.embed_called else (time.perf_counter() - started) * 1000
            _write_index_build_log(
                scope=state.scope,
                topic=state.topic,
                status="failed" if failed else "completed",
                chunks=state.chunks,
                batches=state.batches,
                batch_size=state.batch_size,
                workers=state.workers,
                elapsed_ms=elapsed,
                retries=state.retries,
                rate_limited_429=state.rate_limited_429,
                channel=state.channel,
                error=err_msg,
            )


def _qdrant_read_exceptions() -> tuple[type[BaseException], ...]:
    types: list[type[BaseException]] = [OSError, TimeoutError, RuntimeError, ValueError]
    try:
        import httpx

        types.append(httpx.HTTPError)
    except ImportError:
        pass
    try:
        from qdrant_client.http.exceptions import (
            ApiException,
            ResponseHandlingException,
        )

        types.extend([ApiException, ResponseHandlingException])
    except ImportError:
        pass
    return tuple(types)


def _evict_shared_seed_local_cache(seed_dir: Path | None = None, *, keep_identity: str | None = None) -> None:
    resolved = str(seed_dir.resolve(strict=False)) if seed_dir is not None else None
    with _SHARED_SEED_LOCAL_CACHE_LOCK:
        if resolved is None:
            _SHARED_SEED_LOCAL_INDEX_CACHE.clear()
            return
        for key in list(_SHARED_SEED_LOCAL_INDEX_CACHE):
            if key[0] == resolved and (keep_identity is None or key[1] != keep_identity):
                _SHARED_SEED_LOCAL_INDEX_CACHE.pop(key, None)


def _retire_superseded_shared_seed(
    dir_name: str, current_collection: str, current_cache: Path,
) -> None:
    """Delete this seed directory's older shared collections / cache dirs.

    Caller holds the directory's shared-seed lock and has just loaded or
    published ``current_collection``. Only names of this exact namespace are
    considered; cached tenant façades bound to a superseded snapshot are evicted
    before their store is deleted.
    """
    namespace = _shared_seed_namespace(dir_name)
    prefix = _shared_seed_collection_prefix(dir_name)
    root = current_cache.parent
    current_dir_key = f"dir:{current_cache.resolve(strict=False)}"
    with _SHARED_SEED_READERS_COND:
        _unmark_active_snapshot_locked(current_collection, current_cache)
        has_pending = any(
            c != current_collection and c.startswith(prefix)
            for c in _PENDING_RETIRE_COLLECTIONS
        ) or any(
            k != current_dir_key and p.parent == root
            for k, p in _PENDING_RETIRE_DIRS.items()
        )
    with _SHARED_SEED_RETIRED_LOCK:
        if _SHARED_SEED_RETIRED.get(namespace) == current_collection and not has_pending:
            return
    stale_collections: list[str] = []
    client = None
    if _use_qdrant_kb():
        client = _get_qdrant_client()
        stale_collections = sorted(
            c.name for c in client.get_collections().collections
            if c.name != current_collection
            and c.name.startswith(prefix)
            and _SHARED_SEED_COLLECTION_TAIL.fullmatch(c.name[len(prefix):])
        )
    stale_dirs = sorted(
        path for path in (root.iterdir() if root.is_dir() else ())
        if path.is_dir() and not path.is_symlink()
        and path.name != current_cache.name
        and _SHARED_SEED_CACHE_DIR_NAME.fullmatch(path.name)
    )
    with _index_cache_lock:
        for key, (_expire, cached, _fingerprint) in list(_index_cache.items()):
            if (
                isinstance(cached, _SharedSeedOverlayIndex)
                and cached.seed_namespace == namespace
                and cached.seed_collection != current_collection
            ):
                _index_cache.pop(key, None)
    try:
        from backend.seed_knowledge import seed_topic_dir

        seed_dir = seed_topic_dir(dir_name)
    except (ImportError, ValueError):
        seed_dir = None
    if seed_dir is not None:
        keep_id = f"{_shared_seed_identity(dir_name)}:{_embedding_fingerprint()}"
        _evict_shared_seed_local_cache(seed_dir, keep_identity=keep_id)
    for name in stale_collections:
        col_key = f"col:{name}"
        defer = False
        with _SHARED_SEED_READERS_COND:
            if _SHARED_SEED_ACTIVE_READERS.get(col_key, 0) > 0:
                _PENDING_RETIRE_COLLECTIONS.add(name)
                defer = True
            else:
                _PENDING_RETIRE_COLLECTIONS.discard(name)
                _mark_retired_snapshot_locked(name)
        if defer:
            logger.info("Deferring retirement of superseded shared seed collection %s (active readers)", name)
        else:
            logger.info("Retiring superseded shared seed collection %s", name)
            client.delete_collection(name)
    for path in stale_dirs:
        dir_key = f"dir:{path.resolve(strict=False)}"
        defer = False
        with _SHARED_SEED_READERS_COND:
            if _SHARED_SEED_ACTIVE_READERS.get(dir_key, 0) > 0:
                _PENDING_RETIRE_DIRS[dir_key] = path
                defer = True
            else:
                _PENDING_RETIRE_DIRS.pop(dir_key, None)
                _mark_retired_snapshot_locked(dir_key)
        if defer:
            logger.info("Deferring retirement of superseded shared seed cache %s (active readers)", path)
        else:
            logger.info("Retiring superseded shared seed cache %s", path)
            _clear_embed_stage(path)
            shutil.rmtree(path)
    with _SHARED_SEED_RETIRED_LOCK:
        _SHARED_SEED_RETIRED[namespace] = current_collection


def _build_source_index(
    *, collection: str, source_dir: Path, cache_dir: Path, force_rebuild: bool,
    required_exts: list[str], progress_cb, build_if_missing: bool,
    skip_incremental: bool = False, shared_cache_key: tuple[str, str] | None = None,
) -> VectorStoreIndex:
    """Build/load one source-only index using the configured vector backend."""
    if _use_qdrant_kb():
        kwargs: dict = {
            "required_exts": required_exts,
            "allow_empty": True,
            "progress_cb": progress_cb,
            "build_if_missing": build_if_missing,
            "manifest_dir": cache_dir,
        }
        if skip_incremental:
            kwargs["skip_incremental"] = True
        return _build_or_load_qdrant_index(
            collection, source_dir, force_rebuild, **kwargs,
        )
    if shared_cache_key is not None and not force_rebuild:
        cached_seed = _shared_seed_local_cache_get(shared_cache_key)
        if cached_seed is not None and _embedding_fingerprint_matches(cache_dir):
            return cached_seed
    local_kwargs: dict = {
        "required_exts": required_exts,
        "allow_empty": True,
        "progress_cb": progress_cb,
        "build_if_missing": build_if_missing,
    }
    if skip_incremental:
        local_kwargs["skip_incremental"] = True
    index = _build_or_load_local_index(
        cache_dir, source_dir, force_rebuild, **local_kwargs,
    )
    if shared_cache_key is not None:
        wrapped = SharedSeedIndex(
            index, seed_dir=shared_cache_key[0], identity=shared_cache_key[1],
        )
        _shared_seed_local_cache_set(shared_cache_key, wrapped)
        return wrapped
    return index


def _tree_stat_signature(root: Path | None, required_exts: list[str]) -> list[tuple[str, int, int]]:
    if root is None or not root.is_dir():
        return []
    allowed = {ext.lower() for ext in required_exts}
    rows: list[tuple[str, int, int]] = []
    for path in sorted(root.rglob("*")):
        if (
            path.is_symlink() or not path.is_file()
            or path.suffix.lower() not in allowed or _scan_skips(path, root)
        ):
            continue
        try:
            stat = path.stat()
            rows.append((path.relative_to(root).as_posix(), stat.st_size, stat.st_mtime_ns))
        except OSError:
            continue
    return rows


def _topic_sources_revision(
    topic: str,
    sources: tuple[Path | None, Path, set[str]] | None,
    required_exts: list[str],
    dir_name: str,
) -> str:
    """Fast source identity for tenant-scoped combined-index/corpus caches."""
    if sources is None:
        return "legacy"
    _seed_dir, overlay_dir, tombstones = sources
    with _shared_source_view():
        overlay_signature = _tree_stat_signature(overlay_dir, required_exts)
    payload = [
        topic,
        _shared_seed_identity(dir_name),
        overlay_signature,
        sorted(tombstones),
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _queryable_source(collection: str) -> bool:
    """False when a published side has no vector store to query.

    A clean 0-document Qdrant baseline never creates its collection, so a
    loaded handle on it would raise "Collection not found" at query time.
    Local stores always exist (an empty one simply returns no hits).
    """
    return not _use_qdrant_kb() or _get_qdrant_client().collection_exists(collection)


def _overlay_relpaths(
    overlay_dir: Path | None,
    required_exts: list[str] | None = None,
) -> set[str]:
    """Return indexable POSIX relative paths present under ``overlay_dir``."""
    if overlay_dir is None or not overlay_dir.is_dir():
        return set()
    allowed = {ext.lower() for ext in (required_exts or [".md", ".txt", ".py"])}
    out: set[str] = set()
    with _shared_source_view():
        for path in overlay_dir.rglob("*"):
            if (
                not path.is_file()
                or _scan_skips(path, overlay_dir)
                or path.suffix.lower() not in allowed
            ):
                continue
            out.add(path.relative_to(overlay_dir).as_posix())
    return out


def _shared_seed_index_status(
    dir_name: str,
    required_exts: list[str] | None = None,
) -> tuple[bool, bool]:
    """Return ``(seed_has_content, seed_ready)`` for one seed directory."""
    from backend.seed_knowledge import seed_topic_dir

    exts = required_exts or [".md", ".txt", ".py"]
    seed_dir = seed_topic_dir(dir_name)
    if seed_dir is None:
        return False, True
    with _shared_source_view():
        seed_has_content = bool(_tree_stat_signature(seed_dir, exts))
    seed_identity = _shared_seed_identity(dir_name)
    seed_cache = _shared_seed_cache_dir(dir_name, seed_identity)
    seed_collection = _shared_seed_collection(dir_name, seed_identity)
    if _use_qdrant_kb():
        client = _get_qdrant_client()
        seed_ready = _embedding_fingerprint_matches(seed_cache) and (
            client.collection_exists(seed_collection)
            or _is_clean_empty_index(seed_cache, seed_collection)
        )
    else:
        seed_ready = _embedding_fingerprint_matches(seed_cache)
    return seed_has_content, seed_ready


def shared_seed_index_exists(dir_name: str) -> bool:
    """Return True when the shared seed index for ``dir_name`` is published and current."""
    try:
        _has_content, ready = _shared_seed_index_status(dir_name)
        return ready
    except _qdrant_read_exceptions() as exc:
        logger.warning("shared_seed_index_exists failed for %s: %s", dir_name, exc)
        return False


def _maybe_schedule_shared_seed_build(dir_name: str) -> bool:
    """Best-effort deduplicated enqueue of a missing shared-seed index build."""
    try:
        from backend.embedding_tasks import schedule_shared_seed_build

        return schedule_shared_seed_build(dir_name)
    except (ImportError, RuntimeError) as exc:
        logger.warning("schedule_shared_seed_build failed for %s: %s", dir_name, exc)
        return False


@_shared_source_view()
def _load_or_build_shared_seed_index(
    dir_name: str,
    *,
    seed_dir: Path | None = None,
    force_rebuild: bool = False,
    skip_incremental: bool = False,
    progress_cb=None,
    build_if_missing: bool = True,
    required_exts: list[str] | None = None,
    label_topic: str | None = None,
):
    """Build or load the global shared-seed index for ``dir_name`` under its lock."""
    from backend.seed_knowledge import seed_topic_dir

    exts = required_exts or [".md", ".txt", ".py"]
    if seed_dir is None:
        seed_dir = seed_topic_dir(dir_name)
    namespace = _shared_seed_namespace(dir_name)
    if seed_dir is None:
        return None, False, False, namespace, ""

    seed_identity = _shared_seed_identity(dir_name)
    seed_cache = _shared_seed_cache_dir(dir_name, seed_identity)
    seed_collection = _shared_seed_collection(dir_name, seed_identity)
    seed_has_content = bool(_tree_stat_signature(seed_dir, exts))
    seed_needs_index = force_rebuild or (
        seed_has_content
        and (
            not _embedding_fingerprint_matches(seed_cache)
            or _dirty_path(seed_cache).exists()
            or (
                _use_qdrant_kb()
                and not _get_qdrant_client().collection_exists(seed_collection)
                and not _is_clean_empty_index(seed_cache, seed_collection)
            )
        )
    )
    # All tenants converge on the same global collection. One lock per seed
    # directory serializes its first build/recovery and the retirement of
    # superseded snapshots without serializing unrelated tenant overlays.
    # Request-path loads must not queue behind a long background seed build
    # (they hold this tenant's build lock and an asyncio.to_thread worker).
    _ensure_embed_dim_warm()
    seed_lock = _get_build_lock(("__shared_seed__", namespace))
    with _acquire_index_lock(
        seed_lock,
        blocking=build_if_missing or force_rebuild,
        busy_msg=f"shared seed index build in progress: {label_topic or dir_name}",
    ):
        with _SHARED_SEED_READERS_COND:
            _unmark_active_snapshot_locked(seed_collection, seed_cache)
        if force_rebuild:
            with _index_cache_lock:
                for key, (_exp, cached, _fp) in list(_index_cache.items()):
                    if isinstance(cached, _SharedSeedOverlayIndex) and cached.seed_namespace == namespace:
                        _index_cache.pop(key, None)
            _evict_shared_seed_local_cache(seed_dir)
            _clear_embed_stage(seed_cache)
            with _SHARED_SEED_RETIRED_LOCK:
                _SHARED_SEED_RETIRED.pop(namespace, None)

        local_cache_key = (
            str(seed_dir.resolve(strict=False)),
            f"{seed_identity}:{_embedding_fingerprint()}",
        )
        seed_index = _build_source_index(
            collection=seed_collection,
            source_dir=seed_dir,
            cache_dir=seed_cache,
            force_rebuild=force_rebuild,
            required_exts=exts,
            progress_cb=progress_cb if seed_needs_index else None,
            build_if_missing=build_if_missing,
            skip_incremental=skip_incremental,
            shared_cache_key=local_cache_key,
        )
        # The global corpus may be edited while a rebuild is running. Do not
        # publish/cache a handle whose versioned collection ID describes a
        # different seed snapshot.
        if _shared_seed_identity(dir_name) != seed_identity:
            with _SHARED_SEED_RETIRED_LOCK:
                _SHARED_SEED_RETIRED.pop(namespace, None)
            raise IndexSnapshotChanged(
                f"Shared seed corpus changed during index load: {label_topic or dir_name}"
            )
        seed_queryable = _queryable_source(seed_collection)
        _retire_superseded_shared_seed(dir_name, seed_collection, seed_cache)
        return seed_index, seed_queryable, seed_needs_index, namespace, seed_collection


def build_shared_seed_topic_index(
    topic_dir_name: str,
    force: bool = False,
    progress_cb=None,
) -> VectorStoreIndex:
    """Public helper to pre-build or repair one global shared-seed topic index."""
    from backend.seed_knowledge import seed_topic_dir

    if seed_topic_dir(topic_dir_name) is None:
        raise FileNotFoundError(f"Seed topic directory not found: {topic_dir_name}")
    _init_llama_settings()
    with _build_telemetry_scope("seed", topic_dir_name):
        seed_index, _queryable, _needs, _ns, _col = _load_or_build_shared_seed_index(
            topic_dir_name,
            force_rebuild=force,
            skip_incremental=force,
            progress_cb=progress_cb,
            build_if_missing=True,
        )
        return seed_index


@_shared_source_view()
def _build_shared_topic_index(
    topic: str,
    user_id: str,
    index_id: str,
    dir_name: str,
    sources: tuple[Path | None, Path, set[str]],
    force_rebuild: bool,
    progress_cb,
    build_if_missing: bool,
    required_exts: list[str],
):
    """Build a global read-only seed index and a tenant-only overlay index."""
    seed_dir, overlay_dir, tombstones = sources
    seed_index = None
    seed_queryable = False
    seed_needs_index = False
    namespace = _shared_seed_namespace(dir_name)
    seed_collection = ""
    seed_cache_dir: Path | None = None
    if seed_dir is not None:
        with _build_telemetry_scope("seed", dir_name):
            try:
                seed_index, seed_queryable, seed_needs_index, namespace, seed_collection = (
                    _load_or_build_shared_seed_index(
                        dir_name,
                        seed_dir=seed_dir,
                        force_rebuild=False,
                        skip_incremental=False,
                        progress_cb=progress_cb,
                        build_if_missing=build_if_missing,
                        required_exts=required_exts,
                        label_topic=topic,
                    )
                )
                seed_cache_dir = _shared_seed_cache_dir(dir_name, _shared_seed_identity(dir_name))
            except IndexNotReady:
                if not build_if_missing:
                    _maybe_schedule_shared_seed_build(dir_name)
                raise

    overlay_cache = settings.user_index_cache_path(user_id) / index_id
    overlay_collection = _kb_collection_name(user_id, index_id)
    overlay_has_files = bool(_tree_stat_signature(overlay_dir, required_exts))
    if (
        seed_dir is not None
        and seed_queryable
        and not build_if_missing
        and not force_rebuild
        and not overlay_has_files
        and not _dirty_path(overlay_cache).exists()
        and not any(_load_floating_sources(overlay_cache))
    ):
        if _use_qdrant_kb():
            client = _get_qdrant_client()
            if not client.collection_exists(overlay_collection):
                overlay_index = VectorStoreIndex.from_vector_store(
                    _new_kb_vector_store(client, overlay_collection),
                )
                return _SharedSeedOverlayIndex(
                    seed_index, overlay_index, seed_dir=seed_dir,
                    overlay_dir=overlay_dir, tombstones=tombstones,
                    seed_queryable=seed_queryable,
                    overlay_queryable=False,
                    seed_namespace=namespace,
                    seed_collection=seed_collection,
                    seed_cache_dir=seed_cache_dir,
                )
        elif not (overlay_cache / "docstore.json").exists():
            overlay_index = VectorStoreIndex([])
            return _SharedSeedOverlayIndex(
                seed_index, overlay_index, seed_dir=seed_dir,
                overlay_dir=overlay_dir, tombstones=tombstones,
                seed_queryable=seed_queryable,
                overlay_queryable=False,
                seed_namespace=namespace,
                seed_collection=seed_collection,
                seed_cache_dir=seed_cache_dir,
            )

    with _build_telemetry_scope("overlay", topic):
        overlay_index = _build_source_index(
            collection=overlay_collection,
            source_dir=overlay_dir,
            cache_dir=overlay_cache,
            force_rebuild=force_rebuild,
            required_exts=required_exts,
            progress_cb=progress_cb if not seed_needs_index else None,
            build_if_missing=build_if_missing,
        )
    return _SharedSeedOverlayIndex(
        seed_index, overlay_index, seed_dir=seed_dir, overlay_dir=overlay_dir,
        tombstones=tombstones,
        seed_queryable=seed_queryable,
        overlay_queryable=_queryable_source(overlay_collection),
        seed_namespace=namespace,
        seed_collection=seed_collection,
        seed_cache_dir=seed_cache_dir,
    )


def embedding_producer_identity(embed_model) -> str:
    """Vector-space identity of the instance that actually encodes.

    Bind the producer first and ask it: reading the global config separately
    lets a concurrent settings save label model B's vectors as model A's.
    Producers that cannot describe themselves (e.g. a local model not pinned
    to a snapshot) fall back to the configuration fingerprint.
    """
    return getattr(embed_model, "text_cache_identity", None) or _embedding_fingerprint()


def _fingerprint_path(cache_dir: Path) -> Path:
    return cache_dir / "_embedding_fingerprint"


def _load_embedding_fingerprint(cache_dir: Path) -> str:
    try:
        return _fingerprint_path(cache_dir).read_text(encoding="ascii").strip()
    except OSError:
        return ""


def _save_embedding_fingerprint(cache_dir: Path, fingerprint: str) -> None:
    atomic_write_text(_fingerprint_path(cache_dir), fingerprint + "\n")


def _discard_embedding_fingerprint(cache_dir: Path) -> None:
    try:
        _fingerprint_path(cache_dir).unlink()
    except FileNotFoundError:
        pass


def _embedding_fingerprint_matches(
    cache_dir: Path, expected_fingerprint: str | None = None, *, allow_dirty: bool = False,
) -> bool:
    persisted = _load_embedding_fingerprint(cache_dir)
    expected = expected_fingerprint or _embedding_fingerprint()
    return bool(persisted) and persisted == expected and (allow_dirty or not _dirty_path(cache_dir).exists())


def _dirty_path(cache_dir: Path) -> Path:
    # Separate source staleness from the model identity of the vectors. An
    # interrupted, potentially partial vector-store mutation has NO fingerprint;
    # a plain source edit has a trusted baseline but must not be served yet.
    return cache_dir / "_source_dirty"


def _load_manifest(cache_dir: Path) -> dict[str, str]:
    p = _manifest_path(cache_dir)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {}
            if not all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in data.items()
            ):
                return {}
            return data
        except (OSError, UnicodeError, json.JSONDecodeError):
            return {}
    return {}


def _has_valid_manifest(cache_dir: Path) -> bool:
    """Distinguish an established empty manifest ``{}`` from missing/corrupt JSON."""
    p = _manifest_path(cache_dir)
    if not p.exists():
        return False
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in data.items()
    )


def _save_manifest(cache_dir: Path, hashes: dict[str, str]):
    cache_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        _manifest_path(cache_dir),
        json.dumps(hashes, ensure_ascii=False, indent=2) + "\n",
    )


def _save_manifest_if_unchanged(
    cache_dir: Path,
    source_dir: Path,
    expected_hashes: dict[str, str],
    required_exts: list[str] | None,
    expected_fingerprint: str,
    expected_config_version: int,
    expected_dirty_generation: int | None = None,
) -> bool:
    """Publish the applied snapshot as a baseline; only serve it if still current."""
    if expected_dirty_generation is None:
        expected_dirty_generation = _get_index_dirty_generation(cache_dir)
    current_hashes = _compute_file_hashes(source_dir, required_exts)
    marker = _dirty_path(cache_dir)
    with _index_dirty_lock:
        if _embedding_fingerprint() != expected_fingerprint or get_embedding_epoch() != expected_config_version:
            _discard_embedding_fingerprint(cache_dir)
            return False
        # The caller has completed the vector-store write. Even if the source
        # changed in the meantime, these hashes describe the bytes actually
        # indexed, so the next worker can diff them rather than drop all vectors.
        atomic_write_text(marker, "pending\n")
        _save_manifest(cache_dir, expected_hashes)
        _save_embedding_fingerprint(cache_dir, expected_fingerprint)
    if current_hashes != expected_hashes or _compute_file_hashes(source_dir, required_exts) != expected_hashes:
        return False
    with _index_dirty_lock:
        if _embedding_fingerprint() != expected_fingerprint or get_embedding_epoch() != expected_config_version:
            _discard_embedding_fingerprint(cache_dir)
            return False
        if _index_dirty_generations.get(_dirty_cache_key(cache_dir), 0) != expected_dirty_generation:
            return False
        marker.unlink(missing_ok=True)
        return True


def _diff_file_hashes(
    old: dict[str, str], new: dict[str, str],
) -> tuple[list[str], list[str], list[str]]:
    """Compare old and new file hashes.

    Returns ``(added, modified, deleted)`` — each a list of relative paths.
    """
    added = [f for f in new if f not in old]
    deleted = [f for f in old if f not in new]
    modified = [f for f in new if f in old and old[f] != new[f]]
    return added, modified, deleted


# 沉淀文件 <-> schedule_incremental_insert 的 source 标签映射。
# 这两个文件（含分片）的内容 = 历次增量插入文本的累积（写回流程先落盘再插入），所以增量
# 重建把整个沉淀文件重新嵌入时，必须同步清掉对应 source 的浮动插入节点——
# 否则同一段沉淀会以「文件 chunk」+「插入节点」两份形式重复参与检索。
_DEPOSIT_FILE_SOURCES = {"自动沉淀.md": "auto_evolution", "用户沉淀_qa.md": "qa_ingest"}
_SOURCE_TO_DEPOSIT_FILE = {"auto_evolution": "自动沉淀.md", "qa_ingest": "用户沉淀_qa.md"}
_DEPOSIT_SHARD_RE = re.compile(r"^(自动沉淀|用户沉淀_qa)(?:_(\d+))?\.md$")


def _deposit_sources_for_file(filename: str) -> set[str]:
    out: set[str] = set()
    if filename in _DEPOSIT_FILE_SOURCES:
        out.add(_DEPOSIT_FILE_SOURCES[filename])
    m = _DEPOSIT_SHARD_RE.match(filename)
    if m:
        stem = Path(filename).stem
        out.add(stem)
        base = m.group(1)
        if base == "自动沉淀":
            out.add("auto_evolution")
        elif base == "用户沉淀_qa":
            out.add("qa_ingest")
    return out


def _deposit_file_for_source(source: str) -> str:
    if source in _SOURCE_TO_DEPOSIT_FILE:
        return _SOURCE_TO_DEPOSIT_FILE[source]
    return source if source.endswith(".md") else f"{source}.md"


def _diff_with_collateral(
    old_hashes: dict[str, str], new_hashes: dict[str, str],
    *,
    floating_sources: set[str] | None = None,
    floating_files: set[str] | None = None,
) -> tuple[list[str], list[str], list[str], set[str], list[str], set[str]]:
    """Diff manifests and derive everything the incremental updaters need."""
    added, modified, deleted = _diff_file_hashes(old_hashes, new_hashes)
    files_to_remove = {Path(f).name for f in modified + deleted}
    if floating_files:
        files_to_remove.update(floating_files)
    for src in floating_sources or ():
        files_to_remove.add(_deposit_file_for_source(src))
        files_to_remove.add(f"{src}.md")

    collateral = [
        f for f in new_hashes
        if f in old_hashes and old_hashes[f] == new_hashes[f]
        and Path(f).name in files_to_remove
    ]
    sources_to_purge: set[str] = set(floating_sources or ())
    for f in added + modified + deleted:
        sources_to_purge.update(_deposit_sources_for_file(Path(f).name))
    for fname in list(files_to_remove):
        sources_to_purge.update(_deposit_sources_for_file(fname))
    return added, modified, deleted, files_to_remove, collateral, sources_to_purge


def is_topic_enabled(info: dict | None) -> bool:
    """Return True unless the topic entry explicitly sets enabled=False."""
    return isinstance(info, dict) and info.get("enabled", True) is not False


def filter_enabled_topics(topics: dict) -> dict:
    """Return only topics enabled to participate in user training."""
    return {k: v for k, v in topics.items() if is_topic_enabled(v)}


def load_topics(user_id: str) -> dict:
    """Load topics from user's topics.json. Returns {key: {name, icon, dir, enabled}}."""
    path = settings.user_topics_path(user_id)
    with _get_topics_lock(user_id):
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {
                    k: (
                        {**v, "enabled": is_topic_enabled(v)}
                        if isinstance(v, dict)
                        else v
                    )
                    for k, v in raw.items()
                }
    return {}


_ORIG_LOAD_TOPICS = load_topics


def save_topics(topics: dict, user_id: str):
    """Write topics back to user's topics.json."""
    path = settings.user_topics_path(user_id)
    with _get_topics_lock(user_id):
        atomic_write_text(
            path, json.dumps(topics, ensure_ascii=False, indent=2) + "\n",
        )


def get_topic_map(user_id: str) -> dict[str, str]:
    """Returns {key: dir_name}."""
    return {k: v["dir"] for k, v in load_topics(user_id).items()}


def _init_llama_settings():
    LlamaSettings.llm = get_llama_llm()
    LlamaSettings.embed_model = get_embedding()


# Hard token cap per chunk. MarkdownNodeParser splits ONLY on headings and has no
# size limit, so a long section in a big .md (we've seen 300k+ char files) becomes a
# single huge node. Embedding such a node either 400s (exceeds the model's input
# limit) or times out mid-upload — and crucially the request often never reaches the
# provider, so the failure looks like "no request logged, rebuild failed". Capping
# below any embedding model's input window (8k+) makes every node embeddable. 1024
# matches the SentenceSplitter default already used for non-md docs.
_MAX_CHUNK_TOKENS = 1024
_CHUNK_OVERLAP = 100
_MAX_RESUME_PDF_PAGES = 30
_MAX_RESUME_NODES = 64


_BQ_SINGLE_RE = re.compile(r"^[ \t]*>[ \t]?")
_BQ_PREFIX_RE = re.compile(r"^(?:[ \t]*>[ \t]?)*")
_FENCE_OPEN_RE = re.compile(r"^((?:[ \t]*>[ \t]?)*)[ \t]*(`{3,}|~{3,})(.*)$")
_UNESCAPED_DOLLAR_PAIR_RE = re.compile(r"(?<!\\)(?:\\\\)*\$\$")


def _strip_bq_markers(line: str, depth: int) -> str | None:
    """Strip exactly ``depth`` leading blockquote ``>`` markers, or return None if fewer."""
    rem = line
    for _ in range(depth):
        m = _BQ_SINGLE_RE.match(rem)
        if m is None:
            return None
        rem = rem[m.end():]
    return rem


def _strip_inline_code_spans(line: str) -> str:
    """Replace CommonMark inline backtick code spans on a single line with spaces."""
    if "`" not in line:
        return line
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            out.append(line[i:i + 2])
            i += 2
            continue
        if ch == "`":
            run_end = i
            while run_end < n and line[run_end] == "`":
                run_end += 1
            tick_len = run_end - i
            j = run_end
            closed_at = -1
            while j < n:
                if line[j] == "`":
                    close_end = j
                    while close_end < n and line[close_end] == "`":
                        close_end += 1
                    if close_end - j == tick_len:
                        closed_at = close_end
                        break
                    j = close_end
                else:
                    j += 1
            if closed_at != -1:
                out.append(" ")
                i = closed_at
                continue
            out.append(line[i:run_end])
            i = run_end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _try_consume_inline_math(clean: str, start: int) -> int | None:
    """If ``clean[start]`` opens a valid closed inline-math span (including
    adjacent ``$a$$b$`` chains), return the index immediately after the closing
    ``$``; otherwise return ``None``.
    """
    n = len(clean)
    if start + 1 >= n or clean[start + 1] == "$" or clean[start + 1].isspace():
        return None
    k = start + 1
    while k < n:
        ch = clean[k]
        if ch == "\\" and k + 1 < n:
            k += 2
            continue
        if ch == "$":
            run_end = k
            while run_end < n and clean[run_end] == "$":
                run_end += 1
            run_len = run_end - k
            if run_len == 1:
                if not clean[k - 1].isspace():
                    return k + 1
                k += 1
                continue
            if run_len == 2:
                if not clean[k - 1].isspace():
                    chained = _try_consume_inline_math(clean, k + 1)
                    if chained is not None:
                        return chained
                return None
            return None
        k += 1
    return None


def _count_display_math_delimiters(line: str) -> int:
    """Count genuine ``$$`` display-math tokens on a single line, ignoring
    CommonMark inline code spans (e.g. `` `$$` ``) and adjacent inline math
    spans (e.g. ``$a$$b$``).
    """
    clean = _strip_inline_code_spans(line)
    if "$$" not in clean:
        return 0
    dd_count = 0
    i = 0
    n = len(clean)
    while i < n:
        ch = clean[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "$":
            if i + 1 < n and clean[i + 1] == "$":
                dd_count += 1
                i += 2
                continue
            end = _try_consume_inline_math(clean, i)
            if end is not None:
                i = end
                continue
        i += 1
    return dd_count


def _split_markdown_atomic_blocks(text: str) -> list[str]:
    """Split a Markdown section into atomic blocks that keep fenced code (with
    optional blockquote prefixes) and display-math (``$$...$$``) intact while
    splitting plain prose on blank lines.
    """
    blocks: list[str] = []
    para_lines: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    fence_bq_depth = 0
    fence_lines: list[str] = []
    in_math = False
    math_lines: list[str] = []

    def flush_para() -> None:
        if para_lines:
            block = "\n".join(para_lines)
            if block.strip():
                blocks.append(block)
            para_lines.clear()

    def flush_fence() -> None:
        nonlocal fence_char, fence_len, fence_bq_depth
        if fence_lines:
            blocks.append("\n".join(fence_lines))
            fence_lines.clear()
        fence_char = None
        fence_len = 0
        fence_bq_depth = 0

    for line in text.splitlines():
        if fence_char is not None:
            inner = _strip_bq_markers(line, fence_bq_depth) if fence_bq_depth > 0 else line
            if inner is None:
                # Leaving a blockquote implicitly closes an unclosed blockquoted fence.
                flush_fence()
            else:
                fence_lines.append(line)
                inner_stripped = inner.strip()
                if len(inner_stripped) >= fence_len and set(inner_stripped) == {fence_char}:
                    flush_fence()
                continue

        if in_math:
            math_lines.append(line)
            if _count_display_math_delimiters(line) % 2 == 1:
                blocks.append("\n".join(math_lines))
                math_lines.clear()
                in_math = False
            continue

        stripped = line.strip()
        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            bq_prefix, marker, rest = fence_match.group(1), fence_match.group(2), fence_match.group(3)
            # Backtick info strings cannot contain backticks; otherwise it is an
            # inline code span (e.g. ```` ```foo``` ````) on a single line.
            if marker[0] == "~" or "`" not in rest:
                flush_para()
                fence_char = marker[0]
                fence_len = len(marker)
                fence_bq_depth = bq_prefix.count(">")
                fence_lines = [line]
                continue

        dd_count = _count_display_math_delimiters(line)
        if dd_count % 2 == 1:
            flush_para()
            in_math = True
            math_lines = [line]
            continue

        unquoted_stripped = _BQ_PREFIX_RE.sub("", line, count=1).strip()
        if (
            dd_count == 2
            and unquoted_stripped.startswith("$$")
            and unquoted_stripped.endswith("$$")
            and len(unquoted_stripped) > 2
        ):
            flush_para()
            blocks.append(line)
            continue

        if not stripped:
            flush_para()
            continue

        para_lines.append(line)

    flush_para()
    if fence_lines:
        blocks.append("\n".join(fence_lines))
    if math_lines:
        blocks.append("\n".join(math_lines))
    return [b for b in blocks if b.strip()]


def _count_tokens(text: str, splitter: SentenceSplitter) -> int:
    """Count tokens using ``splitter._tokenizer`` when callable, else fallback."""
    if not text:
        return 0
    tokenizer = getattr(splitter, "_tokenizer", None)
    if callable(tokenizer):
        try:
            tokens = tokenizer(text)
            return tokens if isinstance(tokens, int) else len(tokens)
        except Exception:
            pass
    return max(1, len(text) // 3)


def _parse_fenced_block(block: str) -> tuple[str, str, str, str] | None:
    """If ``block`` is a single fenced code block (optionally blockquoted),
    return ``(open_line, inner_body, close_line, bq_prefix)``; else ``None``.
    """
    lines = block.splitlines()
    if len(lines) < 2:
        return None
    m = _FENCE_OPEN_RE.match(lines[0])
    if not m:
        return None
    bq_prefix, marker, rest = m.group(1), m.group(2), m.group(3)
    if marker[0] == "`" and "`" in rest:
        return None
    fence_char = marker[0]
    fence_len = len(marker)
    bq_depth = bq_prefix.count(">")

    def _is_close(ln: str) -> bool:
        inner = _strip_bq_markers(ln, bq_depth) if bq_depth > 0 else ln
        if inner is None:
            return False
        s = inner.strip()
        return len(s) >= fence_len and set(s) == {fence_char}

    for interior in lines[1:-1]:
        if _is_close(interior):
            return None

    if _is_close(lines[-1]):
        return lines[0], "\n".join(lines[1:-1]), lines[-1], bq_prefix
    return lines[0], "\n".join(lines[1:]), f"{bq_prefix}{fence_char * fence_len}", bq_prefix


def _parse_display_math_block(block: str) -> tuple[str, str, str, str] | None:
    """If ``block`` is a single ``$$...$$`` display-math block (optionally
    blockquoted), return ``(open_line, inner_body, close_line, bq_prefix)``;
    else ``None``.
    """
    lines = block.splitlines()
    if not lines:
        return None
    m0 = _BQ_PREFIX_RE.match(lines[0])
    bq_prefix = m0.group(0) if m0 else ""
    bq_depth = bq_prefix.count(">")
    unquoted_lines: list[str] = []
    for ln in lines:
        inner = _strip_bq_markers(ln, bq_depth) if bq_depth > 0 else ln
        if inner is None:
            return None
        unquoted_lines.append(inner)
    unquoted = "\n".join(unquoted_lines).strip()
    if not (unquoted.startswith("$$") and unquoted.endswith("$$") and len(unquoted) > 4):
        return None
    if sum(_count_display_math_delimiters(ln) for ln in lines) != 2:
        return None
    core = unquoted[2:-2].strip("\r\n")
    if bq_depth > 0 and bq_prefix:
        core = "\n".join(f"{bq_prefix}{ln}" for ln in core.splitlines())
    return f"{bq_prefix}$$", core, f"{bq_prefix}$$", bq_prefix


def _split_line_by_chars(
    line: str,
    fits: Callable[[str], bool],
    line_prefix: str = "",
) -> list[str]:
    """Slice a single oversized line into pieces that each satisfy ``fits``."""
    pieces: list[str] = []
    has_prefix = bool(line_prefix) and line.startswith(line_prefix)
    body = line[len(line_prefix):] if has_prefix else line
    prefix = line_prefix if has_prefix else ""
    pos = 0
    n = len(body)
    while pos < n:
        rem = prefix + body[pos:]
        if fits(rem):
            if rem.strip():
                pieces.append(rem)
            break
        lo, hi = 1, n - pos
        best = 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if fits(prefix + body[pos:pos + mid]):
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        chunk = prefix + body[pos:pos + best]
        if chunk.strip():
            pieces.append(chunk)
        pos += best
    return pieces


def _split_text_within_budget(
    text: str,
    splitter: SentenceSplitter,
    budget: int,
    overlap: int,
    *,
    wrap_fn: Callable[[str], str] | None = None,
    max_wrapped_tokens: int | None = None,
    line_prefix: str = "",
) -> list[str]:
    """Split ``text`` via ``SentenceSplitter`` with line/char fallback so every
    returned chunk (after optional ``wrap_fn``) fits within the token cap.
    """
    eff_budget = max(1, budget)
    eff_overlap = max(0, min(overlap, eff_budget // 4, eff_budget - 1)) if eff_budget > 1 else 0
    tokenizer = getattr(splitter, "_tokenizer", None)
    try:
        if (
            isinstance(splitter, SentenceSplitter)
            and splitter.chunk_size == eff_budget
            and splitter.chunk_overlap == eff_overlap
        ):
            sub_splitter = splitter
        else:
            sub_splitter = SentenceSplitter(
                chunk_size=eff_budget,
                chunk_overlap=eff_overlap,
                tokenizer=tokenizer if callable(tokenizer) else None,
            )
        initial = [p for p in sub_splitter.split_text(text) if p and p.strip()]
    except Exception:
        initial = [text] if text.strip() else []

    cap = max_wrapped_tokens if (wrap_fn is not None and max_wrapped_tokens is not None) else eff_budget

    def _fits(candidate: str) -> bool:
        if not candidate or not candidate.strip():
            return True
        measured = wrap_fn(candidate) if wrap_fn is not None else candidate
        return _count_tokens(measured, splitter) <= cap

    bounded_pieces: list[str] = []
    for piece in initial:
        if _fits(piece):
            bounded_pieces.append(piece)
            continue
        cur_lines: list[str] = []
        for ln in piece.splitlines():
            if cur_lines:
                trial = "\n".join([*cur_lines, ln])
                if _fits(trial):
                    cur_lines.append(ln)
                    continue
                flushed = "\n".join(cur_lines)
                if flushed.strip():
                    bounded_pieces.append(flushed)
                cur_lines = []
            if _fits(ln):
                cur_lines = [ln]
            else:
                bounded_pieces.extend(_split_line_by_chars(ln, _fits, line_prefix=line_prefix))
        if cur_lines:
            flushed = "\n".join(cur_lines)
            if flushed.strip():
                bounded_pieces.append(flushed)

    if wrap_fn is not None:
        return [wrap_fn(p) for p in bounded_pieces if p.strip()]
    return [p for p in bounded_pieces if p.strip()]


def _split_oversized_atomic_block(
    block: str,
    splitter: SentenceSplitter,
    max_tokens: int,
    overlap_tokens: int,
) -> list[str]:
    """Split a single atomic block exceeding ``max_tokens`` while preserving
    balanced code fences and ``$$...$$`` display-math delimiters in every chunk.
    """
    fenced = _parse_fenced_block(block)
    if fenced is not None:
        open_line, inner_body, close_line, bq_prefix = fenced
        wrapper_cost = _count_tokens(f"{open_line}\n\n{close_line}", splitter)
        raw_budget = max_tokens - wrapper_cost - 8
        inner_budget = max(64, raw_budget)
        if inner_budget + wrapper_cost > max_tokens:
            inner_budget = max(1, max_tokens - wrapper_cost - 2)
        return _split_text_within_budget(
            inner_body,
            splitter,
            inner_budget,
            min(overlap_tokens, inner_budget // 4),
            wrap_fn=lambda p: f"{open_line}\n{p.strip()}\n{close_line}",
            max_wrapped_tokens=max_tokens,
            line_prefix=bq_prefix,
        )

    math_block = _parse_display_math_block(block)
    if math_block is not None:
        open_line, inner_body, close_line, bq_prefix = math_block
        wrapper_cost = _count_tokens(f"{open_line}\n\n{close_line}", splitter)
        raw_budget = max_tokens - wrapper_cost - 8
        inner_budget = max(64, raw_budget)
        if inner_budget + wrapper_cost > max_tokens:
            inner_budget = max(1, max_tokens - wrapper_cost - 2)
        return _split_text_within_budget(
            inner_body,
            splitter,
            inner_budget,
            min(overlap_tokens, inner_budget // 4),
            wrap_fn=lambda p: f"{open_line}\n{p.strip()}\n{close_line}",
            max_wrapped_tokens=max_tokens,
            line_prefix=bq_prefix,
        )

    return _split_text_within_budget(
        block,
        splitter,
        max_tokens,
        min(overlap_tokens, max_tokens // 4),
    )


def _pack_atomic_blocks(
    blocks: list[str],
    splitter: SentenceSplitter,
    max_tokens: int = _MAX_CHUNK_TOKENS,
    overlap_tokens: int = _CHUNK_OVERLAP,
) -> list[str]:
    """Pack atomic blocks greedily up to ``max_tokens``, carrying trailing atomic
    blocks as overlap when budget permits and splitting oversized blocks while
    keeping fences and display math balanced.
    """
    clean_blocks = [b for b in blocks if b.strip()]
    if not clean_blocks:
        return []

    chunks: list[str] = []
    current: list[str] = []

    for block in clean_blocks:
        if _count_tokens(block, splitter) > max_tokens:
            if current:
                chunks.append("\n\n".join(current))
                current = []
            chunks.extend(
                _split_oversized_atomic_block(block, splitter, max_tokens, overlap_tokens)
            )
            continue

        if not current:
            current = [block]
            continue

        candidate = "\n\n".join([*current, block])
        if _count_tokens(candidate, splitter) <= max_tokens:
            current.append(block)
            continue

        chunks.append("\n\n".join(current))
        overlap_blocks: list[str] = []
        for prev in reversed(current):
            trial_overlap = [prev, *overlap_blocks]
            if _count_tokens("\n\n".join(trial_overlap), splitter) > overlap_tokens:
                break
            if _count_tokens("\n\n".join([*trial_overlap, block]), splitter) > max_tokens:
                break
            overlap_blocks = trial_overlap
        current = [*overlap_blocks, block]

    if current:
        chunks.append("\n\n".join(current))
    return chunks


_HEADING_OR_RULE_LINE_RE = re.compile(
    r"^\s*(?:#{1,6}(?:\s+.*)?|(?:-+\s*){3,}|(?:\*+\s*){3,}|(?:_+\s*){3,})$"
)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")


def _is_heading_only_stub(text: str) -> bool:
    """Return True when a Markdown node contains only ATX headings / rules / comments."""
    cleaned = _HTML_COMMENT_RE.sub("", text or "")
    non_empty = [ln for ln in cleaned.splitlines() if ln.strip()]
    if not non_empty:
        return True
    return all(_HEADING_OR_RULE_LINE_RE.match(ln) is not None for ln in non_empty)


def _filter_heading_stubs(raw_nodes: list[TextNode]) -> list[TextNode]:
    """Drop zero-prose heading stubs when sibling prose sections exist in the doc."""
    if not raw_nodes:
        return []
    by_doc: dict[str, list[tuple[int, TextNode]]] = {}
    for idx, node in enumerate(raw_nodes):
        rels = getattr(node, "relationships", None) or {}
        src = rels.get(NodeRelationship.SOURCE)
        key = src.node_id if src is not None else f"__doc_{node.metadata.get('file_name', idx)}"
        by_doc.setdefault(key, []).append((idx, node))

    keep_indices: set[int] = set()
    for items in by_doc.values():
        non_stubs = [idx for idx, n in items if not _is_heading_only_stub(n.text)]
        if non_stubs:
            keep_indices.update(non_stubs)
        else:
            non_blank = [idx for idx, n in items if (n.text or "").strip()]
            if non_blank:
                keep_indices.add(non_blank[-1])
    return [n for idx, n in enumerate(raw_nodes) if idx in keep_indices]


def _build_nodes(docs: list) -> list:
    """Route documents to the right node parser by extension, then enforce a
    uniform per-chunk token cap so no single node can blow past the embedding
    model's input limit.

    .md  -> MarkdownNodeParser (preserves the section heading path under the
            "header_path" metadata key so retrieved chunks carry their heading
            breadcrumb — better signal for embeddings and downstream LLM prompts),
            drops zero-prose heading-only stub nodes, THEN atomic-block packing
            for any oversized section so ``$$...$$`` display math and fenced code
            blocks are never split mid-block unless a single atomic block alone
            exceeds ``_MAX_CHUNK_TOKENS``.
    other -> SentenceSplitter (LlamaIndex default 1024-token chunking).
    """
    md_docs, other_docs = [], []
    for d in docs:
        fname = (d.metadata.get("file_name") or "").lower()
        if fname.endswith(".md"):
            if "\r" in (d.text or ""):
                norm_doc = Document(
                    text=(d.text or "").replace("\r\n", "\n").replace("\r", "\n"),
                    metadata=dict(d.metadata or {}),
                    excluded_embed_metadata_keys=list(
                        getattr(d, "excluded_embed_metadata_keys", []) or []
                    ),
                    excluded_llm_metadata_keys=list(
                        getattr(d, "excluded_llm_metadata_keys", []) or []
                    ),
                )
                norm_doc.id_ = d.doc_id
                md_docs.append(norm_doc)
            else:
                md_docs.append(d)
        else:
            other_docs.append(d)

    splitter = SentenceSplitter(chunk_size=_MAX_CHUNK_TOKENS, chunk_overlap=_CHUNK_OVERLAP)
    nodes = []
    if md_docs:
        raw_md_nodes = _filter_heading_stubs(
            MarkdownNodeParser().get_nodes_from_documents(md_docs)
        )
        md_nodes: list[TextNode] = []
        for node in raw_md_nodes:
            if _count_tokens(node.text, splitter) <= _MAX_CHUNK_TOKENS:
                md_nodes.append(node)
                continue
            base_rels = {
                rel: info
                for rel, info in (getattr(node, "relationships", None) or {}).items()
                if rel not in (NodeRelationship.PREVIOUS, NodeRelationship.NEXT)
            }
            atomic_blocks = _split_markdown_atomic_blocks(node.text)
            for chunk_text in _pack_atomic_blocks(atomic_blocks, splitter):
                if not chunk_text.strip():
                    continue
                md_nodes.append(
                    TextNode(
                        text=chunk_text,
                        metadata=dict(node.metadata or {}),
                        excluded_embed_metadata_keys=list(
                            getattr(node, "excluded_embed_metadata_keys", []) or []
                        ),
                        excluded_llm_metadata_keys=list(
                            getattr(node, "excluded_llm_metadata_keys", []) or []
                        ),
                        relationships=dict(base_rels),
                    )
                )

        by_source: dict[str, list[TextNode]] = {}
        for idx, md_node in enumerate(md_nodes):
            md_node.relationships.pop(NodeRelationship.PREVIOUS, None)
            md_node.relationships.pop(NodeRelationship.NEXT, None)
            src_info = md_node.relationships.get(NodeRelationship.SOURCE)
            src_key = src_info.node_id if src_info is not None else f"__orphan_{idx}"
            by_source.setdefault(src_key, []).append(md_node)

        for doc_nodes in by_source.values():
            for idx, md_node in enumerate(doc_nodes):
                if idx > 0:
                    md_node.relationships[NodeRelationship.PREVIOUS] = RelatedNodeInfo(
                        node_id=doc_nodes[idx - 1].node_id,
                    )
                if idx + 1 < len(doc_nodes):
                    md_node.relationships[NodeRelationship.NEXT] = RelatedNodeInfo(
                        node_id=doc_nodes[idx + 1].node_id,
                    )

        nodes.extend(md_nodes)
    if other_docs:
        nodes.extend(splitter.get_nodes_from_documents(other_docs))
    return nodes


# ── Optional Qdrant backend for the knowledge base ──
# 知识库按 (user_id, topic) 分 collection（LlamaIndex 每个 index 对应一个 store），
# 与记忆库的「单 collection + payload 多租户」互补 —— 两种 multitenancy 策略并存。
#
# 健壮性约定（与记忆库后端对齐）：qdrant-only。配置走 Qdrant 时绝不降级本地——
# 探针失败 / 运行期出错收敛为 IndexNotReady，请求路径降级空上下文并委派后台重建。
# Docker compose 部署默认 VECTOR_BACKEND=qdrant（见 docker-compose.yml）；
# 裸 uvicorn 本地开发默认 numpy/本地 persist。

_qdrant_client_singleton = None
_kb_qdrant_healthy: bool | None = None   # None=未探测；探测后缓存健康与否
_kb_qdrant_checked_at = 0.0
_QDRANT_HEALTH_CACHE_TTL = 10.0
_qdrant_health_lock = threading.Lock()
_embed_dim_cache: int | None = None      # 当前 embedding 维度（探测一次后缓存）


def _use_qdrant_kb() -> bool:
    """配置上是否要求知识库走 Qdrant（VECTOR_BACKEND=qdrant 且配了 QDRANT_URL）。"""
    return bool(settings.qdrant_url) and settings.vector_backend_mode() == "qdrant"


def _get_qdrant_client():
    global _qdrant_client_singleton
    if _qdrant_client_singleton is None:
        from qdrant_client import QdrantClient
        _qdrant_client_singleton = QdrantClient(
            url=settings.qdrant_url, api_key=settings.qdrant_api_key or None, timeout=10.0,
        )
    return _qdrant_client_singleton


def _qdrant_kb_available() -> bool:
    """启动期 KB Qdrant 连通性探针 —— 只用于日志/可观测，**不再参与路由**。

    Qdrant-only：路由一律按 `_use_qdrant_kb()`（配置）走 Qdrant，不因探针失败降级本地。
    本函数在启动时被调用一次，给出"Qdrant 是否真的连得上"的运维信号；结果缓存，
    配置变更时由 reset_qdrant_state() 清空。
    """
    global _kb_qdrant_healthy, _kb_qdrant_checked_at
    if not _use_qdrant_kb():
        # Do not retain a successful result from an earlier Qdrant
        # configuration if the backend has since been disabled.
        with _qdrant_health_lock:
            _kb_qdrant_healthy = None
            _kb_qdrant_checked_at = 0.0
        return False
    # Readiness can be hit by several workers/threads at once.  Serialize the
    # short probe and the cache update so a cold start does not fan out a
    # request per health-check caller or race singleton construction.
    with _qdrant_health_lock:
        now = time.monotonic()
        # A transient startup/network failure must not poison readiness forever.
        # Keep a short cache while allowing Docker's periodic probe to recover.
        if (
            _kb_qdrant_healthy is None
            or now - _kb_qdrant_checked_at >= _QDRANT_HEALTH_CACHE_TTL
        ):
            previous = _kb_qdrant_healthy
            try:
                _get_qdrant_client().get_collections()
                _kb_qdrant_healthy = True
                if previous is not True:
                    logger.info("Qdrant KB backend healthy.")
                else:
                    logger.debug("Qdrant KB backend healthy.")
            except Exception as e:
                _kb_qdrant_healthy = False
                log_fn = logger.warning if previous is not False else logger.debug
                log_fn(
                    "Qdrant KB connectivity probe failed (%s); readiness remains unavailable",
                    type(e).__name__,
                )
            # Timestamp after the call, so the TTL describes the period since
            # the observed result rather than including network latency.
            _kb_qdrant_checked_at = time.monotonic()
        return bool(_kb_qdrant_healthy)


_embed_dim_probe_lock = threading.Lock()


def _current_embed_dim() -> int:
    """当前 embedding 模型的维度（探测一次后缓存）。用于校验 Qdrant collection 维度。"""
    global _embed_dim_cache
    if _embed_dim_cache is None:
        with _embed_dim_probe_lock:
            if _embed_dim_cache is None:
                _embed_dim_cache = len(get_embedding().get_text_embedding("dimension probe"))
    return _embed_dim_cache


def _ensure_embed_dim_warm() -> None:
    """Pre-warm embedding dim outside per-topic/seed locks on Qdrant cold start."""
    if _embed_dim_cache is not None or not _use_qdrant_kb():
        return
    try:
        from openai import OpenAIError
    except ImportError:
        openai_errors: tuple[type[BaseException], ...] = ()
    else:
        openai_errors = (OpenAIError,)
    try:
        _init_llama_settings()
        _current_embed_dim()
    except (OSError, RuntimeError, ValueError, TimeoutError, *openai_errors):
        # Let the downstream Qdrant load path surface/handle real provider errors.
        pass


def remember_embedding_dimension(dimension: int) -> None:
    """Remember a dimension observed from a successful embedding call.

    Failure fallbacks must never make a synchronous provider request from an
    async path merely to construct a zero vector.
    """
    global _embed_dim_cache
    if dimension > 0:
        _embed_dim_cache = int(dimension)


def cached_embedding_dimension() -> int | None:
    """Return the known dimension without performing provider/network I/O."""
    return _embed_dim_cache


def reset_qdrant_state() -> None:
    """清空 Qdrant client / 健康标志 / 维度缓存，使配置变更（换 embedding 通道等）
    对知识库生效 —— 由 llm_provider.invalidate_singletons 调用。"""
    global _qdrant_client_singleton, _kb_qdrant_healthy, _kb_qdrant_checked_at, _embed_dim_cache
    with _qdrant_health_lock:
        _qdrant_client_singleton = None
        _kb_qdrant_healthy = None
        _kb_qdrant_checked_at = 0.0
        _embed_dim_cache = None
    with _SHARED_SEED_RETIRED_LOCK:
        _SHARED_SEED_RETIRED.clear()
    clear_index_cache()


def _kb_collection_name(user_id: str, topic: str) -> str:
    """Sanitize 成合法 Qdrant collection 名（字母数字 / 下划线 / 连字符）。"""
    return re.sub(r"[^A-Za-z0-9_-]", "_", f"kb_{user_id}_{topic}")


def _qdrant_collection_dim(client, collection: str) -> int | None:
    """Qdrant collection 的向量维度；取不到返回 None。"""
    try:
        vectors = client.get_collection(collection).config.params.vectors
        return vectors.size if hasattr(vectors, "size") else next(iter(vectors.values())).size
    except Exception:
        return None


def _kb_dense_config():
    """LlamaIndex Qdrant adapter 的 ``dense_config``（低内存画像）。

    adapter 只在**创建** collection 时用这个 VectorParams（``_create_collection``
    非 hybrid 分支直接把它作为 unnamed vectors_config），已存在的 collection 不受
    影响 —— 所以这里既不会改动存量数据，也不需要额外的存在性判断。

    需要显式维度，故要探一次当前 embedding 维度；探测失败时返回 None，让 adapter
    退回自己的默认建表（RAM 驻留）而不是让整次重建失败：省内存不该以丢索引为代价。
    """
    from backend.vector_store.qdrant_tuning import vector_params

    try:
        dim = _current_embed_dim()
    except Exception as exc:
        logger.warning(
            "Could not probe embedding dim for the Qdrant low-memory profile "
            "(%s); falling back to adapter defaults", exc,
        )
        return None
    return vector_params(dim)


def _new_kb_vector_store(client, collection: str):
    """新建一个绑定 ``collection`` 的 LlamaIndex Qdrant store（带低内存画像）。

    每次 ``delete_collection`` 之后都必须重新构造：adapter 只在 ``__init__`` 探一次
    collection 是否存在并缓存结果，复用旧实例会让 add() 跳过建表、把向量写进虚空。
    """
    from llama_index.vector_stores.qdrant import QdrantVectorStore as _LlamaQdrant

    dense_config = _kb_dense_config()
    if dense_config is None:
        return _LlamaQdrant(client=client, collection_name=collection)
    return _LlamaQdrant(
        client=client, collection_name=collection, dense_config=dense_config,
    )


def _load_bounded_pdf_docs(pdf_path: Path, max_pages: int) -> list[Document]:
    """Extract at most ``max_pages`` pages from a PDF so oversized uploads cannot stall indexing."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(pdf_path))
        if reader.is_encrypted and not reader.decrypt(""):
            logger.warning("Skipping encrypted PDF during indexing: %s", pdf_path.name)
            return []
        total_pages = len(reader.pages)
        if total_pages > max_pages:
            logger.warning(
                "PDF %s has %d pages; capping index extraction at %d pages",
                pdf_path.name, total_pages, max_pages,
            )
        docs: list[Document] = []
        for idx, page in enumerate(reader.pages[:max_pages]):
            try:
                text = (page.extract_text() or "").strip()
            except Exception as exc:
                logger.warning(
                    "PDF page %d text extraction failed in %s (%s)",
                    idx + 1, pdf_path.name, type(exc).__name__,
                )
                continue
            if text:
                docs.append(Document(
                    text=text,
                    metadata={
                        "page_label": str(idx + 1),
                        "file_name": pdf_path.name,
                        "file_path": str(pdf_path),
                    },
                ))
        return docs
    except Exception as exc:
        logger.warning("PDF parsing failed for %s (%s)", pdf_path.name, type(exc).__name__)
        return []


def _iter_file_docs(
    file_paths: list[str], *, max_pdf_pages: int | None = None,
):
    for file_str in file_paths:
        p = Path(file_str)
        if max_pdf_pages is not None and p.suffix.lower() == ".pdf":
            docs = _load_bounded_pdf_docs(p, max_pdf_pages)
            if docs:
                yield docs
            continue
        reader = SimpleDirectoryReader(input_files=[file_str])
        for file_docs in reader.iter_data():
            if max_pdf_pages is not None and len(file_docs) > max_pdf_pages:
                file_docs = file_docs[:max_pdf_pages]
            yield file_docs


def _load_nodes_streaming(
    source_dir: Path, required_exts: list[str] | None = None,
    metadata_source_dir: Path | None = None,
    *,
    max_pdf_pages: int | None = None,
    max_nodes: int | None = None,
) -> list:
    """Read a directory file-by-file and chunk each before moving on.

    SimpleDirectoryReader.load_data() materializes EVERY document's full text in
    memory at once; for a topic with many 30万字+ .md files that's a large peak
    before chunking even starts. iter_data() yields one file's documents at a
    time, so we chunk-and-discard each file's raw text and only the (bounded)
    nodes accumulate. Peak memory drops from (all docs + all nodes) to roughly
    (one file's docs + all nodes).
    """
    if required_exts:
        allowed = {ext.lower() for ext in required_exts}
        input_files = [
            str(path) for path in sorted(source_dir.rglob("*"))
            if path.is_file() and path.suffix.lower() in allowed
            and not _scan_skips(path, source_dir)
        ]
    else:
        input_files = [
            str(path) for path in sorted(source_dir.rglob("*"))
            if path.is_file() and not _scan_skips(path, source_dir)
        ]
    if not input_files:
        return []
    nodes = []
    doc_stream = (
        _iter_file_docs(input_files, max_pdf_pages=max_pdf_pages)
        if max_pdf_pages is not None
        else SimpleDirectoryReader(input_files=input_files).iter_data()
    )
    for file_docs in doc_stream:
        if metadata_source_dir is not None:
            _remap_snapshot_metadata(file_docs, source_dir, metadata_source_dir)
        nodes.extend(_build_nodes(file_docs))
        if max_nodes is not None and len(nodes) >= max_nodes:
            if len(nodes) > max_nodes:
                logger.warning(
                    "Index node count (%d) exceeded cap (%d) for %s; truncating",
                    len(nodes), max_nodes, source_dir.name,
                )
                nodes = nodes[:max_nodes]
            break
    return nodes


_SOURCE_RELPATH_KEY = "source_relpath"


def _remap_snapshot_metadata(
    docs: list, snapshot_dir: Path, source_dir: Path,
) -> None:
    """Keep persisted document metadata pointed at the durable source tree."""
    snapshot_root = snapshot_dir.resolve()
    shared_view = _SHARED_SOURCE_VIEW.get()
    for doc in docs:
        raw_path = (doc.metadata or {}).get("file_path")
        if not raw_path:
            continue
        try:
            relative = Path(raw_path).resolve().relative_to(snapshot_root)
        except (OSError, ValueError):
            continue
        doc.metadata["file_path"] = str(source_dir / relative)
        if shared_view:
            # Tombstones are source-relative POSIX paths. Persist the exact key
            # so masking never depends on where the tree lives at query time
            # (or degrades to basename matching). Not part of embedded/LLM text.
            doc.metadata[_SOURCE_RELPATH_KEY] = relative.as_posix()
            for keys in (doc.excluded_embed_metadata_keys, doc.excluded_llm_metadata_keys):
                if _SOURCE_RELPATH_KEY not in keys:
                    keys.append(_SOURCE_RELPATH_KEY)


def _load_nodes_for_files(
    source_dir: Path, rel_paths: list[str],
    metadata_source_dir: Path | None = None,
    *,
    max_pdf_pages: int | None = None,
    max_nodes: int | None = None,
) -> list:
    """Chunk only the given manifest-relative files (incremental re-embed set).

    Paths that vanished between diff and read are skipped — their deletion is
    already reflected in the new manifest, so nothing is lost.
    """
    paths = [source_dir / f for f in rel_paths]
    existing = [str(p) for p in paths if p.exists()]
    if not existing:
        return []
    nodes = []
    doc_stream = (
        _iter_file_docs(existing, max_pdf_pages=max_pdf_pages)
        if max_pdf_pages is not None
        else SimpleDirectoryReader(input_files=existing).iter_data()
    )
    for file_docs in doc_stream:
        if metadata_source_dir is not None:
            _remap_snapshot_metadata(file_docs, source_dir, metadata_source_dir)
        nodes.extend(_build_nodes(file_docs))
        if max_nodes is not None and len(nodes) >= max_nodes:
            if len(nodes) > max_nodes:
                logger.warning(
                    "Incremental node count (%d) exceeded cap (%d) for %s; truncating",
                    len(nodes), max_nodes, source_dir.name,
                )
                nodes = nodes[:max_nodes]
            break
    return nodes


def _index_embed_is_api(embed_model) -> bool:
    """Return True when ``embed_model`` routes to a network/API embedding endpoint."""
    inner_model = getattr(embed_model, "_inner", embed_model)
    return bool(getattr(inner_model, "api_base", None) or hasattr(embed_model, "_space"))


def effective_index_embed_workers(
    embed_model=None,
    batch_count: int | None = None,
) -> int:
    """Compute effective worker concurrency for background index embedding."""
    workers = min(
        max(1, _EMBED_NUM_WORKERS),
        max(1, settings.embedding_background_concurrency),
        max(1, settings.embedding_channel_concurrency),
        max(1, settings.embedding_user_concurrency),
        max(1, settings.embedding_concurrency - 1),
    )
    if batch_count is not None:
        workers = min(workers, max(1, int(batch_count)))
    if embed_model is not None and not _index_embed_is_api(embed_model):
        workers = 1
    return max(1, workers)


def _is_rate_limit_error(exc: BaseException) -> bool:
    from backend.llm_provider import _extract_status_code

    return _extract_status_code(exc) == 429


def _embed_stage_file(stage_dir: Path) -> Path:
    digest = hashlib.sha256(str(stage_dir.resolve(strict=False)).encode("utf-8")).hexdigest()[:24]
    return settings.base_dir / "data" / ".index_cache" / "_embed_stage" / f"{digest}.jsonl"


def _validate_stage_vector(vec: object) -> list[float] | None:
    if not isinstance(vec, list) or not vec:
        return None
    out: list[float] = []
    for item in vec:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        val = float(item)
        if not math.isfinite(val):
            return None
        out.append(val)
    return out


def _load_embed_stage(stage_dir: Path | None, stage_identity: str) -> dict[str, list[float]]:
    if stage_dir is None:
        return {}
    path = _embed_stage_file(stage_dir)
    if not path.is_file():
        return {}
    staged: dict[str, list[float]] = {}
    expected_dim: int | None = None
    saw_foreign_identity = False
    dim_mismatch = False
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    row = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict):
                    continue
                if row.get("id") != stage_identity:
                    saw_foreign_identity = True
                    continue
                text_hash = row.get("h")
                vec = _validate_stage_vector(row.get("v"))
                if not (isinstance(text_hash, str) and text_hash and vec is not None):
                    continue
                if expected_dim is None:
                    expected_dim = len(vec)
                elif len(vec) != expected_dim:
                    dim_mismatch = True
                    break
                staged[text_hash] = vec
    except OSError as exc:
        logger.warning("Could not load staged embeddings from %s: %s", path, exc)
        return {}

    if dim_mismatch:
        logger.warning(
            "Inconsistent vector dimensions in staged embeddings %s; discarding stage",
            path,
        )
        _clear_embed_stage(stage_dir)
        return {}

    if saw_foreign_identity:
        # Identity changed: truncate/overwrite stale rows so dead vectors never accumulate.
        if not staged:
            _clear_embed_stage(stage_dir)
        else:
            try:
                content = "".join(
                    json.dumps(
                        {"id": stage_identity, "h": text_hash, "v": vec},
                        separators=(",", ":"),
                    ) + "\n"
                    for text_hash, vec in staged.items()
                )
                atomic_write_text(path, content)
            except OSError as exc:
                logger.warning("Could not compact staged embeddings %s: %s", path, exc)
    return staged


def _stage_file_matches_identity(path: Path, stage_identity: str) -> bool:
    if not path.is_file():
        return True
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    row = json.loads(raw)
                except json.JSONDecodeError:
                    return False
                return isinstance(row, dict) and row.get("id") == stage_identity
    except OSError:
        return True
    return True


def _append_embed_stage(
    stage_dir: Path | None,
    stage_identity: str,
    entries: list[tuple[str, list]],
) -> None:
    if stage_dir is None or not entries:
        return
    path = _embed_stage_file(stage_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if _stage_file_matches_identity(path, stage_identity) else "w"
        with path.open(mode, encoding="utf-8") as fh:
            for text_hash, vec in entries:
                fh.write(
                    json.dumps(
                        {"id": stage_identity, "h": text_hash, "v": vec},
                        separators=(",", ":"),
                    ) + "\n"
                )
    except OSError as exc:
        logger.warning("Could not persist staged embeddings to %s: %s", path, exc)


def _clear_embed_stage(stage_dir: Path | None) -> None:
    if stage_dir is None:
        return
    try:
        _embed_stage_file(stage_dir).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not clear staged embeddings for %s: %s", stage_dir, exc)


def _embed_nodes_with_progress(
    nodes,
    embed_model,
    progress_cb=None,
    *,
    stage_dir: Path | None = None,
    scope: str | None = None,
    topic: str | None = None,
) -> None:
    """Pre-embed provider-sized batches with bounded AIMD concurrency and batch staging.

    LlamaIndex's synchronous ``get_text_embedding_batch`` path is serial even
    when ``num_workers`` is greater than one. This method submits complete
    provider-sized batches to a small thread pool; the embedding adapter's
    shared admission layer remains the final concurrency limit. Results are
    staged (and optionally checkpointed to ``stage_dir`` across retries) and
    attached to ``nodes`` only after every batch succeeds.
    """
    if not nodes:
        return
    if progress_cb is None:
        progress_cb = lambda *_: None
    total = len(nodes)
    progress_cb(0, total)

    from backend.embedding_router import (
        EmbedEventCollector,
        collect_embed_events,
        extract_retry_after,
    )

    stage_identity = embedding_producer_identity(embed_model)
    node_texts = [n.get_content(metadata_mode=MetadataMode.EMBED) for n in nodes]
    node_hashes = [
        hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
        for text in node_texts
    ]
    staged_vectors = _load_embed_stage(stage_dir, stage_identity)
    staged_by_idx: dict[int, list] = {}
    pending_indices: list[int] = []
    for idx, text_hash in enumerate(node_hashes):
        cached_vec = staged_vectors.get(text_hash)
        if cached_vec is not None:
            staged_by_idx[idx] = cached_vec
        else:
            pending_indices.append(idx)

    done = len(staged_by_idx)
    if done:
        progress_cb(done, total)

    batch_size = max(1, _EMBED_BATCH_SIZE)
    pending_batches = [
        pending_indices[start:start + batch_size]
        for start in range(0, len(pending_indices), batch_size)
    ]
    batch_count = len(pending_batches)
    worker_count = effective_index_embed_workers(embed_model, max(1, batch_count))
    batch_latencies_ms: list[float] = []
    started = time.perf_counter()
    collector = EmbedEventCollector()
    local_retries = 0
    local_429s = 0
    max_429_batch_retries = 4
    aimd_increase_threshold = 4

    def _embed_batch(batch_indices: list[int]):
        batch_started = time.perf_counter()
        texts = [node_texts[i] for i in batch_indices]
        before_429 = collector.snapshot()[1]
        embeddings = embed_model.get_text_embedding_batch(texts)
        if len(embeddings) != len(batch_indices):
            # Never publish a partially embedded batch (or let LlamaIndex fill
            # the missing rows with a different query-time model).
            raise RuntimeError("Index embedding provider returned an incomplete batch")
        after_429 = collector.snapshot()[1]
        return embeddings, (time.perf_counter() - batch_started) * 1000, after_429 > before_429

    logger.info(
        "Index embedding started: nodes=%d batch_size=%d batches=%d workers=%d cached=%d",
        total, batch_size, batch_count, worker_count, done,
    )
    active_telemetry = _ACTIVE_BUILD_TELEMETRY.get()
    build_failed = False
    build_error = ""

    try:
        if pending_batches:
            active_limit = worker_count
            consecutive_successes = 0
            pending_queue: deque[tuple[list[int], int]] = deque(
                (batch_indices, 0) for batch_indices in pending_batches
            )
            next_allowed_submit_at = 0.0

            with (
                collect_embed_events(collector),
                ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="kb-embed") as pool,
            ):
                futures: dict = {}
                try:
                    while pending_queue or futures:
                        while pending_queue and len(futures) < active_limit:
                            now_mono = time.monotonic()
                            if now_mono < next_allowed_submit_at:
                                wait_for = next_allowed_submit_at - now_mono
                                if not futures:
                                    time.sleep(wait_for)
                                else:
                                    break
                            batch_indices, attempt = pending_queue.popleft()
                            # Each thread gets its own context snapshot so request/user/deadline
                            # context remains attached to synchronous provider calls.
                            context = contextvars.copy_context()
                            futures[pool.submit(context.run, _embed_batch, batch_indices)] = (
                                batch_indices, attempt,
                            )
                        if not futures:
                            continue
                        wait_timeout = None
                        if pending_queue and next_allowed_submit_at > time.monotonic():
                            wait_timeout = max(0.01, next_allowed_submit_at - time.monotonic())
                        completed, _ = wait(
                            futures, timeout=wait_timeout, return_when=FIRST_COMPLETED,
                        )
                        if not completed:
                            continue
                        for future in completed:
                            batch_indices, attempt = futures.pop(future)
                            try:
                                embeddings, batch_ms, saw_internal_429 = future.result()
                            except Exception as exc:
                                if _is_rate_limit_error(exc) and attempt < max_429_batch_retries:
                                    local_429s += 1
                                    local_retries += 1
                                    active_limit = max(1, active_limit // 2)
                                    consecutive_successes = 0
                                    delay = extract_retry_after(exc)
                                    if delay is None:
                                        delay = min(30.0, 0.5 * (2 ** attempt))
                                    next_allowed_submit_at = max(
                                        next_allowed_submit_at,
                                        time.monotonic() + delay,
                                    )
                                    logger.warning(
                                        "Index embedding batch hit 429 (attempt %d/%d); "
                                        "AIMD workers=%d backoff=%.2fs",
                                        attempt + 1, max_429_batch_retries, active_limit, delay,
                                    )
                                    pending_queue.appendleft((batch_indices, attempt + 1))
                                    continue
                                raise
                            stage_entries: list[tuple[str, list]] = []
                            for idx, embedding in zip(batch_indices, embeddings):
                                staged_by_idx[idx] = embedding
                                text_hash = node_hashes[idx]
                                staged_vectors[text_hash] = embedding
                                stage_entries.append((text_hash, embedding))
                            _append_embed_stage(stage_dir, stage_identity, stage_entries)
                            batch_latencies_ms.append(batch_ms)
                            done += len(batch_indices)
                            progress_cb(done, total)
                            if saw_internal_429:
                                active_limit = max(1, active_limit // 2)
                                consecutive_successes = 0
                            else:
                                consecutive_successes += 1
                                if active_limit < worker_count and consecutive_successes >= aimd_increase_threshold:
                                    active_limit += 1
                                    consecutive_successes = 0
                except BaseException:
                    for future in futures:
                        future.cancel()
                    raise

        # Keep the original node order and avoid mutating any node until all batches
        # have succeeded and passed the completeness check.
        for idx, node in enumerate(nodes):
            node.embedding = staged_by_idx[idx]
    except Exception as exc:
        build_failed = True
        build_error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        elapsed_ms = (time.perf_counter() - started) * 1000
        col_retries, col_429s, col_channel = collector.snapshot()
        total_retries = col_retries + local_retries
        total_429s = col_429s + local_429s
        channel_label = col_channel or str(getattr(embed_model, "model_name", "") or "local")
        if active_telemetry is not None:
            active_telemetry.embed_called = True
            active_telemetry.chunks += total
            active_telemetry.batches += batch_count
            active_telemetry.batch_size = batch_size
            active_telemetry.workers = worker_count
            active_telemetry.elapsed_ms += elapsed_ms
            active_telemetry.retries += total_retries
            active_telemetry.rate_limited_429 += total_429s
            if channel_label:
                active_telemetry.channel = channel_label
        elif scope is not None or build_failed or pending_batches:
            _write_index_build_log(
                scope=scope or "direct",
                topic=topic or "",
                status="failed" if build_failed else "completed",
                chunks=total,
                batches=batch_count,
                batch_size=batch_size,
                workers=worker_count,
                elapsed_ms=elapsed_ms,
                retries=total_retries,
                rate_limited_429=total_429s,
                channel=channel_label,
                error=build_error,
            )

    logger.info(
        "Index embedding complete: nodes=%d batches=%d workers=%d elapsed_ms=%.1f "
        "avg_batch_ms=%.1f max_batch_ms=%.1f retries=%d rate_limited_429=%d",
        total, batch_count, worker_count, elapsed_ms,
        sum(batch_latencies_ms) / max(1, len(batch_latencies_ms)),
        max(batch_latencies_ms, default=0.0),
        total_retries,
        total_429s,
    )


def _qdrant_delete_kb_points(client, collection: str,
                             file_names: set[str], sources: set[str]) -> None:
    """Delete points whose flat payload ``file_name`` / ``source`` matches.

    LlamaIndex's QdrantVectorStore flattens node metadata into top-level payload
    keys (verified against a live collection), so filtering on ``file_name`` hits
    exactly the chunks of those files. Deposit-insert nodes carry ``source`` but
    no ``file_name``, so the two filters never overlap.
    """
    from qdrant_client import models as qm

    def _delete_by(key: str, values: set[str]) -> None:
        if not values:
            return
        client.delete(
            collection_name=collection,
            points_selector=qm.FilterSelector(filter=qm.Filter(must=[
                qm.FieldCondition(key=key, match=qm.MatchAny(any=sorted(values))),
            ])),
            wait=True,
        )

    _delete_by("file_name", file_names)
    _delete_by("source", sources)


def _try_incremental_qdrant_update(
    client, collection: str, vector_store, source_dir: Path,
    manifest_dir: Path, required_exts: list[str] | None = None,
    progress_cb=None,
    *,
    max_pdf_pages: int | None = None,
    max_nodes: int | None = None,
) -> "VectorStoreIndex | None":
    """Incrementally update an existing Qdrant collection from the file manifest.

    Mirrors ``_try_incremental_local_update``: diff the hash manifest, delete the
    changed/removed files' points via payload filter, re-embed only the changed
    files, and refresh the manifest. Returns ``None`` to signal that a full
    rebuild (delete_collection + re-embed everything) is required — no manifest
    yet, embedding model changed, or an independently confirmed empty store.
    Operational errors propagate for a bounded retry; they do not justify deletion.
    """
    build_fingerprint = _embedding_fingerprint()
    build_config_version = get_embedding_epoch()
    build_dirty_generation = _get_index_dirty_generation(manifest_dir)
    old_hashes = _load_manifest(manifest_dir)
    floating_sources, floating_files = _load_floating_sources(manifest_dir)
    if (
        (not old_hashes and not _has_valid_manifest(manifest_dir))
        or not _embedding_fingerprint_matches(
            manifest_dir, build_fingerprint, allow_dirty=True,
        )
    ):
        return None  # no baseline (pre-manifest collection) -> full rebuild once

    with _source_snapshot(source_dir, required_exts) as (
        snapshot_dir, new_hashes,
    ):
        if not new_hashes:
            return None
        added, modified, deleted, files_to_remove, collateral, sources_to_purge = (
            _diff_with_collateral(
                old_hashes, new_hashes,
                floating_sources=floating_sources,
                floating_files=floating_files,
            )
        )

        # Stale-manifest guard: manifest claims an established baseline but the
        # collection is empty (e.g. recreated Qdrant volume).
        # A failed read is not evidence of an empty collection. Propagate it
        # to the retry queue, never translate a transient error into deletion.
        if (
            old_hashes
            and new_hashes
            and not _empty_nodes_path(manifest_dir).is_file()
            and client.count(collection).count == 0
        ):
            logger.info("Qdrant KB %s: collection empty but manifest present, full rebuild", collection)
            return None

        if not added and not modified and not deleted and not files_to_remove and not sources_to_purge:
            if _dirty_path(manifest_dir).exists():
                if client.count(collection, exact=True).count == 0:
                    _mark_empty_nodes(manifest_dir)
                else:
                    _clear_empty_nodes(manifest_dir)
                if not _save_manifest_if_unchanged(
                    manifest_dir, source_dir, new_hashes, required_exts,
                    build_fingerprint, build_config_version, build_dirty_generation,
                ):
                    raise IndexSnapshotChanged(f"Source changed during no-op Qdrant rebuild: {collection}")
            if (
                _compute_file_hashes(source_dir, required_exts) != new_hashes
                or _embedding_fingerprint() != build_fingerprint
                or get_embedding_epoch() != build_config_version
                or _get_index_dirty_generation(manifest_dir)
                != build_dirty_generation
            ):
                raise IndexSnapshotChanged(
                    f"Source changed during no-op Qdrant rebuild: {collection}"
                )
            _clear_floating_sources(manifest_dir)
            logger.info("Qdrant KB %s: no file changes, skip rebuild", collection)
            return VectorStoreIndex.from_vector_store(vector_store)

        # A changed dimension cannot be inserted into the existing collection.
        col_dim = _qdrant_collection_dim(client, collection)
        if col_dim is not None and col_dim != _current_embed_dim():
            logger.info(
                "Qdrant KB %s: dim %s != current %s, full rebuild required",
                collection, col_dim, _current_embed_dim(),
            )
            return None

        files_to_embed = [
            path for path in added + modified + collateral
            if (snapshot_dir / path).exists()
        ]
        logger.info(
            "Qdrant KB %s incremental: +%d ~%d -%d "
            "(re-embedding %d files, keeping %d unchanged)",
            collection, len(added), len(modified), len(deleted),
            len(files_to_embed), len(new_hashes) - len(files_to_embed),
        )

        atomic_write_text(_dirty_path(manifest_dir), "pending\n")
        new_nodes = _load_nodes_for_files(
            snapshot_dir, files_to_embed, metadata_source_dir=source_dir,
            max_pdf_pages=max_pdf_pages, max_nodes=max_nodes,
        )
        embed_model = get_embedding_for_index()
        index = VectorStoreIndex.from_vector_store(vector_store, embed_model=embed_model)
        # Prepare embeddings before any destructive operation. A provider
        # outage leaves the collection and its incremental baseline intact.
        _embed_nodes_with_progress(
            new_nodes, embed_model, progress_cb or (lambda *_: None), stage_dir=manifest_dir,
        )
        _discard_embedding_fingerprint(manifest_dir)
        _qdrant_delete_kb_points(client, collection, files_to_remove, sources_to_purge)
        if new_nodes:
            index.insert_nodes(new_nodes)
            _clear_empty_nodes(manifest_dir)
        elif client.count(collection, exact=True).count == 0:
            _mark_empty_nodes(manifest_dir)
        else:
            _clear_empty_nodes(manifest_dir)

        if not _save_manifest_if_unchanged(
            manifest_dir, source_dir, new_hashes, required_exts,
            build_fingerprint, build_config_version,
            build_dirty_generation,
        ):
            raise IndexSnapshotChanged(
                f"Source or embedding config changed during Qdrant rebuild: {collection}"
            )
        _clear_floating_sources(manifest_dir)
        _clear_embed_stage(manifest_dir)
        return index


def _build_or_load_qdrant_index(
    collection: str, source_dir: Path, force_rebuild: bool,
    required_exts: list[str] | None = None, allow_empty: bool = False,
    progress_cb=None, build_if_missing: bool = True,
    manifest_dir: Path | None = None,
    *,
    max_pdf_pages: int | None = None,
    max_nodes: int | None = None,
    skip_incremental: bool = False,
) -> VectorStoreIndex:
    """Qdrant 版构建/加载：已有 collection 直接 from_vector_store 恢复（不重嵌入），
    否则从磁盘文档构建并写入 Qdrant（不再用本地 persist_dir）。

    加载已有 collection 前会校验其维度与当前 embedding 模型一致；不一致（换过模型）
    则丢弃并从磁盘源文档重建 —— 知识库的真相源在磁盘，重建无损。

    ``build_if_missing=False`` 时：collection 不存在（或维度不一致需重建）就抛
    :class:`IndexNotReady`，且**不删除**任何现有 collection——请求路径用它避免现场重建，
    真正的重建交后台队列（force_rebuild=True）处理。"""
    client = _get_qdrant_client()
    vector_store = _new_kb_vector_store(client, collection)
    exists = client.collection_exists(collection)

    if exists and not force_rebuild and manifest_dir and _dirty_path(manifest_dir).exists():
        if not build_if_missing:
            raise IndexNotReady(f"qdrant index awaiting source reconciliation: {collection}")
        force_rebuild = True

    if exists and not force_rebuild:
        current_fingerprint = _embedding_fingerprint()
        col_dim = _qdrant_collection_dim(client, collection)
        fingerprint_ok = bool(
            manifest_dir and _embedding_fingerprint_matches(
                manifest_dir, current_fingerprint,
            )
        )
        if not fingerprint_ok or (
            col_dim is not None and col_dim != _current_embed_dim()
        ):
            if not build_if_missing:
                raise IndexNotReady(
                    f"qdrant collection embedding identity mismatch: {collection}"
                )
            logger.warning(
                "Qdrant KB '%s' embedding identity changed; rebuilding from source",
                collection,
            )
        else:
            return VectorStoreIndex.from_vector_store(vector_store)

    if exists and force_rebuild and not skip_incremental and manifest_dir:
        # Incremental first: diff the file-hash manifest and only re-embed the
        # changed files (the all-or-nothing skip lived here before — any single
        # changed file used to trigger delete_collection + full re-embed).
        index = _try_incremental_qdrant_update(
            client, collection, vector_store, source_dir,
            manifest_dir, required_exts, progress_cb,
            max_pdf_pages=max_pdf_pages, max_nodes=max_nodes,
        )
        if index is not None:
            return index

    if not exists and not force_rebuild and manifest_dir:
        floating_s, floating_f = _load_floating_sources(manifest_dir)
        if (
            not floating_s
            and not floating_f
            and _has_valid_manifest(manifest_dir)
            and (_load_manifest(manifest_dir) == {} or _empty_nodes_path(manifest_dir).is_file())
            and _embedding_fingerprint_matches(manifest_dir)
        ):
            return VectorStoreIndex.from_vector_store(vector_store)

    if not build_if_missing:
        raise IndexNotReady(f"qdrant collection missing: {collection}")

    if manifest_dir and skip_incremental:
        _clear_embed_stage(manifest_dir)

    build_fingerprint = _embedding_fingerprint()
    build_config_version = get_embedding_epoch()
    build_dirty_generation = (
        _get_index_dirty_generation(manifest_dir) if manifest_dir else 0
    )
    if not source_dir.exists():
        if not allow_empty:
            raise FileNotFoundError(f"Knowledge directory not found: {source_dir}")
    if manifest_dir:
        atomic_write_text(_dirty_path(manifest_dir), "pending\n")

    with _source_snapshot(source_dir, required_exts) as (
        snapshot_dir, expected_hashes,
    ):
        nodes = _load_nodes_streaming(
            snapshot_dir, required_exts, metadata_source_dir=source_dir,
            max_pdf_pages=max_pdf_pages, max_nodes=max_nodes,
        )
        if not nodes and not allow_empty:
            raise ValueError(f"No documents found in {source_dir}")

        embed_model = get_embedding_for_index()
        _embed_nodes_with_progress(
            nodes, embed_model, progress_cb or (lambda *_: None), stage_dir=manifest_dir,
        )
        if _embedding_fingerprint() != build_fingerprint or get_embedding_epoch() != build_config_version:
            raise IndexSnapshotChanged(f"Embedding configuration changed before Qdrant publish: {collection}")
        if manifest_dir:
            _discard_embedding_fingerprint(manifest_dir)
        if exists:
            _wait_for_collection_readers(collection)
            client.delete_collection(collection)
            # The old adapter remembers collection_initialized even after a delete.
            vector_store = _new_kb_vector_store(client, collection)
        storage_context = StorageContext.from_defaults(vector_store=vector_store)
        index = VectorStoreIndex(
            nodes, storage_context=storage_context, embed_model=embed_model,
        )
        if manifest_dir:
            if nodes:
                _clear_empty_nodes(manifest_dir)
            else:
                _mark_empty_nodes(manifest_dir)
        if manifest_dir and not _save_manifest_if_unchanged(
            manifest_dir, source_dir, expected_hashes, required_exts,
            build_fingerprint, build_config_version,
            build_dirty_generation,
        ):
            raise IndexSnapshotChanged(
                f"Source or embedding config changed during Qdrant build: {collection}"
            )
        if manifest_dir:
            _clear_floating_sources(manifest_dir)
            _clear_embed_stage(manifest_dir)
        return index


def _try_incremental_local_update(
    cache_dir: Path, source_dir: Path,
    required_exts: list[str] | None = None,
    progress_cb=None,
    *,
    max_pdf_pages: int | None = None,
    max_nodes: int | None = None,
) -> "VectorStoreIndex | None":
    """Try incremental update of an existing local index.

    Compares a file-hash manifest against the current source directory to
    determine which files were added, modified, or deleted.  Only the changed
    files are re-embedded; unchanged files' vectors are preserved.

    Returns the updated index on success, or ``None`` to signal that a full
    rebuild is needed (no manifest yet, corrupted index, or unexpected error).
    """
    build_fingerprint = _embedding_fingerprint()
    build_config_version = get_embedding_epoch()
    build_dirty_generation = _get_index_dirty_generation(cache_dir)
    old_hashes = _load_manifest(cache_dir)
    floating_sources, floating_files = _load_floating_sources(cache_dir)
    if (
        (not old_hashes and not _has_valid_manifest(cache_dir))
        or not _embedding_fingerprint_matches(
            cache_dir, build_fingerprint, allow_dirty=True,
        )
    ):
        return None  # no manifest -> first time; full rebuild to establish baseline

    with _source_snapshot(source_dir, required_exts) as (
        snapshot_dir, new_hashes,
    ):
        if not new_hashes:
            return None
        added, modified, deleted, files_to_remove, collateral, sources_to_purge = (
            _diff_with_collateral(
                old_hashes, new_hashes,
                floating_sources=floating_sources,
                floating_files=floating_files,
            )
        )

        if not added and not modified and not deleted and not files_to_remove and not sources_to_purge:
            if _dirty_path(cache_dir).exists() and not _save_manifest_if_unchanged(
                cache_dir, source_dir, new_hashes, required_exts,
                build_fingerprint, build_config_version, build_dirty_generation,
            ):
                raise IndexSnapshotChanged(f"Source changed during no-op local rebuild: {cache_dir.name}")
            if (
                _compute_file_hashes(source_dir, required_exts) != new_hashes
                or _embedding_fingerprint() != build_fingerprint
                or get_embedding_epoch() != build_config_version
                or _get_index_dirty_generation(cache_dir)
                != build_dirty_generation
            ):
                raise IndexSnapshotChanged(
                    f"Source changed during no-op local rebuild: {cache_dir.name}"
                )
            _clear_floating_sources(cache_dir)
            try:
                storage_context = StorageContext.from_defaults(
                    persist_dir=str(cache_dir),
                )
                index = load_index_from_storage(storage_context)
                logger.info(
                    "Incremental update: %s — no file changes, skip rebuild",
                    cache_dir.name,
                )
                return index
            except Exception:
                return None

        unchanged = len(new_hashes) - len(added) - len(modified) - len(collateral)
        logger.info(
            "Incremental index update: %s — +%d ~%d -%d (skipping %d unchanged)",
            cache_dir.name, len(added), len(modified), len(deleted), unchanged,
        )

        try:
            storage_context = StorageContext.from_defaults(persist_dir=str(cache_dir))
            index = load_index_from_storage(storage_context)
        except Exception as exc:
            logger.warning("Cannot load existing index for incremental update: %s", exc)
            return None

        # This is a private in-memory copy. Its persisted baseline is still
        # intact until persist() below; an embed error must not discard it.
        atomic_write_text(_dirty_path(cache_dir), "pending\n")
        if files_to_remove or sources_to_purge:
            try:
                node_ids_to_delete = [
                    nid for nid, node in list(index.docstore.docs.items())
                    if (node.metadata or {}).get("file_name", "") in files_to_remove
                    or (node.metadata or {}).get("source", "") in sources_to_purge
                ]
                if node_ids_to_delete:
                    vs_data = index._vector_store._data
                    for node_id in node_ids_to_delete:
                        vs_data.embedding_dict.pop(node_id, None)
                        vs_data.text_id_to_ref_doc_id.pop(node_id, None)
                        vs_data.metadata_dict.pop(node_id, None)
                        index.docstore.delete_document(node_id, raise_error=False)
                    logger.info(
                        "Incremental: removed %d nodes from %d files",
                        len(node_ids_to_delete), len(files_to_remove),
                    )
            except Exception as exc:
                logger.warning(
                    "Incremental node deletion failed, falling back to full rebuild: %s",
                    exc,
                )
                return None

        files_to_add = [
            path for path in added + modified + collateral
            if (snapshot_dir / path).exists()
        ]
        if files_to_add:
            try:
                new_nodes = _load_nodes_for_files(
                    snapshot_dir, files_to_add, metadata_source_dir=source_dir,
                    max_pdf_pages=max_pdf_pages, max_nodes=max_nodes,
                )
                if new_nodes:
                    embed_model = get_embedding_for_index()
                    _embed_nodes_with_progress(
                        new_nodes, embed_model, progress_cb, stage_dir=cache_dir,
                    )
                    index.insert_nodes(new_nodes)
                    logger.info(
                        "Incremental: inserted %d nodes from %d files",
                        len(new_nodes), len(files_to_add),
                    )
            except Exception:
                logger.exception("Incremental node insertion failed; preserving baseline for %s", cache_dir.name)
                raise

        _discard_embedding_fingerprint(cache_dir)
        index.storage_context.persist(persist_dir=str(cache_dir))
        if len(index.docstore.docs) == 0:
            _mark_empty_nodes(cache_dir)
        else:
            _clear_empty_nodes(cache_dir)
        if not _save_manifest_if_unchanged(
            cache_dir, source_dir, new_hashes, required_exts,
            build_fingerprint, build_config_version,
            build_dirty_generation,
        ):
            raise IndexSnapshotChanged(
                f"Source or embedding config changed during local rebuild: {cache_dir.name}"
            )
        _clear_floating_sources(cache_dir)
        _clear_embed_stage(cache_dir)
        return index


def _build_or_load_local_index(
    cache_dir: Path, source_dir: Path, force_rebuild: bool,
    required_exts: list[str] | None = None, allow_empty: bool = False,
    progress_cb=None, build_if_missing: bool = True,
    *,
    max_pdf_pages: int | None = None,
    max_nodes: int | None = None,
    skip_incremental: bool = False,
) -> VectorStoreIndex:
    """本地 SimpleVectorStore 版构建/加载（默认后端，也是 Qdrant 不可用时的降级路径）。

    已有磁盘 persist 缓存直接加载；否则从源文档构建并 persist 到磁盘。

    ``build_if_missing=False`` 时：磁盘无 persist 缓存就抛 :class:`IndexNotReady`
    而非现场全量重嵌入——请求路径用它避免 100s 死线内的同步重建。"""
    if cache_dir.exists() and not force_rebuild:
        if _embedding_fingerprint_matches(cache_dir):
            storage_context = StorageContext.from_defaults(persist_dir=str(cache_dir))
            return load_index_from_storage(storage_context)
        if not build_if_missing:
            raise IndexNotReady(
                f"local index embedding identity mismatch: {cache_dir.name}"
            )
        force_rebuild = True

    # force_rebuild with an existing index on disk → try incremental update
    if force_rebuild and cache_dir.exists() and not skip_incremental:
        result = _try_incremental_local_update(
            cache_dir, source_dir, required_exts, progress_cb,
            max_pdf_pages=max_pdf_pages, max_nodes=max_nodes,
        )
        if result is not None:
            return result
        # incremental failed → fall through to full rebuild

    if not build_if_missing:
        raise IndexNotReady(f"local index missing: {cache_dir}")

    if skip_incremental:
        _clear_embed_stage(cache_dir)

    build_fingerprint = _embedding_fingerprint()
    build_config_version = get_embedding_epoch()
    build_dirty_generation = _get_index_dirty_generation(cache_dir)
    if not source_dir.exists():
        if not allow_empty:
            raise FileNotFoundError(f"Knowledge directory not found: {source_dir}")

    _discard_embedding_fingerprint(cache_dir)
    with _source_snapshot(source_dir, required_exts) as (
        snapshot_dir, expected_hashes,
    ):
        nodes = _load_nodes_streaming(
            snapshot_dir, required_exts, metadata_source_dir=source_dir,
            max_pdf_pages=max_pdf_pages, max_nodes=max_nodes,
        )
        if not nodes and not allow_empty:
            raise ValueError(f"No documents found in {source_dir}")

        embed_model = get_embedding_for_index()
        _embed_nodes_with_progress(nodes, embed_model, progress_cb, stage_dir=cache_dir)
        index = VectorStoreIndex(nodes, embed_model=embed_model)
        cache_dir.mkdir(parents=True, exist_ok=True)
        index.storage_context.persist(persist_dir=str(cache_dir))
        if nodes:
            _clear_empty_nodes(cache_dir)
        else:
            _mark_empty_nodes(cache_dir)
        if not _save_manifest_if_unchanged(
            cache_dir, source_dir, expected_hashes, required_exts,
            build_fingerprint, build_config_version,
            build_dirty_generation,
        ):
            raise IndexSnapshotChanged(
                f"Source or embedding config changed during local build: {cache_dir.name}"
            )
        _clear_floating_sources(cache_dir)
        _clear_embed_stage(cache_dir)
        return index


def build_resume_index(user_id: str, force_rebuild: bool = False) -> VectorStoreIndex:
    """Build or load the resume index."""
    cache_key = (user_id, _RESUME_INDEX_ID)
    _ensure_embed_dim_warm()
    build_lock = _get_build_lock(cache_key)
    with _acquire_index_lock(
        build_lock,
        blocking=True,
        busy_msg="resume index build in progress",
    ):
        if force_rebuild:
            with _index_cache_lock:
                _index_cache.pop(cache_key, None)
        else:
            cached = _cache_get(cache_key)
            if cached is not None:
                return cached

        _init_llama_settings()
        resume_path = settings.user_resume_path(user_id)
        cache_dir = settings.user_index_cache_path(user_id) / _RESUME_INDEX_ID
        collection = _kb_collection_name(user_id, _RESUME_INDEX_ID)

        with _build_telemetry_scope("resume", _RESUME_INDEX_ID):
            if _use_qdrant_kb():
                # Qdrant-only：错误收敛成 IndexNotReady，绝不退本地（与 build_topic_index 一致）。
                try:
                    index = _build_or_load_qdrant_index(
                        collection, resume_path, force_rebuild, allow_empty=True,
                        manifest_dir=cache_dir,
                        max_pdf_pages=_MAX_RESUME_PDF_PAGES, max_nodes=_MAX_RESUME_NODES,
                    )
                except (IndexNotReady, IndexSnapshotChanged, ValueError, FileNotFoundError):
                    raise
                except Exception as e:
                    logger.warning("Qdrant KB 操作失败（resume/%s）：%s", user_id, e)
                    raise IndexNotReady(f"qdrant kb unavailable: resume/{user_id}") from e
            else:
                index = _build_or_load_local_index(
                    cache_dir, resume_path, force_rebuild, allow_empty=True,
                    max_pdf_pages=_MAX_RESUME_PDF_PAGES, max_nodes=_MAX_RESUME_NODES,
                )

        persisted_fingerprint = _load_embedding_fingerprint(cache_dir)
        if not persisted_fingerprint or not _cache_set(
            cache_key, index, persisted_fingerprint,
        ):
            raise IndexSnapshotChanged(
                f"Embedding configuration changed while loading resume index: {user_id}"
            )
        return index


def build_topic_index(topic: str, user_id: str, force_rebuild: bool = False,
                       progress_cb=None, build_if_missing: bool = True) -> VectorStoreIndex:
    """Build or load index for a specific knowledge topic.

    ``progress_cb(done, total)`` is invoked during a full rebuild's embedding pass
    so callers (the task queue) can surface a real progress bar.

    ``build_if_missing=False`` makes a cold (no in-memory cache, no persisted index)
    lookup raise :class:`IndexNotReady` instead of synchronously re-embedding the
    whole topic — request-path callers pass it to avoid blocking on a rebuild.
    """
    index_id = _topic_index_id(topic)
    cache_key = (user_id, index_id)

    # Serialize the actual build per (user, topic) so concurrent rebuild paths
    # don't corrupt the persisted index / Qdrant collection. A local strong ref
    # keeps the WeakValueDictionary entry alive for the duration of the hold.
    _ensure_embed_dim_warm()
    build_lock = _get_build_lock(cache_key)
    # Request-path callers (build_if_missing=False) must not block behind a long
    # in-progress rebuild — treat writer-held lock as "not ready yet", while
    # allowing concurrent non-building readers to share fast load/cache reads.
    blocking = build_if_missing or force_rebuild
    with _acquire_index_lock(
        build_lock,
        blocking=blocking,
        busy_msg=f"index rebuild in progress: {topic}",
    ):
        _init_llama_settings()

        topic_map = get_topic_map(user_id)
        if topic not in topic_map:
            raise ValueError(f"Unknown topic: {topic}. Available: {list(topic_map.keys())}")

        dir_name = topic_map[topic]
        topic_dir = settings.user_knowledge_path(user_id) / dir_name
        cache_dir = settings.user_index_cache_path(user_id) / index_id
        exts = [".md", ".txt", ".py"]
        sources = _user_topic_sources(user_id, topic, dir_name)
        source_revision = _topic_sources_revision(topic, sources, exts, dir_name)

        # Double-check: a concurrent builder may have populated the cache while we
        # waited. Only short-circuit for non-forced loads.
        if force_rebuild:
            # A cached Qdrant index points at the live collection (not a
            # snapshot). Don't let it survive a failed in-place rebuild.
            with _index_cache_lock:
                _index_cache.pop(cache_key, None)
        else:
            cached = _cache_get(cache_key)
            if cached is not None:
                if sources is None or getattr(cached, "_source_revision", None) == source_revision:
                    return cached
                # Seed version, tenant overlay or tombstone changed. Discard only
                # this tenant's façade; never evict or mutate the shared seed store.
                with _index_cache_lock:
                    _index_cache.pop(cache_key, None)

        if sources is not None:
            try:
                index = _build_shared_topic_index(
                    topic, user_id, index_id, dir_name, sources, force_rebuild,
                    progress_cb, build_if_missing, exts,
                )
            except (IndexNotReady, IndexSnapshotChanged, ValueError, FileNotFoundError):
                raise
            except Exception as e:
                logger.warning("Shared-seed Qdrant/index operation failed (%s/%s): %s", topic, user_id, e)
                raise IndexNotReady(f"shared topic index unavailable: {topic}") from e
            index._source_revision = source_revision
        elif _use_qdrant_kb():
            # Qdrant-only：配置走 Qdrant 时绝不退本地。任何 Qdrant 错误（缺 collection /
            # 连接失败）都收敛成 IndexNotReady —— 请求路径据此降级空上下文 + 调度后台重建；
            # 后台重建失败则由任务队列重试。全程不读写本地 .index_cache。
            with _build_telemetry_scope("legacy", topic):
                try:
                    index = _build_or_load_qdrant_index(
                        _kb_collection_name(user_id, index_id), topic_dir, force_rebuild,
                        required_exts=exts, allow_empty=True,
                        progress_cb=progress_cb, build_if_missing=build_if_missing,
                        manifest_dir=cache_dir,
                    )
                except (IndexNotReady, IndexSnapshotChanged, ValueError, FileNotFoundError):
                    raise
                except Exception as e:
                    logger.warning("Qdrant KB 操作失败（%s/%s）：%s", topic, user_id, e)
                    raise IndexNotReady(f"qdrant kb unavailable: {topic}") from e
        else:
            with _build_telemetry_scope("legacy", topic):
                index = _build_or_load_local_index(
                    cache_dir, topic_dir, force_rebuild, required_exts=exts,
                    allow_empty=True,
                    progress_cb=progress_cb, build_if_missing=build_if_missing,
                )

        persisted_fingerprint = _load_embedding_fingerprint(cache_dir)
        if (
            not persisted_fingerprint
            and isinstance(index, _SharedSeedOverlayIndex)
            and not index.overlay_queryable
            and index.seed_queryable
        ):
            persisted_fingerprint = _embedding_fingerprint()
        if not persisted_fingerprint or not _cache_set(
            cache_key, index, persisted_fingerprint,
        ):
            raise IndexSnapshotChanged(
                f"Embedding configuration changed while loading topic index: {topic}"
            )
        return index


def topic_index_exists(topic: str, user_id: str) -> bool:
    """Check the published store, not an old in-memory handle to a collection."""
    index_id = _topic_index_id(topic)
    cache_dir = settings.user_index_cache_path(user_id) / index_id
    topics = load_topics(user_id)
    if topic in topics:
        dir_name = topics[topic]["dir"]
        sources = _user_topic_sources(user_id, topic, dir_name)
        if sources is not None:
            seed_dir, overlay_dir, _tombstones = sources
            exts = [".md", ".txt", ".py"]
            with _shared_source_view():
                overlay_has_files = bool(_tree_stat_signature(overlay_dir, exts))
            overlay_clean_empty = (
                seed_dir is not None
                and not overlay_has_files
                and not _dirty_path(cache_dir).exists()
                and not any(_load_floating_sources(cache_dir))
            )
            if _use_qdrant_kb():
                try:
                    client = _get_qdrant_client()
                    # No seed directory means no seed side to wait for (same
                    # as the local branch below), e.g. a tenant-created topic.
                    seed_has_content = False
                    seed_ready = True
                    if seed_dir is not None:
                        seed_has_content, seed_ready = _shared_seed_index_status(dir_name, exts)
                        if seed_has_content and not seed_ready:
                            _maybe_schedule_shared_seed_build(dir_name)
                    overlay_col = _kb_collection_name(user_id, index_id)
                    overlay_col_exists = client.collection_exists(overlay_col)
                    if overlay_clean_empty and seed_has_content and not overlay_col_exists:
                        overlay_ready = True
                    else:
                        overlay_ready = _embedding_fingerprint_matches(cache_dir) and (
                            overlay_col_exists
                            or _is_clean_empty_index(cache_dir, overlay_col)
                        )
                    return seed_ready and overlay_ready
                except _qdrant_read_exceptions() as exc:
                    logger.warning(
                        "topic_index_exists (shared/qdrant) failed for %s/%s: %s",
                        topic, user_id, exc,
                    )
                    return False
            seed_has_content = False
            seed_ready = True
            if seed_dir is not None:
                seed_has_content, seed_ready = _shared_seed_index_status(dir_name, exts)
                if seed_has_content and not seed_ready:
                    _maybe_schedule_shared_seed_build(dir_name)
            if overlay_clean_empty and not (cache_dir / "docstore.json").exists():
                overlay_ready = True
            else:
                overlay_ready = _embedding_fingerprint_matches(cache_dir)
            return seed_ready and overlay_ready
    if not _embedding_fingerprint_matches(cache_dir):
        return False
    if _is_published_empty_topic(topic, user_id):
        return True
    if _use_qdrant_kb():
        try:
            return _get_qdrant_client().collection_exists(_kb_collection_name(user_id, index_id))
        except _qdrant_read_exceptions() as exc:
            logger.warning(
                "topic_index_exists (qdrant) failed for %s/%s: %s",
                topic, user_id, exc,
            )
            return False
    return True


def topic_chunk_count(topic: str, user_id: str) -> int:
    """已索引的 chunk（节点）数量。Qdrant 后端 O(1) 取 collection 点数；本地后端取
    docstore 节点数（不做整索引加载）。取不到 / 未建 返回 0。"""
    index_id = _topic_index_id(topic)
    topics = load_topics(user_id)
    if topic in topics:
        dir_name = topics[topic]["dir"]
        sources = _user_topic_sources(user_id, topic, dir_name)
        if sources is not None:
            # Count only a published effective index, from the stores
            # themselves (no corpus parse): seed chunks minus tombstoned or
            # overlaid seed files, plus the tenant overlay.
            if not topic_index_exists(topic, user_id):
                return 0
            seed_dir, overlay_dir, tombstones = sources
            try:
                effective_mask = set(tombstones) | _overlay_relpaths(overlay_dir, [".md", ".txt", ".py"])
                total = _stored_chunk_count(
                    _kb_collection_name(user_id, index_id),
                    settings.user_index_cache_path(user_id) / index_id,
                )
                if seed_dir is not None:
                    seed_identity = _shared_seed_identity(dir_name)
                    total += _stored_chunk_count(
                        _shared_seed_collection(dir_name, seed_identity),
                        _shared_seed_cache_dir(dir_name, seed_identity),
                        masked=effective_mask,
                    )
                return total
            except (*_qdrant_read_exceptions(), json.JSONDecodeError, UnicodeError) as exc:
                logger.warning("topic_chunk_count (shared) failed for %s/%s: %s", topic, user_id, exc)
                return 0
    if _use_qdrant_kb():
        try:
            client = _get_qdrant_client()
            collection = _kb_collection_name(user_id, index_id)
            cache_dir = settings.user_index_cache_path(user_id) / index_id
            return (
                client.count(collection).count
                if client.collection_exists(collection)
                and _embedding_fingerprint_matches(cache_dir)
                else 0
            )
        except Exception as e:
            logger.warning("topic_chunk_count (qdrant) failed for %s/%s: %s", topic, user_id, e)
            return 0
    # 本地：优先用已缓存的内存索引；否则数 docstore.json 的节点（比向量文件小，免整载）。
    cached = _cache_get((user_id, index_id))
    if cached is not None:
        try:
            return len(cached.docstore.docs)
        except Exception:
            pass
    cache_dir = settings.user_index_cache_path(user_id) / index_id
    if not _embedding_fingerprint_matches(cache_dir):
        return 0
    docstore = cache_dir / "docstore.json"
    if docstore.exists():
        try:
            data = json.loads(docstore.read_text(encoding="utf-8"))
            return len(data.get("docstore/data") or {})
        except Exception:
            pass
    return 0


def _stored_chunk_count(
    collection: str, cache_dir: Path, *, masked: set[str] | frozenset[str] = frozenset(),
) -> int:
    """Chunks in one published shared-mode store, minus nodes of ``masked`` files.

    Shared-mode nodes carry their exact source-relative path, so masking is one
    filtered count (Qdrant) or a metadata scan of the docstore (local, the same
    file the legacy path reads).
    """
    if _use_qdrant_kb():
        from qdrant_client import models as qm

        client = _get_qdrant_client()
        if not client.collection_exists(collection):
            return 0
        total = client.count(collection, exact=True).count
        if masked:
            total -= client.count(
                collection,
                count_filter=qm.Filter(must=[qm.FieldCondition(
                    key=_SOURCE_RELPATH_KEY, match=qm.MatchAny(any=sorted(masked)),
                )]),
                exact=True,
            ).count
        return max(0, total)
    docstore = cache_dir / "docstore.json"
    if not docstore.is_file():
        return 0
    rows = (json.loads(docstore.read_text(encoding="utf-8")).get("docstore/data") or {}).values()
    if not masked:
        return len(rows)
    return sum(
        1 for row in rows
        if ((row.get("__data__") or {}).get("metadata") or {}).get(_SOURCE_RELPATH_KEY) not in masked
    )


_ORIG_BUILD_RESUME_INDEX = build_resume_index


def _is_clean_empty_resume(user_id: str) -> bool:
    """Return True when the user's resume index is a clean, current 0-document baseline."""
    cache_dir = settings.user_index_cache_path(user_id) / _RESUME_INDEX_ID
    collection = _kb_collection_name(user_id, _RESUME_INDEX_ID)
    return _is_clean_empty_index(cache_dir, collection)


def retrieve_resume_chunks(question: str, user_id: str, top_k: int = 5) -> list[str]:
    """Retrieve raw resume chunks (no LLM synthesis).

    ``query_resume`` runs the text through a query engine, which costs an extra
    LLM call and can return the literal strings ``"Empty Response"`` / ``"None"``
    — both of which then read as resume *content* downstream. Callers that want
    context for their own prompt should use this retriever instead and treat an
    empty list as "no resume context available". Mirrors
    ``retrieve_topic_context`` for the knowledge base.

    Raises on infrastructure failure so callers can tell "no resume text" apart
    from "retrieval broke".
    """
    index = build_resume_index(user_id)
    if build_resume_index is _ORIG_BUILD_RESUME_INDEX and _is_clean_empty_resume(user_id):
        return []
    retriever = index.as_retriever(similarity_top_k=top_k)
    nodes = retriever.retrieve(question)
    return [content for node in nodes if (content := node.get_content().strip())]


def query_resume(question: str, user_id: str, top_k: int = 3) -> str:
    """Query the resume index. Returns "" if the resume index is unavailable
    (Qdrant-only: a backend failure degrades to no resume context, never crashes
    the job_prep / resume_interview callers)."""
    try:
        index = build_resume_index(user_id)
        if build_resume_index is _ORIG_BUILD_RESUME_INDEX and _is_clean_empty_resume(user_id):
            return ""
        engine = index.as_query_engine(similarity_top_k=top_k)
        response = engine.query(question)
        answer = str(response).strip()
        # The synthesizer emits these placeholders when nothing was retrieved;
        # passing them on would put the word "None" into an interview prompt.
        if answer.lower() in {"none", "empty response"}:
            return ""
        return answer
    except Exception as e:
        logger.warning("query_resume degraded to empty (resume index unavailable): %s", e)
        return ""


def query_topic(topic: str, question: str, user_id: str, top_k: int = 5) -> str:
    """Query a topic knowledge base."""
    index = build_topic_index(topic, user_id)
    engine = index.as_query_engine(similarity_top_k=top_k)
    response = engine.query(question)
    return str(response)


def _invalidate_index(index_id: str, user_id: str, *, strict: bool) -> None:
    cache_key = (user_id, index_id)
    cache_dir = settings.user_index_cache_path(user_id) / index_id
    failures: list[tuple[str, Exception]] = []

    # Never delete persisted state underneath an active build. This lock also
    # covers resume builds, which share the same cache-key convention.
    build_lock = _get_build_lock(cache_key)
    with _acquire_index_lock(
        build_lock,
        blocking=True,
        busy_msg=f"index invalidation in progress: {index_id}",
    ):
        with _index_cache_lock:  # see lock comment: every access must hold it
            _index_cache.pop(cache_key, None)

        # Remove the validity marker first. Even if a later delete fails, the
        # remaining persisted data cannot be mistaken for a usable index.
        try:
            _discard_embedding_fingerprint(cache_dir)
        except OSError as exc:
            failures.append(("embedding fingerprint", exc))

        _clear_empty_nodes(cache_dir)
        _clear_embed_stage(cache_dir)

        if _use_qdrant_kb():
            try:
                client = _get_qdrant_client()
                collection = _kb_collection_name(user_id, index_id)
                if client.collection_exists(collection):
                    client.delete_collection(collection)
            except Exception as exc:
                failures.append(("Qdrant collection", exc))

        if cache_dir.exists():
            try:
                shutil.rmtree(cache_dir)
            except OSError as exc:
                failures.append(("local index cache", exc))

    for target, exc in failures:
        logger.warning(
            "Failed to invalidate %s for %s/%s: %s",
            target, user_id, index_id, exc,
        )
    if strict and failures:
        details = "; ".join(f"{target}: {exc}" for target, exc in failures)
        raise RuntimeError(
            f"Unable to fully invalidate index for {user_id}/{index_id}: {details}"
        ) from failures[0][1]


def invalidate_topic_index(
    topic: str, user_id: str, *, strict: bool = False, keep_revision: bool = True,
) -> None:
    """Remove a topic index so it gets rebuilt on next access.

    Prefer incremental_insert_to_index() for knowledge evolution. Full
    invalidation is intended for source deletion, renaming, or forced rebuilds.
    Pass ``keep_revision=False`` when purging a deleted topic so its cache
    directory is not recreated.
    """
    try:
        _invalidate_index(_topic_index_id(topic), user_id, strict=strict)
    finally:
        if keep_revision:
            _touch_context_revision(topic, user_id)


def invalidate_resume_index(user_id: str, *, strict: bool = False) -> None:
    """Invalidate the resume index in its reserved internal namespace."""
    _invalidate_index(_RESUME_INDEX_ID, user_id, strict=strict)


def evict_topic_cache(topic: str, user_id: str):
    """Evict the in-memory cache and mark the persisted baseline dirty.

    Preserves the on-disk/Qdrant baseline for fast manifest-diff incremental
    rebuild while preventing concurrent reads from repopulating ``_index_cache``
    with stale/deleted-file vectors before the background worker finishes.
    """
    mark_topic_index_dirty(topic, user_id)


def _touch_context_revision(topic: str, user_id: str) -> None:
    cache_dir = settings.user_index_cache_path(user_id) / _topic_index_id(topic)
    cache_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(cache_dir / "_context_revision", uuid.uuid4().hex)


def topic_context_revision(topic: str, user_id: str) -> str:
    """O(1) metadata reads; no knowledge scan or embedding on a cache hit.

    Source mutation changes the explicit marker; a published manifest or
    fingerprint changes the identity again once the new index is ready.
    """
    cache_dir = settings.user_index_cache_path(user_id) / _topic_index_id(topic)
    values = []
    for name in ("_context_revision", "_file_hashes.json", "_embedding_fingerprint"):
        path = cache_dir / name
        try:
            stat = path.stat()
            values.append((name, stat.st_mtime_ns, stat.st_size, path.read_text(encoding="utf-8") if name == "_context_revision" else ""))
        except FileNotFoundError:
            values.append((name, None))
    return hashlib.sha256(repr(values).encode()).hexdigest()[:24]


def mark_topic_index_dirty(topic: str, user_id: str) -> None:
    """Make a topic's persisted index unusable without deleting its baseline.

    Used when a requested rebuild cannot enter the bounded queue.  Keeping the
    manifest/store and model identity allows an incremental rebuild. The dirty marker prevents
    retrieval from re-caching stale vectors.  A generation also rejects an older
    concurrent build that started before this mark.
    """
    global _index_dirty_generation
    _touch_context_revision(topic, user_id)

    index_id = _topic_index_id(topic)
    cache_key = (user_id, index_id)
    cache_dir = settings.user_index_cache_path(user_id) / index_id
    with _index_dirty_lock:
        _index_dirty_generation += 1
        _index_dirty_generations[_dirty_cache_key(cache_dir)] = (
            _index_dirty_generation
        )
        atomic_write_text(_dirty_path(cache_dir), "pending\n")
    with _index_cache_lock:
        _index_cache.pop(cache_key, None)


def incremental_insert_to_index(topic: str, user_id: str, new_text: str, source: str = "auto_evolution"):
    """Insert new content into an existing topic index WITHOUT full rebuild.

    This leverages the existing cached index (memory or disk) and only embeds
    the new content, avoiding the expensive full-directory re-indexing.
    If the baseline does not exist, the queue must recover from durable sources.

    ``source`` tags the node metadata ("auto_evolution" for drill writeback,
    "qa_ingest" for user-confirmed QA-card ingestion) so retrieval/eval can later
    distinguish or down-weight user-deposited knowledge from curated seed docs.
    """
    index_id = _topic_index_id(topic)
    cache_key = (user_id, index_id)
    cache_dir = settings.user_index_cache_path(user_id) / index_id
    try:
        with _acquire_index_lock(
            _get_build_lock(cache_key),
            blocking=True,
            busy_msg=f"incremental insert in progress: {topic}",
        ):
            build_fingerprint = _embedding_fingerprint()
            build_dirty_generation = _get_index_dirty_generation(cache_dir)
            # This task only appends to an established baseline. A cold/missing
            # store must be reconciled once from the source file, which ALREADY
            # includes this text; building it here and then appending duplicates it.
            index = build_topic_index(topic, user_id, build_if_missing=False)
            deposit_file_name = _deposit_file_for_source(source)
            doc = Document(
                text=new_text,
                metadata={
                    "source": source,
                    "topic": topic,
                    "file_name": deposit_file_name,
                },
            )
            # Use the index-specific model explicitly. ``index.insert`` reads
            # LlamaIndex's query Settings model, which may be a different
            # provider or dimension from the KB index model.
            nodes = _build_nodes([doc])
            # A storage error can follow a partially accepted batch. Replay
            # must upsert the same nodes, rather than append duplicate UUIDs.
            fragment_id = hashlib.sha256(new_text.encode("utf-8")).hexdigest()
            for i, node in enumerate(nodes):
                node.id_ = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([user_id, topic, source, fragment_id, i])))
            embed_model = get_embedding_for_index()
            with _build_telemetry_scope("incremental", topic):
                _embed_nodes_with_progress(nodes, embed_model, lambda _done, _total: None)
                index.insert_nodes(nodes)
            _record_floating_source(cache_dir, source, deposit_file_name)
            if (
                _embedding_fingerprint() != build_fingerprint
                or _get_index_dirty_generation(cache_dir)
                != build_dirty_generation
            ):
                raise IndexSnapshotChanged(
                    f"Index state changed during insert: {topic}"
                )
            if not _use_qdrant_kb():
                cache_dir.mkdir(parents=True, exist_ok=True)
                index.storage_context.persist(persist_dir=str(cache_dir))
            if not _cache_set(cache_key, index, build_fingerprint):
                raise IndexSnapshotChanged(
                    f"Embedding configuration changed while caching insert: {topic}"
                )
            _touch_context_revision(topic, user_id)
        logger.info(f"Incremental insert to index: topic={topic}, user={user_id}, text_len={len(new_text)}")
    except IndexNotReady as e:
        logger.info(
            "Incremental insert deferred for %s/%s (index not ready): %s",
            user_id, topic, e,
        )
        raise
    except Exception as e:
        # Preserve the existing index and let the bounded embedding queue retry.
        # Its terminal-failure path marks this index dirty and schedules a rebuild.
        logger.warning(
            "Incremental insert failed for %s/%s; propagating for retry: %s",
            user_id, topic, e,
        )
        raise


async def async_rebuild_topic_index(topic: str, user_id: str):
    """Rebuild topic index in the background (non-blocking).

    Uses a per-(user, topic) lock to prevent concurrent rebuilds.
    No total timeout — a large topic may take hours across many embedding requests.
    Protection against hangs is handled at the individual embedding call level:
      - Each _embed() / _embed_batch() call has its own timeout (see vector_memory.py)
      - Circuit breaker stops calling embedding API if it's consistently failing
      - When circuit breaker is OPEN, embed calls return zero vectors instantly,
        so the rebuild finishes quickly (with degraded quality, but no deadlock)
    """
    cache_key = (user_id, topic)
    # get-or-create with a local strong ref taken before/at the dict insert, so the
    # WeakValueDictionary entry can't be GC'd out from under us. No await in this
    # block → atomic under the single-threaded event loop.
    lock = _rebuild_locks.get(cache_key)
    if lock is None:
        lock = asyncio.Lock()
        _rebuild_locks[cache_key] = lock
    if lock.locked():
        logger.info(f"Index rebuild already in progress for {topic}/{user_id}, skipping.")
        return

    async with lock:
        try:
            await asyncio.to_thread(build_topic_index, topic, user_id, True)
            logger.info(f"Background index rebuild completed: topic={topic}, user={user_id}")
        except Exception as e:
            logger.warning(f"Background index rebuild failed for {topic}/{user_id}: {e}")
            # This legacy entry point does not acquire an embedding-circuit
            # permit.  Failure accounting belongs to the queue worker (which
            # owns the permit) or to vector_memory's admitted embedding calls;
            # reporting here would let an unadmitted/late failure mutate a
            # HALF_OPEN recovery probe.


# ── Safe retrieval timeout (seconds) ──
_RETRIEVAL_TIMEOUT = 60.0

# Upper bound for warming a single topic at startup. A warm disk-cache load is
# seconds; a full rebuild can be longer, but past this we skip to the next topic
# so one slow/unreachable topic can't stall the whole serial warmup queue.
_WARMUP_PER_TOPIC_TIMEOUT = 120.0

@dataclass
class ChunkWithMeta:
    """A retrieved chunk with its similarity score and source metadata."""
    content: str
    score: float
    source_file: str
    header_path: str
    node_id: str = ""


class _SharedSeedOverlayRetriever:
    """Merge read-only seed and one tenant's overlay without crossing tenants."""

    def __init__(
        self,
        seed_index,
        overlay_index,
        *,
        seed_dir,
        tombstones,
        top_k: int,
        overlay_dir: Path | None = None,
        seed_collection: str = "",
        seed_cache_dir: Path | None = None,
        seed_namespace: str = "",
    ):
        # ``None`` means "no store on that side" (absent seed dir or a clean
        # 0-document Qdrant baseline without a collection): skip, don't query.
        self.seed_index = seed_index
        self.overlay_index = overlay_index
        self.seed_dir = seed_dir
        self.overlay_dir = overlay_dir
        self.tombstones = set(tombstones or ())
        self.top_k = max(1, int(top_k))
        self.seed_collection = seed_collection
        self.seed_cache_dir = seed_cache_dir
        self.seed_namespace = seed_namespace

    def _effective_masked_paths(self) -> set[str]:
        return self.tombstones | _overlay_relpaths(self.overlay_dir)

    def _seed_node_is_masked(self, node, masked: set[str] | None = None) -> bool:
        return _seed_node_is_masked(
            node,
            self.seed_dir,
            self.tombstones if masked is None else masked,
        )

    def _resolve_query_embed_model(self):
        for side in (self.seed_index, self.overlay_index):
            if side is None:
                continue
            inner = side._index if isinstance(side, SharedSeedIndex) else side
            model = getattr(inner, "_embed_model", None)
            if model is not None and callable(getattr(model, "get_query_embedding", None)):
                return model
        return None

    def _prepare_query_arg(self, query):
        """Embed the query once so seed (including seed_k retries) and overlay share it."""
        if isinstance(query, QueryBundle):
            if query.embedding is not None:
                return query
            query_str = query.query_str
        else:
            query_str = str(query)
        embed_model = self._resolve_query_embed_model()
        if embed_model is None or (self.seed_index is None and self.overlay_index is None):
            return query
        return QueryBundle(
            query_str=query_str,
            embedding=embed_model.get_query_embedding(query_str),
        )

    def retrieve(self, query: str):
        candidates: list[tuple[int, int, object]] = []
        guard_col = self.seed_collection if self.seed_index is not None else ""
        guard_dir = self.seed_cache_dir if self.seed_index is not None else None
        guard_ns = self.seed_namespace if self.seed_index is not None else ""
        # Seed tombstones and same-path overlay files apply only to the shared
        # corpus. A same-path overlay is the tenant's replacement and stays visible.
        with _shared_seed_read_guard(guard_col, guard_dir, seed_namespace=guard_ns):
            query_arg = self._prepare_query_arg(query)
            if self.seed_index is not None:
                masked = self._effective_masked_paths()
                seed_k = min(200, max(self.top_k * 2, self.top_k + min(len(masked), 32)))
                seed_nodes = []
                while True:
                    seed_nodes = self.seed_index.as_retriever(
                        similarity_top_k=seed_k,
                    ).retrieve(query_arg)
                    visible = [node for node in seed_nodes if not self._seed_node_is_masked(node, masked)]
                    if len(visible) >= self.top_k or len(seed_nodes) < seed_k or seed_k >= 200:
                        break
                    seed_k = min(200, seed_k * 2)
                for position, node in enumerate(visible):
                    candidates.append((1, position, node))
        if self.overlay_index is not None:
            for position, node in enumerate(
                self.overlay_index.as_retriever(similarity_top_k=self.top_k).retrieve(query_arg)
            ):
                candidates.append((0, position, node))

        candidates.sort(
            key=lambda item: (
                float(item[2].score) if getattr(item[2], "score", None) is not None else float("-inf"),
                -item[0],
                -item[1],
            ),
            reverse=True,
        )
        result = []
        seen: set[str] = set()
        for _origin, _position, node in candidates:
            raw = node.get_content()
            source_file, header_path = _extract_node_lineage(node)
            stable = hashlib.sha256(
                f"{source_file}\0{header_path}\0{raw}".encode("utf-8", errors="replace")
            ).hexdigest()
            if stable in seen:
                continue
            seen.add(stable)
            result.append(node)
            if len(result) >= self.top_k:
                break
        return result

    async def aretrieve(self, query):
        return await asyncio.to_thread(self.retrieve, query)


class _SharedSeedOverlayIndex:
    """Small retrieval façade; all persistent writes target tenant overlay only."""

    def __init__(
        self, seed_index, overlay_index, *, seed_dir, tombstones,
        seed_queryable: bool = True, overlay_queryable: bool = True,
        seed_namespace: str = "", seed_collection: str = "",
        overlay_dir: Path | None = None,
        seed_cache_dir: Path | None = None,
    ):
        self.seed_index = seed_index
        self.overlay_index = overlay_index
        self.seed_dir = seed_dir
        self.overlay_dir = overlay_dir
        self.tombstones = set(tombstones or ())
        self.seed_queryable = seed_queryable
        self.overlay_queryable = overlay_queryable
        self.seed_namespace = seed_namespace
        self.seed_collection = seed_collection
        self.seed_cache_dir = seed_cache_dir
        self._source_revision = ""

    @property
    def storage_context(self):
        return self.overlay_index.storage_context

    @property
    def docstore(self):
        raise NotImplementedError(
            "A shared-seed topic spans the global seed store and a tenant overlay; "
            "there is no single docstore. Use topic_chunk_count / load_topic_corpus."
        )

    def insert_nodes(self, nodes, **kwargs):
        result = self.overlay_index.insert_nodes(nodes, **kwargs)
        if nodes:
            # Qdrant creates the overlay collection on the first insert.
            self.overlay_queryable = True
        return result

    def as_retriever(self, similarity_top_k: int = 5, **kwargs):
        if kwargs:
            raise TypeError(
                "Shared-seed retriever supports only similarity_top_k; "
                f"unsupported options: {sorted(kwargs)}"
            )
        return _SharedSeedOverlayRetriever(
            self.seed_index if self.seed_queryable else None,
            self.overlay_index if self.overlay_queryable else None,
            seed_dir=self.seed_dir,
            overlay_dir=self.overlay_dir,
            tombstones=self.tombstones,
            top_k=similarity_top_k,
            seed_collection=self.seed_collection if self.seed_queryable else "",
            seed_cache_dir=self.seed_cache_dir if self.seed_queryable else None,
            seed_namespace=self.seed_namespace if self.seed_queryable else "",
        )

    def as_query_engine(self, similarity_top_k: int = 5, **kwargs):
        from llama_index.core.query_engine import RetrieverQueryEngine
        return RetrieverQueryEngine.from_args(
            self.as_retriever(similarity_top_k=similarity_top_k), **kwargs,
        )


_ORIG_BUILD_TOPIC_INDEX = build_topic_index


def _is_published_empty_topic(topic: str, user_id: str) -> bool:
    """Return True when a topic has a clean, current 0-document baseline."""
    index_id = _topic_index_id(topic)
    cache_dir = settings.user_index_cache_path(user_id) / index_id
    topics = load_topics(user_id)
    if topic in topics:
        sources = _user_topic_sources(user_id, topic, topics[topic]["dir"])
        if sources is not None:
            seed_dir, overlay_dir, tombstones = sources
            with _shared_source_view():
                if seed_dir is not None and _tree_stat_signature(seed_dir, [".md", ".txt", ".py"]):
                    return False
                if _tree_stat_signature(overlay_dir, [".md", ".txt", ".py"]):
                    return False
            if tombstones:
                # An empty overlay plus tombstones may still expose some seed
                # documents, so it is not equivalent to an empty topic.
                return False
    return _is_clean_empty_index(cache_dir, _kb_collection_name(user_id, index_id))


def _is_clean_empty_index(cache_dir: Path, collection: str | None = None) -> bool:
    """True only for a clean, current 0-document baseline (Qdrant may omit it)."""
    if not _has_valid_manifest(cache_dir) or (
        _load_manifest(cache_dir) != {} and not _empty_nodes_path(cache_dir).is_file()
    ):
        return False
    if not _embedding_fingerprint_matches(cache_dir):
        return False
    floating_sources, floating_files = _load_floating_sources(cache_dir)
    if floating_sources or floating_files:
        return False
    if _use_qdrant_kb() and collection:
        try:
            client = _get_qdrant_client()
            if not client.collection_exists(collection):
                return True
            return client.count(collection).count == 0
        except _qdrant_read_exceptions() as exc:
            logger.warning("Qdrant empty-index check failed for %s: %s", collection, exc)
            return False
    return True


def _extract_node_lineage(node) -> tuple[str, str]:
    meta = (node.metadata if hasattr(node, "metadata") else None) or {}
    source_file = str(meta.get("file_name", "") or "").strip()
    raw_header = str(meta.get("header_path", "") or "")
    segs = [seg.strip() for seg in raw_header.split("/") if seg.strip()]
    header_path = " > ".join(segs)
    return source_file, header_path


def _seed_node_is_masked(
    node,
    seed_dir: Path | None,
    tombstones: set[str],
    overlay_dir: Path | None = None,
) -> bool:
    """Exact seed-relative path match only.

    Nodes built in the shared view carry ``source_relpath``. Older/foreign
    nodes fall back to resolving ``file_path`` under the current seed dir; a
    bare basename is never used (a tombstone for ``a/README.md`` must not hide
    every ``README.md``). Any path present under ``overlay_dir`` structurally
    masks the corresponding seed node even when the tombstone file lacks it.
    """
    masked = set(tombstones or ())
    if overlay_dir is not None:
        masked |= _overlay_relpaths(overlay_dir)
    if not masked:
        return False
    metadata = getattr(node, "metadata", None) or {}
    relative = str(metadata.get(_SOURCE_RELPATH_KEY) or "")
    raw_path = str(metadata.get("file_path") or "")
    if not relative and seed_dir is not None and raw_path:
        try:
            relative = Path(raw_path).resolve().relative_to(seed_dir.resolve()).as_posix()
        except (OSError, ValueError):
            relative = ""
    return bool(relative) and relative in masked


_CORPUS_CACHE_LOCK = threading.RLock()
_CORPUS_CACHE: OrderedDict[tuple[str, str, str], tuple[list[ChunkWithMeta], int]] = OrderedDict()
_CORPUS_CACHE_MAX_ENTRIES = 4
_CORPUS_CACHE_MAX_BYTES = 12 * 1024 * 1024
_CORPUS_CACHE_BYTES = 0


def topic_corpus_revision(topic: str, user_id: str) -> str:
    """Cheap, content-change-sensitive identity for a tenant's effective corpus."""
    topics = load_topics(user_id)
    if topic not in topics:
        return "missing"
    exts = [".md", ".txt", ".py"]
    sources = _user_topic_sources(user_id, topic, topics[topic]["dir"])
    if sources is not None:
        return _topic_sources_revision(topic, sources, exts, topics[topic]["dir"])
    source_dir = settings.user_knowledge_path(user_id) / topics[topic]["dir"]
    raw = json.dumps(
        [topic, _tree_stat_signature(source_dir, exts)],
        ensure_ascii=True, separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_topic_corpus(topic: str, user_id: str) -> list[ChunkWithMeta]:
    """Load the complete, effective topic chunks for sparse retrieval.

    Shared-mode tenants receive seed chunks except those hidden by a tombstone,
    followed by their own overlay chunks. Legacy users read only their historical
    per-user directory. A small byte-bounded LRU avoids reparsing source files on
    every query without retaining an unbounded copy of the corpus in RAM.
    """
    global _CORPUS_CACHE_BYTES
    topics = load_topics(user_id)
    if topic not in topics:
        return []
    info = topics[topic]
    exts = [".md", ".txt", ".py"]
    sources = _user_topic_sources(user_id, topic, info["dir"])
    revision = topic_corpus_revision(topic, user_id)
    cache_key = (user_id, topic, revision)
    with _CORPUS_CACHE_LOCK:
        cached = _CORPUS_CACHE.get(cache_key)
        if cached is not None:
            _CORPUS_CACHE.move_to_end(cache_key)
            return list(cached[0])

    if sources is None:
        source_dirs = [(settings.user_knowledge_path(user_id) / info["dir"], None, set())]
    else:
        seed_dir, overlay_dir, tombstones = sources
        effective_mask = set(tombstones) | _overlay_relpaths(overlay_dir, exts)
        source_dirs = []
        if seed_dir is not None:
            source_dirs.append((seed_dir, seed_dir, effective_mask))
        source_dirs.append((overlay_dir, None, set()))

    chunks: list[ChunkWithMeta] = []
    from backend.rag_ids import stable_chunk_id
    for source_dir, seed_root, tombstones in source_dirs:
        if not source_dir.is_dir():
            continue
        if sources is None:
            nodes = _load_nodes_streaming(source_dir, required_exts=exts)
        else:
            # Same view as the shared index: no hidden/symlinked sources, and
            # exact source-relative paths for tombstone masking.
            with _shared_source_view():
                nodes = _load_nodes_streaming(
                    source_dir, required_exts=exts, metadata_source_dir=source_dir,
                )
        for node in nodes:
            if seed_root is not None and _seed_node_is_masked(node, seed_root, tombstones):
                continue
            source_file, header_path = _extract_node_lineage(node)
            raw_content = node.get_content()
            chunks.append(ChunkWithMeta(
                content=_format_chunk_with_lineage(raw_content, source_file, header_path),
                score=0.0,
                source_file=source_file,
                header_path=header_path,
                node_id=stable_chunk_id(raw_content, source_file, header_path),
            ))

    size = sum(len(chunk.content.encode("utf-8", errors="replace")) for chunk in chunks)
    if size <= _CORPUS_CACHE_MAX_BYTES:
        with _CORPUS_CACHE_LOCK:
            # Another request may have populated the same revision while this
            # thread parsed it. Keep the already-published immutable result.
            prior = _CORPUS_CACHE.get(cache_key)
            if prior is not None:
                _CORPUS_CACHE.move_to_end(cache_key)
                return list(prior[0])
            _CORPUS_CACHE[cache_key] = (chunks, size)
            _CORPUS_CACHE_BYTES += size
            while (
                len(_CORPUS_CACHE) > _CORPUS_CACHE_MAX_ENTRIES
                or _CORPUS_CACHE_BYTES > _CORPUS_CACHE_MAX_BYTES
            ):
                _old_key, (_old_chunks, old_size) = _CORPUS_CACHE.popitem(last=False)
                _CORPUS_CACHE_BYTES -= old_size
    return list(chunks)


def _format_chunk_with_lineage(
    raw_content: str, source_file: str, header_path: str,
) -> str:
    """Prefix chunk text with ``[source_file > header_path]`` when not present."""
    body = raw_content or ""
    parts = [p.strip() for p in (source_file, header_path) if p and p.strip()]
    if not parts:
        return body
    prefix = f"[{' > '.join(parts)}]"
    if body.lstrip().startswith(prefix):
        return body
    return f"{prefix}\n{body}"


def _evict_retired_shared_cache(
    user_id: str, topic: str, retired_collection: str,
) -> None:
    if not retired_collection:
        return
    cache_key = (user_id, _topic_index_id(topic))
    with _index_cache_lock:
        entry = _index_cache.get(cache_key)
        if (
            entry is not None
            and isinstance(entry[1], _SharedSeedOverlayIndex)
            and entry[1].seed_collection == retired_collection
        ):
            _index_cache.pop(cache_key, None)


def retrieve_topic_context(topic: str, question: str, user_id: str, top_k: int = 5,
                           build_if_missing: bool = True) -> list[str]:
    """Retrieve text chunks with parent section lineage from topic index."""
    if build_topic_index is _ORIG_BUILD_TOPIC_INDEX and _is_published_empty_topic(topic, user_id):
        return []
    nodes = []
    for attempt in range(2):
        index = build_topic_index(topic, user_id, build_if_missing=build_if_missing)
        seed_col = index.seed_collection if isinstance(index, _SharedSeedOverlayIndex) and index.seed_queryable else ""
        seed_dir_cache = index.seed_cache_dir if isinstance(index, _SharedSeedOverlayIndex) and index.seed_queryable else None
        seed_ns = index.seed_namespace if isinstance(index, _SharedSeedOverlayIndex) and index.seed_queryable else ""
        try:
            with _shared_seed_read_guard(seed_col, seed_dir_cache, seed_namespace=seed_ns):
                retriever = index.as_retriever(similarity_top_k=top_k)
                nodes = retriever.retrieve(question)
            break
        except _SharedSeedSnapshotRetired:
            _evict_retired_shared_cache(user_id, topic, seed_col)
            if attempt == 0:
                continue
            raise
    results: list[str] = []
    for node in nodes:
        raw_content = node.get_content()
        source_file, header_path = _extract_node_lineage(node)
        results.append(_format_chunk_with_lineage(raw_content, source_file, header_path))
    return results


def retrieve_topic_context_with_scores(
    topic: str, question: str, user_id: str, top_k: int = 5,
    build_if_missing: bool = True,
) -> list[ChunkWithMeta]:
    """Retrieve chunks with similarity scores, lineage prefix, and stable IDs."""
    if build_topic_index is _ORIG_BUILD_TOPIC_INDEX and _is_published_empty_topic(topic, user_id):
        return []
    nodes = []
    for attempt in range(2):
        index = build_topic_index(topic, user_id, build_if_missing=build_if_missing)
        seed_col = index.seed_collection if isinstance(index, _SharedSeedOverlayIndex) and index.seed_queryable else ""
        seed_dir_cache = index.seed_cache_dir if isinstance(index, _SharedSeedOverlayIndex) and index.seed_queryable else None
        seed_ns = index.seed_namespace if isinstance(index, _SharedSeedOverlayIndex) and index.seed_queryable else ""
        try:
            with _shared_seed_read_guard(seed_col, seed_dir_cache, seed_namespace=seed_ns):
                retriever = index.as_retriever(similarity_top_k=top_k)
                nodes = retriever.retrieve(question)
            break
        except _SharedSeedSnapshotRetired:
            _evict_retired_shared_cache(user_id, topic, seed_col)
            if attempt == 0:
                continue
            raise
    results: list[ChunkWithMeta] = []
    from backend.rag_ids import stable_chunk_id
    for node in nodes:
        source_file, header_path = _extract_node_lineage(node)
        raw_content = node.get_content()
        formatted = _format_chunk_with_lineage(raw_content, source_file, header_path)
        results.append(ChunkWithMeta(
            content=formatted,
            score=node.score if hasattr(node, "score") and node.score is not None else 0.0,
            source_file=source_file,
            header_path=header_path,
            node_id=stable_chunk_id(raw_content, source_file, header_path),
        ))
    return results


async def async_retrieve_topic_context_with_scores(
    topic: str, question: str, user_id: str,
    top_k: int = 5, timeout: float = _RETRIEVAL_TIMEOUT,
    build_if_missing: bool = True,
) -> list[ChunkWithMeta]:
    """Strict async wrapper used by evaluators that need truthful failures.

    Unlike ``safe_retrieve_topic_context_with_scores`` this function does not
    turn infrastructure errors into an empty result. Production request paths
    continue using the fail-soft wrapper below.
    """
    return await asyncio.wait_for(
        asyncio.to_thread(
            retrieve_topic_context_with_scores,
            topic,
            question,
            user_id,
            top_k,
            build_if_missing,
        ),
        timeout=timeout,
    )


def _schedule_topic_rebuild(topic: str, user_id: str) -> None:
    """Fire-and-forget background rebuild of a topic index via the embedding task
    queue. Used by the request path when an index is missing (IndexNotReady): the
    drill degrades to empty context now and the index self-heals for next time.

    Submission is deduplicated by the queue's ``rebuild:{user}:{topic}`` task_id, so
    the retrieval fan-out calling this several times for one topic still builds once.
    Lazy import keeps indexer ⇄ embedding_tasks free of an import cycle (mirrors
    async_rebuild_topic_index's lazy import of get_circuit_breaker).
    """
    try:
        from backend.embedding_tasks import schedule_index_rebuild
        schedule_index_rebuild(topic, user_id, passive=True)
    except Exception as e:
        logger.warning("schedule background rebuild failed for %s/%s: %s", topic, user_id, e)


async def safe_retrieve_topic_context_with_scores(
    topic: str, question: str, user_id: str,
    top_k: int = 5, timeout: float = _RETRIEVAL_TIMEOUT,
    build_if_missing: bool = True,
) -> list[ChunkWithMeta]:
    """Async-safe wrapper around retrieve_topic_context_with_scores."""
    try:
        return await async_retrieve_topic_context_with_scores(
            topic,
            question,
            user_id,
            top_k=top_k,
            timeout=timeout,
            build_if_missing=build_if_missing,
        )
    except IndexBusy:
        return []  # a writer already owns the topic; no extra rebuild/SQLite write
    except IndexNotReady:
        logger.info("Index not built for topic=%s; degrading to empty + scheduling background rebuild", topic)
        _schedule_topic_rebuild(topic, user_id)
        return []
    except asyncio.TimeoutError:
        logger.warning("Knowledge retrieval (scored) timed out for topic=%s", topic)
        return []
    except Exception as e:
        logger.warning("Knowledge retrieval (scored) failed for topic=%s: %s", topic, e)
        return []


def _content_fingerprint(text: str) -> str:
    from backend.utils import safe_logging

    fn = getattr(safe_logging, "content_fingerprint", None)
    if callable(fn):
        return str(fn(text))
    raw = (text or "").encode("utf-8", errors="replace")
    return f"len={len(text or '')},sha256={hashlib.sha256(raw).hexdigest()[:12]}"


async def safe_retrieve_topic_context(
    topic: str, question: str, user_id: str,
    top_k: int = 5, timeout: float = _RETRIEVAL_TIMEOUT,
    build_if_missing: bool = True,
) -> list[str]:
    """Async-safe wrapper around retrieve_topic_context with timeout protection.

    Returns empty list on timeout or error instead of crashing.
    """
    try:
        chunks = await asyncio.wait_for(
            asyncio.to_thread(
                retrieve_topic_context, topic, question, user_id, top_k, build_if_missing,
            ),
            timeout=timeout,
        )
        return chunks
    except IndexBusy:
        return []
    except IndexNotReady:
        logger.info("Index not built for topic=%s; degrading to empty + scheduling background rebuild", topic)
        _schedule_topic_rebuild(topic, user_id)
        return []
    except asyncio.TimeoutError:
        logger.warning(
            "Knowledge retrieval timed out (%ss) for topic=%s, question=%s",
            timeout, topic, _content_fingerprint(question),
        )
        return []
    except Exception as e:
        logger.warning(f"Knowledge retrieval failed for topic={topic}: {e}")
        return []


def gather_topic_contexts(
    requests: list[tuple[str, str]],
    user_id: str,
    top_k: int = 2,
    timeout: float = _RETRIEVAL_TIMEOUT,
    max_workers: int = 4,
    build_if_missing: bool = False,
) -> list[list[str]]:
    """Run several retrieve_topic_context calls concurrently under one overall
    deadline. Returns results aligned to ``requests`` order (each item is a
    (topic_key, question) pair); slots that error or are still running when
    ``timeout`` elapses come back as [].

    Replaces the old "fresh ThreadPoolExecutor(max_workers=1) per topic" pattern,
    which ran retrievals serially (worst case len(requests)×timeout). Never blocks
    on stragglers — shutdown(wait=False) lets a hung sync retrieval finish in the
    background while the caller proceeds with whatever completed in time.

    ``build_if_missing`` defaults to False: request-path callers must not pay for
    a synchronous full re-embed of a cold index. A missing index degrades to []
    and schedules a background rebuild, matching safe_retrieve_topic_context.
    """
    import concurrent.futures

    if not requests:
        return []

    def _retrieve(topic: str, question: str) -> list[str]:
        try:
            return retrieve_topic_context(
                topic, question, user_id, top_k, build_if_missing,
            )
        except IndexBusy:
            return []
        except IndexNotReady:
            logger.info(
                "Index not built for topic=%s; degrading to empty + scheduling rebuild",
                topic,
            )
            _schedule_topic_rebuild(topic, user_id)
            return []

    results: list[list[str]] = [[] for _ in requests]
    executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=max(1, min(len(requests), max_workers))
    )
    try:
        future_to_idx = {
            executor.submit(contextvars.copy_context().run, _retrieve, topic, question): i
            for i, (topic, question) in enumerate(requests)
        }
        done, _ = concurrent.futures.wait(future_to_idx, timeout=timeout)
        for future in done:
            i = future_to_idx[future]
            try:
                results[i] = future.result()
            except Exception as e:
                logger.warning(f"Knowledge retrieval failed for topic={requests[i][0]}: {e}")
        not_done = len(requests) - len(done)
        if not_done:
            logger.warning(
                f"Knowledge retrieval: {not_done}/{len(requests)} topic queries "
                f"exceeded {timeout}s; proceeding with partial results"
            )
    finally:
        executor.shutdown(wait=False)
    return results


# ── Startup warmup ────────────────────────────────────────────────────────────

def _first_user_id() -> str | None:
    """Oldest user's id from the DB — the user whose indices we warm at startup.

    Mirrors scripts/warmup_index.py's lookup so manual and automatic warmup
    target the same user.
    """
    import sqlite3
    db_path = settings.db_path
    if not db_path.exists():
        return None
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute(
                "SELECT id FROM users ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
        return row[0] if row else None
    except Exception as e:
        logger.warning("Index warmup: could not read first user id: %s", e)
        return None


async def warmup_user_indices(user_id: str | None = None) -> None:
    """Pre-load every topic index into the in-process cache at startup.

    Without this, the first retrieval for each topic pays a 12-27s cold start: a
    synchronous load_index_from_storage (disk cache present) or, worse, a full
    rebuild that re-embeds every chunk via the embedding API. Warming on startup
    moves that cost off the user's first request.

    Designed to run fire-and-forget from the app lifespan:
      - Never raises — a failed topic logs and falls back to lazy-load on demand.
      - LOAD-only: warmup never inline-rebuilds. A persisted index loads into the
        in-memory cache; a topic with no built index raises IndexNotReady fast and
        is delegated to the background rebuild queue. So one big/unbuilt topic can
        neither stall (no 100s+ inline re-embed) nor abort the rest of the queue.
      - Topics are warmed SEQUENTIALLY smallest-first, so the cheap common case is
        cached before any time is risked on a large one.
    """
    # Startup operational signal: log the KB index backend + (qdrant) real connectivity
    # once. Does NOT gate routing (qdrant-only keys off _use_qdrant_kb()); purely the
    # boot-time "is Qdrant actually reachable" line mirroring the memory backend log.
    logger.info("KB index backend: %s", "qdrant" if _use_qdrant_kb() else "local")
    if _use_qdrant_kb():
        _qdrant_kb_available()

    # Proactively schedule missing global shared-seed builds at startup even
    # before any shared-seed user triggers a drill.
    seed_root = settings.base_dir / "data" / "knowledge"
    if seed_root.is_dir():
        candidate_dirs: list[str] = []
        global_topics_path = settings.base_dir / "data" / "topics.json"
        if global_topics_path.is_file():
            try:
                global_topics = json.loads(global_topics_path.read_text(encoding="utf-8"))
                if isinstance(global_topics, dict):
                    for t_info in global_topics.values():
                        if isinstance(t_info, dict) and t_info.get("dir"):
                            d_name = str(t_info["dir"])
                            if d_name not in candidate_dirs:
                                candidate_dirs.append(d_name)
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                logger.warning("Index warmup: could not parse global topics.json: %s", exc)
        if not candidate_dirs:
            candidate_dirs = sorted(
                p.name for p in seed_root.iterdir() if p.is_dir() and not p.name.startswith(".")
            )
        for dir_name in candidate_dirs:
            try:
                has_content, ready = _shared_seed_index_status(dir_name)
                if has_content and not ready:
                    logger.info(
                        "Index warmup: shared seed topic=%s missing — scheduling background build",
                        dir_name,
                    )
                    _maybe_schedule_shared_seed_build(dir_name)
            except _qdrant_read_exceptions() as exc:
                logger.warning("Index warmup: shared seed check failed for %s: %s", dir_name, exc)

    if user_id is None:
        user_id = _first_user_id()
    if not user_id:
        logger.info("Index warmup skipped: no user available yet.")
        return

    try:
        all_topics = load_topics(user_id)
    except Exception as e:
        logger.warning("Index warmup skipped: cannot load topics for %s: %s", user_id, e)
        return
    if not all_topics:
        logger.info("Index warmup skipped: user %s has no topics.", user_id)
        return
    topics = filter_enabled_topics(all_topics)
    if not topics:
        logger.info("Index warmup skipped: user %s has no enabled topics.", user_id)
        return

    def _source_weight(key: str) -> int:
        dir_name = topics[key].get("dir", key)
        sources = _user_topic_sources(user_id, key, dir_name)
        if sources is not None:
            seed_dir, overlay_dir, _tombstones = sources
            total = 0
            for root in (seed_dir, overlay_dir):
                if root is not None and root.is_dir():
                    try:
                        total += sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
                    except OSError:
                        pass
            return total
        d = settings.user_knowledge_path(user_id) / dir_name
        try:
            return sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        except OSError:
            return 0
    ordered = sorted(topics, key=_source_weight)

    logger.info("Index warmup starting: user=%s topics=%s", user_id, ordered)
    for key in ordered:
        t0 = time.time()
        try:
            # LOAD only (build_if_missing=False): populate the cache from a persisted
            # index, or raise IndexNotReady instantly for an unbuilt one — no inline
            # re-embed, so no un-cancellable zombie thread to collide with the next
            # topic, which is why this loop no longer has to abort on the first miss.
            await asyncio.wait_for(
                asyncio.to_thread(build_topic_index, key, user_id, build_if_missing=False),
                timeout=_WARMUP_PER_TOPIC_TIMEOUT,
            )
            logger.info("Index warmup ready: topic=%s (%.1fs)", key, time.time() - t0)
        except asyncio.CancelledError:
            logger.info("Index warmup cancelled.")
            raise
        except IndexNotReady:
            dir_name = topics[key].get("dir", key)
            sources = _user_topic_sources(user_id, key, dir_name)
            if sources is not None:
                seed_dir, overlay_dir, _tombstones = sources
                with _shared_source_view():
                    overlay_has_files = bool(_tree_stat_signature(overlay_dir, [".md", ".txt", ".py"]))
                if seed_dir is not None:
                    _maybe_schedule_shared_seed_build(dir_name)
                if overlay_has_files or _dirty_path(settings.user_index_cache_path(user_id) / _topic_index_id(key)).exists():
                    logger.info(
                        "Index warmup: topic=%s overlay not built — scheduling background rebuild",
                        key,
                    )
                    _schedule_topic_rebuild(key, user_id)
            else:
                logger.info(
                    "Index warmup: topic=%s has no built index — scheduling background rebuild",
                    key,
                )
                _schedule_topic_rebuild(key, user_id)
        except asyncio.TimeoutError:
            logger.warning(
                "Index warmup: loading topic=%s exceeded %.0fs — skipping; "
                "it will lazy-load on demand", key, _WARMUP_PER_TOPIC_TIMEOUT,
            )
        except Exception as e:
            logger.warning(
                "Index warmup failed for topic=%s: %s (lazy-load will retry on demand)",
                key, e,
            )
    logger.info("Index warmup complete: user=%s", user_id)
