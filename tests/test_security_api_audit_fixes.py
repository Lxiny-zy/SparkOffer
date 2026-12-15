"""Regression tests for Security, SSRF, DoS/Quota, Rate-Limit & Observability fixes."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend import ai_config, auth, main
from backend.auth import require_owner
from backend.embedding_tasks import TaskStatus, TaskSubmitResult
from backend.graphs import checkpointer
from backend.routers import diagnostics, knowledge, profile, qa_arena, rag_eval, settings_router
from backend.storage import database, qa_sessions
from backend.utils import outbound, request_context
from backend.utils.error_store import (
    ErrorCaptureHandler,
    ErrorStore,
    init_error_store,
    redact_secrets,
    redact_value,
)
from backend.utils.obs_logging import JsonLogFormatter
from backend.utils.request_middleware import RequestContextMiddleware


# ── H-16: SSRF guard & connect-time IP pinning ──────────────────────────────


@pytest.mark.parametrize(
    "address",
    [
        "100.100.100.200",          # Aliyun metadata (RFC 6598)
        "100.64.0.1",               # RFC 6598 CGNAT
        "169.254.169.254",          # Cloud metadata / link-local
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "127.0.0.1",
        "0.0.0.1",
        "::1",
        "fc00::1",
        "fd12::1",
        "fe80::1",
        "::",
        "::ffff:127.0.0.1",
        "::ffff:100.100.100.200",
        "::ffff:169.254.169.254",
        "2002:7f00:0001::1",        # 6to4 -> 127.0.0.1
        "2002:6464:64c8::1",        # 6to4 -> 100.100.100.200
        "2002:a9fe:a9fe::1",        # 6to4 -> 169.254.169.254
        "2001:0000:4136:e378:8000:63bf:3fff:fdd2",  # Teredo
        "64:ff9b::100.100.100.200", # NAT64 well-known -> Aliyun metadata
        "64:ff9b::169.254.169.254", # NAT64 well-known -> AWS metadata
        "64:ff9b::93.184.216.34",   # NAT64 well-known treated as non-public
        "64:ff9b:1::127.0.0.1",     # NAT64 local-use
        "64:ff9b:1::93.184.216.34", # NAT64 local-use
    ],
)
def test_h16_is_public_ip_rejects_private_metadata_and_ipv6_transitions(address):
    assert outbound._is_public_ip(address) is False


@pytest.mark.parametrize(
    "address",
    [
        "93.184.216.34",
        "1.1.1.1",
        "::ffff:93.184.216.34",
        "2606:2800:220:1:248:1893:25c8:1946",
    ],
)
def test_h16_is_public_ip_accepts_global_public_addresses(address):
    assert outbound._is_public_ip(address) is True


def test_h16_probe_targets_reject_aliyun_metadata_and_nat64_and_6to4():
    for addr in ("100.100.100.200", "64:ff9b::169.254.169.254", "2002:7f00:0001::1"):
        with pytest.raises(outbound.OutboundTargetError, match="private or non-public"):
            outbound.validate_probe_targets(
                "https://provider.example/v1",
                resolver=lambda _h, _p, **_kw: [(None, None, None, None, (addr, 0))],
            )


def test_h16_probe_client_connect_time_pinning_blocks_dns_rebinding():
    public_client = settings_router._probe_client()
    private_client = settings_router._probe_client(allow_private=True)
    try:
        assert isinstance(
            public_client._transport._pool._network_backend,
            settings_router._PublicOnlyNetworkBackend,
        )
        assert not isinstance(
            private_client._transport._pool._network_backend,
            settings_router._PublicOnlyNetworkBackend,
        )
    finally:
        asyncio.run(public_client.aclose())
        asyncio.run(private_client.aclose())

    dialed: list[tuple[str, int]] = []

    class FakeInnerBackend:
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            dialed.append((host, port))
            return "fake-stream"

        async def sleep(self, seconds):
            return None

    # Rebinding to Aliyun metadata at connect time must fail before dialing.
    rebind_backend = settings_router._PublicOnlyNetworkBackend(
        FakeInnerBackend(),
        resolver=lambda _h, _p, **_kw: [(None, None, None, None, ("100.100.100.200", 443))],
    )
    with pytest.raises(outbound.OutboundTargetError, match="private or non-public"):
        asyncio.run(rebind_backend.connect_tcp("rebind.example", 443))
    assert dialed == []

    # Unix sockets are rejected for public probes.
    with pytest.raises(outbound.OutboundTargetError, match="unix sockets"):
        asyncio.run(rebind_backend.connect_unix_socket("/var/run/docker.sock"))

    # Public resolution pins the dialed address to the validated IP literal.
    ok_backend = settings_router._PublicOnlyNetworkBackend(
        FakeInnerBackend(),
        resolver=lambda _h, _p, **_kw: [(None, None, None, None, ("93.184.216.34", 443))],
    )
    stream = asyncio.run(ok_backend.connect_tcp("api.example.com", 443))
    assert stream == "fake-stream"
    assert dialed == [("93.184.216.34", 443)]


# ── H-21: Bounded graceful shutdown ─────────────────────────────────────────


def test_h21_shutdown_databases_closes_checkpointer_and_checkpoints_main_db(tmp_path, monkeypatch):
    cp_db = tmp_path / "checkpoints.db"
    cp_conn = sqlite3.connect(str(cp_db))
    cp_conn.execute("PRAGMA journal_mode=WAL")
    fake_saver = SimpleNamespace(conn=cp_conn)
    monkeypatch.setattr(checkpointer, "_saver", fake_saver)

    original_db_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    test_db = tmp_path / "interviews.db"
    database.DB_PATH = test_db
    database._local.conn = None
    conn = database.get_db()
    conn.execute("CREATE TABLE t (id INTEGER)")
    conn.commit()
    try:
        main._shutdown_databases()
        assert checkpointer._saver is None
        with pytest.raises(sqlite3.ProgrammingError):
            cp_conn.execute("SELECT 1")
    finally:
        temp_conn = getattr(database._local, "conn", None)
        if temp_conn is not None:
            temp_conn.close()
        database.DB_PATH = original_db_path
        database._local.conn = original_conn


def test_h21_lifespan_bounds_qa_arena_and_embedding_queue_stop(monkeypatch, caplog):
    """Hanging stop() calls must time out cleanly instead of hanging past Docker grace."""
    orig_wait_for = asyncio.wait_for
    timeouts_seen: list[float] = []

    async def fast_wait_for(coro, timeout):
        timeouts_seen.append(timeout)
        return await orig_wait_for(coro, timeout=0.05)

    async def hang_qa(timeout=5.0):
        await asyncio.sleep(5.0)

    class HangingQueue:
        async def start(self):
            return None

        async def stop(self):
            await asyncio.sleep(5.0)

    monkeypatch.setattr(asyncio, "wait_for", fast_wait_for)
    monkeypatch.setattr(qa_arena, "stop", hang_qa)

    import backend.embedding_tasks as embedding_tasks
    monkeypatch.setattr(embedding_tasks, "get_task_queue", lambda: HangingQueue())

    import backend.llm_provider as llm_provider
    import backend.indexer as indexer
    import backend.redis_cache as redis_cache
    import backend.memory_dreaming as memory_dreaming
    import backend.training_runs as training_runs
    import backend.memory_reembed as memory_reembed
    import backend.storage.assistant_turns as assistant_turns
    import backend.storage.rebuild_queue as rebuild_queue
    import backend.storage.maintenance as maintenance
    import backend.storage.live_sessions as live_sessions
    import backend.storage.sessions as sessions

    monkeypatch.setattr(main, "install_structured_logging", lambda **_kw: "text")
    monkeypatch.setattr(type(main.settings), "validate_security_settings", lambda _self: [])
    monkeypatch.setattr(ai_config, "init_config", lambda: None)
    monkeypatch.setattr(database, "init_all_tables", lambda: None)
    monkeypatch.setattr(sessions, "recover_session_claims", lambda: 0)
    monkeypatch.setattr(rag_eval, "recover_rag_eval_leases", lambda: 0)
    monkeypatch.setattr(llm_provider, "get_embedding", lambda: None)
    monkeypatch.setattr(indexer, "_init_llama_settings", lambda: None)
    monkeypatch.setattr(live_sessions, "cleanup_expired_sessions", lambda: None)
    monkeypatch.setattr(auth, "ensure_default_user", lambda: None)
    monkeypatch.setattr(redis_cache, "init_cache", lambda _url: SimpleNamespace(health=lambda: {"backend": "memory"}))
    monkeypatch.setattr(memory_dreaming, "start_memory_dream_worker", lambda: asyncio.sleep(0))
    monkeypatch.setattr(memory_dreaming, "stop_memory_dream_worker", lambda: asyncio.sleep(0))
    monkeypatch.setattr(training_runs, "recover", lambda: asyncio.sleep(0))
    monkeypatch.setattr(training_runs, "stop", lambda: asyncio.sleep(0))
    monkeypatch.setattr(assistant_turns, "recover", lambda: None)
    monkeypatch.setattr(rebuild_queue, "requeue_pending", lambda: {"found": 0})
    monkeypatch.setattr(memory_reembed, "schedule_memory_reembed", lambda _reason: None)
    monkeypatch.setattr(indexer, "warmup_user_indices", lambda: asyncio.sleep(0))
    monkeypatch.setattr(maintenance, "maintenance_loop", lambda: asyncio.sleep(10))
    monkeypatch.setattr(rag_eval, "stop", lambda: asyncio.sleep(0))
    shutdown_called = []
    monkeypatch.setattr(main, "_shutdown_databases", lambda: shutdown_called.append(True))

    async def exercise():
        async with main.lifespan(main.app):
            pass

    with caplog.at_level(logging.WARNING, logger="uvicorn"):
        asyncio.run(exercise())

    assert timeouts_seen == [5.0, 8.0]
    assert shutdown_called == [True]
    combined = " ".join(r.getMessage() for r in caplog.records)
    assert "qa_arena" in combined
    assert "embedding task queue" in combined


# ── M-17 & L-9: Redaction, run_id/session_id, bad-format emit, 500 exc_info ─


def _fake_jwt(sub: str = "u1") -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode("ascii").rstrip("=")
    body = base64.urlsafe_b64encode(f'{{"sub":"{sub}"}}'.encode("utf-8")).decode("ascii").rstrip("=")
    return f"{hdr}.{body}.test_signature_0123456789"


def test_m17_redact_secrets_and_recursive_redact_value():
    jwt_token = _fake_jwt("u1")
    assert jwt_token.startswith("eyJ")
    raw = (
        f"Authorization: Basic dXNlcjpwYXNz "
        f"jwt={jwt_token} "
        f"https://example.com/cb?token=tok123&access_token=acc456&secret=sec789&password=pw000&ok=1"
    )
    scrubbed = redact_secrets(raw)
    for leaked in ("dXNlcjpwYXNz", jwt_token, "tok123", "acc456", "sec789", "pw000"):
        assert leaked not in scrubbed
    assert "ok=1" in scrubbed

    nested = {
        "headers": {"Authorization": f"Bearer {jwt_token}"},
        "items": ["https://a.test?token=my_tok", ("Authorization: Basic c2VjcmV0", 42, None)],
    }
    clean = redact_value(nested)
    assert jwt_token not in json.dumps(clean)
    assert "my_tok" not in json.dumps(clean)
    assert "c2VjcmV0" not in json.dumps(clean)
    assert clean["items"][1][1] == 42
    assert clean["items"][1][2] is None


def test_m17_error_store_records_run_id_session_id_and_redacts_extra():
    store = ErrorStore(ring_size=10)
    jwt_token = _fake_jwt("u2")
    tokens = request_context.bind(
        request_id="rid-m17",
        user_id="u-m17",
        run_id="run-xyz",
        session_id="sess-789",
        route="/api/test",
    )
    try:
        store.record(
            level="ERROR",
            message="boom",
            extra={"nested": {"url": "https://x.test?secret=topsecret", "jwt": jwt_token}},
        )
    finally:
        request_context.unbind(tokens)

    item = store.list()[0]
    assert item["run_id"] == "run-xyz"
    assert item["session_id"] == "sess-789"
    assert "topsecret" not in json.dumps(item["extra"])
    assert jwt_token not in json.dumps(item["extra"])


def test_m17_capture_handler_falls_back_on_bad_getMessage_and_json_formatter_redacts_nested():
    store = init_error_store(10)
    handler = ErrorCaptureHandler()
    bad = logging.LogRecord(
        name="x", level=logging.ERROR, pathname="", lineno=0,
        msg="failed with %d token=sk-abcdef123456", args=("not-an-int",), exc_info=None,
    )
    handler.emit(bad)
    items = store.list()
    assert len(items) == 1
    assert "sk-abcdef123456" not in items[0]["message"]
    assert "%d" in items[0]["message"]

    rec = logging.LogRecord(
        name="uvicorn", level=logging.INFO, pathname="", lineno=0,
        msg="ok", args=(), exc_info=None,
    )
    rec.details = {"url": "https://x.test?access_token=leak_acc", "tags": ["Bearer leak_b"]}
    formatted = JsonLogFormatter().format(rec)
    assert "leak_acc" not in formatted
    assert "leak_b" not in formatted


def test_l9_request_middleware_logs_exc_info_on_unhandled_500(caplog):
    store = init_error_store(10)

    async def failing_app(_scope, _receive, _send):
        raise ValueError("sensitive sk-secretkey999")

    sent = []

    async def run():
        mw = RequestContextMiddleware(failing_app)
        await mw(
            {"type": "http", "method": "GET", "path": "/api/boom", "headers": []},
            lambda: asyncio.sleep(0, result={"type": "http.request", "body": b""}),
            lambda msg: asyncio.sleep(0, result=sent.append(msg)),
        )

    with caplog.at_level(logging.ERROR, logger="uvicorn"):
        asyncio.run(run())

    err_records = [r for r in caplog.records if "Unhandled exception" in r.getMessage()]
    assert len(err_records) == 1
    assert err_records[0].exc_info is not None
    assert err_records[0].exc_info[0] is ValueError
    assert len(store.list()) == 1
    assert "sk-secretkey999" not in store.list()[0]["traceback_tail"]


# ── M-19: _large_body_guard concurrency & QA session pre-check ──────────────


@pytest.mark.parametrize(
    "path",
    ["/api/resume/upload", "/api/qa-arena/sessions/s1/chat"],
)
def test_m19_large_body_guard_enforces_per_user_and_global_caps(path, monkeypatch):
    monkeypatch.setattr(auth, "get_current_user", lambda creds: creds.credentials)

    def guard(user: bytes):
        return main._large_body_guard({
            "path": path,
            "headers": [(b"authorization", b"Bearer " + user), (b"content-length", b"2")],
        })

    async def scenario():
        async with guard(b"alice") as first:
            assert first is None
            async with guard(b"alice") as dup:
                assert dup is not None and dup[0] == 429
            async with guard(b"bob") as second:
                assert second is None
                async with guard(b"carol") as third:
                    assert third is not None and third[0] == 429
        async with guard(b"carol") as freed:
            assert freed is None

    asyncio.run(scenario())


def test_m19_qa_chat_large_body_rejects_missing_or_unowned_session_before_body(monkeypatch):
    monkeypatch.setattr(auth, "get_current_user", lambda creds: creds.credentials)
    monkeypatch.setattr(
        qa_sessions,
        "get_session",
        lambda sid, uid: {"id": sid, "user_id": uid} if (sid == "owned-s" and uid == "alice") else None,
    )

    large_len = str((2 << 20)).encode("ascii")

    async def check(path: str, headers: list[tuple[bytes, bytes]]):
        async with main._large_body_guard({"path": path, "headers": headers}) as rejection:
            return rejection

    # Unauthenticated still gets 401
    assert asyncio.run(check("/api/qa-arena/sessions/missing/chat", [(b"content-length", large_len)]))[0] == 401

    # Missing session with >1 MiB body gets 404 early
    rej = asyncio.run(check(
        "/api/qa-arena/sessions/missing/chat",
        [(b"authorization", b"Bearer alice"), (b"content-length", large_len)],
    ))
    assert rej is not None and rej[0] == 404

    # Another user's session with chunked body gets 404 early
    rej_other = asyncio.run(check(
        "/api/qa-arena/sessions/owned-s/chat",
        [(b"authorization", b"Bearer bob"), (b"transfer-encoding", b"chunked")],
    ))
    assert rej_other is not None and rej_other[0] == 404

    # Owned session with >1 MiB body is allowed
    assert asyncio.run(check(
        "/api/qa-arena/sessions/owned-s/chat",
        [(b"authorization", b"Bearer alice"), (b"content-length", large_len)],
    )) is None


# ── M-20: MAX_TOPICS_PER_USER & high_freq quota + lock ──────────────────────


def test_m20_create_topic_enforces_max_topics_per_user(monkeypatch, tmp_path):
    monkeypatch.setattr(
        type(profile.settings),
        "user_knowledge_path",
        lambda _s, _uid: tmp_path,
    )
    existing = {f"t{i}": {"name": f"T{i}", "dir": f"t{i}"} for i in range(profile.MAX_TOPICS_PER_USER)}

    @contextmanager
    def fake_tx(_uid):
        yield existing

    monkeypatch.setattr(profile, "topics_transaction", fake_tx)

    with pytest.raises(HTTPException) as exc_info:
        profile.create_topic({"name": "One Too Many", "key": "overflow"}, user_id="u-max")
    assert exc_info.value.status_code == 400


def test_m20_high_freq_counts_toward_quota_and_acquires_lock(monkeypatch, tmp_path):
    monkeypatch.setattr(
        type(knowledge.settings),
        "user_knowledge_path",
        lambda _s, uid: tmp_path / uid / "knowledge",
    )
    monkeypatch.setattr(
        type(knowledge.settings),
        "user_high_freq_path",
        lambda _s, uid: tmp_path / uid / "high_freq",
    )
    monkeypatch.setattr(knowledge, "is_shared_seed_user", lambda _uid: False)
    monkeypatch.setattr(
        knowledge,
        "load_topics",
        lambda _uid: {"python": {"dir": "python", "name": "Python"}},
    )
    monkeypatch.setattr(knowledge.settings, "knowledge_upload_quota_bytes", 16)
    monkeypatch.setattr(knowledge.settings, "knowledge_upload_max_files_per_user", 10)

    lock = asyncio.Lock()
    acquired: list[bool] = []
    orig_acquire = lock.acquire

    async def tracked_acquire():
        res = await orig_acquire()
        acquired.append(True)
        return res

    monkeypatch.setattr(lock, "acquire", tracked_acquire)
    monkeypatch.setattr(knowledge, "_upload_promote_lock", lock)

    # First write (10 bytes) fits under 16-byte quota
    res = asyncio.run(
        knowledge.update_high_freq("python", {"content": "0123456789"}, user_id="u-hf")
    )
    assert res["ok"] is True
    assert acquired == [True]

    # Existing high_freq file now counts toward _check_knowledge_quota
    with pytest.raises(HTTPException) as exc_info:
        knowledge._check_knowledge_quota("u-hf", delta_bytes=10, delta_files=1)
    assert exc_info.value.status_code == 413

    # Updating high_freq beyond quota fails with 413
    with pytest.raises(HTTPException) as exc_info2:
        asyncio.run(
            knowledge.update_high_freq("python", {"content": "x" * 20}, user_id="u-hf")
        )
    assert exc_info2.value.status_code == 413


# ── M-21 & H-1: RAG eval per-user cap/rate limit & knowledge rebuild limits ─


def test_m21_rag_eval_per_user_limit_and_rate_limit(monkeypatch):
    import backend.eval.rag_benchmark as benchmark

    rag_eval._start_rate_history.clear()
    monkeypatch.setattr(rag_eval, "load_topics", lambda _uid: {"python": {}, "java": {}})
    monkeypatch.setattr(
        benchmark,
        "load_frozen_cases",
        lambda topic, limit: ([object()], "2", "hash"),
    )
    monkeypatch.setattr(rag_eval, "is_owner", lambda uid: uid == "owner-1")

    async def scenario():
        gate = asyncio.Event()

        async def blocked_run(job, *args, **kwargs):
            await gate.wait()
            job["status"] = "completed"

        monkeypatch.setattr(benchmark, "run_frozen_benchmark", blocked_run)

        # Non-owner gets 1 active job; second distinct topic is rejected with 429
        req_py = rag_eval.RagEvalStartRequest(topic="python", eval_kind="frozen_retrieval")
        req_java = rag_eval.RagEvalStartRequest(topic="java", eval_kind="frozen_retrieval")
        await rag_eval.start_rag_eval(req_py, "regular-user")
        with pytest.raises(HTTPException) as exc_info:
            await rag_eval.start_rag_eval(req_java, "regular-user")
        assert exc_info.value.status_code == 429

        # Owner can still use remaining global slots
        await rag_eval.start_rag_eval(req_py, "owner-1")
        await rag_eval.start_rag_eval(req_java, "owner-1")

        gate.set()
        await asyncio.gather(*tuple(rag_eval._eval_tasks), return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(rag_eval.stop())

    # Sliding-window rate limit
    rag_eval._start_rate_history.clear()
    monkeypatch.setattr(rag_eval, "RAG_EVAL_START_RATE_LIMIT", 2)
    rag_eval._check_start_rate_limit("spammer")
    rag_eval._check_start_rate_limit("spammer")
    with pytest.raises(HTTPException) as rate_exc:
        rag_eval._check_start_rate_limit("spammer")
    assert rate_exc.value.status_code == 429
    assert rate_exc.value.headers and "Retry-After" in rate_exc.value.headers
    rag_eval._start_rate_history.clear()


def test_m21_and_h1_knowledge_rebuild_rate_limits_and_event_loop_thread(monkeypatch):
    knowledge._force_rebuild_history.clear()
    knowledge._rebuild_all_history.clear()
    monkeypatch.setattr(knowledge, "FORCE_REBUILD_RATE_LIMIT", 2)
    monkeypatch.setattr(knowledge, "REBUILD_ALL_RATE_LIMIT", 1)
    monkeypatch.setattr(
        knowledge,
        "load_topics",
        lambda _uid: {"python": {"dir": "python", "name": "Python"}},
    )
    monkeypatch.setattr(knowledge, "_count_files", lambda _uid, _d: 3)
    monkeypatch.setattr(knowledge, "evict_topic_cache", lambda *_a: None)

    caller_threads: list[int] = []

    def fake_schedule(topic, user_id, file_count=0, label=None, force_invalidate=False):
        caller_threads.append(threading.get_ident())
        return TaskSubmitResult(
            task_id=f"rebuild:{user_id}:{topic}",
            submitted=True,
            reason=None,
        )

    monkeypatch.setattr(knowledge, "try_schedule_index_rebuild", fake_schedule)

    main_thread_id = threading.get_ident()
    # Non-force rebuild runs try_schedule_index_rebuild on event-loop thread
    asyncio.run(knowledge.rebuild_topic_index("python", force=False, user_id="u-rl"))
    assert caller_threads == [main_thread_id]

    # Force rebuild limited to 2 in window
    asyncio.run(knowledge.rebuild_topic_index("python", force=True, user_id="u-rl"))
    asyncio.run(knowledge.rebuild_topic_index("python", force=True, user_id="u-rl"))
    with pytest.raises(HTTPException) as exc_force:
        asyncio.run(knowledge.rebuild_topic_index("python", force=True, user_id="u-rl"))
    assert exc_force.value.status_code == 429

    # rebuild-all limited to 1 in window
    asyncio.run(knowledge.rebuild_all_topics(user_id="u-rl"))
    with pytest.raises(HTTPException) as exc_all:
        asyncio.run(knowledge.rebuild_all_topics(user_id="u-rl"))
    assert exc_all.value.status_code == 429

    knowledge._force_rebuild_history.clear()
    knowledge._rebuild_all_history.clear()


# ── M-33: Diagnostics rebuild-shared-seed single-flight guard ───────────────


def test_m33_rebuild_shared_seed_rejects_concurrent_run_and_resets_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics.settings, "base_dir", tmp_path)
    (tmp_path / "data" / "knowledge" / "java").mkdir(parents=True)
    (tmp_path / "data" / "topics.json").write_text(
        json.dumps({"java": {"name": "Java", "dir": "java"}}), encoding="utf-8",
    )

    app = FastAPI()
    app.include_router(diagnostics.router)
    app.dependency_overrides[require_owner] = lambda: "owner-1"
    client = TestClient(app)

    # Simulate an already-running rebuild -> 409
    diagnostics._rebuild_shared_seed_running = True
    try:
        resp = client.post("/api/diagnostics/rebuild-shared-seed", json={"topic": "java"})
        assert resp.status_code == 409
    finally:
        diagnostics._rebuild_shared_seed_running = False

    # Even if builder raises, flag is cleared in finally
    import backend.indexer as indexer
    monkeypatch.setattr(
        indexer,
        "build_shared_seed_topic_index",
        lambda _d, force=False: (_ for _ in ()).throw(RuntimeError("boom")),
        raising=False,
    )
    resp2 = client.post("/api/diagnostics/rebuild-shared-seed", json={"topic": "java"})
    assert resp2.status_code == 200
    assert diagnostics._rebuild_shared_seed_running is False


# ── L-3 & L-12: shared_seed lookup, dotfile rejection, 0o600 temp creation ──


def test_l3_resolve_topic_index_state_uses_shared_seed_task_id_directly(monkeypatch, tmp_path):
    monkeypatch.setattr(knowledge, "seed_topic_dir", lambda d: tmp_path if d == "java_dir" else None)
    monkeypatch.setattr(knowledge, "topic_index_exists", lambda _t, _u: False)

    other_user_task = TaskStatus(
        task_id="rebuild:other-user:java",
        user_id="other-user",
        topic="java",
        label="other",
        state="running",
        submitted_at=100.0,
    )
    # Other user's task must NOT make this user's topic look "building"
    state, pos, _err = knowledge._resolve_topic_index_state(
        "java",
        "java_dir",
        "me",
        shared_mode=True,
        file_count=3,
        chunk_count=0,
        pending_positions={},
        by_task_id={other_user_task.task_id: other_user_task},
        durable_statuses={},
    )
    assert state == "queued"
    assert pos is None

    # Actual shared_seed:{topic_dir_name} task IS recognized
    shared_task = TaskStatus(
        task_id="shared_seed:java_dir",
        user_id="",
        topic="java_dir",
        label="shared",
        state="running",
        submitted_at=101.0,
    )
    state2, pos2, _err2 = knowledge._resolve_topic_index_state(
        "java",
        "java_dir",
        "me",
        shared_mode=True,
        file_count=3,
        chunk_count=0,
        pending_positions={},
        by_task_id={shared_task.task_id: shared_task},
        durable_statuses={},
    )
    assert state2 == "building"
    assert pos2 is None


@pytest.mark.parametrize("bad_name", [".env", ".hidden.md", ".seed_knowledge.json", "..", "."])
def test_l3_validate_filename_rejects_dotfiles(bad_name):
    with pytest.raises(HTTPException) as exc_info:
        knowledge._validate_filename(bad_name)
    assert exc_info.value.status_code == 400


def test_l12_ai_config_write_and_bump_creates_temp_file_with_0600(monkeypatch, tmp_path):
    target = tmp_path / "ai_config.json"
    monkeypatch.setattr(ai_config, "AI_CONFIG_PATH", target)
    monkeypatch.setattr(ai_config, "_cache", {"llm": {"channels": [{"id": "c1", "keys": ["sk-secret"]}]}})

    opened_modes: list[int] = []
    real_open = os.open

    def spy_open(path, flags, mode=0o777):
        if str(path).startswith(str(target)):
            opened_modes.append(mode)
        return real_open(path, flags, mode)

    monkeypatch.setattr(ai_config.os, "open", spy_open)
    ai_config._write_and_bump()

    assert opened_modes == [0o600]
    assert target.exists()
    assert json.loads(target.read_text(encoding="utf-8"))["llm"]["channels"][0]["keys"] == ["sk-secret"]
    if os.name != "nt":
        assert (target.stat().st_mode & 0o777) == 0o600
