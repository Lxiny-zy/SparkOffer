import hashlib
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request

from backend import auth, rate_limit
from backend.config import Settings
from backend.routers import auth as auth_router
from backend.storage import auth_rate_limit_store
from backend.storage.sessions import new_session_id


@pytest.mark.parametrize(
    "field,value",
    [
        ("embedding_queue_workers", 0),
        ("embedding_queue_max_size", 0),
        ("index_cache_max_size", 0),
        ("index_cache_ttl_seconds", 0),
        ("error_ring_size", 0),
        ("maintenance_interval_hours", 0),
        ("retention_days_rag_metrics", -1),
    ],
)
def test_resource_settings_reject_invalid_bounds(field, value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="development", **{field: value})


def _request(peer: str, **headers: str) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "headers": [
            (name.lower().replace("_", "-").encode(), value.encode())
            for name, value in headers.items()
        ],
        "client": (peer, 12345),
        "server": ("testserver", 80),
        "scheme": "http",
    }
    return Request(scope)


def test_production_rejects_public_auth_defaults():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="change-me-in-production",
        default_password="legend",
        cors_allow_origins="*",
        vector_backend="numpy",
    )

    with pytest.raises(RuntimeError, match="Refusing to start"):
        configured.validate_security_settings()


def test_explicit_development_mode_allows_defaults_with_warnings():
    configured = Settings(
        _env_file=None,
        app_env="development",
        jwt_secret="change-me-in-production",
        default_password="legend",
        cors_allow_origins="*",
        vector_backend="numpy",
    )

    issues = configured.validate_security_settings()

    assert len(issues) == 3


def test_passwords_over_bcrypt_utf8_limit_are_rejected_cleanly():
    too_long = "密" * 25  # 75 UTF-8 bytes, despite being only 25 characters.

    with pytest.raises(HTTPException) as exc_info:
        auth.validate_new_password(too_long)

    assert exc_info.value.status_code == 422
    assert "72 UTF-8 bytes" in str(exc_info.value.detail)
    valid_hash = auth._hash_password("valid-password")
    assert auth._verify_password(too_long, valid_hash) is False


def test_production_rejects_bcrypt_incompatible_default_password():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="a-private-jwt-secret",
        default_password="密" * 25,
        cors_allow_origins="https://app.example.com",
        vector_backend="numpy",
    )

    with pytest.raises(RuntimeError, match="72-byte"):
        configured.validate_security_settings()


def test_production_qdrant_requires_api_key():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="a-private-jwt-secret",
        default_password="a-private-password",
        cors_allow_origins="https://app.example.com",
        vector_backend="qdrant",
        qdrant_url="http://qdrant:6333",
        qdrant_api_key="",
    )

    with pytest.raises(RuntimeError, match="QDRANT_API_KEY"):
        configured.validate_security_settings()


def test_qdrant_readiness_retries_after_transient_probe_failure(monkeypatch):
    import backend.indexer as indexer

    class ProbeClient:
        calls = 0

        def get_collections(self):
            self.calls += 1
            if self.calls == 1:
                raise OSError("qdrant still starting")
            return object()

    client = ProbeClient()
    clock = iter((1.0, 1.0, 1.0, 12.0, 12.0))
    monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: True)
    monkeypatch.setattr(indexer, "_get_qdrant_client", lambda: client)
    monkeypatch.setattr(indexer.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(indexer, "_kb_qdrant_healthy", None)
    monkeypatch.setattr(indexer, "_kb_qdrant_checked_at", 0.0)

    assert indexer._qdrant_kb_available() is False
    assert indexer._qdrant_kb_available() is False  # cached within TTL
    assert indexer._qdrant_kb_available() is True   # retried after TTL
    assert client.calls == 2


def test_production_rejects_empty_cors_allowlist():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="a-private-jwt-secret",
        default_password="a-private-password",
        cors_allow_origins="",
        vector_backend="numpy",
    )

    with pytest.raises(RuntimeError, match="CORS_ALLOW_ORIGINS"):
        configured.validate_security_settings()


def test_production_rejects_short_jwt_secret():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="too-short",
        default_password="a-private-password",
        cors_allow_origins="https://app.example.com",
        vector_backend="numpy",
    )

    with pytest.raises(RuntimeError, match="at least 32"):
        configured.validate_security_settings()


def test_production_rejects_weak_bootstrap_password():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="x" * 32,
        default_password="1234567890",
        cors_allow_origins="https://app.example.com",
        vector_backend="numpy",
    )

    with pytest.raises(RuntimeError, match="at least 12"):
        configured.validate_security_settings()


def test_production_rejects_short_qdrant_key():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="x" * 32,
        default_password="a-private-password",
        cors_allow_origins="https://app.example.com",
        vector_backend="qdrant",
        qdrant_url="http://qdrant:6333",
        qdrant_api_key="too-short",
    )

    with pytest.raises(RuntimeError, match="QDRANT_API_KEY.*32"):
        configured.validate_security_settings()


def test_production_rejects_plaintext_public_cors_origin():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="x" * 32,
        default_password="a-private-password",
        cors_allow_origins="http://app.example.com",
        vector_backend="numpy",
    )

    with pytest.raises(RuntimeError, match="must use HTTPS"):
        configured.validate_security_settings()


def test_production_allows_plaintext_loopback_cors_origin():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="x" * 32,
        default_password="a-private-password",
        cors_allow_origins="http://127.0.0.1:9000",
        vector_backend="numpy",
    )

    assert configured.validate_security_settings() == []


