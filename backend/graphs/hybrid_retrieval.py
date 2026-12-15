"""Bounded, tenant-scoped BM25 candidate retrieval for the production RAG path."""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.eval.lexical import BM25, tokens as lexical_tokens

# A corpus larger than these bounds falls back to dense retrieval rather than
# risking unbounded transient or resident memory on the shared 2C2G deployment.
MAX_BM25_CHUNKS = 20_000
MAX_BM25_TEXT_CHARS = 2_000_000
BM25_CACHE_MAX_TOPICS = 4
BM25_CACHE_MAX_TEXT_CHARS = 2_000_000
SEED_BM25_CACHE_MAX_TOPICS = 8
SEED_BM25_CACHE_MAX_TEXT_CHARS = 3_000_000
BM25_CACHE_TTL_SECONDS = 15 * 60
SPARSE_MIN_SCORE = 0.2
_BYTES_PER_CHAR_ESTIMATE = 17.5
_CORPUS_LIMIT_CACHE_MAX = 128


@dataclass(frozen=True)
class TopicLexicalIndex:
    """One topic's term index and the chunk identities matching BM25 positions."""

    bm25: BM25
    chunk_keys: tuple[str, ...]
    text_chars: int
    utf8_bytes: int = 0

    def search(
        self,
        query: str,
        top_k: int,
        *,
        min_score: float = SPARSE_MIN_SCORE,
    ) -> list[tuple[int, str, float]]:
        return [
            (index, self.chunk_keys[index], score)
            for index, score in self.bm25.search(
                query, top_k=top_k, min_score=min_score,
            )
        ]


@dataclass(frozen=True)
class _SeedLexicalEntry:
    """Immutable, tenant-neutral BM25 index for one built-in seed directory."""

    bm25: BM25
    chunks: tuple[Any, ...]
    chunk_keys: tuple[str, ...]
    relpaths: tuple[str, ...]
    text_chars: int
    utf8_bytes: int


@dataclass(frozen=True)
class _OverlayLexicalEntry:
    """Per-tenant overlay chunks and BM25 index for a shared-seed topic."""

    bm25: BM25 | None
    chunks: tuple[Any, ...]
    chunk_keys: tuple[str, ...]
    relpaths: frozenset[str]
    text_chars: int
    utf8_bytes: int


