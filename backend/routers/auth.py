"""Auth routes — login, register, config, account management.

Login, registration, and password revalidation use a durable SQLite
sliding-window limiter (per-account/IP, per-IP, and per-user respectively) and
write to the audit log. Forwarding headers are accepted only from explicitly
configured trusted proxy networks.
"""
import hashlib
import ipaddress

from fastapi import APIRouter, HTTPException, Depends, Request

from backend.models import RegisterRequest, LoginRequest, UpdateProfileRequest, ChangePasswordRequest
from backend.config import settings
from backend.auth import (
    create_user, authenticate_user, create_token, get_current_user,
    update_user_profile, change_user_password, get_user_by_id,
    validate_new_password,
)
from backend.storage import auth_rate_limit_store
from backend.storage.audit import log_event

router = APIRouter(prefix="/api")

# Sliding-window limits per client IP
_LOGIN_MAX_FAILURES = 5        # per (ip, email) — protects each account
_LOGIN_IP_MAX_FAILURES = 30    # per ip across all emails — slows credential spraying
_LOGIN_WINDOW_S = 900
_REGISTER_MAX_ATTEMPTS = 5     # attempts per window, success or not
_REGISTER_WINDOW_S = 3600
_PASSWORD_CHANGE_MAX_ATTEMPTS = 5
_PASSWORD_CHANGE_WINDOW_S = 900


def _check_password_revalidation_limit(user_id: str, request: Request, operation: str) -> None:
    """Share one per-user budget across operations that verify a password."""
    allowed = _durable_auth_limit(
        auth_rate_limit_store.check_and_record,
        f"password-revalidation:{user_id}",
        _PASSWORD_CHANGE_MAX_ATTEMPTS,
        _PASSWORD_CHANGE_WINDOW_S,
    )
    if not allowed:
        log_event(
            f"{operation}_rate_limited", user_id=user_id, ip=client_ip(request),
        )
        raise HTTPException(429, "Too many password verification attempts, try again later")


def _durable_auth_limit(operation, *args):
    """Fail closed with an explicit service error if SQLite cannot record limits."""
    try:
        return operation(*args)
    except (
        auth_rate_limit_store.RateLimitStoreUnavailable,
        auth_rate_limit_store.RateLimitCapacityExceeded,
    ) as exc:
        raise HTTPException(503, "Authentication service unavailable") from exc


def _public_user(user: dict) -> dict:
    """Remove internal authentication metadata from API responses."""
    return {key: value for key, value in user.items() if not key.startswith("_")}


def client_ip(request: Request) -> str:
    peer_host = request.client.host if request.client else "unknown"
    try:
        peer_ip = ipaddress.ip_address(peer_host)
    except ValueError:
        return peer_host

    try:
        trusted_networks = settings.trusted_proxy_networks()
        trusted = any(peer_ip in network for network in trusted_networks)
    except ValueError:
        # Startup validation normally catches this. Staying on the direct peer
        # is the secure behavior if this helper is invoked independently.
        trusted = False
    if not trusted:
        return str(peer_ip)

    # Walk X-Forwarded-For lazily from the server side of the chain across all
    # duplicate headers. Stop immediately once an untrusted hop is reached so
    # client-controlled left-hand tokens can neither spoof an address nor force
    # a ValueError fallback to peer_ip.
    forwarded_headers = (
        request.headers.getlist("x-forwarded-for")
        if hasattr(request.headers, "getlist")
        else [v for v in (request.headers.get("x-forwarded-for", ""),) if v]
    )
    raw_tokens = [
        token.strip()
        for header in forwarded_headers
        if header.strip()
        for token in header.split(",")
    ]
    if raw_tokens:
        current = peer_ip
        for token in reversed(raw_tokens):
            if not any(current in network for network in trusted_networks):
                return str(current)
            try:
                current = ipaddress.ip_address(token)
            except ValueError:
                return str(current)
        return str(current)

    real = request.headers.get("x-real-ip", "").strip()
    if real:
        try:
            return str(ipaddress.ip_address(real))
        except ValueError:
            return str(peer_ip)
    return str(peer_ip)


@router.get("/auth/config")
def auth_config():
    return {
        "allow_registration": settings.allow_registration,
        "invite_required": bool(settings.invite_code),
    }