@pytest.mark.parametrize(
    "origin",
    ["null", "https://app.example.com/path", "javascript://app.example.com"],
)
def test_production_rejects_malformed_cors_origins(origin):
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="x" * 32,
        default_password="a-private-password",
        cors_allow_origins=origin,
        vector_backend="numpy",
    )

    with pytest.raises(RuntimeError, match="invalid browser origins"):
        configured.validate_security_settings()


def test_production_rejects_catch_all_trusted_proxy_network():
    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="x" * 32,
        default_password="a-private-password",
        cors_allow_origins="https://app.example.com",
        trusted_proxy_cidrs="0.0.0.0/0",
        vector_backend="numpy",
    )

    with pytest.raises(RuntimeError, match="must not trust the entire"):
        configured.validate_security_settings()


def test_client_ip_ignores_headers_from_untrusted_peer(monkeypatch):
    monkeypatch.setattr(auth_router.settings, "trusted_proxy_cidrs", "10.0.0.0/24")
    request = _request("203.0.113.7", x_real_ip="198.51.100.9")

    assert auth_router.client_ip(request) == "203.0.113.7"


def test_client_ip_accepts_valid_header_from_trusted_peer(monkeypatch):
    monkeypatch.setattr(auth_router.settings, "trusted_proxy_cidrs", "10.0.0.10/32")
    request = _request("10.0.0.10", x_real_ip="198.51.100.9")

    assert auth_router.client_ip(request) == "198.51.100.9"


def test_client_ip_rejects_malformed_forwarded_value(monkeypatch):
    monkeypatch.setattr(auth_router.settings, "trusted_proxy_cidrs", "10.0.0.10/32")
    request = _request("10.0.0.10", x_real_ip="not-an-ip")

    assert auth_router.client_ip(request) == "10.0.0.10"


def test_client_ip_ignores_spoofed_leftmost_forwarded_value(monkeypatch):
    monkeypatch.setattr(auth_router.settings, "trusted_proxy_cidrs", "10.0.0.10/32")
    request = _request(
        "10.0.0.10",
        x_forwarded_for="192.0.2.123, 198.51.100.9",
    )

    assert auth_router.client_ip(request) == "198.51.100.9"


def test_client_ip_walks_across_multiple_trusted_proxies(monkeypatch):
    monkeypatch.setattr(auth_router.settings, "trusted_proxy_cidrs", "10.0.0.0/24")
    request = _request(
        "10.0.0.10",
        x_forwarded_for="198.51.100.9, 10.0.0.20",
    )

    assert auth_router.client_ip(request) == "198.51.100.9"


def test_client_ip_stops_before_spoofed_garbage_left_of_untrusted_client(monkeypatch):
    monkeypatch.setattr(
        auth_router.settings,
        "trusted_proxy_cidrs",
        "172.30.10.1/32,172.30.10.10/32",
    )
    single_header = _request(
        "172.30.10.10",
        x_forwarded_for="x, 203.0.113.50, 172.30.10.1",
    )
    assert auth_router.client_ip(single_header) == "203.0.113.50"

    duplicate_headers = Request({
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "headers": [
            (b"x-forwarded-for", b"x, 203.0.113.50"),
            (b"x-forwarded-for", b"172.30.10.1"),
        ],
        "client": ("172.30.10.10", 12345),
        "server": ("testserver", 80),
        "scheme": "http",
    })
    assert auth_router.client_ip(duplicate_headers) == "203.0.113.50"

    malformed_trusted_hop = _request(
        "172.30.10.10",
        x_forwarded_for="203.0.113.50, not-an-ip, 172.30.10.1",
    )
    assert auth_router.client_ip(malformed_trusted_hop) == "172.30.10.1"


def test_public_ingress_nginx_sets_forwarded_for_from_remote_addr():
    from pathlib import Path

    conf = (Path(__file__).resolve().parent.parent / "deploy" / "nginx" / "offer-sse.conf").read_text(encoding="utf-8")
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in conf
    assert "$proxy_add_x_forwarded_for" not in conf


@pytest.fixture(autouse=True)
def clear_rate_limit_buckets(monkeypatch, tmp_path):
    with rate_limit._LOCK:
        rate_limit._BUCKETS.clear()
    limiter_path = tmp_path / "auth-limits.sqlite3"
    limiter_path.touch()
    monkeypatch.setattr(auth_rate_limit_store, "_db_path", lambda: limiter_path)
    yield
    with rate_limit._LOCK:
        rate_limit._BUCKETS.clear()


def test_rate_limiter_hard_caps_active_bucket_count(monkeypatch):
    monkeypatch.setattr(rate_limit, "_MAX_BUCKETS", 3)

    for index in range(12):
        assert rate_limit.check_and_record(f"key-{index}", 5, 900)

    assert len(rate_limit._BUCKETS) == 3
    assert list(rate_limit._BUCKETS) == ["key-9", "key-10", "key-11"]