@dataclass(frozen=True)
class SharedOverlayLexicalIndex:
    """Tenant view combining shared seed BM25 (masked) + tenant overlay BM25."""

    seed: _SeedLexicalEntry | None
    overlay: _OverlayLexicalEntry
    excluded_seed_indices: frozenset[int]
    text_chars: int

    def search(
        self,
        query: str,
        top_k: int,
        *,
        min_score: float = SPARSE_MIN_SCORE,
    ) -> list[tuple[int, str, float]]:
        if top_k <= 0:
            return []
        query_tokens = set(lexical_tokens(query))
        if not query_tokens:
            return []

        seed_bm25 = (
            self.seed.bm25
            if self.seed is not None and self.seed.chunks
            else None
        )
        overlay_bm25 = (
            self.overlay.bm25
            if self.overlay.bm25 is not None and self.overlay.chunks
            else None
        )
        seed_len = len(self.seed.chunks) if self.seed is not None else 0
        valid_excluded = (
            frozenset(i for i in self.excluded_seed_indices if 0 <= i < seed_len)
            if seed_bm25 is not None
            else frozenset()
        )
        visible_seed_count = (
            len(seed_bm25.documents) - len(valid_excluded)
            if seed_bm25 is not None
            else 0
        )
        overlay_count = len(overlay_bm25.documents) if overlay_bm25 is not None else 0
        total_n = visible_seed_count + overlay_count
        if total_n <= 0:
            return []

        seed_total_length = (
            sum(seed_bm25.lengths) - sum(seed_bm25.lengths[i] for i in valid_excluded)
            if seed_bm25 is not None
            else 0
        )
        overlay_total_length = (
            sum(overlay_bm25.lengths) if overlay_bm25 is not None else 0
        )
        avg_length = (seed_total_length + overlay_total_length) / max(1, total_n)
        avg_denom = max(1, avg_length)

        idf: dict[str, float] = {}
        for token in query_tokens:
            seed_df = seed_bm25.df.get(token, 0) if seed_bm25 is not None else 0
            if valid_excluded and seed_df:
                excluded_df = sum(
                    1 for i in valid_excluded if token in seed_bm25.documents[i]
                )
                seed_df = max(0, seed_df - excluded_df)
            overlay_df = overlay_bm25.df.get(token, 0) if overlay_bm25 is not None else 0
            combined_df = seed_df + overlay_df
            idf[token] = math.log(
                1 + (total_n - combined_df + 0.5) / (combined_df + 0.5)
            )

        hits: list[tuple[int, str, float]] = []
        if seed_bm25 is not None:
            for index, (document, length) in enumerate(
                zip(seed_bm25.documents, seed_bm25.lengths)
            ):
                if index in valid_excluded:
                    continue
                score = 0.0
                norm = 1.2 * (0.25 + 0.75 * length / avg_denom)
                for token in query_tokens:
                    frequency = document.get(token, 0)
                    if frequency:
                        score += idf[token] * frequency * 2.2 / (frequency + norm)
                if score > 0 and score >= min_score:
                    hits.append((index, self.seed.chunk_keys[index], score))
        if overlay_bm25 is not None:
            for index, (document, length) in enumerate(
                zip(overlay_bm25.documents, overlay_bm25.lengths)
            ):
                score = 0.0
                norm = 1.2 * (0.25 + 0.75 * length / avg_denom)
                for token in query_tokens:
                    frequency = document.get(token, 0)
                    if frequency:
                        score += idf[token] * frequency * 2.2 / (frequency + norm)
                if score > 0 and score >= min_score:
                    hits.append((seed_len + index, self.overlay.chunk_keys[index], score))
        hits.sort(key=lambda item: (-item[2], item[0]))
        return hits[:top_k]


_cache_lock = threading.RLock()
# Legacy / monkeypatched per-tenant LRU: (user_id, topic) -> (expires_at, revision, keys, TopicLexicalIndex, corpus)
_cache: OrderedDict[
    tuple[str, str], tuple[float, str | None, tuple[str, ...], TopicLexicalIndex, list]
] = OrderedDict()
# Shared read-only seed LRU: (dir_name, seed_identity) -> (expires_at, _SeedLexicalEntry)
_seed_cache: OrderedDict[
    tuple[str, str], tuple[float, _SeedLexicalEntry]
] = OrderedDict()
# Per-tenant overlay LRU: (user_id, topic) -> (expires_at, overlay_revision, _OverlayLexicalEntry)
_overlay_cache: OrderedDict[
    tuple[str, str], tuple[float, str, _OverlayLexicalEntry]
] = OrderedDict()
# Cached corpus_limit skips keyed by (user_id, topic, revision) -> (expires_at, max_chunks, max_chars)
_corpus_limit_cache: OrderedDict[
    tuple[str, str, str], tuple[float, int, int]
] = OrderedDict()
_stats: dict[str, int] = {
    "hits": 0,
    "misses": 0,
    "busy_skips": 0,
    "corpus_limit_skips": 0,
}
_build_semaphore = threading.BoundedSemaphore(1)

_EMPTY_OVERLAY = _OverlayLexicalEntry(
    bm25=None,
    chunks=(),
    chunk_keys=(),
    relpaths=frozenset(),
    text_chars=0,
    utf8_bytes=0,
)


