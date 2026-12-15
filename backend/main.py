"""FastAPI entry point — SparkOffer interview training system."""
import logging
import os
import asyncio
import contextvars
from contextlib import asynccontextmanager, nullcontext

from fastapi import FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.ai_runtime import TurnBudgetExceeded
from backend.config import REQUEST_BODY_CEILINGS, settings
from backend.utils import request_context
from backend.utils.error_store import get_error_store, init_error_store
from backend.utils.obs_logging import install_structured_logging, resolve_log_format
from backend.utils.request_limits import RequestBodyLimitMiddleware
from backend.utils.request_middleware import RequestContextMiddleware
from backend.routers import (
    auth, settings_router, resume, interview,
    profile, knowledge, job_prep, algorithm, favorites,
    assistant, graph_router, qa_arena, rag_eval, debug,
    knowledge_training, diagnostics, workspace, training_runs,
)

logger = logging.getLogger("uvicorn")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup / shutdown lifecycle."""
    # Logging first: everything below this line should already be emitting in the
    # configured format, and the error ring buffer must exist before the first
    # warning is logged or that warning is lost.
    init_error_store(settings.error_ring_size)
    resolved_format = install_structured_logging(
        log_format=resolve_log_format(settings.log_format, settings.is_development()),
        level=settings.log_level,
    )
    logger.info("Logging initialized: format=%s level=%s", resolved_format, settings.log_level)

    security_issues = settings.validate_security_settings()
    for issue in security_issues:
        logger.warning("Insecure development setting: %s", issue)

    from backend.llm_provider import get_embedding
    from backend.indexer import _init_llama_settings
    from backend.storage.database import init_all_tables
    from backend.ai_config import init_config, get_effective
    from backend.storage.live_sessions import cleanup_expired_sessions
    from backend.auth import ensure_default_user

    init_config()
    init_all_tables()

    # Claims are process-local leases persisted in session metadata. On startup
    # there is no live request owner from the prior process; clearing their
    # tokens fences stale workers while preserving resumable sync_steps.
    from backend.storage.sessions import recover_session_claims
    recovered_claims = recover_session_claims()
    if recovered_claims:
        logger.info("Recovered %d session claim(s) from the previous process", recovered_claims)
    recovered_eval_leases = rag_eval.recover_rag_eval_leases()
    if recovered_eval_leases:
        logger.info("Recovered %d orphaned RAG eval lease(s) from the previous process", recovered_eval_leases)

    emb_backend = get_effective("embedding", "backend") or settings.embedding_backend_mode()
    emb_model = get_effective("embedding", "api_model") or settings.active_embedding_target()
    logger.info("Initializing embedding backend=%s target=%s", emb_backend, emb_model)
    get_embedding()
    _init_llama_settings()
    from backend.llm_provider import _EMBED_BATCH_SIZE, _EMBED_NUM_WORKERS
    effective_index_workers = min(
        max(1, _EMBED_NUM_WORKERS),
        max(1, settings.embedding_background_concurrency),
        max(1, settings.embedding_channel_concurrency),
        max(1, settings.embedding_user_concurrency),
        max(1, settings.embedding_concurrency - 1),
    )
    if emb_backend != "api":
        effective_index_workers = 1
    logger.info(
        "Embedding runtime config: concurrency=%d background=%d channel=%d user=%d "
        "embed_num_workers=%d embed_batch_size=%d effective_index_workers=%d",
        settings.embedding_concurrency,
        settings.embedding_background_concurrency,
        settings.embedding_channel_concurrency,
        settings.embedding_user_concurrency,
        _EMBED_NUM_WORKERS,
        _EMBED_BATCH_SIZE,
        effective_index_workers,
    )
    logger.info("Embedding backend ready.")

    cleanup_expired_sessions()
    ensure_default_user()

    from backend.redis_cache import init_cache
    cache = init_cache(settings.redis_url)
    logger.info("Cache backend: %s", cache.health()["backend"])

    from backend.channel_manager import get_all_channels
    for sec in ("llm", "embedding"):
        chs = get_all_channels(sec)
        if chs:
            enabled = sum(1 for c in chs if c.get("enabled", True))
            logger.info("Multi-channel %s: %d channels (%d enabled)", sec.upper(), len(chs), enabled)

    # Start background embedding task queue
    from backend.embedding_tasks import get_task_queue
    await get_task_queue().start()
    from backend.memory_dreaming import start_memory_dream_worker
    await start_memory_dream_worker()
    from backend.training_runs import recover as recover_training_runs
    await recover_training_runs()
    from backend.storage.assistant_turns import recover as recover_assistant_turns
    recover_assistant_turns()

    # Recover rebuild work that an earlier process never finished. The queue is
    # in-process, so without this a deploy/OOM/reboot mid-rebuild leaves the topic
    # permanently un-indexed while the UI still reports the upload as successful.
    # Must run AFTER the queue is started so submissions are accepted.
    #
    # Called directly rather than via asyncio.to_thread: it ends in
    # EmbeddingTaskQueue.submit(), which does put_nowait() on an asyncio queue —
    # not thread-safe. It reads a handful of rows, so the few ms of blocking here
    # are irrelevant next to the embedding init above.
    from backend.storage.rebuild_queue import requeue_pending
    recovered = requeue_pending()
    if recovered["found"]:
        logger.info("Rebuild recovery: %s", recovered)

    try:
        from backend.storage.memory_sync_outbox import requeue_pending as requeue_memory_sync
        recovered_memory = requeue_memory_sync()
        if recovered_memory.get("found"):
            logger.info("Memory sync recovery: %s", recovered_memory)
    except Exception as exc:
        logger.warning("Memory sync outbox recovery failed on startup: %s", exc)

    # Long-term memory rows from another embedding space (model switched while
    # the process was down, or rows written before spaces were recorded) are
    # excluded from recall until re-embedded. Queued LOW like the rebuilds
    # above; the job is a no-op when nothing is stale.
    from backend.memory_reembed import schedule_memory_reembed
    schedule_memory_reembed("startup")

    # Pre-warm knowledge indices in the background. The first retrieval per topic
    # otherwise pays a 12-27s cold start (synchronous index load / full rebuild +
    # re-embedding). Fire-and-forget so startup isn't blocked; lazy-load still
    # covers any topic that hasn't finished warming. Keep a reference so the task
    # isn't garbage-collected mid-flight.
    from backend.indexer import warmup_user_indices
    app.state.warmup_task = asyncio.create_task(warmup_user_indices())

    # Periodic SQLite housekeeping (retention + WAL truncation + orphaned
    # checkpoint pruning). Self-delays its first pass so it doesn't compete with
    # warmup for the same two cores.
    from backend.storage.maintenance import maintenance_loop

    async def _run_maintenance_with_context() -> None:
        tokens = request_context.bind(
            request_id=request_context.new_request_id(),
            route="",
            stage="bg:maintenance",
        )
        try:
            await maintenance_loop()
        finally:
            request_context.unbind(tokens)

    app.state.maintenance_task = asyncio.create_task(
        _run_maintenance_with_context(),
        context=contextvars.Context(),
    )

    logger.info("Startup complete.")

    yield
    from backend import resume_index_jobs
    stop_resume_jobs = getattr(resume_index_jobs, "stop", None)
    if callable(stop_resume_jobs):
        maybe_coro = stop_resume_jobs()
        if asyncio.iscoroutine(maybe_coro):
            await maybe_coro
    await rag_eval.stop()
    try:
        await asyncio.wait_for(qa_arena.stop(timeout=5.0), timeout=5.0)
    except asyncio.TimeoutError:
        logger.warning("Timed out waiting for qa_arena tasks to stop during shutdown")
    from backend.memory_dreaming import stop_memory_dream_worker
    await stop_memory_dream_worker()
    from backend.training_runs import stop as stop_training_runs
    await stop_training_runs()

    # Graceful shutdown: cancel warmup if still running, then stop the task queue
    maintenance_task = getattr(app.state, "maintenance_task", None)
    if maintenance_task is not None and not maintenance_task.done():
        maintenance_task.cancel()
        try:
            await maintenance_task
        except asyncio.CancelledError:
            pass

    warmup_task = getattr(app.state, "warmup_task", None)
    if warmup_task is not None:
        if not warmup_task.done():
            warmup_task.cancel()
        try:
            await warmup_task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Knowledge-index warmup ended with an error: %s", exc)

    from backend.embedding_tasks import get_task_queue as _get_tq
    try:
        await asyncio.wait_for(_get_tq().stop(), timeout=8.0)
    except asyncio.TimeoutError:
        logger.warning("Timed out waiting for embedding task queue to stop during shutdown")

    await asyncio.to_thread(_shutdown_databases)


def _shutdown_databases() -> None:
    """Close the LangGraph checkpointer and passively checkpoint interviews.db."""
    try:
        from backend.graphs import checkpointer as _checkpointer
        with _checkpointer._lock:
            saver = _checkpointer._saver
            _checkpointer._saver = None
        if saver is not None:
            with (getattr(saver, "lock", None) or nullcontext()):
                cp_conn = getattr(saver, "conn", None)
                if cp_conn is not None:
                    try:
                        cp_conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                    except Exception:
                        pass
                    cp_conn.close()
                elif callable(getattr(saver, "close", None)):
                    saver.close()
    except Exception as exc:
        logger.warning("Error closing LangGraph checkpointer during shutdown: %s", exc)

    try:
        from backend.storage import database as _database
        _database.close_all_connections()
    except Exception as exc:
        logger.warning("WAL checkpoint on interviews.db failed during shutdown: %s", exc)


app = FastAPI(title="SparkOffer", version="0.3.0", lifespan=lifespan)


def _large_body_route(path: str) -> str | None:
    """Single allowlist shared by the byte cap and pre-parser authentication."""
    normalized = path.rstrip("/")
    segments = normalized.split("/")
    if (len(segments) == 5 and segments[:3] == ["", "api", "knowledge"]
            and segments[3] and segments[4] == "upload"):
        return "knowledge"
    if normalized == "/api/resume/upload":
        return "resume"
    if (len(segments) == 6 and segments[:4] == ["", "api", "qa-arena", "sessions"]
            and segments[4] and segments[5] == "chat"):
        return "qa_chat"
    return None


def _effective_body_limit(setting: str) -> int:
    # Older .env examples set 40 MiB/512 MiB. Keep accepting those files at
    # startup without letting them raise an ASGI parser ceiling; lower is fine.
    return max(1, min(getattr(settings, setting), REQUEST_BODY_CEILINGS[setting]))


def _request_limit_for_path(path: str) -> int | None:
    setting = {
        "knowledge": "max_knowledge_upload_request_bytes",
        "resume": "max_resume_upload_request_bytes",
        "qa_chat": "max_qa_chat_request_bytes",
    }.get(_large_body_route(path))
    return _effective_body_limit(setting) if setting else None


_active_knowledge_uploads: set[str] = set()
_active_resume_uploads: set[str] = set()
_active_qa_chats: set[str] = set()
_RESUME_UPLOAD_CONCURRENCY = 2
_QA_CHAT_CONCURRENCY = 2


def _qa_chat_session_id(path: str) -> str | None:
    segments = path.rstrip("/").split("/")
    if (
        len(segments) == 6
        and segments[:4] == ["", "api", "qa-arena", "sessions"]
        and segments[4]
        and segments[5] == "chat"
    ):
        return segments[4]
    return None


def _is_large_body_request(scope) -> bool:
    """Return True when headers indicate a >1 MiB, chunked, ambiguous, or unsized payload."""
    default_limit = _effective_body_limit("max_request_body_bytes")
    content_lengths: list[bytes] = []
    transfer_encodings: list[bytes] = []
    for name, value in scope.get("headers", []):
        lower = name.lower()
        if lower == b"content-length":
            content_lengths.append(value.strip())
        elif lower == b"transfer-encoding":
            transfer_encodings.append(value.lower())
    if any(b"chunked" in te for te in transfer_encodings):
        return True
    if not content_lengths:
        return True
    if len(set(content_lengths)) > 1:
        return True
    for raw_length in content_lengths:
        if not raw_length.isdigit():
            return True
        try:
            length = int(raw_length)
        except ValueError:
            return True
        if length < 0 or length > default_limit:
            return True
    return False


@asynccontextmanager
async def _large_body_guard(scope):
    path = scope.get("path", "")
    route = _large_body_route(path)
    if route is None:
        yield None
        return
    authorization = next(
        (value for name, value in scope.get("headers", []) if name.lower() == b"authorization"),
        b"",
    ).decode("latin-1", errors="ignore")
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token.strip():
        yield (401, "Not authenticated")
        return
    try:
        from backend.auth import get_current_user
        credentials = HTTPAuthorizationCredentials(
            scheme="Bearer", credentials=token.strip(),
        )
        user_id = await asyncio.to_thread(get_current_user, credentials)
    except HTTPException as exc:
        yield (exc.status_code, str(exc.detail))
        return

    if route == "qa_chat" and _is_large_body_request(scope):
        session_id = _qa_chat_session_id(path)
        from backend.storage import qa_sessions
        session = (
            await asyncio.to_thread(qa_sessions.get_session, session_id, user_id)
            if session_id
            else None
        )
        if session is None:
            yield (404, "会话不存在")
            return

    if route == "knowledge":
        active_set = _active_knowledge_uploads
        global_cap = settings.knowledge_upload_concurrency
        busy_detail = "知识上传正在进行，请稍后重试"
    elif route == "resume":
        active_set = _active_resume_uploads
        global_cap = _RESUME_UPLOAD_CONCURRENCY
        busy_detail = "简历上传正在进行，请稍后重试"
    else:
        active_set = _active_qa_chats
        global_cap = _QA_CHAT_CONCURRENCY
        busy_detail = "问答请求正在处理中，请稍后重试"

    # Single-worker deployment: check and reserve without an await. Reject,
    # don't queue large bodies. A busy tenant cannot occupy more than one slot.
    if user_id in active_set or len(active_set) >= global_cap:
        yield (429, busy_detail)
        return
    active_set.add(user_id)
    try:
        yield None
    finally:
        active_set.discard(user_id)


@app.get("/health/live", include_in_schema=False)
def health_live():
    """Process liveness probe: no dependency calls and safe during startup."""
    return {"status": "ok"}


@app.get("/health/ready", include_in_schema=False)
def health_ready():
    """Readiness probe covering the database and configured vector backend."""
    from backend.storage.database import get_db

    try:
        get_db().execute("SELECT 1").fetchone()
        if settings.vector_backend_mode() == "qdrant":
            from backend.indexer import _qdrant_kb_available
            if not _qdrant_kb_available():
                raise RuntimeError("qdrant is not ready")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="dependencies not ready") from exc
    return {"status": "ok", "vector_backend": settings.vector_backend_mode()}


@app.get("/version", include_in_schema=False)
def version():
    """Which build is actually running.

    APP_GIT_SHA is baked into the image at build time but was previously only read
    by the RAG eval manifest — so there was no way to confirm from outside which
    commit a container was serving. Unauthenticated on purpose: it is the first
    thing you check while debugging a deploy, and it reveals nothing an attacker
    cannot infer from the frontend bundle.
    """
    return {
        "name": "SparkOffer",
        "version": app.version,
        "git_sha": os.getenv("APP_GIT_SHA", "unknown"),
        "app_env": settings.app_env,
    }


# ── Error responses carry the correlation id ──
# Every handler below preserves the existing body shape and only ADDS
# `request_id`, so current frontend code that reads `detail` keeps working while
# gaining the id it needs to look the failure up in /api/diagnostics/errors.

def _error_body(detail, status: int) -> JSONResponse:
    request_id = request_context.get_request_id()
    payload = {"detail": detail}
    if request_id:
        payload["request_id"] = request_id
    return JSONResponse(status_code=status, content=payload)


def _safe_validation_errors(errors) -> list[dict]:
    """Return client-safe validation details without echoing rejected values.

    FastAPI's default 422 serializer includes ``input`` and ``ctx``. Both are
    untrusted and may contain credentials or entire uploaded payloads. The
    stable contract clients need is the location, error type, message and docs
    URL; keep only those fields and redact a scalar value if a custom validator
    interpolated it into its message.
    """
    safe_errors: list[dict] = []
    for error in errors:
        raw = error.get("input")
        item = {}
        for key in ("type", "loc", "msg", "url"):
            value = error.get(key)
            if key == "msg" and isinstance(value, str) and isinstance(raw, str) and raw:
                if raw in value:
                    value = value.replace(raw, "[redacted]")
                # Custom validators often include only a fragment of the
                # rejected value in their message. If a substantial prefix is
                # present, discard the whole message rather than risk leaking
                # the remainder of a credential or token.
                elif len(raw) >= 8 and raw[:8] in value:
                    value = "Invalid value"
            if value is not None:
                item[key] = value
        safe_errors.append(item)
    return safe_errors


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    # Registered on Starlette's HTTPException, not FastAPI's subclass: handler
    # lookup walks the raised class's MRO upward, so registering only the subclass
    # would miss the ones the router itself raises (404 on an unmatched path, 405
    # on a wrong method) — exactly the errors a frontend hits while integrating.
    #
    # 5xx only for capture: a 4xx is usually the caller's problem, and recording
    # every one would flood the bounded ring buffer with 401s from expired tokens.
    if exc.status_code >= 500:
        get_error_store().record(
            level="ERROR",
            message=f"HTTP {exc.status_code} on {request.method} {request.url.path}",
            logger_name="http",
            status=exc.status_code,
            method=request.method,
            extra={
                "error_type": type(exc.detail).__name__,
                "detail_len": len(exc.detail) if isinstance(exc.detail, str) else 0,
            },
        )
    response = _error_body(exc.detail, exc.status_code)
    # Preserve headers the raising code set deliberately (WWW-Authenticate,
    # Retry-After on rate limits).
    for key, value in (getattr(exc, "headers", None) or {}).items():
        response.headers[key] = value
    return response


@app.exception_handler(TurnBudgetExceeded)
async def turn_budget_exception_handler(request: Request, exc: TurnBudgetExceeded):
    status_code = int(getattr(exc, "status_code", 409) or 409)
    detail = getattr(exc, "detail", None) or str(exc) or "Turn budget exceeded"
    return _error_body(detail, status_code)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """422s carry request_id for frontend debugging without polluting the 5xx ring buffer."""
    # Pydantic's error dictionaries include the rejected value under ``input``.
    # That value can be a password, token, or uploaded document, so never copy
    # the raw dictionaries into logs or responses.
    safe_errors = _safe_validation_errors(exc.errors())

    request_id = request_context.get_request_id()
    payload = {"detail": safe_errors}
    if request_id:
        payload["request_id"] = request_id
    return JSONResponse(status_code=422, content=jsonable_encoder(payload))


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Genuine last resort, and normally unreachable.

    Starlette hoists this handler into ``ServerErrorMiddleware``, which is always
    the outermost layer — outside ``RequestContextMiddleware`` (so the contextvar
    is already unbound and ``_error_body`` would emit no id, and the response
    bypasses ``send_wrapper`` so it carries no ``X-Request-Id``) and outside
    ``CORSMiddleware`` (so a browser could not read it cross-origin). That is why
    ``RequestContextMiddleware`` answers unhandled exceptions itself and this
    handler only ever sees one raised *above* it. Kept so such a failure still
    returns JSON rather than uvicorn's bare text 500; the middleware owns the
    ring-buffer record, so nothing is filed here.
    """
    logger.error(
        "Unhandled exception above the context middleware on %s %s",
        request.method, request.url.path,
    )
    return _error_body("Internal server error", 500)