def test_rate_limiter_prunes_each_bucket_using_its_own_window(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(rate_limit, "_MAX_BUCKETS", 2)
    rate_limit.record_failure("short", window_seconds=1)
    rate_limit.record_failure("long", window_seconds=100)

    now[0] = 2.0
    rate_limit.record_failure("new", window_seconds=100)

    assert "short" not in rate_limit._BUCKETS
    assert "long" in rate_limit._BUCKETS
    assert "new" in rate_limit._BUCKETS


def test_login_rate_limit_reserves_account_and_ip_slots_atomically(monkeypatch):
    monkeypatch.setattr(auth_router, "authenticate_user", lambda *_args: None)
    monkeypatch.setattr(auth_router, "log_event", lambda *args, **kwargs: None)

    def attempt(_index):
        try:
            auth_router.login(
                auth_router.LoginRequest(email="user@example.com", password="wrong"),
                _request("203.0.113.9"),
            )
        except HTTPException as exc:
            return exc.status_code
        return 200

    with ThreadPoolExecutor(max_workers=20) as pool:
        statuses = list(pool.map(attempt, range(20)))

    assert statuses.count(401) == 5
    assert statuses.count(429) == 15


def test_auth_routes_fail_closed_when_durable_limiter_is_unavailable(monkeypatch):
    monkeypatch.setattr(auth_router, "log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        auth_router.auth_rate_limit_store,
        "reserve_many",
        lambda *_args: (_ for _ in ()).throw(
            auth_router.auth_rate_limit_store.RateLimitStoreUnavailable("locked")
        ),
    )
    monkeypatch.setattr(
        auth_router, "authenticate_user",
        lambda *_args: pytest.fail("login must not proceed without durable rate limiting"),
    )

    with pytest.raises(HTTPException) as exc_info:
        auth_router.login(
            auth_router.LoginRequest(email="user@example.com", password="candidate"),
            _request("203.0.113.8"),
        )
    assert exc_info.value.status_code == 503

    monkeypatch.setattr(
        auth_router.auth_rate_limit_store,
        "check_and_record",
        lambda *_args: (_ for _ in ()).throw(
            auth_router.auth_rate_limit_store.RateLimitStoreUnavailable("locked")
        ),
    )
    with pytest.raises(HTTPException) as register_error:
        auth_router.register(
            auth_router.RegisterRequest(
                email="user@example.com", password="candidate", name="User",
            ),
            _request("203.0.113.8"),
        )
    assert register_error.value.status_code == 503


def test_password_revalidation_routes_fail_closed_when_durable_store_is_unavailable(
    monkeypatch,
):
    monkeypatch.setattr(auth_router, "log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        auth_rate_limit_store,
        "check_and_record",
        lambda *_args: (_ for _ in ()).throw(
            auth_rate_limit_store.RateLimitStoreUnavailable("locked")
        ),
    )
    monkeypatch.setattr(
        auth_router, "change_user_password",
        lambda *_args: pytest.fail("password mutation must not run without its limiter"),
    )
    monkeypatch.setattr(
        auth_router, "update_user_profile",
        lambda *_args, **_kwargs: pytest.fail("email update must not run without its limiter"),
    )

    with pytest.raises(HTTPException) as password_error:
        auth_router.change_password(
            auth_router.ChangePasswordRequest(
                current_password="candidate", new_password="new-password",
            ),
            _request("203.0.113.11"),
            "deadbeef",
        )
    assert password_error.value.status_code == 503

    email_request = type("RequestModel", (), {
        "name": "User", "email": "new@example.com", "current_password": "candidate",
    })()
    with pytest.raises(HTTPException) as email_error:
        auth_router.update_profile(email_request, _request("203.0.113.11"), "deadbeef")
    assert email_error.value.status_code == 503


def test_global_limiter_capacity_maps_to_service_unavailable(monkeypatch):
    monkeypatch.setattr(auth_rate_limit_store, "_MAX_ACTIVE_EVENTS", 0)
    monkeypatch.setattr(auth_router, "log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        auth_router, "authenticate_user",
        lambda *_args: pytest.fail("login must not proceed when limiter capacity is exhausted"),
    )

    with pytest.raises(HTTPException) as exc_info:
        auth_router.login(
            auth_router.LoginRequest(email="user@example.com", password="candidate"),
            _request("203.0.113.7"),
        )

    assert exc_info.value.status_code == 503


def test_registration_route_uses_the_durable_ip_bucket(monkeypatch):
    calls = []
    monkeypatch.setattr(auth_router, "_REGISTER_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(auth_router, "_REGISTER_WINDOW_S", 60)
    monkeypatch.setattr(auth_router, "log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        auth_router, "create_user",
        lambda *args: calls.append(args) or (_ for _ in ()).throw(HTTPException(403, "fixture")),
    )
    request = _request("198.51.100.45")
    body = auth_router.RegisterRequest(
        email="user@example.com", password="private-password", name="User",
    )

    with pytest.raises(HTTPException) as first:
        auth_router.register(body, request)
    assert first.value.status_code == 403
    with pytest.raises(HTTPException) as second:
        auth_router.register(body, request)
    assert second.value.status_code == 429
    assert len(calls) == 1


def test_successful_login_releases_its_own_concurrent_reservation(monkeypatch):
    clock = threading.local()
    successful_auth_started = threading.Event()
    finish_successful_auth = threading.Event()

    monkeypatch.setattr(auth_rate_limit_store, "_utc_epoch_now", lambda: clock.now)
    monkeypatch.setattr(auth_router, "log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(auth_router, "create_token", lambda _user_id: "token")

    def authenticate(_email, password):
        if password == "success":
            successful_auth_started.set()
            assert finish_successful_auth.wait(timeout=2)
            return {"id": "user-id", "email": "user@example.com"}
        return None

    monkeypatch.setattr(auth_router, "authenticate_user", authenticate)

    def attempt(password, timestamp):
        clock.now = timestamp
        try:
            auth_router.login(
                auth_router.LoginRequest(
                    email="user@example.com", password=password
                ),
                _request("203.0.113.10"),
            )
        except HTTPException as exc:
            return exc.status_code
        return 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        success = pool.submit(attempt, "success", 10.0)
        assert successful_auth_started.wait(timeout=2)

        # This failure reserves the same account/IP buckets after the success
        # request, but completes while the successful bcrypt check is blocked.
        failure = pool.submit(attempt, "failure", 20.0)
        assert failure.result(timeout=2) == 401

        finish_successful_auth.set()
        assert success.result(timeout=2) == 200

    account_hash = auth_rate_limit_store._bucket_digest(
        f"login:203.0.113.10:{hashlib.sha256(b'user@example.com').hexdigest()[:20]}"
    )
    ip_hash = auth_rate_limit_store._bucket_digest("login-ip:203.0.113.10")
    with sqlite3.connect(str(auth_rate_limit_store._db_path())) as conn:
        remaining_events = conn.execute(
            "SELECT bucket_hash, event_id, created_at FROM auth_rate_limit_events "
            "WHERE bucket_hash IN (?, ?) ORDER BY bucket_hash",
            (account_hash, ip_hash),
        ).fetchall()

    # Both buckets retain the actual failure at t=20. A positional pop would
    # remove that newer failure and leave the successful t=10 reservation.
    assert len(remaining_events) == 2
    assert {row[0] for row in remaining_events} == {account_hash, ip_hash}
    assert all(row[2] == 20.0 for row in remaining_events)


def test_unknown_login_email_still_runs_bcrypt_verification(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE, password TEXT, "
        "name TEXT, token_version INTEGER NOT NULL DEFAULT 0)"
    )
    conn.commit()
    monkeypatch.setattr(auth, "get_db", lambda: conn)

    checked_hashes = []
    real_verify = auth._verify_password

    def verify(password, hashed):
        checked_hashes.append(hashed)
        return real_verify(password, hashed)

    monkeypatch.setattr(auth, "_verify_password", verify)

    assert auth.authenticate_user("missing@example.com", "candidate-password") is None
    assert checked_hashes == [auth._DUMMY_PASSWORD_HASH]


def test_check_and_record_many_keeps_boolean_compatibility():
    limits = [("first", 1, 60), ("second", 1, 60)]

    assert rate_limit.check_and_record_many(limits) is True
    assert rate_limit.check_and_record_many(limits) is False


def test_reserve_many_rejects_nonpositive_limits_without_creating_buckets():
    assert rate_limit.reserve_many([("zero", 0, 60)]) == (False, None)
    assert rate_limit.reserve_many([("negative", -1, 60)]) == (False, None)

    with rate_limit._LOCK:
        assert "zero" not in rate_limit._BUCKETS
        assert "negative" not in rate_limit._BUCKETS


def test_deleted_user_token_is_rejected(monkeypatch):
    monkeypatch.setattr(auth.settings, "jwt_secret", "test-secret")
    token = auth.create_token("deadbeef")
    monkeypatch.setattr(auth, "get_user_by_id", lambda _user_id: None)
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    with pytest.raises(HTTPException) as exc_info:
        auth.get_current_user(credentials)

    assert exc_info.value.status_code == 401


def test_auth_user_responses_hide_internal_token_version(monkeypatch):
    internal = {
        "id": "deadbeef",
        "email": "user@example.com",
        "name": "User",
        "_token_version": 7,
    }
    monkeypatch.setattr(auth_router, "get_user_by_id", lambda _user_id: dict(internal))
    monkeypatch.setattr(
        auth_router, "update_user_profile", lambda *_args, **_kwargs: dict(internal),
    )
    monkeypatch.setattr(auth_router, "log_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(auth_router, "create_token", lambda _user_id, version: f"token-{version}")

    me = auth_router.get_me("deadbeef")
    updated = auth_router.update_profile(
        type("RequestModel", (), {"name": "User", "email": None, "current_password": None})(),
        _request("127.0.0.1"),
        "deadbeef",
    )

    assert "_token_version" not in me
    assert "_token_version" not in updated["user"]
    assert "token" not in updated


def test_email_profile_update_returns_only_its_committed_generation_token(monkeypatch):
    user = {
        "id": "deadbeef", "email": "new@example.com", "name": "User",
        "_token_version": 8, "_email_changed": True,
    }
    monkeypatch.setattr(auth_router, "update_user_profile", lambda *_args, **_kwargs: dict(user))
    monkeypatch.setattr(auth_router, "log_event", lambda *args, **kwargs: None)
    issued = []
    monkeypatch.setattr(
        auth_router, "create_token",
        lambda user_id, version: issued.append((user_id, version)) or f"token-{version}",
    )

    response = auth_router.update_profile(
        type("RequestModel", (), {
            "name": "User", "email": "new@example.com", "current_password": None,
        })(),
        _request("127.0.0.1"),
        "deadbeef",
    )

    assert response["token"] == "token-8"
    assert issued == [("deadbeef", 8)]
    assert "_token_version" not in response["user"]


def test_email_change_requires_current_password_and_revokes_old_tokens(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE, password TEXT, "
        "name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, "
        "token_version INTEGER NOT NULL DEFAULT 0)"
    )
    user_id = "deadbeef"
    conn.execute(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        (user_id, "current@example.com", auth._hash_password("current-password"), "Original"),
    )
    conn.commit()
    monkeypatch.setattr(auth, "get_db", lambda: conn)
    monkeypatch.setattr(auth.settings, "jwt_secret", "test-secret")

    old_credentials = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=auth.create_token(user_id, 0),
    )
    with pytest.raises(HTTPException) as missing:
        auth.update_user_profile(user_id, name="Changed", email="new@example.com")
    assert missing.value.status_code == 400
    with pytest.raises(HTTPException) as wrong:
        auth.update_user_profile(
            user_id, name="Changed", email="new@example.com", current_password="wrong-password",
        )
    assert wrong.value.status_code == 400
    unchanged = conn.execute(
        "SELECT name, email, token_version FROM users WHERE id = ?", (user_id,),
    ).fetchone()
    assert tuple(unchanged) == ("Original", "current@example.com", 0)

    updated = auth.update_user_profile(
        user_id, name="Changed", email="new@example.com", current_password="current-password",
    )
    assert updated["email"] == "new@example.com"
    assert updated["_token_version"] == 1
    with pytest.raises(HTTPException) as revoked:
        auth.get_current_user(old_credentials)
    assert revoked.value.status_code == 401
    new_credentials = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=auth.create_token(user_id, updated["_token_version"]),
    )
    assert auth.get_current_user(new_credentials) == user_id


def test_email_change_compare_and_swap_rejects_concurrent_password_change(
    monkeypatch, tmp_path,
):
    db_path = tmp_path / "email-cas.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE, password TEXT, "
        "name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, "
        "token_version INTEGER NOT NULL DEFAULT 0)"
    )
    user_id = "deadbeef"
    old_hash = auth._hash_password("current-password")
    conn.execute(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        (user_id, "current@example.com", old_hash, "Original"),
    )
    conn.commit()

    class PasswordRacingConnection:
        def __init__(self):
            self.raced = False

        @property
        def in_transaction(self):
            return conn.in_transaction

        def execute(self, sql, parameters=()):
            if (
                sql.startswith("UPDATE users SET ")
                and "email = ?" in sql
                and "password = ? AND token_version = ?" in sql
                and not self.raced
            ):
                self.raced = True
                competitor = sqlite3.connect(db_path)
                try:
                    competitor.execute(
                        "UPDATE users SET password = ?, token_version = token_version + 1 "
                        "WHERE id = ?",
                        (auth._hash_password("concurrent-new-password"), user_id),
                    )
                    competitor.commit()
                finally:
                    competitor.close()
            return conn.execute(sql, parameters)

        def commit(self):
            conn.commit()

        def rollback(self):
            conn.rollback()

    racing_conn = PasswordRacingConnection()
    monkeypatch.setattr(auth, "get_db", lambda: racing_conn)

    with pytest.raises(HTTPException) as exc_info:
        auth.update_user_profile(
            user_id, name="Changed", email="new@example.com",
            current_password="current-password",
        )

    assert exc_info.value.status_code == 409
    assert "credentials changed" in exc_info.value.detail
    assert racing_conn.raced is True
    row = conn.execute(
        "SELECT email, name, token_version FROM users WHERE id = ?", (user_id,),
    ).fetchone()
    assert tuple(row) == ("current@example.com", "Original", 1)
    assert conn.in_transaction is False


def test_password_change_endpoint_is_rate_limited(monkeypatch):
    calls = []
    monkeypatch.setattr(auth_router, "_PASSWORD_CHANGE_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(auth_router, "change_user_password", lambda *args: calls.append(args) or None)
    monkeypatch.setattr(auth_router, "log_event", lambda *args, **kwargs: None)
    request = _request("203.0.113.22")
    body = auth_router.ChangePasswordRequest(
        current_password="incorrect-password", new_password="new-password",
    )

    with pytest.raises(HTTPException) as failed:
        auth_router.change_password(body, request, "deadbeef")
    assert failed.value.status_code == 400
    shared_bucket = auth_rate_limit_store._bucket_digest(
        "password-revalidation:deadbeef"
    )
    with sqlite3.connect(str(auth_rate_limit_store._db_path())) as conn:
        persisted = conn.execute(
            "SELECT COUNT(*) FROM auth_rate_limit_events WHERE bucket_hash = ?",
            (shared_bucket,),
        ).fetchone()[0]
    assert persisted == 1
    with pytest.raises(HTTPException) as limited:
        auth_router.change_password(body, request, "deadbeef")
    assert limited.value.status_code == 429
    assert len(calls) == 1

    monkeypatch.setattr(
        auth_router, "update_user_profile",
        lambda *_args, **_kwargs: pytest.fail("password-recheck bucket must block email verification"),
    )
    email_body = type("RequestModel", (), {
        "name": "User", "email": "new@example.com", "current_password": "guess",
    })()
    with pytest.raises(HTTPException) as shared_limited:
        auth_router.update_profile(email_body, request, "deadbeef")
    assert shared_limited.value.status_code == 429


def test_password_change_revokes_previously_issued_token(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE, password TEXT, "
        "name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, "
        "token_version INTEGER NOT NULL DEFAULT 0)"
    )
    user_id = "deadbeef"
    conn.execute(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, '')",
        (user_id, "user@example.com", auth._hash_password("old-password")),
    )
    conn.commit()
    monkeypatch.setattr(auth, "get_db", lambda: conn)
    monkeypatch.setattr(auth.settings, "jwt_secret", "test-secret")
    old_credentials = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=auth.create_token(user_id, 0),
    )

    new_version = auth.change_user_password(
        user_id, "old-password", "new-password",
    )

    assert new_version == 1
    with pytest.raises(HTTPException) as exc_info:
        auth.get_current_user(old_credentials)
    assert exc_info.value.status_code == 401
    new_credentials = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=auth.create_token(user_id, new_version),
    )
    assert auth.get_current_user(new_credentials) == user_id