def _chunk_key(chunk) -> str:
    node_id = str(getattr(chunk, "node_id", "") or "")
    if node_id:
        return node_id
    return "\0".join(
        (
            str(getattr(chunk, "source_file", "") or ""),
            str(getattr(chunk, "header_path", "") or ""),
            str(getattr(chunk, "content", "") or ""),
        )
    )


def _utf8_bytes(chunks) -> int:
    return sum(
        len(getattr(chunk, "content", "").encode("utf-8", errors="replace"))
        for chunk in chunks
    )


def _load_topic_corpus(topic: str, user_id: str):
    """Load the effective tenant corpus (including any seed/overlay masking)."""
    # Imported lazily to keep this helper independent of indexer initialization.
    from backend.indexer import load_topic_corpus

    return load_topic_corpus(topic, user_id)


_DEFAULT_LOAD_TOPIC_CORPUS = _load_topic_corpus


def _topic_corpus_revision(topic: str, user_id: str) -> str | None:
    """Read the cheap source revision when the indexer exposes it."""
    try:
        from backend.indexer import topic_corpus_revision
    except ImportError:
        return None
    try:
        return topic_corpus_revision(topic, user_id)
    except (OSError, ValueError, KeyError, TypeError):
        return None


_DEFAULT_TOPIC_CORPUS_REVISION = _topic_corpus_revision


def _record_corpus_limit(
    user_id: str, topic: str, revision: str | None,
) -> None:
    if revision is None:
        return
    key = (str(user_id), str(topic), str(revision))
    now = time.monotonic()
    with _cache_lock:
        _corpus_limit_cache[key] = (
            now + BM25_CACHE_TTL_SECONDS,
            MAX_BM25_CHUNKS,
            MAX_BM25_TEXT_CHARS,
        )
        _corpus_limit_cache.move_to_end(key)
        while len(_corpus_limit_cache) > _CORPUS_LIMIT_CACHE_MAX:
            _corpus_limit_cache.popitem(last=False)


def _is_corpus_limit_cached(
    user_id: str, topic: str, revision: str | None, now: float,
) -> bool:
    if revision is None:
        return False
    key = (str(user_id), str(topic), str(revision))
    with _cache_lock:
        entry = _corpus_limit_cache.get(key)
        if entry is None:
            return False
        expires_at, cached_max_chunks, cached_max_chars = entry
        if (
            expires_at > now
            and cached_max_chunks == MAX_BM25_CHUNKS
            and cached_max_chars == MAX_BM25_TEXT_CHARS
        ):
            _corpus_limit_cache.move_to_end(key)
            return True
        _corpus_limit_cache.pop(key, None)
    return False


def _cached_index(
    cache_key: tuple[str, str], revision: str | None, now: float,
) -> tuple[TopicLexicalIndex, list] | None:
    with _cache_lock:
        entry = _cache.get(cache_key)
        if entry is None:
            return None
        expires_at, old_revision, _signature, lexical_index, cached_corpus = entry
        if expires_at > now and revision is not None and revision == old_revision:
            _cache.move_to_end(cache_key)
            return lexical_index, cached_corpus
    return None


def _shared_sources_if_applicable(
    topic: str, user_id: str,
) -> tuple[str, str, Path | None, Path, set[str]] | None:
    """Return (dir_name, seed_identity, seed_dir, overlay_dir, tombstones) for shared users.

    Returns None when tests monkeypatched ``_load_topic_corpus`` /
    ``_topic_corpus_revision`` or when the account is a legacy user.
    """
    if (
        _load_topic_corpus is not _DEFAULT_LOAD_TOPIC_CORPUS
        or _topic_corpus_revision is not _DEFAULT_TOPIC_CORPUS_REVISION
    ):
        return None
    try:
        from backend.indexer import load_topics
        from backend.seed_knowledge import seed_topic_identity, user_topic_sources
    except ImportError:
        return None
    topics = load_topics(user_id)
    info = topics.get(topic)
    if not isinstance(info, dict) or not info.get("dir"):
        return None
    dir_name = str(info["dir"])
    sources = user_topic_sources(user_id, topic, dir_name)
    if sources is None:
        return None
    seed_dir, overlay_dir, tombstones = sources
    seed_id = str(seed_topic_identity(dir_name) or "missing")
    return dir_name, seed_id, seed_dir, overlay_dir, tombstones