@router.post("/auth/register")
def register(req: RegisterRequest, request: Request):
    ip = client_ip(request)
    if not _durable_auth_limit(
        auth_rate_limit_store.check_and_record,
        f"reg:{ip}", _REGISTER_MAX_ATTEMPTS, _REGISTER_WINDOW_S,
    ):
        log_event("register_rate_limited", email=req.email, ip=ip)
        raise HTTPException(429, "Too many registration attempts, try again later")
    try:
        user = create_user(req.email, req.password, req.name, req.invite_code)
    except HTTPException as e:
        log_event("register_blocked", email=req.email, ip=ip, detail={"reason": e.detail})
        raise
    log_event("register_success", user_id=user["id"], email=user["email"], ip=ip)
    token = create_token(user["id"])
    return {"token": token, "user": user}


@router.post("/auth/login")
def login(req: LoginRequest, request: Request):
    ip = client_ip(request)
    email = req.email.lower().strip()
    # Two buckets: (ip, email) so one user's typos can't lock out others behind
    # the same NAT, plus a coarse per-ip cap against credential spraying.
    email_key = hashlib.sha256(email.encode("utf-8")).hexdigest()[:20]
    acct_key = f"login:{ip}:{email_key}"
    ip_key = f"login-ip:{ip}"
    reserved, reservation_token = _durable_auth_limit(
        auth_rate_limit_store.reserve_many,
        [
            (acct_key, _LOGIN_MAX_FAILURES, _LOGIN_WINDOW_S),
            (ip_key, _LOGIN_IP_MAX_FAILURES, _LOGIN_WINDOW_S),
        ],
    )
    if not reserved:
        log_event("login_rate_limited", email=email, ip=ip)
        raise HTTPException(429, "Too many failed attempts, try again later")
    user = authenticate_user(email, req.password)
    if not user:
        log_event("login_failed", email=email, ip=ip)
        raise HTTPException(401, "Invalid email or password")
    # The reservation protects the bcrypt interval. Successful attempts do not
    # count toward the failed-attempt windows, so remove exactly this request's
    # event without clearing failures from concurrent requests.
    _durable_auth_limit(
        auth_rate_limit_store.release_many,
        [acct_key, ip_key], reservation_token,
    )
    log_event("login_success", user_id=user["id"], email=user["email"], ip=ip)
    token_version = user.pop("_token_version", None)
    token = (
        create_token(user["id"])
        if token_version is None
        else create_token(user["id"], int(token_version))
    )
    return {"token": token, "user": user}


@router.get("/auth/me")
def get_me(user_id: str = Depends(get_current_user)):
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(404, "User not found")
    return _public_user(user)


@router.put("/auth/profile")
def update_profile(req: UpdateProfileRequest, request: Request, user_id: str = Depends(get_current_user)):
    # Charge any credential-bearing or email-changing profile request to the
    # same revalidation budget as password changes, preventing unthrottled
    # email-change probes even when current_password is omitted.
    needs_email_revalidation = bool(req.current_password)
    if not needs_email_revalidation and req.email is not None:
        existing_user = get_user_by_id(user_id)
        if (
            existing_user is None
            or req.email.lower().strip() != (existing_user.get("email") or "").lower().strip()
        ):
            needs_email_revalidation = True
    if needs_email_revalidation:
        _check_password_revalidation_limit(user_id, request, "profile_email")
    user = update_user_profile(
        user_id, name=req.name, email=req.email,
        current_password=getattr(req, "current_password", None),
    )
    log_event("profile_updated", user_id=user_id, ip=client_ip(request),
              detail={"fields": [k for k, v in (("name", req.name), ("email", req.email)) if v is not None]})
    response = {"ok": True, "user": _public_user(user)}
    if user.get("_email_changed"):
        response["token"] = create_token(
            user_id, int(user.get("_token_version", 0)),
        )
    return response


@router.put("/auth/password")
def change_password(req: ChangePasswordRequest, request: Request, user_id: str = Depends(get_current_user)):
    _check_password_revalidation_limit(user_id, request, "password_change")
    validate_new_password(req.new_password)
    token_version = change_user_password(
        user_id, req.current_password, req.new_password,
    )
    if token_version is None:
        log_event("password_change_failed", user_id=user_id, ip=client_ip(request))
        raise HTTPException(400, "Current password is incorrect")
    log_event("password_changed", user_id=user_id, ip=client_ip(request))
    return {"ok": True, "token": create_token(user_id, token_version)}


@router.get("/")
def root():
    return {"service": "SparkOffer", "version": "0.3.0"}