@pytest.mark.parametrize(
    ("email", "expected_status"),
    [
        ("not-an-email", 422),
        ("taken@example.com", 409),
    ],
)
def test_profile_email_validation_does_not_partially_update_name(
    monkeypatch, email, expected_status
):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE, "
        "password TEXT, name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, "
        "token_version INTEGER NOT NULL DEFAULT 0)"
    )
    password_hash = auth._hash_password("CurrentPass!123")
    conn.executemany(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        [
            ("profile-user", "current@example.com", password_hash, "Original name"),
            ("other-user", "taken@example.com", password_hash, "Other user"),
        ],
    )
    conn.commit()
    monkeypatch.setattr(auth, "get_db", lambda: conn)

    with pytest.raises(HTTPException) as exc_info:
        auth.update_user_profile(
            "profile-user",
            name="Changed name",
            email=email,
            current_password="CurrentPass!123",
        )

    assert exc_info.value.status_code == expected_status
    row = conn.execute(
        "SELECT name, email FROM users WHERE id = 'profile-user'"
    ).fetchone()
    assert (row["name"], row["email"]) == ("Original name", "current@example.com")
    assert conn.in_transaction is False


def test_profile_email_unique_race_returns_conflict_and_rolls_back(
    monkeypatch, tmp_path
):
    db_path = tmp_path / "profile-race.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE, "
        "password TEXT, name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, "
        "token_version INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        ("profile-user", "current@example.com", auth._hash_password("profile-password"), "Original name"),
    )
    conn.commit()

    class RacingConnection:
        def __init__(self):
            self.raced = False

        @property
        def in_transaction(self):
            return conn.in_transaction

        def execute(self, sql, parameters=()):
            if sql.startswith("UPDATE users SET") and not self.raced:
                self.raced = True
                competitor = sqlite3.connect(db_path)
                try:
                    competitor.execute(
                        "INSERT INTO users (id, email, password, name) "
                        "VALUES (?, ?, '', ?)",
                        ("racing-user", "raced@example.com", "Racing user"),
                    )
                    competitor.commit()
                finally:
                    competitor.close()
            return conn.execute(sql, parameters)

        def commit(self):
            conn.commit()

        def rollback(self):
            conn.rollback()

    racing_conn = RacingConnection()
    monkeypatch.setattr(auth, "get_db", lambda: racing_conn)

    with pytest.raises(HTTPException) as exc_info:
        auth.update_user_profile(
            "profile-user", name="Changed name", email="raced@example.com",
            current_password="profile-password",
        )

    assert exc_info.value.status_code == 409
    assert racing_conn.raced is True
    row = conn.execute(
        "SELECT name, email FROM users WHERE id = 'profile-user'"
    ).fetchone()
    assert (row["name"], row["email"]) == ("Original name", "current@example.com")
    assert conn.in_transaction is False


