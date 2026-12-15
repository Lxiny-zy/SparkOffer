"""AI settings routes — runtime config, connection tests, multi-channel management."""
import asyncio
import threading
import time
from collections import deque
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpcore as _httpcore
import httpx as _httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ValidationError

from backend.auth import require_owner
from backend.model_limits import provider_output_params
from backend.models import (
    EmbeddingChannelConfig,
    LLMChannelConfig,
    RerankerChannelConfig,
    TestChannelRequest,
    TuningConfig,
)
from backend.routers.auth import client_ip
from backend.storage.audit import log_event
from backend.utils.outbound import (
    OutboundTargetError,
    _host_ips,
    _is_public_ip,
    redact_url_credentials,
    validate_probe_targets,
)
from backend.utils.safe_logging import redact_secrets

router = APIRouter(prefix="/api")


def _validate_test_network(api_base: str = "", proxy: str = "") -> str | None:
    """Validate an operator-supplied probe destination before opening sockets."""
    try:
        validate_probe_targets(api_base, proxy)
    except OutboundTargetError as exc:
        return str(exc)
    return None


class _PublicOnlyNetworkBackend(_httpcore.AsyncNetworkBackend):
    """Connect-time SSRF guard preventing DNS rebinding TOCTOU on public probes.

    Resolves *host* immediately before opening the TCP socket, rejects any
    non-public IP via ``outbound._is_public_ip``, and dials the validated IP
    literal directly while httpcore preserves the original ``Host`` header and
    TLS SNI ``server_hostname``.
    """

    def __init__(self, inner: _httpcore.AsyncNetworkBackend, *, resolver=None) -> None:
        self._inner = inner
        self._resolver = resolver

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ):
        addresses = await asyncio.to_thread(_host_ips, host, port, resolver=self._resolver)
        for address in addresses:
            if not _is_public_ip(address):
                raise OutboundTargetError(
                    "probe target resolves to a private or non-public address"
                )
        last_exc: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    str(address),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options=None,
    ):
        raise OutboundTargetError("unix sockets are not permitted for public probes")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _probe_client(
    proxy: str | None = None,
    *,
    allow_private: bool = False,
    **kw,
) -> _httpx.AsyncClient:
    """Build the async client a connection probe must use.

    Probes await ``ainvoke`` / ``aget_text_embedding``, which read the SDK's
    *async* client parameter. Passing a sync ``httpx.Client`` there is silently
    ignored, so the SDK falls back to a default client that follows redirects
    and skips the proxy — defeating the SSRF guard in ``_validate_test_network``.
    When ``not allow_private``, the transport also pins connect-time peer IP
    validation to block DNS rebinding TOCTOU. Callers must close it
    (``async with``).
    """
    from backend.llm_provider import _normalize_proxy_url

    kw.setdefault("headers", {"User-Agent": "curl/7.88.1"})
    kw["follow_redirects"] = False
    normalized_proxy = _normalize_proxy_url(proxy) if proxy else None
    if not allow_private:
        kw.setdefault("trust_env", False)
        if "transport" not in kw:
            transport = _httpx.AsyncHTTPTransport(
                proxy=normalized_proxy,
                trust_env=False,
            )
            pool = getattr(transport, "_pool", None)
            inner_backend = getattr(pool, "_network_backend", None)
            if pool is not None and inner_backend is not None:
                pool._network_backend = _PublicOnlyNetworkBackend(inner_backend)
            kw["transport"] = transport
        elif normalized_proxy:
            kw["proxy"] = normalized_proxy
    elif normalized_proxy:
        kw["proxy"] = normalized_proxy
    return _httpx.AsyncClient(**kw)


class _MaskedTestCredentialTargetChange(ValueError):
    """A stored key cannot be used to probe a different target pair."""


def _stored_test_channel(section: str, channel: dict) -> dict | None:
    channel_id = str(channel.get("id") or "")
    if not channel_id:
        return None
    from backend.channel_manager import get_all_channels

    return next(
        (
            stored for stored in get_all_channels(section)
            if str(stored.get("id") or "") == channel_id
        ),
        None,
    )