def _overlay_revision(overlay_dir: Path) -> tuple[str, bool]:
    """Return (revision_hash, is_empty) for one tenant's overlay directory."""
    from backend.indexer import _shared_source_view, _tree_stat_signature

    with _shared_source_view():
        sig = _tree_stat_signature(overlay_dir, [".md", ".txt", ".py"])
    if not sig:
        return "empty", True
    raw = json.dumps(sig, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24], False


def _load_dir_chunks(source_dir: Path | None) -> tuple[tuple[Any, ...], tuple[str, ...]]:
    if source_dir is None or not source_dir.is_dir():
        return (), ()
    from backend.indexer import (
        _SOURCE_RELPATH_KEY,
        ChunkWithMeta,
        _extract_node_lineage,
        _format_chunk_with_lineage,
        _load_nodes_streaming,
        _shared_source_view,
    )
    from backend.rag_ids import stable_chunk_id

    with _shared_source_view():
        nodes = _load_nodes_streaming(
            source_dir,
            required_exts=[".md", ".txt", ".py"],
            metadata_source_dir=source_dir,
        )
    chunks: list[ChunkWithMeta] = []
    relpaths: list[str] = []
    root_resolved = source_dir.resolve()
    for node in nodes:
        raw_content = node.get_content()
        if not isinstance(raw_content, str) or not raw_content.strip():
            continue
        source_file, header_path = _extract_node_lineage(node)
        formatted = _format_chunk_with_lineage(raw_content, source_file, header_path)
        meta = getattr(node, "metadata", None) or {}
        rel = str(meta.get(_SOURCE_RELPATH_KEY) or "")
        if not rel and meta.get("file_path"):
            try:
                rel = Path(str(meta["file_path"])).resolve().relative_to(root_resolved).as_posix()
            except (OSError, ValueError):
                rel = ""
        chunks.append(
            ChunkWithMeta(
                content=formatted,
                score=0.0,
                source_file=source_file,
                header_path=header_path,
                node_id=stable_chunk_id(raw_content, source_file, header_path),
            )
        )
        relpaths.append(rel)
    return tuple(chunks), tuple(relpaths)


def _get_cached_seed(dir_name: str, seed_id: str, now: float) -> _SeedLexicalEntry | None:
    if seed_id == "missing":
        return None
    key = (dir_name, seed_id)
    with _cache_lock:
        entry = _seed_cache.get(key)
        if entry is None:
            return None
        expires_at, seed_entry = entry
        if expires_at > now:
            _seed_cache.move_to_end(key)
            return seed_entry
        _seed_cache.pop(key, None)
    return None


def _get_cached_overlay(
    user_id: str, topic: str, overlay_rev: str, is_empty: bool, now: float,
) -> _OverlayLexicalEntry | None:
    if is_empty:
        return _EMPTY_OVERLAY
    key = (str(user_id), str(topic))
    with _cache_lock:
        entry = _overlay_cache.get(key)
        if entry is None:
            return None
        expires_at, old_rev, overlay_entry = entry
        if expires_at > now and old_rev == overlay_rev:
            _overlay_cache.move_to_end(key)
            return overlay_entry
        _overlay_cache.pop(key, None)
    return None