@pytest.mark.parametrize("user_id", ["deadbeef", "a" * 32])
def test_tokens_accept_legacy_and_full_length_user_ids(monkeypatch, user_id):
    monkeypatch.setattr(auth.settings, "jwt_secret", "test-secret")
    monkeypatch.setattr(
        auth,
        "get_user_by_id",
        lambda candidate: {"id": candidate, "_token_version": 0},
    )
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials=auth.create_token(user_id),
    )

    assert auth.get_current_user(credentials) == user_id


def test_token_validation_fails_closed_when_record_version_is_missing(monkeypatch):
    monkeypatch.setattr(auth.settings, "jwt_secret", "test-secret")
    monkeypatch.setattr(auth, "get_user_by_id", lambda candidate: {"id": candidate})
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=auth.create_token("deadbeef", 0),
    )

    with pytest.raises(HTTPException) as exc_info:
        auth.get_current_user(credentials)

    assert exc_info.value.status_code == 503


def test_token_validation_fails_closed_when_identity_store_is_unavailable(monkeypatch):
    monkeypatch.setattr(auth.settings, "jwt_secret", "test-secret")

    def unavailable(_user_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(auth, "get_user_by_id", unavailable)
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=auth.create_token("deadbeef", 0),
    )

    with pytest.raises(HTTPException) as exc_info:
        auth.get_current_user(credentials)

    assert exc_info.value.status_code == 503
    assert "database is locked" not in str(exc_info.value.detail)