def _restore_masked_test_target_urls(section: str, channel: dict) -> dict:
    """Restore unchanged redacted URLs from the saved channel before probing."""
    result = dict(channel)
    stored = _stored_test_channel(section, channel)
    if stored is None:
        return result
    from backend.ai_config import _restore_masked_url

    for field in ("api_base", "proxy"):
        result[field] = _restore_masked_url(result.get(field), stored.get(field))
    return result


def _stored_target_matches(channel: dict, stored: dict) -> bool:
    """Compare both target components, treating redacted unchanged URLs as equal."""
    from backend.ai_config import _restore_masked_url

    for field in ("api_base", "proxy"):
        old_value = stored.get(field) or ""
        supplied = _restore_masked_url(channel.get(field), old_value) or ""
        if supplied != old_value:
            return False
    return True


def _resolve_test_api_key(section: str, channel: dict) -> str:
    """Resolve stored credentials only for their original base/proxy pair.

    Explicit credentials can be tested against an edited target. A missing or
    masked credential may use the saved key for the same channel only when
    both target fields still match; changing either requires a freshly entered
    key rather than silently sending the old one elsewhere.
    """
    from backend.ai_config import is_secret_mask, key_mask_slot

    supplied = channel.get("api_key")
    if isinstance(supplied, str) and supplied and not is_secret_mask(supplied):
        return supplied
    if supplied not in (None, "") and not is_secret_mask(supplied):
        return str(supplied)

    slot = key_mask_slot(supplied)
    has_masked_key = is_secret_mask(supplied)
    # Older callers may omit api_key and submit the key list itself. Honor an
    # explicit first key, or resolve its mask marker to the corresponding slot.
    if supplied in (None, ""):
        for index, key in enumerate(channel.get("keys") or []):
            if isinstance(key, str) and key and not is_secret_mask(key):
                return key
            if is_secret_mask(key):
                has_masked_key = True
                slot = key_mask_slot(key)
                if slot is None:
                    slot = index
                break

    should_resolve_stored = has_masked_key or (
        supplied is None
        and "keys" not in channel
        and "api_key" not in channel
    )
    if should_resolve_stored:
        stored = _stored_test_channel(section, channel)
        if stored is not None:
            keys = stored.get("keys") or []
            if slot is not None:
                stored_key = str(keys[slot]) if 0 <= slot < len(keys) else ""
            else:
                stored_key = str(keys[0]) if keys else ""
            if stored_key:
                if not _stored_target_matches(channel, stored):
                    raise _MaskedTestCredentialTargetChange(
                        "Stored API key cannot be tested against a changed API base or proxy; "
                        "enter the key again."
                    )
                return stored_key

    # Retain the old behavior for explicit unmasked keys in a direct request
    # that has no persisted channel id.
    for key in channel.get("keys") or []:
        if isinstance(key, str) and key and not is_secret_mask(key):
            return key
    return ""


def _redact_probe_error(exc: Exception, *secrets: object) -> str:
    """Keep provider errors useful without reflecting credentials to the owner UI."""
    text = str(exc)
    extra: list[str] = []
    for secret in secrets:
        if secret is None:
            continue
        value = str(secret)
        if value:
            extra.append(value)
            # A proxy URL may be normalized/percent-encoded by httpx before it
            # appears in an exception. Replace both the raw URL and a safe form.
            safe_url = redact_url_credentials(value)
            if safe_url != value:
                text = text.replace(safe_url, "[redacted-url]")
            try:
                parsed = urlsplit(value)
                for credential in (parsed.username, parsed.password):
                    if credential:
                        extra.append(credential)
            except ValueError:
                pass
    return redact_secrets(text, extra)[:1000]


# ── Multi-Channel Endpoints ──