def _build_shared_view(
    seed_entry: _SeedLexicalEntry | None,
    overlay_entry: _OverlayLexicalEntry,
    tombstones: set[str],
    user_id: str,
    topic: str,
    revision: str | None,
) -> tuple[SharedOverlayLexicalIndex | None, list, str | None]:
    seed_chunks = seed_entry.chunks if seed_entry is not None else ()
    overlay_chunks = overlay_entry.chunks
    masked_relpaths = set(tombstones) | set(overlay_entry.relpaths)
    if seed_entry is not None and masked_relpaths:
        excluded = frozenset(
            idx
            for idx, rel in enumerate(seed_entry.relpaths)
            if rel and rel in masked_relpaths
        )
    else:
        excluded = frozenset()

    visible_seed_count = len(seed_chunks) - len(excluded)
    total_chunks = visible_seed_count + len(overlay_chunks)
    if total_chunks == 0:
        return None, [], None
    seed_chars = seed_entry.text_chars if seed_entry is not None else 0
    if excluded and seed_entry is not None:
        excluded_chars = sum(len(seed_chunks[idx].content) for idx in excluded)
        visible_seed_chars = max(0, seed_chars - excluded_chars)
    else:
        visible_seed_chars = seed_chars
    total_chars = visible_seed_chars + overlay_entry.text_chars
    corpus = list(seed_chunks) + list(overlay_chunks)
    if (
        total_chunks > MAX_BM25_CHUNKS
        or total_chars > MAX_BM25_TEXT_CHARS
        or overlay_entry.text_chars > BM25_CACHE_MAX_TEXT_CHARS
    ):
        _record_corpus_limit(user_id, topic, revision)
        with _cache_lock:
            _stats["corpus_limit_skips"] += 1
        return None, corpus, "corpus_limit"

    index = SharedOverlayLexicalIndex(
        seed=seed_entry,
        overlay=overlay_entry,
        excluded_seed_indices=excluded,
        text_chars=total_chars,
    )
    return index, corpus, None


def _store_seed_entry(dir_name: str, seed_id: str, seed_entry: _SeedLexicalEntry, now: float) -> None:
    key = (dir_name, seed_id)
    with _cache_lock:
        for stale_key in [k for k in _seed_cache if k[0] == dir_name and k[1] != seed_id]:
            _seed_cache.pop(stale_key, None)
        _seed_cache[key] = (now + BM25_CACHE_TTL_SECONDS, seed_entry)
        _seed_cache.move_to_end(key)
        cached_chars = sum(item[1].text_chars for item in _seed_cache.values())
        while (
            len(_seed_cache) > SEED_BM25_CACHE_MAX_TOPICS
            or cached_chars > SEED_BM25_CACHE_MAX_TEXT_CHARS
        ):
            _old_key, (_exp, old_entry) = _seed_cache.popitem(last=False)
            cached_chars -= old_entry.text_chars


def _store_overlay_entry(
    user_id: str, topic: str, overlay_rev: str, overlay_entry: _OverlayLexicalEntry, now: float,
) -> None:
    key = (str(user_id), str(topic))
    with _cache_lock:
        _overlay_cache[key] = (now + BM25_CACHE_TTL_SECONDS, overlay_rev, overlay_entry)
        _overlay_cache.move_to_end(key)
        _evict_tenant_caches_locked()


def _evict_tenant_caches_locked() -> None:
    cached_chars = (
        sum(item[3].text_chars for item in _cache.values())
        + sum(item[2].text_chars for item in _overlay_cache.values())
    )
    while (
        len(_cache) + len(_overlay_cache) > BM25_CACHE_MAX_TOPICS
        or cached_chars > BM25_CACHE_MAX_TEXT_CHARS
    ):
        # Evict whichever tenant entry was least recently used across both dicts
        if _cache and _overlay_cache:
            legacy_key = next(iter(_cache))
            overlay_key = next(iter(_overlay_cache))
            if _cache[legacy_key][0] <= _overlay_cache[overlay_key][0]:
                _, old_entry = _cache.popitem(last=False)
                cached_chars -= old_entry[3].text_chars
            else:
                _, old_overlay = _overlay_cache.popitem(last=False)
                cached_chars -= old_overlay[2].text_chars
        elif _cache:
            _, old_entry = _cache.popitem(last=False)
            cached_chars -= old_entry[3].text_chars
        elif _overlay_cache:
            _, old_overlay = _overlay_cache.popitem(last=False)
            cached_chars -= old_overlay[2].text_chars
        else:
            break


