"""Regression tests for auth audit fixes (H-11, M-22, L-11)."""
from __future__ import annotations

import hmac
import sqlite3

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from backend import auth
from backend.routers import auth as auth_router
from backend.storage import auth_rate_limit_store, database


def _request(peer: str = "203.0.113.50") -> Request:
    return Request({
        "type": "http",
        "method": "PUT",
        "path": "/api/auth/profile",
        "query_string": b"",
        "headers": [],
        "client": (peer, 12345),
        "server": ("testserver", 80),
        "scheme": "http",
    })


@pytest.fixture
def isolated_auth_db(tmp_path, monkeypatch):
    original_conn = getattr(database._local, "conn", None)
    db_path = tmp_path / "auth-audit.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    database._local.conn = None
    database.init_all_tables()
    limiter_path = tmp_path / "auth-limits.db"
    limiter_path.touch()
    monkeypatch.setattr(auth_rate_limit_store, "_db_path", lambda: limiter_path)
    monkeypatch.setattr(auth, "_init_user_knowledge", lambda _uid: None)
    monkeypatch.setattr(auth_router, "log_event", lambda *a, **k: None)
    try:
        yield database.get_db()
    finally:
        conn = getattr(database._local, "conn", None)
        if conn is not None:
            conn.close()
        database._local.conn = original_conn


def test_create_user_rolls_back_transaction_before_raising_409(isolated_auth_db, monkeypatch):
    conn = isolated_auth_db
    monkeypatch.setattr(auth.settings, "allow_registration", True)
    monkeypatch.setattr(auth.settings, "invite_code", "")

    created = auth.create_user("dup@example.com", "strong-password-123", name="First")
    assert created["email"] == "dup@example.com"

    with pytest.raises(HTTPException) as exc_info:
        auth.create_user("dup@example.com", "strong-password-123", name="Second")
    assert exc_info.value.status_code == 409
    assert conn.in_transaction is False


def test_update_user_profile_verifies_password_before_email_uniqueness_or_default_email(
    isolated_auth_db, monkeypatch,
):
    conn = isolated_auth_db
    monkeypatch.setattr(auth.settings, "default_email", "owner@example.com")
    pw_hash = auth._hash_password("correct-password-123")
    conn.executemany(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        [
            ("user-a", "alice@example.com", pw_hash, "Alice"),
            ("user-b", "taken@example.com", pw_hash, "Bob"),
        ],
    )
    conn.commit()

    # Missing current_password must return 400 identically whether the target
    # email is taken, DEFAULT_EMAIL, or unused (no 409 vs 400 enumeration oracle).
    for target_email in ("taken@example.com", "owner@example.com", "available@example.com"):
        with pytest.raises(HTTPException) as missing_exc:
            auth.update_user_profile("user-a", name="Changed", email=target_email)
        assert missing_exc.value.status_code == 400
        assert "required" in missing_exc.value.detail

        with pytest.raises(HTTPException) as wrong_exc:
            auth.update_user_profile(
                "user-a", name="Changed", email=target_email, current_password="wrong-guess",
            )
        assert wrong_exc.value.status_code == 400
        assert "incorrect" in wrong_exc.value.detail

    # Name was never partially updated.
    row = conn.execute("SELECT name, email FROM users WHERE id = 'user-a'").fetchone()
    assert tuple(row) == ("Alice", "alice@example.com")

    # With the valid current_password, uniqueness & DEFAULT_EMAIL still return 409.
    for conflict_email in ("taken@example.com", "owner@example.com"):
        with pytest.raises(HTTPException) as conflict_exc:
            auth.update_user_profile(
                "user-a", name="Changed", email=conflict_email,
                current_password="correct-password-123",
            )
        assert conflict_exc.value.status_code == 409

    # Unchanged email + name update succeeds without current_password.
    updated_name = auth.update_user_profile("user-a", name="Alice Renamed", email="alice@example.com")
    assert updated_name["name"] == "Alice Renamed"
    assert updated_name["_email_changed"] is False


def test_update_profile_route_rate_limits_email_change_even_without_password(
    isolated_auth_db, monkeypatch,
):
    conn = isolated_auth_db
    monkeypatch.setattr(auth_router, "_PASSWORD_CHANGE_MAX_ATTEMPTS", 2)
    pw_hash = auth._hash_password("correct-password-123")
    conn.execute(
        "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
        ("deadbeef", "alice@example.com", pw_hash, "Alice"),
    )
    conn.commit()
    req = _request()

    # Name-only edit sending the unchanged email does NOT consume the rate-limit budget.
    for idx in range(4):
        resp = auth_router.update_profile(
            auth_router.UpdateProfileRequest(name=f"Alice-{idx}", email="alice@example.com"),
            req,
            "deadbeef",
        )
        assert resp["ok"] is True

    # Email-change attempts WITHOUT current_password DO consume the shared rate-limit budget.
    for idx in range(2):
        with pytest.raises(HTTPException) as bad:
            auth_router.update_profile(
                auth_router.UpdateProfileRequest(email=f"probe-{idx}@example.com"),
                req,
                "deadbeef",
            )
        assert bad.value.status_code == 400

    with pytest.raises(HTTPException) as limited:
        auth_router.update_profile(
            auth_router.UpdateProfileRequest(email="probe-3@example.com"),
            req,
            "deadbeef",
        )
    assert limited.value.status_code == 429


def test_invite_code_uses_constant_time_comparison(isolated_auth_db, monkeypatch):
    monkeypatch.setattr(auth.settings, "allow_registration", True)
    monkeypatch.setattr(auth.settings, "invite_code", "secret-invite-2026")
    calls = []
    real_compare = hmac.compare_digest

    def spy_compare(a, b):
        calls.append((a, b))
        return real_compare(a, b)

    monkeypatch.setattr(auth.hmac, "compare_digest", spy_compare)

    with pytest.raises(HTTPException) as wrong:
        auth.create_user("u1@example.com", "strong-password-123", invite_code="wrong")
    assert wrong.value.status_code == 403
    assert len(calls) == 1

    created = auth.create_user(
        "u1@example.com", "strong-password-123", invite_code="  secret-invite-2026  ",
    )
    assert created["email"] == "u1@example.com"
    assert len(calls) == 2


def test_validate_new_password_rejects_public_defaults_and_enforces_prod_length(monkeypatch):
    # Development mode allows 6+ chars, but still rejects known public defaults like "legend".
    monkeypatch.setattr(auth.settings, "app_env", "development")
    auth.validate_new_password("abcdef")
    with pytest.raises(HTTPException) as short_dev:
        auth.validate_new_password("abcde")
    assert short_dev.value.status_code == 422

    for default_pw in ("legend", "LEGEND", " legend "):
        with pytest.raises(HTTPException) as default_exc:
            auth.validate_new_password(default_pw)
        assert default_exc.value.status_code == 422

    # Production mode enforces >= 12 characters.
    monkeypatch.setattr(auth.settings, "app_env", "production")
    with pytest.raises(HTTPException) as short_prod:
        auth.validate_new_password("short123456")  # 11 chars
    assert short_prod.value.status_code == 422
    assert "12" in short_prod.value.detail
    auth.validate_new_password("strongpass12")  # 12 chars