@router.get("/settings/ai/channels")
def get_channels_config(user_id: str = Depends(require_owner)):
    from backend.ai_config import get_channels
    from backend.channel_manager import get_health

    return {
        "llm": {"channels": get_channels("llm"), "health": get_health("llm"), "defaults": LLMChannelConfig().model_dump()},
        "embedding": {"channels": get_channels("embedding"), "health": get_health("embedding")},
        "reranker": {"channels": get_channels("reranker"), "health": get_health("reranker")},
    }


def _ensure_embedding_models_match(channels: list[EmbeddingChannelConfig]) -> None:
    emb_models = {
        ch.api_model for ch in channels
        if ch.enabled and ch.backend.strip().lower() == "api" and ch.api_model
    }
    if len(emb_models) > 1:
        raise HTTPException(400, f"All embedding channels must use the same model. Found: {emb_models}")


_CHANNEL_SECTION_MODELS = {
    "llm": LLMChannelConfig,
    "embedding": EmbeddingChannelConfig,
    "reranker": RerankerChannelConfig,
}


def _collect_channel_secrets(ch: object) -> list[str]:
    """Gather candidate secret strings from a raw channel payload for error redaction."""
    if not isinstance(ch, dict):
        return []
    secrets: list[str] = []
    for field in ("api_key", "token", "password", "secret"):
        val = ch.get(field)
        if isinstance(val, str) and val:
            secrets.append(val)
    raw_keys = ch.get("keys")
    if isinstance(raw_keys, (list, tuple, set)):
        for item in raw_keys:
            if isinstance(item, str) and item:
                secrets.append(item)
    for url_field in ("proxy", "api_base"):
        raw_url = ch.get(url_field)
        if isinstance(raw_url, str) and raw_url:
            try:
                parsed = urlsplit(raw_url)
                if parsed.password:
                    secrets.append(parsed.password)
                if parsed.query:
                    secrets.append(raw_url)
            except ValueError:
                secrets.append(raw_url)
    return secrets


def _format_validation_error(index: int, exc: ValidationError, secrets: list[str]) -> str:
    parts: list[str] = []
    for err in exc.errors(include_input=False, include_url=False):
        loc = ".".join(str(part) for part in (err.get("loc") or ()))
        msg = redact_secrets(str(err.get("msg") or "Invalid value"), secrets)
        parts.append(f"{loc}: {msg}" if loc else msg)
    summary = "; ".join(parts) if parts else "Invalid channel configuration"
    return f"Channel {index + 1}: {summary}"


