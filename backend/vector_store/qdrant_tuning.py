"""Qdrant low-memory collection profile.

By default Qdrant keeps both the raw vectors and the HNSW graph in RAM. That is
the right default on a database host; on a 2 GB box that also runs the FastAPI
app, an embedding pipeline and Redis, it is the single largest avoidable
allocation — and nothing in this project ever passed collection parameters, so
every collection was created with those RAM-resident defaults.

The profile applied here is Qdrant's documented low-memory recipe:

  ``on_disk=True``                     raw float32 vectors are mmap'd, not heap
  ``hnsw_config.on_disk=True``          the graph links live on disk too
  ``ScalarQuantization(int8, always_ram=True)``
                                        a 4×-smaller quantized copy stays in RAM
                                        and answers the search; matches are then
                                        rescored against the on-disk originals

Net effect at this project's scale (thousands to tens of thousands of vectors):
RAM per collection drops to roughly a quarter of the raw vector size, and the
added latency is a disk read on rescore — invisible next to an LLM turn.

Both vector backends route through here so the memory profile cannot drift
between the memory store (single multi-tenant collection) and the knowledge base
(one collection per ``(user, topic)``).
"""
from __future__ import annotations

import logging

from qdrant_client.models import (
    Distance,
    HnswConfigDiff,
    ScalarQuantization,
    ScalarQuantizationConfig,
    ScalarType,
    VectorParams,
    VectorParamsDiff,
)

from backend.config import settings

logger = logging.getLogger("uvicorn")

# quantile=0.99 clips the extreme 1% of each dimension's range before mapping to
# int8, so a single outlier component cannot compress the useful range of every
# other value. always_ram keeps the quantized copy resident — that is the whole
# point: search touches RAM, only rescoring touches disk.
_QUANTILE = 0.99

# Qdrant addresses the default (unnamed) vector as the empty-string key in the
# per-vector maps used by update_collection.
_UNNAMED_VECTOR_KEY = ""


def low_memory_enabled() -> bool:
    return bool(getattr(settings, "qdrant_low_memory", True))


def scalar_quantization() -> ScalarQuantization:
    return ScalarQuantization(
        scalar=ScalarQuantizationConfig(
            type=ScalarType.INT8, quantile=_QUANTILE, always_ram=True,
        )
    )


def vector_params(dim: int, *, distance: Distance = Distance.COSINE) -> VectorParams:
    """``VectorParams`` for a new collection, memory profile applied if enabled.

    Passed to ``create_collection`` directly by the memory store, and handed to
    LlamaIndex's Qdrant adapter as ``dense_config`` for knowledge-base
    collections (the adapter uses it verbatim when it creates a collection, and
    ignores it for one that already exists).
    """
    if not low_memory_enabled():
        return VectorParams(size=dim, distance=distance)
    return VectorParams(
        size=dim,
        distance=distance,
        on_disk=True,
        hnsw_config=HnswConfigDiff(on_disk=True),
        quantization_config=scalar_quantization(),
    )


def _vector_config_of(info) -> object | None:
    """The single unnamed ``VectorParams`` of a collection, or None if named."""
    try:
        vectors = info.config.params.vectors
    except AttributeError:
        return None
    if vectors is None:
        return None
    if hasattr(vectors, "on_disk") or hasattr(vectors, "size"):
        return vectors
    if isinstance(vectors, dict) and vectors:
        return next(iter(vectors.values()))
    return None


def describe_collection(client, name: str) -> dict:
    """Memory-profile summary of one collection, for the diagnostics endpoint."""
    out: dict = {"name": name}
    try:
        info = client.get_collection(name)
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    out["points"] = getattr(info, "points_count", None)
    vector_config = _vector_config_of(info)
    if vector_config is not None:
        out["dim"] = getattr(vector_config, "size", None)
        out["vectors_on_disk"] = bool(getattr(vector_config, "on_disk", False))
        vector_hnsw = getattr(vector_config, "hnsw_config", None)
        out["quantized"] = getattr(vector_config, "quantization_config", None) is not None
    else:
        vector_hnsw = None

    # on_disk / quantization can be set per-vector or collection-wide; either
    # placement is effective, so report the OR of both.
    collection_hnsw = getattr(getattr(info, "config", None), "hnsw_config", None)
    out["hnsw_on_disk"] = bool(
        getattr(vector_hnsw, "on_disk", False) or getattr(collection_hnsw, "on_disk", False)
    )
    if not out.get("quantized"):
        out["quantized"] = (
            getattr(getattr(info, "config", None), "quantization_config", None) is not None
        )

    out["low_memory"] = bool(
        out.get("vectors_on_disk") and out.get("quantized") and out.get("hnsw_on_disk")
    )
    return out


def apply_low_memory(client, name: str) -> dict:
    """Retrofit the profile onto an existing collection via ``update_collection``.

    Never called automatically: Qdrant re-optimizes the affected segments in the
    background, which costs CPU that a 2-core box would rather not spend
    unannounced during boot. Exposed as an explicit admin action so the operator
    picks the moment.
    """
    before = describe_collection(client, name)
    if "error" in before:
        return {"name": name, "ok": False, "error": before["error"]}
    if before.get("low_memory"):
        return {"name": name, "ok": True, "changed": False, "reason": "already_optimized"}
    try:
        client.update_collection(
            collection_name=name,
            vectors_config={_UNNAMED_VECTOR_KEY: VectorParamsDiff(on_disk=True)},
            hnsw_config=HnswConfigDiff(on_disk=True),
            quantization_config=scalar_quantization(),
        )
    except Exception as exc:
        logger.warning("Could not apply low-memory profile to '%s': %s", name, exc)
        return {"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    logger.info("Applied Qdrant low-memory profile to '%s'", name)
    return {
        "name": name,
        "ok": True,
        "changed": True,
        "before": before,
        "after": describe_collection(client, name),
    }