def test_new_user_and_default_user_ids_use_full_128_bits(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE, "
        "password TEXT, name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    monkeypatch.setattr(auth, "get_db", lambda: conn)
    monkeypatch.setattr(auth, "_init_user_knowledge", lambda _user_id: None)
    monkeypatch.setattr(auth.settings, "allow_registration", True)
    monkeypatch.setattr(auth.settings, "invite_code", "")

    created = auth.create_user("new@example.com", "private-password")

    assert len(created["id"]) == 32
    assert auth._USER_ID_PATTERN.fullmatch(created["id"])
    assert len(auth._default_user_id("owner@example.com")) == 32


def test_generated_session_ids_are_full_length_and_unique():
    generated = {new_session_id() for _ in range(1_000)}

    assert len(generated) == 1_000
    assert all(len(value) == 32 and auth._USER_ID_PATTERN.fullmatch(value) for value in generated)


def test_user_id_migration_rewrites_all_tables_and_user_directories(monkeypatch, tmp_path):
    monkeypatch.setattr(auth.settings, "base_dir", tmp_path)
    old_id = "default0"
    new_id = "0123abcd"
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE)")
    conn.execute("CREATE TABLE sessions (id INTEGER, user_id TEXT)")
    conn.execute("CREATE TABLE knowledge_cards (id TEXT, user_id TEXT, PRIMARY KEY (id, user_id))")
    conn.execute("CREATE TABLE audit_logs (id INTEGER, user_id TEXT)")
    conn.execute("INSERT INTO users VALUES (?, ?)", (old_id, "owner@example.com"))
    conn.execute("INSERT INTO sessions VALUES (1, ?)", (old_id,))
    conn.execute("INSERT INTO knowledge_cards VALUES ('card', ?)", (old_id,))
    conn.execute("INSERT INTO audit_logs VALUES (1, ?)", (old_id,))
    conn.commit()

    old_user_dir = tmp_path / "data" / "users" / old_id
    new_user_dir = tmp_path / "data" / "users" / new_id
    old_user_dir.mkdir(parents=True)
    new_user_dir.mkdir(parents=True)
    (old_user_dir / "legacy.txt").write_text("legacy", encoding="utf-8")
    (new_user_dir / "keep.txt").write_text("keep", encoding="utf-8")
    old_notes = tmp_path / "data" / "qa_notes" / old_id
    new_notes = tmp_path / "data" / "qa_notes" / new_id
    old_notes.mkdir(parents=True)
    new_notes.mkdir(parents=True)
    (old_notes / "summary.md").write_text("summary", encoding="utf-8")

    changed = auth.migrate_user_id(conn, old_id, new_id)

    assert changed == 3
    assert conn.execute("SELECT id FROM users").fetchone()[0] == new_id
    for table in ("sessions", "knowledge_cards", "audit_logs"):
        assert conn.execute(f"SELECT user_id FROM {table}").fetchone()[0] == new_id
    assert (new_user_dir / "legacy.txt").read_text(encoding="utf-8") == "legacy"
    assert (new_user_dir / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert (new_notes / "summary.md").exists()
    assert not old_user_dir.exists()
    assert not old_notes.exists()


def test_user_id_migration_rolls_back_db_and_keeps_old_files_on_conflict(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(auth.settings, "base_dir", tmp_path)
    old_id = "default0"
    new_id = "0123abcd"
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE)")
    conn.execute(
        "CREATE TABLE cards (id TEXT, user_id TEXT, UNIQUE (id, user_id))"
    )
    conn.execute("INSERT INTO users VALUES (?, ?)", (old_id, "owner@example.com"))
    conn.execute("INSERT INTO cards VALUES ('same-card', ?)", (old_id,))
    conn.execute("INSERT INTO cards VALUES ('same-card', ?)", (new_id,))
    conn.commit()
    old_dir = tmp_path / "data" / "users" / old_id
    old_dir.mkdir(parents=True)
    (old_dir / "profile.json").write_text("{}", encoding="utf-8")

    with pytest.raises(sqlite3.IntegrityError):
        auth.migrate_user_id(conn, old_id, new_id)

    assert conn.execute("SELECT id FROM users").fetchone()[0] == old_id
    assert conn.execute(
        "SELECT COUNT(*) FROM cards WHERE user_id = ?", (old_id,)
    ).fetchone()[0] == 1
    assert (old_dir / "profile.json").exists()
    assert not (tmp_path / "data" / "users" / new_id).exists()


def test_user_id_migration_does_not_overwrite_conflicting_target_file(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(auth.settings, "base_dir", tmp_path)
    old_id = "default0"
    new_id = "0123abcd"
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE)")
    conn.execute("INSERT INTO users VALUES (?, ?)", (old_id, "owner@example.com"))
    conn.commit()
    old_dir = tmp_path / "data" / "users" / old_id
    new_dir = tmp_path / "data" / "users" / new_id
    old_dir.mkdir(parents=True)
    new_dir.mkdir(parents=True)
    (old_dir / "same.txt").write_text("legacy", encoding="utf-8")
    (new_dir / "same.txt").write_text("newer", encoding="utf-8")

    with pytest.raises(RuntimeError, match="content conflict"):
        auth.migrate_user_id(conn, old_id, new_id)

    assert conn.execute("SELECT id FROM users").fetchone()[0] == old_id
    assert (old_dir / "same.txt").read_text(encoding="utf-8") == "legacy"
    assert (new_dir / "same.txt").read_text(encoding="utf-8") == "newer"


def test_user_id_migration_removes_copies_when_commit_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(auth.settings, "base_dir", tmp_path)
    old_id = "default0"
    new_id = "0123abcd"
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE)")
    conn.execute("CREATE TABLE allowed_ids (id TEXT PRIMARY KEY)")
    conn.execute(
        "CREATE TABLE records (user_id TEXT REFERENCES allowed_ids(id) "
        "DEFERRABLE INITIALLY DEFERRED)"
    )
    conn.execute("INSERT INTO users VALUES (?, ?)", (old_id, "owner@example.com"))
    conn.execute("INSERT INTO allowed_ids VALUES (?)", (old_id,))
    conn.execute("INSERT INTO records VALUES (?)", (old_id,))
    conn.commit()
    old_dir = tmp_path / "data" / "users" / old_id
    new_dir = tmp_path / "data" / "users" / new_id
    old_dir.mkdir(parents=True)
    (old_dir / "profile.json").write_text("{}", encoding="utf-8")

    with pytest.raises(sqlite3.IntegrityError):
        auth.migrate_user_id(conn, old_id, new_id)

    assert conn.execute("SELECT id FROM users").fetchone()[0] == old_id
    assert conn.execute("SELECT user_id FROM records").fetchone()[0] == old_id
    assert (old_dir / "profile.json").exists()
    assert not new_dir.exists()


