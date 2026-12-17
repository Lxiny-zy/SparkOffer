"""Owner-only diagnostics — the backend half of "debug it from the frontend".

Three endpoints, three different questions:

  ``GET /api/diagnostics/summary``  Is the system healthy *right now*?
      Aggregates state this codebase already collects but never exposed: channel
      cooldowns, both circuit breakers, embedding queue depth, cache hit rate,
      index cache occupancy, Qdrant collection memory profile, database + disk
      sizes, and the last maintenance pass.

  ``GET /api/diagnostics/errors``   Why did *that* request fail?
      The recent-errors ring buffer, filterable by ``request_id`` — the id the
      frontend shows on its error card. This is what removes the
      `ssh` + `docker logs | grep` loop.

  ``GET /api/diagnostics/rebuilds`` Which knowledge indices still owe work?
      The durable rebuild ledger, including rows parked as ``failed`` with the
      error that parked them.

Plus two explicit maintenance actions (VACUUM, Qdrant retrofit) that are
deliberately manual because both cost real I/O or CPU on a small box.

Everything here is gated by ``require_owner``: it exposes internal topology and
error text, which is not user-facing data.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel

from backend.auth import require_owner
from backend.config import settings
from backend.utils import request_context
from backend.utils.error_store import get_error_store

logger = logging.getLogger("uvicorn")

router = APIRouter(prefix="/api/diagnostics", tags=["diagnostics"])

_STARTED_AT = time.time()


def _redact_diag_error(exc: BaseException) -> str:
    """Redact API keys, bearer tokens, and URL credentials from diagnostics logs."""
    from backend.utils.safe_logging import redact_secrets

    text = str(exc)
    try:
        from backend.ai_config import get_effective
        from backend.channel_manager import get_all_channels
        from backend.llm_provider import _redact_channel_error

        for section in ("embedding", "llm", "reranker"):
            for ch in get_all_channels(section):
                text = _redact_channel_error(text, ch)
            env_key = get_effective(section, "api_key")
            if env_key:
                text = text.replace(str(env_key), "[redacted]")
        text = _redact_channel_error(text)
    except Exception:
        pass
    return redact_secrets(text)[:400]


def _process_memory() -> dict:
    """Resident set size, read from /proc — no psutil dependency.

    Adding a dependency for one number would be poor value on a box this size,
    and /proc is exactly where psutil would read it from anyway. Returns an empty
    dict off Linux (local Windows development), where the field is simply absent.
    """
    try:
        with open("/proc/self/statm", "r", encoding="ascii") as handle:
            fields = handle.read().split()
        page_size = os.sysconf("SC_PAGE_SIZE")
        rss_bytes = int(fields[1]) * page_size
    except (OSError, ValueError, IndexError, AttributeError):
        return {}
    out = {"rss_bytes": rss_bytes, "rss_mb": round(rss_bytes / 1024 / 1024, 1)}

    # cgroup v2 then v1: inside a container this is the limit that actually gets
    # enforced, which is the number worth comparing RSS against.
    for limit_path in (
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
    ):
        try:
            with open(limit_path, "r", encoding="ascii") as handle:
                raw = handle.read().strip()
            if raw and raw != "max":
                limit = int(raw)
                # cgroup v1 reports an absurd sentinel when unlimited.
                if 0 < limit < (1 << 62):
                    out["limit_bytes"] = limit
                    out["limit_mb"] = round(limit / 1024 / 1024, 1)
                    out["used_pct"] = round(rss_bytes / limit * 100, 1)
            break
        except (OSError, ValueError):
            continue
    return out


def _disk_usage() -> dict:
    try:
        usage = shutil.disk_usage(settings.base_dir / "data")
    except OSError as exc:
        return {"error": str(exc)}
    return {
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "free_mb": round(usage.free / 1024 / 1024, 1),
        "used_pct": round(usage.used / usage.total * 100, 1) if usage.total else None,
    }


def _channel_health() -> dict:
    """Per-section channel state. ``get_health`` is a pure read (it deliberately
    avoids ``is_available()``, which would revive a cooled-down channel), so it is
    safe to poll from a dashboard."""
    from backend.channel_manager import get_health

    now = time.time()
    out: dict = {}
    for section in ("llm", "embedding", "reranker"):
        try:
            entries = get_health(section)
        except Exception as exc:
            out[section] = {"error": str(exc)}
            continue
        out[section] = {
            "total": len(entries),
            "unhealthy": sum(1 for e in entries if not e.get("healthy", True)),
            # Compare against the clock, not just presence: get_health keeps
            # `cooldown_until` populated after the window has elapsed (the channel
            # is only revived lazily by is_available), so counting non-null values
            # reported a recovered channel as still cooling.
            "cooling_down": sum(1 for e in entries if (e.get("cooldown_until") or 0) > now),
            "channels": entries,
        }
    return out


def _breakers() -> dict:
    from backend.embedding_tasks import get_circuit_breaker, get_queue_circuit_breaker

    out: dict = {}
    for label, getter in (
        ("embedding", get_circuit_breaker),
        ("queue", get_queue_circuit_breaker),
    ):
        try:
            breaker = getter()
            state = getattr(breaker, "_state", None)
            out[label] = {
                "state": getattr(state, "value", str(state)),
                "failure_count": getattr(breaker, "_failure_count", None),
                "threshold": getattr(breaker, "failure_threshold", None),
            }
        except Exception as exc:
            out[label] = {"error": str(exc)}
    return out


def _index_cache() -> dict:
    from backend import indexer

    try:
        with indexer._index_cache_lock:
            entries = list(indexer._index_cache.keys())
        return {"cached": len(entries), "keys": [str(k) for k in entries[:50]]}
    except Exception as exc:
        return {"error": str(exc)}


def _qdrant_state() -> dict:
    """Collection inventory plus whether each one carries the low-memory profile.

    The profile only applies to collections created after it was introduced, so
    "which of mine are still RAM-resident" is the actionable question — hence the
    per-collection flag rather than a single global boolean.
    """
    backend_mode = settings.vector_backend_mode()
    out: dict = {"backend": backend_mode, "low_memory_configured": settings.qdrant_low_memory}
    if backend_mode != "qdrant":
        return out

    from backend.indexer import _get_qdrant_client
    from backend.vector_store.qdrant_tuning import describe_collection

    try:
        client = _get_qdrant_client()
        names = [c.name for c in client.get_collections().collections]
    except Exception as exc:
        out["reachable"] = False
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    out["reachable"] = True
    collections = []
    for name in sorted(names):
        try:
            collections.append(describe_collection(client, name))
        except Exception as exc:
            collections.append({"name": name, "error": str(exc)})
    out["collections"] = collections
    out["needs_optimization"] = [
        c["name"] for c in collections if c.get("low_memory") is False
    ]
    return out


def _shared_seed_dirs() -> dict[str, str]:
    """Return {topic_dir_name: topic_dir_name} for seed knowledge directories."""
    knowledge_root = settings.base_dir / "data" / "knowledge"
    dirs: dict[str, str] = {}
    topics_file = settings.base_dir / "data" / "topics.json"
    if topics_file.is_file():
        try:
            raw = json.loads(topics_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key, info in raw.items():
                    if isinstance(info, dict) and isinstance(info.get("dir"), str):
                        d = info["dir"].strip()
                        if d and (knowledge_root / d).is_dir():
                            dirs[key] = d
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
    if knowledge_root.is_dir():
        for child in sorted(knowledge_root.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                dirs.setdefault(child.name, child.name)
    return dirs


def _shared_seed_state() -> dict:
    """Shared-seed user counts, kb_seed_* collection points, and corpus cache bytes."""
    from backend import indexer as _indexer
    from backend.indexer import (
        _CORPUS_CACHE_LOCK,
        _get_qdrant_client,
        _shared_seed_collection_prefix,
    )
    from backend.seed_knowledge import is_shared_seed_user

    shared_users = 0
    legacy_users = 0
    users_root = settings.base_dir / "data" / "users"
    if users_root.is_dir():
        for user_dir in sorted(users_root.iterdir()):
            if not user_dir.is_dir() or user_dir.name.startswith("."):
                continue
            try:
                if is_shared_seed_user(user_dir.name):
                    shared_users += 1
                else:
                    legacy_users += 1
            except (OSError, ValueError, json.JSONDecodeError):
                legacy_users += 1

    corpus_cache_bytes = 0
    try:
        with _CORPUS_CACHE_LOCK:
            corpus_cache_bytes = int(getattr(_indexer, "_CORPUS_CACHE_BYTES", 0) or 0)
    except (TypeError, ValueError, RuntimeError):
        corpus_cache_bytes = 0

    collections: list[dict] = []
    if settings.vector_backend_mode() == "qdrant":
        dir_names = sorted(set(_shared_seed_dirs().values()))
        prefix_to_dir = {
            _shared_seed_collection_prefix(d): d for d in dir_names
        }
        client = _get_qdrant_client()
        names = sorted(
            c.name for c in client.get_collections().collections
            if c.name.startswith("kb_seed_")
        )
        for name in names:
            topic_dir = ""
            for prefix, d in prefix_to_dir.items():
                if name.startswith(prefix):
                    topic_dir = d
                    break
            points = 0
            try:
                info = client.get_collection(name)
                points = int(getattr(info, "points_count", 0) or 0)
            except Exception as exc:
                logger.warning(
                    "Shared seed collection inspect failed for %s (%s): %s",
                    name,
                    type(exc).__name__,
                    _redact_diag_error(exc),
                )
                points = 0
            collections.append({
                "name": name,
                "topic_dir": topic_dir,
                "points": points,
            })

    return {
        "shared_users": shared_users,
        "legacy_users": legacy_users,
        "collections": collections,
        "corpus_cache_bytes": corpus_cache_bytes,
    }


def _lexical_cache_state() -> dict:
    from backend.graphs.hybrid_retrieval import get_lexical_cache_stats

    return get_lexical_cache_stats()


def _embedding_runtime_state() -> dict:
    from backend.ai_config import get_effective
    from backend.ai_runtime import embedding_admission
    from backend.llm_provider import _EMBED_BATCH_SIZE, _EMBED_NUM_WORKERS

    emb_backend = get_effective("embedding", "backend") or settings.embedding_backend_mode()
    effective_workers = min(
        max(1, _EMBED_NUM_WORKERS),
        max(1, settings.embedding_background_concurrency),
        max(1, settings.embedding_channel_concurrency),
        max(1, settings.embedding_user_concurrency),
        max(1, settings.embedding_concurrency - 1),
    )
    if emb_backend != "api":
        effective_workers = 1

    with embedding_admission.lock:
        active = int(embedding_admission.active)
        background_active = int(embedding_admission.background_active)
        waiters = int(embedding_admission.waiters)

    try:
        from backend.storage.index_build_logs import list_recent_index_builds

        recent_builds = list_recent_index_builds(limit=20)
    except ImportError:
        recent_builds = []

    return {
        "concurrency": int(settings.embedding_concurrency),
        "background_concurrency": int(settings.embedding_background_concurrency),
        "channel_concurrency": int(settings.embedding_channel_concurrency),
        "user_concurrency": int(settings.embedding_user_concurrency),
        "embed_num_workers": int(_EMBED_NUM_WORKERS),
        "embed_batch_size": int(_EMBED_BATCH_SIZE),
        "effective_index_workers": int(effective_workers),
        "active": active,
        "background_active": background_active,
        "waiters": waiters,
        "recent_builds": recent_builds,
    }


def _memory_sync_outbox_state() -> dict:
    from backend.storage import memory_sync_outbox

    stats = memory_sync_outbox.summary()
    return {
        **stats,
        "recent": memory_sync_outbox.list_pending(include_failed=True, limit=20),
    }


def _assistant_context_loads_state() -> dict:
    from backend.storage import assistant_turns

    summarizer = getattr(assistant_turns, "summarize_context_loads", None)
    if not callable(summarizer):
        return {"available": False}
    result = summarizer()
    if isinstance(result, dict):
        return {"available": True, **result}
    return {"available": True, "data": result}


@router.get("/summary")
def diagnostics_summary(_owner: str = Depends(require_owner)):
    """One aggregated snapshot. Every section is independently fault-isolated so a
    single broken subsystem still lets the page render the rest."""
    from backend.embedding_tasks import get_task_queue
    from backend.redis_cache import get_cache
    from backend.storage import llm_usage_store, llm_attempts, maintenance, rebuild_queue

    sections: dict = {}

    def _collect(name: str, producer):
        try:
            sections[name] = producer()
        except Exception as exc:
            safe_err = _redact_diag_error(exc)
            logger.warning("Diagnostics section %s failed: %s", name, safe_err)
            sections[name] = {"error": f"{type(exc).__name__}: {safe_err}"}

    _collect("process", lambda: {
        "git_sha": os.getenv("APP_GIT_SHA", "unknown"),
        "app_env": settings.app_env,
        "started_at": _STARTED_AT,
        "uptime_seconds": round(time.time() - _STARTED_AT, 1),
        "log_format": settings.log_format or ("text" if settings.is_development() else "json"),
        "memory": _process_memory(),
    })
    _collect("disk", _disk_usage)
    _collect("database", maintenance.database_sizes)
    _collect("maintenance", lambda: {
        "interval_hours": settings.maintenance_interval_hours,
        "resume_checkpoint_compaction_days": {
            "completed": settings.checkpoint_completed_after_days,
            "idle": settings.checkpoint_idle_after_days,
        },
        "retention_days": {
            "rag_metrics": settings.retention_days_rag_metrics,
            "llm_usage": settings.retention_days_llm_usage,
            "audit_logs": settings.retention_days_audit_logs,
            "idempotency": settings.retention_days_idempotency,
        },
        "last_run": maintenance.get_last_report(),
    })
    _collect("channels", _channel_health)
    _collect("circuit_breakers", _breakers)
    _collect("embedding_queue", lambda: get_task_queue().get_stats())
    _collect("cache", lambda: get_cache().health())
    _collect("index_cache", _index_cache)
    _collect("vector_store", _qdrant_state)
    _collect("llm_usage", lambda: llm_usage_store.summary(window_hours=24))
    _collect("llm_attempts", lambda: llm_attempts.summary(window_hours=24))
    def runtime_status():
        from backend.ai_runtime import admission, embedding_admission
        from backend.training_runs import _tasks
        with admission.lock:
            status = {"active_model_calls": admission.active, "queued_model_calls": admission.waiters,
                    "model_limit": settings.llm_concurrency, "channel_limit": settings.llm_channel_concurrency,
                    "user_limit": settings.llm_user_concurrency, "training_tasks": len(_tasks)}
        with embedding_admission.lock:
            status["embedding"] = {"active": embedding_admission.active, "background_active": embedding_admission.background_active,
                                   "queued": embedding_admission.waiters, "limit": settings.embedding_concurrency,
                                   "channel_limit": settings.embedding_channel_concurrency,
                                   "background_limit": min(settings.embedding_background_concurrency, max(1, settings.embedding_concurrency - 1))}
        return status
    _collect("ai_runtime", runtime_status)
    _collect("shared_seed", _shared_seed_state)
    _collect("lexical_cache", _lexical_cache_state)
    _collect("embedding_runtime", _embedding_runtime_state)
    _collect("rebuilds", rebuild_queue.stats)
    _collect("memory_sync_outbox", _memory_sync_outbox_state)
    _collect("assistant_context_loads", _assistant_context_loads_state)
    _collect("errors", lambda: get_error_store().stats())
    return sections


_rebuild_shared_seed_lock = threading.Lock()
_rebuild_shared_seed_running = False


class RebuildSharedSeedRequest(BaseModel):
    topic: str | None = None


def _run_rebuild_shared_seed(topics: list[str], origin_request_id: str) -> None:
    global _rebuild_shared_seed_running
    from backend import indexer

    tokens = request_context.bind(
        request_id=origin_request_id or request_context.new_request_id(),
        route="",
        stage="bg:rebuild_shared_seed",
    )
    try:
        builder = getattr(indexer, "build_shared_seed_topic_index", None)
        for dir_name in topics:
            try:
                if callable(builder):
                    builder(dir_name, force=True)
                else:
                    logger.warning(
                        "Shared seed rebuild skipped for %s: build_shared_seed_topic_index unavailable",
                        dir_name,
                    )
            except Exception as exc:
                logger.warning(
                    "Shared seed rebuild failed for %s (%s): %s",
                    dir_name,
                    type(exc).__name__,
                    _redact_diag_error(exc),
                )
    finally:
        with _rebuild_shared_seed_lock:
            _rebuild_shared_seed_running = False
        request_context.unbind(tokens)


@router.post("/rebuild-shared-seed")
def diagnostics_rebuild_shared_seed(
    req: RebuildSharedSeedRequest,
    background_tasks: BackgroundTasks,
    _owner: str = Depends(require_owner),
):
    """Schedule forced rebuilds for one or all built-in shared-seed topic indices."""
    global _rebuild_shared_seed_running
    seed_map = _shared_seed_dirs()
    if req.topic is not None and req.topic.strip():
        requested = req.topic.strip()
        if requested in seed_map:
            target_dirs = [seed_map[requested]]
        elif requested in seed_map.values():
            target_dirs = [requested]
        else:
            raise HTTPException(400, f"Unknown shared seed topic: {requested}")
    else:
        target_dirs = sorted(set(seed_map.values()))

    with _rebuild_shared_seed_lock:
        if _rebuild_shared_seed_running:
            raise HTTPException(409, "Shared seed rebuild is already running")
        _rebuild_shared_seed_running = True

    origin_request_id = request_context.get_request_id()
    try:
        background_tasks.add_task(_run_rebuild_shared_seed, target_dirs, origin_request_id)
    except Exception:
        with _rebuild_shared_seed_lock:
            _rebuild_shared_seed_running = False
        raise
    return {"status": "scheduled", "topics": target_dirs}


@router.get("/llm-attempts")
def model_attempts(run_id: str | None = Query(default=None, max_length=64),
                   limit: int = Query(default=30, ge=1, le=100), _owner: str = Depends(require_owner)):
    from backend.storage.llm_attempts import recent
    return {"items": recent(run_id, limit)}


@router.get("/errors")
def diagnostics_errors(
    request_id: str | None = Query(default=None, max_length=64),
    level: str | None = Query(default=None, max_length=16),
    route: str | None = Query(default=None, max_length=200),
    since_minutes: int | None = Query(default=None, ge=1, le=10080),
    limit: int = Query(default=50, ge=1, le=200),
    _owner: str = Depends(require_owner),
):
    """Recent captured failures, newest first.

    Passing the ``request_id`` from a frontend error card returns exactly that
    request's backend stack — the whole point of the correlation plumbing.
    """
    store = get_error_store()
    return {
        "items": store.list(
            limit=limit,
            request_id=request_id or None,
            level=level or None,
            route=route or None,
            since_seconds=since_minutes * 60 if since_minutes else None,
        ),
        "stats": store.stats(),
    }


@router.delete("/errors")
def diagnostics_clear_errors(_owner: str = Depends(require_owner)):
    """Reset the ring buffer — useful before reproducing a bug deliberately."""
    return {"cleared": get_error_store().clear()}


@router.get("/rebuilds")
def diagnostics_rebuilds(
    status: str | None = Query(default=None, pattern="^(pending|failed)$"),
    limit: int = Query(default=100, ge=1, le=500),
    _owner: str = Depends(require_owner),
):
    """Knowledge indices that still owe a rebuild, plus ones parked as failed."""
    from backend.storage import rebuild_queue

    return {
        "items": rebuild_queue.list_pending(status=status, limit=limit),
        "stats": rebuild_queue.stats(),
    }


@router.post("/maintenance")
async def diagnostics_run_maintenance(
    vacuum: bool = Query(default=False),
    _owner: str = Depends(require_owner),
):
    """Run a maintenance pass now; optionally VACUUM afterwards.

    ``vacuum=true`` is opt-in because it takes an exclusive lock and needs free
    disk roughly equal to the database size — fine when chosen deliberately, wrong
    as a scheduled default on a small volume.
    """
    import asyncio

    from backend.storage import maintenance

    report = await asyncio.to_thread(maintenance.run_scheduled_maintenance)
    payload = {"maintenance": report.as_dict()}
    if vacuum:
        try:
            payload["vacuum"] = await asyncio.to_thread(maintenance.vacuum_main_db)
        except Exception as exc:
            logger.warning("Manual VACUUM failed: %s", exc)
            payload["vacuum"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return payload


@router.post("/vector-store/optimize")
async def diagnostics_optimize_vector_store(_owner: str = Depends(require_owner)):
    """Retrofit the low-memory profile onto pre-existing Qdrant collections.

    Manual by design: Qdrant re-optimizes the affected segments in the background,
    and that CPU is better spent when the operator chooses the moment rather than
    during a boot that is already contending for two cores.
    """
    import asyncio

    if settings.vector_backend_mode() != "qdrant":
        return {"ok": False, "reason": "vector backend is not qdrant"}

    from backend.indexer import _get_qdrant_client
    from backend.vector_store.qdrant_tuning import apply_low_memory

    def _run() -> list[dict]:
        client = _get_qdrant_client()
        names = sorted(c.name for c in client.get_collections().collections)
        return [apply_low_memory(client, name) for name in names]

    results = await asyncio.to_thread(_run)
    return {
        "ok": True,
        "changed": sum(1 for r in results if r.get("changed")),
        "results": results,
    }