# ── Middleware order ──
# add_middleware() PREPENDS, so the last registered runs first. Resulting stack,
# outermost → innermost:
#
#   ServerErrorMiddleware  (Starlette's, always outermost — see the handler above)
#   CORSMiddleware              decorates every response below it, 500s included
#   RequestContextMiddleware    binds the id, stamps X-Request-Id, answers 500s
#   RequestBodyLimitMiddleware  its 413 is inside both, so it gets id + CORS
#   ExceptionMiddleware   (Starlette's — runs the HTTPException/422 handlers)
#
# CORS sits outside the context middleware so the 500 that middleware generates
# still gets its CORS headers; a split-origin frontend would otherwise be unable
# to read the very error it needs. The context middleware sits outside the body
# limit so the id is bound before an oversized body can be rejected.
app.add_middleware(
    RequestBodyLimitMiddleware,
    max_bytes=_effective_body_limit("max_request_body_bytes"),
    path_limit_resolver=_request_limit_for_path,
    pre_parse_guard=_large_body_guard,
)
app.add_middleware(RequestContextMiddleware)
_cors_origins = [o.strip() for o in settings.cors_allow_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
    # Without this the browser cannot READ X-Request-Id off a cross-origin
    # response, so the frontend error card would have no id to show. Same-origin
    # deployments ignore it; a split-origin setup depends on it.
    expose_headers=[request_context.HEADER_NAME],
)


app.include_router(auth.router)
app.include_router(settings_router.router)
app.include_router(resume.router)
app.include_router(interview.router)
app.include_router(profile.router)
app.include_router(knowledge.router)
app.include_router(knowledge_training.router)
app.include_router(job_prep.router)
app.include_router(workspace.router)
app.include_router(algorithm.router)
app.include_router(favorites.router)
app.include_router(assistant.router)
app.include_router(graph_router.router)
app.include_router(qa_arena.router)
app.include_router(rag_eval.router)
app.include_router(debug.router)
app.include_router(diagnostics.router)
app.include_router(training_runs.router)