def _load_shared_topic_lexical_index(
    topic: str,
    user_id: str,
    revision: str | None,
    shared_info: tuple[str, str, Path | None, Path, set[str]],
) -> tuple[SharedOverlayLexicalIndex | None, list, str | None]:
    dir_name, seed_id, seed_dir, overlay_dir, tombstones = shared_info
    now = time.monotonic()
    overlay_rev, overlay_empty = _overlay_revision(overlay_dir)

    seed_entry = _get_cached_seed(dir_name, seed_id, now)
    need_seed = seed_id != "missing" and seed_dir is not None and seed_dir.is_dir() and seed_entry is None
    overlay_entry = _get_cached_overlay(user_id, topic, overlay_rev, overlay_empty, now)
    need_overlay = overlay_entry is None

    if not need_seed and not need_overlay:
        with _cache_lock:
            _stats["hits"] += 1
        return _build_shared_view(seed_entry, overlay_entry or _EMPTY_OVERLAY, tombstones, user_id, topic, revision)

    if not _build_semaphore.acquire(blocking=False):
        with _cache_lock:
            _stats["misses"] += 1
            _stats["busy_skips"] += 1
        return None, [], "index_busy"

    try:
        with _cache_lock:
            _stats["misses"] += 1
        now = time.monotonic()
        if need_seed:
            seed_entry = _get_cached_seed(dir_name, seed_id, now)
            if seed_entry is None and seed_dir is not None and seed_dir.is_dir():
                s_chunks, s_relpaths = _load_dir_chunks(seed_dir)
                s_chars = sum(len(c.content) for c in s_chunks)
                if len(s_chunks) > MAX_BM25_CHUNKS or s_chars > MAX_BM25_TEXT_CHARS:
                    _record_corpus_limit(user_id, topic, revision)
                    with _cache_lock:
                        _stats["corpus_limit_skips"] += 1
                    return None, list(s_chunks), "corpus_limit"
                if s_chunks:
                    s_keys = tuple(_chunk_key(c) for c in s_chunks)
                    seed_entry = _SeedLexicalEntry(
                        bm25=BM25([c.content for c in s_chunks]),
                        chunks=s_chunks,
                        chunk_keys=s_keys,
                        relpaths=s_relpaths,
                        text_chars=s_chars,
                        utf8_bytes=_utf8_bytes(s_chunks),
                    )
                    if s_chars <= SEED_BM25_CACHE_MAX_TEXT_CHARS:
                        _store_seed_entry(dir_name, seed_id, seed_entry, now)

        if need_overlay:
            overlay_entry = _get_cached_overlay(user_id, topic, overlay_rev, overlay_empty, now)
            if overlay_entry is None:
                from backend import indexer

                o_chunks, o_relpaths = _load_dir_chunks(overlay_dir)
                o_chars = sum(len(c.content) for c in o_chunks)
                if len(o_chunks) > MAX_BM25_CHUNKS or o_chars > MAX_BM25_TEXT_CHARS or o_chars > BM25_CACHE_MAX_TEXT_CHARS:
                    _record_corpus_limit(user_id, topic, revision)
                    with _cache_lock:
                        _stats["corpus_limit_skips"] += 1
                    return None, list(o_chunks), "corpus_limit"
                overlay_relpaths = frozenset(
                    indexer._overlay_relpaths(overlay_dir, [".md", ".txt", ".py"])
                ) | frozenset(rel for rel in o_relpaths if rel)
                if o_chunks or overlay_relpaths:
                    o_keys = tuple(_chunk_key(c) for c in o_chunks)
                    overlay_entry = _OverlayLexicalEntry(
                        bm25=BM25([c.content for c in o_chunks]) if o_chunks else None,
                        chunks=o_chunks,
                        chunk_keys=o_keys,
                        relpaths=overlay_relpaths,
                        text_chars=o_chars,
                        utf8_bytes=_utf8_bytes(o_chunks),
                    )
                    _store_overlay_entry(user_id, topic, overlay_rev, overlay_entry, now)
                else:
                    overlay_entry = _EMPTY_OVERLAY

        return _build_shared_view(
            seed_entry, overlay_entry or _EMPTY_OVERLAY, tombstones, user_id, topic, revision,
        )
    finally:
        _build_semaphore.release()


