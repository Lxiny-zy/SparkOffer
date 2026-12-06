"""Stable cache identity for assembled knowledge, distinct from vector indices."""
import hashlib
import json

from backend.ai_config import RETRIEVAL_PRESETS, get_effective, get_retrieval_setting
from backend.config import settings
from backend.eval.lexical import LEXICAL_TOKENIZER_VERSION


def retrieval_identity(user_id: str, topics: list[str]) -> str:
    from backend.channel_manager import get_all_channels
    from backend.indexer import (
        _embedding_fingerprint,
        topic_context_revision,
        topic_corpus_revision,
    )
    rerankers = [
        {key: channel.get(key) for key in ("id", "api_base", "model", "api_model", "priority")}
        for channel in get_all_channels("reranker") if channel.get("enabled", True)
    ]
    if not rerankers:
        rerankers = [{key: get_effective("reranker", key) for key in ("api_base", "api_model")}]
    sorted_topics = sorted(set(topics))
    payload = {
        "schema": 3,
        "knowledge": {topic: topic_context_revision(topic, user_id) for topic in sorted_topics},
        "corpus": {topic: topic_corpus_revision(topic, user_id) for topic in sorted_topics},
        "retrieval": {key: get_retrieval_setting(key) for key in RETRIEVAL_PRESETS["balanced"]},
        "lexical_tokenizer_version": LEXICAL_TOKENIZER_VERSION,
        "embedding": _embedding_fingerprint(),
        "rerankers": rerankers,
        "vector_backend": settings.vector_backend_mode(),
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]


def jd_identity(jd_text: str) -> str:
    return hashlib.sha256(jd_text.strip().encode("utf-8")).hexdigest()