def _validate_channel_section(section: str, channels: list[dict]):
    model = _CHANNEL_SECTION_MODELS.get(section)
    if model is None:
        raise HTTPException(400, f"Unknown channel section: {section}")
    parsed = []
    all_secrets: list[str] = []
    for index, ch in enumerate(channels):
        ch_secrets = _collect_channel_secrets(ch)
        all_secrets.extend(ch_secrets)
        candidate = ch
        if (
            section == "llm"
            and isinstance(ch, dict)
            and ch.get("context_window") not in (None, "", 0)
            and ch.get("max_output_tokens") in (None, "", 0)
            and ch.get("max_tokens") in (None, "", 0)
        ):
            try:
                cw = int(ch["context_window"])
                if cw > 0 and not isinstance(ch["context_window"], bool):
                    from backend.model_limits import default_max_output_tokens
                    candidate = {**ch, "max_output_tokens": default_max_output_tokens(cw)}
            except (TypeError, ValueError):
                pass
        try:
            parsed.append(model.model_validate(candidate))
        except ValidationError as exc:
            raise HTTPException(422, _format_validation_error(index, exc, ch_secrets)) from exc
        except (TypeError, ValueError) as exc:
            clean = redact_secrets(str(exc), ch_secrets) or "Invalid channel configuration"
            raise HTTPException(422, f"Channel {index + 1}: {clean}") from exc
        except Exception as exc:
            raise HTTPException(422, f"Channel {index + 1}: Invalid channel configuration") from exc

    errors: list[str] = []
    for index, channel in enumerate(parsed):
        # Keep persisted values canonical so provider selection and validation
        # use the same branch even when a client sends "API" / "LOCAL".
        if section == "embedding":
            channel.backend = channel.backend.strip().lower()
        if not channel.enabled:
            continue
        label = channel.name.strip() or f"channel {index + 1}"
        # Persisted runtime channels may intentionally target a local provider
        # (Ollama/LM Studio), so allow private addresses here while still
        # rejecting malformed URLs and public plaintext HTTP. The explicit
        # connection-test endpoint below applies the stricter public-only
        # policy because it performs an operator-requested probe immediately.
        if channel.api_base.strip() or channel.proxy.strip():
            try:
                from backend.utils.outbound import validate_api_base, validate_proxy
                if channel.proxy.strip():
                    validate_proxy(channel.proxy, allow_private=True, resolve_host=False)
                if channel.api_base.strip():
                    validate_api_base(
                        channel.api_base,
                        allow_private=True,
                        allow_http_loopback=True,
                        resolve_host=False,
                    )
            except OutboundTargetError as exc:
                errors.append(f"{label}: {exc}")
                continue
        if section == "llm":
            if not channel.model.strip():
                errors.append(f"{label}: model is required when enabled")
            if not channel.api_base.strip() and not any(k.strip() for k in channel.keys):
                errors.append(f"{label}: api_base or an API key is required when enabled")
        elif section == "embedding":
            backend = channel.backend.strip().lower()
            if backend == "api":
                if not channel.api_model.strip():
                    errors.append(f"{label}: api_model is required for an enabled API channel")
                if not channel.api_base.strip() and not any(k.strip() for k in channel.keys):
                    errors.append(f"{label}: api_base or an API key is required for an enabled API channel")
            elif backend == "local":
                if not channel.local_model.strip() and not channel.local_path.strip():
                    errors.append(f"{label}: local_model or local_path is required for an enabled local channel")
            else:
                errors.append(f"{label}: backend must be 'api' or 'local'")
        elif section == "reranker":
            if not channel.api_base.strip():
                errors.append(f"{label}: api_base is required when enabled")
            if not any(k.strip() for k in channel.keys):
                errors.append(f"{label}: at least one API key is required when enabled")

    if errors:
        raise HTTPException(422, {
            "message": "Invalid enabled channel configuration",
            "errors": [redact_secrets(err, all_secrets) for err in errors],
        })
    if section == "embedding":
        _ensure_embedding_models_match(parsed)
    return parsed


@router.put("/settings/ai/channels/{section}")
def update_channel_section(section: str, request: Request,
                           channels: list[dict] = Body(...),
                           user_id: str = Depends(require_owner)):
    """Update exactly one channel section.

    The settings page renders LLM / embedding / reranker as independent managers.
    Saving a full stale snapshot from any one manager can roll back another
    section. Each manager uses this atomic per-section write path.
    """
    from backend.ai_config import MaskedCredentialEndpointChange, save_channels
    from backend.llm_provider import invalidate_singletons

    parsed = _validate_channel_section(section, channels)
    config = {section: [ch.model_dump() for ch in parsed]}
    try:
        save_channels(config)
    except MaskedCredentialEndpointChange as exc:
        raise HTTPException(422, str(exc)) from exc
    invalidate_singletons()
    if section == "embedding":
        # The model may have changed: memory rows from the old space drop out
        # of recall until re-embedded. The job is a no-op if nothing is stale.
        # This route runs in a worker thread and the task queue is an asyncio
        # queue, so hop to the loop; that hop drops contextvars, hence the id.
        from anyio import from_thread
        from backend.memory_reembed import schedule_memory_reembed
        from backend.utils.request_context import get_request_id

        request_id = get_request_id()
        from_thread.run_sync(lambda: schedule_memory_reembed(
            "embedding_channels_saved", request_id=request_id,
        ))
    log_event("channel_section_updated", user_id=user_id, ip=client_ip(request),
              detail={section: [c.get("name", "?") for c in config[section]]})
    return {"ok": True, "section": section}