def load_topic_lexical_index(
    topic: str,
    user_id: str,
) -> tuple[TopicLexicalIndex | SharedOverlayLexicalIndex | None, list, str | None]:
    """Return a cached BM25 index, building at most one cold corpus at a time."""
    now = time.monotonic()
    revision = _topic_corpus_revision(topic, user_id)
    if _is_corpus_limit_cached(user_id, topic, revision, now):
        with _cache_lock:
            _stats["corpus_limit_skips"] += 1
        return None, [], "corpus_limit"

    shared_info = _shared_sources_if_applicable(topic, user_id)
    if shared_info is not None:
        return _load_shared_topic_lexical_index(topic, user_id, revision, shared_info)

    cache_key = (str(user_id), str(topic))
    hit = _cached_index(cache_key, revision, now)
    if hit is not None:
        with _cache_lock:
            _stats["hits"] += 1
        return hit[0], hit[1], None
    # Cold corpus parsing/tokenization is CPU- and memory-heavy. On the shared
    # 2C2G host, concurrent cache misses should degrade to dense for the extra
    # topic rather than create a burst of parallel parsing work. Warm hits above
    # never contend for this slot.
    if not _build_semaphore.acquire(blocking=False):
        with _cache_lock:
            _stats["misses"] += 1
            _stats["busy_skips"] += 1
        return None, [], "index_busy"
    try:
        with _cache_lock:
            _stats["misses"] += 1
        return _load_topic_lexical_index(topic, user_id, revision)
    finally:
        _build_semaphore.release()


def _load_topic_lexical_index(
    topic: str,
    user_id: str,
    revision: str | None,
) -> tuple[TopicLexicalIndex | None, list, str | None]:
    """Get a current BM25 index for one legacy/custom (tenant, topic) corpus."""
    cache_key = (str(user_id), str(topic))
    now = time.monotonic()
    # Another request may have built this entry while we waited for the slot.
    hit = _cached_index(cache_key, revision, now)
    if hit is not None:
        return hit[0], hit[1], None

    corpus = _load_topic_corpus(topic, user_id)
    if not corpus:
        with _cache_lock:
            _cache.pop(cache_key, None)
        return None, [], None

    valid_chunks = [
        chunk
        for chunk in corpus
        if isinstance(getattr(chunk, "content", None), str) and chunk.content.strip()
    ]
    text_chars = sum(len(chunk.content) for chunk in valid_chunks)
    if (
        len(valid_chunks) > MAX_BM25_CHUNKS
        or text_chars > MAX_BM25_TEXT_CHARS
        or text_chars > BM25_CACHE_MAX_TEXT_CHARS
    ):
        _record_corpus_limit(user_id, topic, revision)
        with _cache_lock:
            _stats["corpus_limit_skips"] += 1
        return None, valid_chunks, "corpus_limit"

    keys = tuple(_chunk_key(chunk) for chunk in valid_chunks)
    with _cache_lock:
        entry = _cache.get(cache_key)
        if entry is not None:
            expires_at, _old_revision, signature, lexical_index, cached_corpus = entry
            if expires_at > now and signature == keys:
                _cache.move_to_end(cache_key)
                return lexical_index, cached_corpus, None
            _cache.pop(cache_key, None)

    if not valid_chunks:
        return None, [], None

    lexical_index = TopicLexicalIndex(
        bm25=BM25([chunk.content for chunk in valid_chunks]),
        chunk_keys=keys,
        text_chars=text_chars,
        utf8_bytes=_utf8_bytes(valid_chunks),
    )
    with _cache_lock:
        _cache[cache_key] = (
            now + BM25_CACHE_TTL_SECONDS,
            revision,
            keys,
            lexical_index,
            valid_chunks,
        )
        _cache.move_to_end(cache_key)
        _evict_tenant_caches_locked()
    return lexical_index, valid_chunks, None