def test_knowledge_user_locks_are_sharded_and_weakly_referenced(monkeypatch):
    import asyncio
    import gc
    from backend.routers import knowledge

    monkeypatch.setattr(knowledge, "_upload_promote_lock", None)
    lock_a1 = knowledge._get_user_knowledge_lock("alice")
    lock_a2 = knowledge._get_user_knowledge_lock("alice")
    lock_b = knowledge._get_user_knowledge_lock("bob")

    assert lock_a1 is lock_a2
    assert lock_a1 is not lock_b
    assert isinstance(lock_a1, asyncio.Lock)

    del lock_a1, lock_a2, lock_b
    gc.collect()
    assert "alice" not in knowledge._user_quota_locks
    assert "bob" not in knowledge._user_quota_locks


def test_knowledge_core_create_update_and_generate_enforce_unified_quota(monkeypatch, tmp_path):
    import asyncio
    import json
    from backend.routers import knowledge

    monkeypatch.setattr(knowledge, "_upload_promote_lock", None)
    monkeypatch.setattr(type(knowledge.settings), "user_knowledge_path", lambda _s, uid: tmp_path / uid)
    monkeypatch.setattr(knowledge, "load_topics", lambda _uid: {"python": {"dir": "python", "name": "Python"}})
    monkeypatch.setattr(knowledge, "evict_topic_cache", lambda *a: None)
    monkeypatch.setattr(knowledge, "schedule_index_rebuild", lambda *a: None)
    monkeypatch.setattr(knowledge.settings, "knowledge_upload_quota_bytes", 12)
    monkeypatch.setattr(knowledge.settings, "knowledge_upload_max_files_per_user", 2)

    created = asyncio.run(knowledge.create_core_knowledge(
        "python",
        knowledge.KnowledgeCreateRequest(filename="a.md", content="123456"),
        user_id="alice",
    ))
    assert created["ok"] is True

    # Expanding beyond 12-byte quota via PUT /core/{filename} is rejected.
    with pytest.raises(HTTPException) as put_over:
        asyncio.run(knowledge.update_core_knowledge(
            "python", "a.md", {"content": "1234567890123"}, user_id="alice",
        ))
    assert put_over.value.status_code == 413
    assert (tmp_path / "alice" / "python" / "a.md").read_text(encoding="utf-8") == "123456"

    # Shrinking an existing file remains allowed even if quota is later tightened.
    monkeypatch.setattr(knowledge.settings, "knowledge_upload_quota_bytes", 4)
    shrunk = asyncio.run(knowledge.update_core_knowledge(
        "python", "a.md", {"content": "123"}, user_id="alice",
    ))
    assert shrunk["ok"] is True

    # Restoring byte cap to 12 and adding second file reaches file cap (2).
    monkeypatch.setattr(knowledge.settings, "knowledge_upload_quota_bytes", 12)
    asyncio.run(knowledge.create_core_knowledge(
        "python",
        knowledge.KnowledgeCreateRequest(filename="b.md", content="45"),
        user_id="alice",
    ))
    with pytest.raises(HTTPException) as post_over_files:
        asyncio.run(knowledge.create_core_knowledge(
            "python",
            knowledge.KnowledgeCreateRequest(filename="c.md", content="6"),
            user_id="alice",
        ))
    assert post_over_files.value.status_code == 413

    # POST /{topic}/generate rejects when creating README.md would exceed file cap.
    with pytest.raises(HTTPException) as gen_preflight:
        asyncio.run(knowledge.generate_core_knowledge("python", user_id="alice"))
    assert gen_preflight.value.status_code == 413

    # When file cap allows README.md but generated bytes exceed remaining quota,
    # SSE returns an error event and does not persist README.md.
    monkeypatch.setattr(knowledge.settings, "knowledge_upload_max_files_per_user", 5)
    from backend.utils import sse_helpers

    async def fake_stream(*_args, **_kwargs):
        yield ("result", "x" * 50)

    monkeypatch.setattr(sse_helpers, "stream_llm_sse", fake_stream)

    async def consume_generate():
        resp = await knowledge.generate_core_knowledge("python", user_id="alice")
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk)
        return [
            json.loads(line[6:])
            for line in "".join(chunks).splitlines()
            if line.startswith("data: ")
        ]

    events = asyncio.run(consume_generate())
    assert any(ev.get("type") == "error" for ev in events)
    assert not (tmp_path / "alice" / "python" / "README.md").exists()


def test_knowledge_doc_size_aligns_utf8_bytes_with_single_core_read_limit():
    from backend.routers import knowledge

    assert knowledge.MAX_SINGLE_CORE_READ_BYTES == 960 * 1024
    # 350k CJK chars < 960k chars, yet > 1 MiB in UTF-8 bytes -> must reject with 413.
    cjk_over = "中" * 350_000
    assert len(cjk_over) < knowledge.MAX_SINGLE_CORE_READ_BYTES
    assert len(cjk_over.encode("utf-8")) > knowledge.MAX_SINGLE_CORE_READ_BYTES
    with pytest.raises(HTTPException) as exc_info:
        knowledge._check_doc_size(cjk_over)
    assert exc_info.value.status_code == 413
    knowledge._check_doc_size("a" * knowledge.MAX_SINGLE_CORE_READ_BYTES)