_PROBE_MAX_CONCURRENT_PER_OWNER = 3
_PROBE_RATE_LIMIT = 20
_PROBE_RATE_WINDOW_SECONDS = 60.0
_PROBE_MAX_TRACKED_OWNERS = 1000
_probe_state_lock = threading.Lock()
_probe_active_counts: dict[str, int] = {}
_probe_rate_history: dict[str, deque[float]] = {}


def _prune_probe_rate_history(now: float) -> None:
    stale_keys = [
        owner
        for owner, history in _probe_rate_history.items()
        if not history or (now - history[-1]) >= _PROBE_RATE_WINDOW_SECONDS
    ]
    for owner in stale_keys:
        _probe_rate_history.pop(owner, None)
    while len(_probe_rate_history) >= _PROBE_MAX_TRACKED_OWNERS:
        oldest_owner = next(iter(_probe_rate_history), None)
        if oldest_owner is None:
            break
        _probe_rate_history.pop(oldest_owner, None)


@contextmanager
def _probe_guard(user_id: str):
    now = time.monotonic()
    owner_key = str(user_id or "")
    with _probe_state_lock:
        active = _probe_active_counts.get(owner_key, 0)
        if active >= _PROBE_MAX_CONCURRENT_PER_OWNER:
            raise HTTPException(
                429,
                "Too many concurrent probe requests; please wait.",
                headers={"Retry-After": "1"},
            )
        history = _probe_rate_history.get(owner_key)
        if history is not None:
            while history and (now - history[0]) >= _PROBE_RATE_WINDOW_SECONDS:
                history.popleft()
            if not history:
                _probe_rate_history.pop(owner_key, None)
                history = None
        if history is not None and len(history) >= _PROBE_RATE_LIMIT:
            retry_after = max(
                1,
                int(_PROBE_RATE_WINDOW_SECONDS - (now - history[0])) + 1,
            )
            raise HTTPException(
                429,
                "Too many probe requests; please retry shortly.",
                headers={"Retry-After": str(retry_after)},
            )
        if history is None:
            _prune_probe_rate_history(now)
            history = deque()
            _probe_rate_history[owner_key] = history
        history.append(now)
        if len(_probe_active_counts) >= _PROBE_MAX_TRACKED_OWNERS and owner_key not in _probe_active_counts:
            stale_active = [k for k, v in _probe_active_counts.items() if v <= 0]
            for k in stale_active:
                _probe_active_counts.pop(k, None)
        _probe_active_counts[owner_key] = active + 1
    try:
        yield
    finally:
        with _probe_state_lock:
            remaining = _probe_active_counts.get(owner_key, 0) - 1
            if remaining <= 0:
                _probe_active_counts.pop(owner_key, None)
            else:
                _probe_active_counts[owner_key] = remaining


def _audit_channel_probe(
    *,
    action: str,
    user_id: str,
    request: Request | None,
    section: str,
    channel: dict,
    ok: bool,
    status: str = "",
    error: str = "",
    secrets: list[object] = (),
) -> None:
    api_base = str(channel.get("api_base") or "").strip()
    proxy = str(channel.get("proxy") or "").strip()
    detail: dict[str, object] = {
        "action": action,
        "section": section,
        "channel_id": str(channel.get("id") or ""),
        "channel_name": str(channel.get("name") or ""),
        "model": str(channel.get("model") or channel.get("api_model") or ""),
        "api_base": redact_url_credentials(api_base) if api_base else "",
        "proxy": redact_url_credentials(proxy) if proxy else "",
        "ok": bool(ok),
    }
    if status:
        detail["status"] = status
    if error:
        extra = [str(s) for s in secrets if s] + _collect_channel_secrets(channel)
        detail["error"] = redact_secrets(error, extra)[:240]
    ip = client_ip(request) if request is not None else ""
    log_event("channel_probed", user_id=user_id, ip=ip, detail=detail)


