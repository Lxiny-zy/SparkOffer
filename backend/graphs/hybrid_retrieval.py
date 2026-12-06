"""Bounded, tenant-scoped BM25 candidate retrieval for the production RAG path."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

from backend.eval.lexical import BM25

# A corpus larger than these bounds falls back to dense retrieval rather than
# risking unbounded transient or resident memory on the shared 2C2G deployment.
MAX_BM25_CHUNKS = 20_000
MAX_BM25_TEXT_CHARS = 2_000_000
BM25_CACHE_MAX_TOPICS = 4
BM25_CACHE_MAX_TEXT_CHARS = 2_000_000
BM25_CACHE_TTL_SECONDS = 15 * 60


@dataclass(frozen=True)
class TopicLexicalIndex:
    """One topic's term index and the chunk identities matching BM25 positions."""

    bm25: BM25
    chunk_keys: tuple[str, ...]
    text_chars: int

    def search(self, query: str, top_k: int) -> list[tuple[int, str, float]]:
        return [
            (index, self.chunk_keys[index], score)
            for index, score in self.bm25.search(query, top_k=top_k)
        ]


_cache_lock = threading.RLock()
_cache: OrderedDict[
    tuple[str, str], tuple[float, str | None, tuple[str, ...], TopicLexicalIndex, list]
] = OrderedDict()
_build_semaphore = threading.BoundedSemaphore(1)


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


def _load_topic_corpus(topic: str, user_id: str):
    """Load the effective tenant corpus (including any seed/overlay masking)."""
    # Imported lazily to keep this helper independent of indexer initialization.
    from backend.indexer import load_topic_corpus

    return load_topic_corpus(topic, user_id)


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


def load_topic_lexical_index(
    topic: str,
    user_id: str,
) -> tuple[TopicLexicalIndex | None, list, str | None]:
    """Return a cached BM25 index, building at most one cold corpus at a time."""
    cache_key = (str(user_id), str(topic))
    revision = _topic_corpus_revision(topic, user_id)
    hit = _cached_index(cache_key, revision, time.monotonic())
    if hit is not None:
        return hit[0], hit[1], None
    # Cold corpus parsing/tokenization is CPU- and memory-heavy. On the shared
    # 2C2G host, concurrent cache misses should degrade to dense for the extra
    # topic rather than create a burst of parallel parsing work. Warm hits above
    # never contend for this slot.
    if not _build_semaphore.acquire(blocking=False):
        return None, [], "index_busy"
    try:
        return _load_topic_lexical_index(topic, user_id, revision)
    finally:
        _build_semaphore.release()


def _load_topic_lexical_index(
    topic: str,
    user_id: str,
    revision: str | None,
) -> tuple[TopicLexicalIndex | None, list, str | None]:
    """Get a current BM25 index for exactly one (tenant, topic) corpus.

    The indexer owns effective-corpus resolution. Stable chunk IDs include the
    source and text, so a changed/removed/added chunk changes this signature.
    The LRU is tenant-scoped and bounded; no cross-account lexical index can be
    returned even when two accounts currently share identical seed documents.
    """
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
        cached_chars = sum(item[3].text_chars for item in _cache.values())
        while (
            len(_cache) > BM25_CACHE_MAX_TOPICS
            or cached_chars > BM25_CACHE_MAX_TEXT_CHARS
        ):
            _old_key, old_entry = _cache.popitem(last=False)
            cached_chars -= old_entry[3].text_chars
    return lexical_index, valid_chunks, None


def search_topic_queries(
    lexical_index: TopicLexicalIndex,
    queries: list[str],
    top_k: int,
) -> dict[str, list[tuple[int, str, float]]]:
    """Run a bounded topic's CPU BM25 scoring outside the asyncio event loop."""
    return {
        query: lexical_index.search(query, top_k) for query in dict.fromkeys(queries)
    }


def clear_topic_lexical_cache(
    user_id: str | None = None, topic: str | None = None
) -> None:
    """Clear all cached corpora, or only a tenant/topic entry (used by tests/ops)."""
    with _cache_lock:
        if user_id is None:
            _cache.clear()
            return
        if topic is not None:
            _cache.pop((str(user_id), str(topic)), None)
            return
        for key in [key for key in _cache if key[0] == str(user_id)]:
            _cache.pop(key, None)