def search_topic_queries(
    lexical_index: TopicLexicalIndex | SharedOverlayLexicalIndex,
    queries: list[str],
    top_k: int,
    *,
    min_score: float = SPARSE_MIN_SCORE,
) -> dict[str, list[tuple[int, str, float]]]:
    """Run a bounded topic's CPU BM25 scoring outside the asyncio event loop."""
    if top_k <= 0:
        return {query: [] for query in dict.fromkeys(queries)}
    if isinstance(lexical_index, (TopicLexicalIndex, SharedOverlayLexicalIndex)):
        return {
            query: lexical_index.search(query, top_k, min_score=min_score)
            for query in dict.fromkeys(queries)
        }
    return {
        query: lexical_index.search(query, top_k) for query in dict.fromkeys(queries)
    }


def get_lexical_cache_stats() -> dict[str, int]:
    """Snapshot BM25 cache occupancy, estimated memory, and hit/skip counters."""
    with _cache_lock:
        legacy_chars = sum(item[3].text_chars for item in _cache.values())
        legacy_bytes = sum(item[3].utf8_bytes for item in _cache.values())
        overlay_chars = sum(item[2].text_chars for item in _overlay_cache.values())
        overlay_bytes = sum(item[2].utf8_bytes for item in _overlay_cache.values())
        seed_chars = sum(item[1].text_chars for item in _seed_cache.values())
        seed_bytes = sum(item[1].utf8_bytes for item in _seed_cache.values())
        total_chars = legacy_chars + overlay_chars + seed_chars
        total_utf8 = legacy_bytes + overlay_bytes + seed_bytes
        return {
            "entries": len(_cache) + len(_overlay_cache),
            "seed_entries": len(_seed_cache),
            "total_chars": total_chars,
            "estimated_bytes": round(total_chars * _BYTES_PER_CHAR_ESTIMATE) + total_utf8,
            "hits": _stats["hits"],
            "misses": _stats["misses"],
            "busy_skips": _stats["busy_skips"],
            "corpus_limit_skips": _stats["corpus_limit_skips"],
        }


def clear_topic_lexical_cache(
    user_id: str | None = None, topic: str | None = None, *, reset_stats: bool = False,
) -> None:
    """Clear all cached corpora, or only a tenant/topic entry (used by tests/ops)."""
    with _cache_lock:
        if reset_stats:
            for k in _stats:
                _stats[k] = 0
        if user_id is None:
            _cache.clear()
            _seed_cache.clear()
            _overlay_cache.clear()
            _corpus_limit_cache.clear()
            return
        uid = str(user_id)
        if topic is not None:
            t = str(topic)
            _cache.pop((uid, t), None)
            _overlay_cache.pop((uid, t), None)
            for key in [k for k in _corpus_limit_cache if k[0] == uid and k[1] == t]:
                _corpus_limit_cache.pop(key, None)
            return
        for key in [k for k in _cache if k[0] == uid]:
            _cache.pop(key, None)
        for key in [k for k in _overlay_cache if k[0] == uid]:
            _overlay_cache.pop(key, None)
        for key in [k for k in _corpus_limit_cache if k[0] == uid]:
            _corpus_limit_cache.pop(key, None)