@router.post("/settings/ai/channels/test")
async def test_channel(
    req: TestChannelRequest,
    request: Request = None,
    user_id: str = Depends(require_owner),
):
    ch = req.channel
    section = req.section
    with _probe_guard(user_id):
        if section not in {"llm", "embedding", "reranker"}:
            result = {"ok": False, "error": f"Unknown section: {section}"}
            _audit_channel_probe(
                action="test", user_id=user_id, request=request, section=section,
                channel=ch, ok=False, error=result["error"],
            )
            return result
        if section == "embedding" and str(ch.get("backend", "api")).strip().lower() == "local":
            result = {"ok": False, "error": "Local embedding test is not supported via API. Requires server-side model files."}
            _audit_channel_probe(
                action="test", user_id=user_id, request=request, section=section,
                channel=ch, ok=False, error=result["error"],
            )
            return result

        ch = _restore_masked_test_target_urls(section, ch)
        try:
            test_api_key = _resolve_test_api_key(section, ch)
        except _MaskedTestCredentialTargetChange as exc:
            result = {"ok": False, "error": str(exc)}
            _audit_channel_probe(
                action="test", user_id=user_id, request=request, section=section,
                channel=ch, ok=False, error=result["error"],
            )
            return result

        api_base = str(ch.get("api_base", "") or "")
        proxy = str(ch.get("proxy", "") or "")
        should_validate_base = bool(api_base.strip() or proxy.strip())
        network_error = (
            _validate_test_network(api_base, proxy)
            if should_validate_base else None
        )
        if network_error:
            result = {"ok": False, "error": network_error}
            _audit_channel_probe(
                action="test", user_id=user_id, request=request, section=section,
                channel=ch, ok=False, error=network_error, secrets=[test_api_key, proxy],
            )
            return result
        proxy = proxy or None
        secrets = [test_api_key, proxy, *(ch.get("keys") or [])]

        if section == "llm":
            try:
                from langchain_openai import ChatOpenAI
                from backend.llm_provider import _resolve_reasoning_effort
                effort = _resolve_reasoning_effort(ch.get("reasoning_effort"))
                extra_body = {"reasoning_effort": effort} if effort else None
                async with _probe_client(proxy) as http_client:
                    llm = ChatOpenAI(
                        model=ch.get("model", ""),
                        api_key=test_api_key,
                        base_url=api_base,
                        **({"temperature": float(ch["temperature"])} if ch.get("temperature") is not None else {}),
                        http_async_client=http_client,
                        default_headers={"User-Agent": "curl/7.88.1"},
                        **provider_output_params(ch),
                        max_retries=0,
                        extra_body=extra_body,
                    )
                    resp = await llm.ainvoke("Say hello in one word.")
                _audit_channel_probe(
                    action="test", user_id=user_id, request=request, section=section,
                    channel=ch, ok=True, secrets=secrets,
                )
                return {"ok": True, "message": resp.content[:100]}
            except Exception as e:
                err = _redact_probe_error(e, test_api_key, proxy, *(ch.get("keys") or []))
                _audit_channel_probe(
                    action="test", user_id=user_id, request=request, section=section,
                    channel=ch, ok=False, error=err, secrets=secrets,
                )
                return {"ok": False, "error": err}

        elif section == "embedding":
            try:
                from llama_index.embeddings.openai import OpenAIEmbedding
                from backend.embedding_space import EmbeddingSpace
                space = EmbeddingSpace.for_channel(ch)
                if space is None:
                    result = {"ok": False, "error": "Only API embedding channels can be tested here"}
                    _audit_channel_probe(
                        action="test", user_id=user_id, request=request, section=section,
                        channel=ch, ok=False, error=result["error"], secrets=secrets,
                    )
                    return result
                async with _probe_client(proxy) as http_client:
                    kwargs = {
                        "model_name": ch.get("api_model", ""),
                        "api_key": test_api_key,
                        "async_http_client": http_client,
                        "max_retries": 0,
                    }
                    if api_base:
                        kwargs["api_base"] = api_base
                    embed = OpenAIEmbedding(**kwargs)
                    result = await embed.aget_text_embedding("hello")
                if space.dimensions is not None and len(result) != space.dimensions:
                    err = f"预期维度 {space.dimensions}，实际 {len(result)}"
                    _audit_channel_probe(
                        action="test", user_id=user_id, request=request, section=section,
                        channel=ch, ok=False, error=err, secrets=secrets,
                    )
                    return {"ok": False, "dimensions": len(result), "error": err}
                _audit_channel_probe(
                    action="test", user_id=user_id, request=request, section=section,
                    channel=ch, ok=True, secrets=secrets,
                )
                return {"ok": True, "dimensions": len(result)}
            except Exception as e:
                err = _redact_probe_error(e, test_api_key, proxy, *(ch.get("keys") or []))
                _audit_channel_probe(
                    action="test", user_id=user_id, request=request, section=section,
                    channel=ch, ok=False, error=err, secrets=secrets,
                )
                return {"ok": False, "error": err}

        elif section == "reranker":
            try:
                api_base = (ch.get("api_base", "") or "").rstrip("/")
                if not api_base:
                    err = "API Base URL 不能为空"
                    _audit_channel_probe(
                        action="test", user_id=user_id, request=request, section=section,
                        channel=ch, ok=False, error=err, secrets=secrets,
                    )
                    return {"ok": False, "error": err}
                url = api_base if api_base.endswith("/rerank") else f"{api_base}/rerank"
                async with _probe_client(proxy, timeout=20.0) as client:
                    resp = await client.post(
                        url,
                        headers={
                            "Authorization": f"Bearer {test_api_key}",
                            "Content-Type": "application/json",
                        },
                        json={
                            "model": ch.get("api_model", ""),
                            "query": "什么是向量检索",
                            "documents": ["向量检索通过语义相似度匹配文档", "今天天气晴朗适合出门"],
                            "top_n": 2,
                            "return_documents": False,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                n = len(data.get("results", []))
                _audit_channel_probe(
                    action="test", user_id=user_id, request=request, section=section,
                    channel=ch, ok=True, secrets=secrets,
                )
                return {"ok": True, "message": f"Rerank OK — {n} 条结果"}
            except _httpx.HTTPStatusError as e:
                detail = _redact_probe_error(
                    Exception(e.response.text[:200]),
                    test_api_key,
                    proxy,
                    *(ch.get("keys") or []),
                )
                err = f"HTTP {e.response.status_code}: {detail}"
                _audit_channel_probe(
                    action="test", user_id=user_id, request=request, section=section,
                    channel=ch, ok=False, error=err, secrets=secrets,
                )
                return {"ok": False, "error": err}
            except Exception as e:
                err = _redact_probe_error(e, test_api_key, proxy, *(ch.get("keys") or []))
                _audit_channel_probe(
                    action="test", user_id=user_id, request=request, section=section,
                    channel=ch, ok=False, error=err, secrets=secrets,
                )
                return {"ok": False, "error": err}

        result = {"ok": False, "error": f"Unsupported section: {section}"}
        _audit_channel_probe(
            action="test", user_id=user_id, request=request, section=section,
            channel=ch, ok=False, error=result["error"], secrets=secrets,
        )
        return result


class ProbeReasoningRequest(BaseModel):
    section: str = "llm"
    channel_id: str = ""
    api_base: str | None = None
    api_key: str | None = None
    api_model: str | None = None
    proxy: str | None = None
    keys: list[str] | None = None
    channel: dict | None = None


@router.post("/settings/ai/channels/probe-reasoning")
async def probe_channel_reasoning(
    req: ProbeReasoningRequest,
    request: Request = None,
    user_id: str = Depends(require_owner),
):
    from backend.reasoning_probe import probe_reasoning_effort

    section = (req.section or "llm").strip().lower()
    if section != "llm":
        raise HTTPException(400, "Reasoning effort probe is only supported for llm channels")

    ch = dict(req.channel) if isinstance(req.channel, dict) else {}
    if req.channel_id:
        ch["id"] = req.channel_id
    else:
        ch.setdefault("id", "")
    if req.api_base is not None:
        ch["api_base"] = req.api_base
    if req.api_key is not None:
        ch["api_key"] = req.api_key
    if req.keys is not None:
        ch["keys"] = list(req.keys)
    if req.api_model is not None:
        ch["model"] = req.api_model
        ch["api_model"] = req.api_model
    if req.proxy is not None:
        ch["proxy"] = req.proxy

    with _probe_guard(user_id):
        ch = _restore_masked_test_target_urls("llm", ch)
        try:
            probe_api_key = _resolve_test_api_key("llm", ch)
        except _MaskedTestCredentialTargetChange as exc:
            _audit_channel_probe(
                action="probe_reasoning", user_id=user_id, request=request, section=section,
                channel=ch, ok=False, status="rejected", error=str(exc),
            )
            raise HTTPException(422, str(exc)) from exc

        api_base = str(ch.get("api_base") or "").strip()
        api_model = str(ch.get("model") or ch.get("api_model") or "").strip()
        proxy = str(ch.get("proxy") or "").strip()
        secrets = [probe_api_key, proxy, *(ch.get("keys") or [])]

        result = await probe_reasoning_effort(
            api_base=api_base,
            api_key=probe_api_key,
            api_model=api_model,
            proxy=proxy,
            client_factory=_probe_client,
        )
        status_val = str(result.get("status") or "")
        _audit_channel_probe(
            action="probe_reasoning",
            user_id=user_id,
            request=request,
            section=section,
            channel=ch,
            ok=status_val in {"supported", "unsupported", "unknown"},
            status=status_val,
            error=str(result.get("detail") or "") if status_val == "failed" else "",
            secrets=secrets,
        )
        return result


@router.get("/settings/ai/channels/health")
def get_channels_health(user_id: str = Depends(require_owner)):
    from backend.channel_manager import get_health
    return {
        "llm": get_health("llm"),
        "embedding": get_health("embedding"),
        "reranker": get_health("reranker"),
    }


# ── Runtime tuning (retrieval) ──

@router.get("/settings/tuning")
def get_tuning_settings(user_id: str = Depends(require_owner)):
    """Resolved tuning values + defaults + retrieval presets for the settings UI."""
    from backend.ai_config import get_tuning_config
    return get_tuning_config()


@router.put("/settings/tuning")
def update_tuning_settings(req: TuningConfig, request: Request, user_id: str = Depends(require_owner)):
    """Persist retrieval tuning; model limits live only in channel settings."""
    from backend.ai_config import save_tuning
    from backend.llm_provider import invalidate_singletons

    save_tuning(req.model_dump())
    invalidate_singletons()
    log_event("tuning_updated", user_id=user_id, ip=client_ip(request))
    return {"ok": True}


# ── Admin: audit log + user list (owner only) ──

@router.get("/admin/audit")
def admin_audit_logs(
                     event: str | None = Query(default=None, max_length=100),
                     limit: int = Query(default=100, ge=1, le=500),
                     offset: int = Query(default=0, ge=0),
                     user_id: str = Depends(require_owner)):
    from backend.storage.audit import list_audit_logs, list_event_names
    result = list_audit_logs(event=event, limit=limit, offset=offset)
    result["events"] = list_event_names()
    return result


@router.get("/admin/users")
def admin_list_users(user_id: str = Depends(require_owner)):
    from backend.storage.database import get_db
    from backend.auth import is_owner
    conn = get_db()
    rows = conn.execute(
        "SELECT id, email, name, created_at FROM users ORDER BY created_at ASC"
    ).fetchall()
    return {"users": [dict(r) | {"is_owner": is_owner(r["id"])} for r in rows]}
