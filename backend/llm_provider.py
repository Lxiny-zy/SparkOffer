"""LLM / Embedding provider with multi-channel failover support."""
import asyncio
import contextvars
import logging
import os
import re
import threading
import time
from urllib.parse import urlparse, urlunparse, quote, unquote

import httpx
from langchain_openai import ChatOpenAI

from backend.ai_config import get_effective, get_config_version
from backend.ai_runtime import (
    AIDeadlineExceeded,
    AIQueueFull,
    CallBudget,
    TurnBudgetExceeded,
    admission,
    get_active_turn_budget,
    task_remaining,
)
from backend.context_assembler import ContextBudgetExceeded, validate_request
from backend.llm_trace import attempt_trace
from backend.config import settings
from backend.model_limits import ModelLimits, provider_output_params

logger = logging.getLogger("uvicorn")
_ATTEMPT_TIMEOUT: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "llm_attempt_timeout", default=None,
)

_embedding_instance = None
_embedding_index_instance = None
_llama_llm_instance = None
_llama_config_version = -1
_embedding_config_version = -1
_embedding_index_config_version = -1

_CUSTOM_HEADERS = {"User-Agent": "curl/7.88.1"}
_EMBED_TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=30.0)  # 与 vector_memory._EMBED_TIMEOUT_SECONDS 对齐

# Embedding throughput knobs (used by full-KB rebuilds; query embeds send 1 text so
# they're unaffected). embed_batch_size = texts per HTTP request. LlamaIndex's
# synchronous batch API does not use num_workers; indexer.py explicitly submits
# separate provider-sized batches through its bounded worker pool.
# NOTE: many providers HARD-CAP batch size at 10 (e.g. DashScope/通义 returns
# "batch size ... should not be larger than 10"). So default batch stays 10 and
# throughput comes from a few concurrent batches instead.
# Parallel requests remain subject to embedding_admission and per-provider
# concurrency limits. Only raise EMBED_BATCH_SIZE if the configured provider
# accepts it. If you hit 429, lower EMBED_NUM_WORKERS first.
#
# On a CPU-constrained or shared host, lower EMBED_NUM_WORKERS as well: these
# batches run in a small indexer thread pool inside this process, so concurrent
# requests also consume CPU and may compete with the event loop serving SSE heartbeats.
_EMBED_BATCH_SIZE = int(os.getenv("EMBED_BATCH_SIZE", "10"))
_EMBED_NUM_WORKERS = int(os.getenv("EMBED_NUM_WORKERS", "2"))
# The QUERY embedding instance fails fast (1 text, latency-sensitive, bounded by the
# outer retrieval timeout). The INDEX instance is for background rebuilds where no one
# waits synchronously: under num_workers concurrency a provider slows each request, so
# it gets a much longer per-request timeout + an extra retry to ride out transient
# slowness/429 instead of failing the whole rebuild. Tune via EMBED_INDEX_TIMEOUT.
_EMBED_QUERY_TIMEOUT_S = 20.0
_EMBED_INDEX_TIMEOUT_S = float(os.getenv("EMBED_INDEX_TIMEOUT", "60"))
_EMBED_INDEX_HTTP_TIMEOUT = httpx.Timeout(
    connect=10.0, read=_EMBED_INDEX_TIMEOUT_S, write=_EMBED_INDEX_TIMEOUT_S, pool=_EMBED_INDEX_TIMEOUT_S,
)

# Same-channel retry: a transient 5xx/429/timeout is often gone on a quick retry, and
# retrying the same channel first avoids needlessly tripping every channel's cooldown (the
# old code failed over on the first blip → on a single-channel deploy that meant instant
# RuntimeError). Mirrors the embedding path's explicit retry policy.
_RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})
_MAX_SAME_CHANNEL_ATTEMPTS = 2          # 1 original + 1 retry
_SAME_CHANNEL_BACKOFF_SECONDS = 1.5


def _resolve_reasoning_effort(value) -> str | None:
    """Provider option is operator-owned; do not hard-code model-era enums."""
    if value is None or not str(value).strip() or str(value).strip().lower() == "off":
        return None
    return str(value).strip()


def _normalize_proxy_url(proxy: str) -> str:
    """Ensure proxy credentials are properly URL-encoded."""
    if not proxy or "@" not in proxy:
        return proxy
    parsed = urlparse(proxy)
    if parsed.username is None and parsed.password is None:
        return proxy
    username = quote(unquote(parsed.username or ""), safe="")
    host_port = parsed.hostname or ""
    if ":" in host_port:
        host_port = f"[{host_port}]"
    if parsed.port:
        host_port += f":{parsed.port}"
    if parsed.password is not None:
        password = quote(unquote(parsed.password), safe="")
        new_netloc = f"{username}:{password}@{host_port}"
    else:
        new_netloc = f"{username}@{host_port}"
    return urlunparse(parsed._replace(netloc=new_netloc))


_http_client_cache: dict[tuple, tuple[httpx.Client, httpx.AsyncClient]] = {}
_http_client_cache_lock = threading.Lock()


def _build_http_clients(proxy: str = "", *, timeout: httpx.Timeout | None = None):
    """Return a cached (sync_client, async_client) pair keyed by (proxy, timeout).

    httpx clients are designed to be long-lived and connection-pooled. Building a
    fresh pair on every invoke/ainvoke/astream call (the previous behaviour) and
    never closing them leaked sockets/file descriptors under sustained load.
    """
    timeout_key = None if timeout is None else (timeout.connect, timeout.read, timeout.write, timeout.pool)
    cache_key = (proxy or "", timeout_key)
    cached = _http_client_cache.get(cache_key)
    if cached is not None:
        return cached
    # Lock the build+store so concurrent first-time callers don't each create a
    # client pair where all but one get orphaned (leaking sockets/FDs).
    with _http_client_cache_lock:
        cached = _http_client_cache.get(cache_key)
        if cached is not None:
            return cached
        # Provider endpoints are operator-configured; following a redirect can
        # turn an otherwise public target into an internal-network request.
        kw: dict = {"headers": _CUSTOM_HEADERS, "follow_redirects": False}
        if timeout:
            kw["timeout"] = timeout
        if proxy:
            kw["proxy"] = _normalize_proxy_url(proxy)
        pair = (httpx.Client(**kw), httpx.AsyncClient(**kw))
        _http_client_cache[cache_key] = pair
        return pair


def _channel_timeout(channel: dict) -> httpx.Timeout:
    """Transport timeout follows the shared call deadline, not another override."""
    return httpx.Timeout(settings.ai_task_timeout_seconds, connect=15.0)


def _resolve_request_timeout() -> httpx.Timeout:
    """Push remaining CallBudget / task deadline down to the per-request SDK timeout."""
    cap = float(settings.ai_task_timeout_seconds)
    candidates = [cap]
    attempt_rem = _ATTEMPT_TIMEOUT.get()
    if attempt_rem is not None:
        candidates.append(float(attempt_rem))
    task_rem = task_remaining()
    if task_rem is not None and task_rem > 0:
        candidates.append(float(task_rem))
    effective = max(0.05, min(candidates))
    return httpx.Timeout(effective, connect=min(15.0, effective))


# Status codes that indicate a deterministic config/request error — failing over
# to another channel won't help and would needlessly trip every channel's
# cooldown. 429 (rate limit) is intentionally excluded: it IS worth failing over.
_FATAL_STATUS_CODES = frozenset({400, 422})


def _extract_status_code(exc: Exception) -> int | None:
    """Best-effort HTTP status from a LangChain/openai/httpx exception.

    LangChain wraps the underlying openai/httpx error, so the status may live on
    the exception itself, on its ``.response``, or on a chained cause/context.
    """
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        code = getattr(cur, "status_code", None)
        if isinstance(code, int):
            return code
        resp_code = getattr(getattr(cur, "response", None), "status_code", None)
        if isinstance(resp_code, int):
            return resp_code
        cur = cur.__cause__ or cur.__context__
    return None


_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@")
_URL_QUERY_SECRET_RE = re.compile(
    r"([?&](?:api[-_]?key|key|access[-_]?token|auth[-_]?token|token|secret|password|passwd|sig|signature)=)([^&#\s\"']+)",
    flags=re.IGNORECASE,
)
_BEARER_SECRET_RE = re.compile(r"(Bearer\s+)[^\s,;\"')\]]+", flags=re.IGNORECASE)
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")


def _redact_channel_error(exc: object, channel: dict | None = None) -> str:
    """Render an SDK error without leaking configured keys, proxy credentials, or URL query tokens."""
    text = str(exc)
    ch = channel or {}
    secrets: list[str] = []
    for candidate in (ch.get("api_key"), *(ch.get("keys") or [])):
        if candidate:
            secrets.append(str(candidate))
    proxy = str(ch.get("proxy") or "")
    if proxy:
        try:
            parsed = urlparse(proxy)
            if parsed.password:
                secrets.append(parsed.password)
                secrets.append(quote(parsed.password, safe=""))
            if parsed.username and parsed.password:
                secrets.append(f"{parsed.username}:{parsed.password}")
                secrets.append(f"{quote(parsed.username, safe='')}:{quote(parsed.password, safe='')}")
            elif parsed.username:
                secrets.append(parsed.username)
                secrets.append(quote(parsed.username, safe=""))
        except Exception:
            pass
    for secret in sorted(set(secrets), key=len, reverse=True):
        if secret:
            text = text.replace(secret, "[redacted]")
    text = _URL_USERINFO_RE.sub(r"\1[redacted]@", text)
    text = _URL_QUERY_SECRET_RE.sub(r"\1[redacted]", text)
    text = _BEARER_SECRET_RE.sub(r"\1[redacted]", text)
    text = _SK_TOKEN_RE.sub("[redacted]", text)
    return text


def _is_fatal_config_error(exc: Exception) -> bool:
    """Request-shape errors are fatal; credentials and model routing are not."""
    return _extract_status_code(exc) in _FATAL_STATUS_CODES


def _reraise_if_fatal(exc: Exception, channel: dict) -> None:
    """Re-raise a deterministic 4xx instead of failing over.

    Failover can't fix a config/request error and would needlessly trip every
    channel's cooldown. Shared by all three ResilientChatModel retry loops.
    """
    if _is_fatal_config_error(exc):
        _release_unreported_probe("llm", channel)
        logger.error(
            "LLM channel '%s' fatal config error, not failing over: %s",
            channel["name"], _redact_channel_error(exc, channel),
        )
        raise exc


def _is_transient_error(exc: Exception) -> bool:
    """Worth one same-channel retry before failing over: a 5xx/429/408/409 or a
    network/transport/timeout error. Fatal 4xx are already filtered by _reraise_if_fatal."""
    code = _extract_status_code(exc)
    if code is not None:
        return code in _RETRYABLE_STATUS
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, (httpx.TimeoutException, httpx.TransportError)):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _resolve_temperature(value, default: float = 0.7) -> float:
    """Preserve an explicit zero while applying the fallback only to missing values."""
    if value is None or value == "":
        return default
    return float(value)


def _extract_usage(result: object) -> dict:
    """Pull provider-reported token counts off a LangChain response.

    Reads ``usage_metadata`` (langchain-core's normalized shape) and falls back to
    the raw ``response_metadata["usage"]`` / ``token_usage`` block that OpenAI-
    compatible gateways return. Every field stays ``None`` when absent —
    "not reported" must not become 0, or a silent gateway would be indistinguishable
    from a genuine cache miss (see storage/llm_usage_store).
    """
    out = {
        "input_tokens": None, "output_tokens": None,
        "cache_read_tokens": None, "reasoning_tokens": None,
    }
    usage = getattr(result, "usage_metadata", None)
    if isinstance(usage, dict) and usage:
        out["input_tokens"] = usage.get("input_tokens")
        out["output_tokens"] = usage.get("output_tokens")
        details = usage.get("input_token_details")
        if isinstance(details, dict):
            out["cache_read_tokens"] = details.get("cache_read")
        out_details = usage.get("output_token_details")
        if isinstance(out_details, dict):
            out["reasoning_tokens"] = out_details.get("reasoning")

    meta = getattr(result, "response_metadata", None)
    if isinstance(meta, dict):
        raw = meta.get("token_usage") or meta.get("usage")
        if isinstance(raw, dict):
            if out["input_tokens"] is None:
                out["input_tokens"] = raw.get("prompt_tokens")
            if out["output_tokens"] is None:
                out["output_tokens"] = raw.get("completion_tokens")
            if out["cache_read_tokens"] is None:
                # OpenAI-compatible gateways nest this under prompt_tokens_details.
                nested = raw.get("prompt_tokens_details")
                if isinstance(nested, dict):
                    out["cache_read_tokens"] = nested.get("cached_tokens")
            if out["reasoning_tokens"] is None:
                # OpenAI-compatible gateways nest this under completion_tokens_details.
                comp_details = raw.get("completion_tokens_details")
                if isinstance(comp_details, dict):
                    out["reasoning_tokens"] = comp_details.get("reasoning_tokens")
    return out


def _record_usage_fields(
    usage: dict, channel: dict, call_kind: str, started: float,
) -> None:
    """Persist already-extracted token counts. Never raises — telemetry is not the payload.

    Attribution reuses the observability contextvars, so a cost row is joinable
    with the log lines and error entries for the same ``request_id``.
    """
    try:
        from backend.storage.llm_usage_store import record_usage
        from backend.utils.request_context import get_request_id, get_route, get_stage, get_user_id

        record_usage(
            request_id=get_request_id(), user_id=get_user_id(),
            route=get_route(), stage=get_stage(),
            channel=channel.get("name", ""), model=channel.get("model", ""),
            call_kind=call_kind,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            **usage,
        )
    except Exception:
        logger.debug("LLM usage telemetry skipped", exc_info=True)


def _record_usage(
    result: object, channel: dict, call_kind: str, started: float,
) -> None:
    """Extract usage off a completed response and persist it.

    Extraction is inside the guard, not just the write: this runs AFTER the call
    already succeeded and its result is about to be returned to the caller, so a
    response object with a hostile ``__getattr__`` must not turn a good response
    into a failed request for the sake of telemetry.
    """
    try:
        usage = _extract_usage(result)
    except Exception:
        logger.debug("LLM usage extraction skipped", exc_info=True)
        return
    _record_usage_fields(usage, channel, call_kind, started)


def _release_unreported_probe(section: str, channel: dict) -> None:
    """Release a channel probe selected only to construct a long-lived client.

    LlamaIndex LLM/embedding singletons do not expose per-request outcome hooks,
    so retaining a HALF_OPEN admission here would block the channel until the
    probe timeout without ever reporting success or failure.
    """
    probe_token = channel.get("_probe_token")
    channel_id = channel.get("id")
    if probe_token is None or not channel_id:
        return
    try:
        from backend.channel_manager import release_probe
        release_probe(section, channel_id, probe_token)
    except Exception:
        logger.debug("Unable to release %s probe lease", section, exc_info=True)


def _align_probe_if_needed(
    channel: dict,
    budget: CallBudget,
    *,
    force_renew: bool = False,
) -> None:
    """Align/renew HALF_OPEN probe lease for slow reasoning probes or active streams."""
    probe_token = channel.get("_probe_token")
    channel_id = channel.get("id")
    if probe_token is None or not channel_id or channel_id == "legacy":
        return
    if not force_renew and _resolve_reasoning_effort(channel.get("reasoning_effort")) is None:
        return
    try:
        from backend.channel_manager import extend_probe

        ttl = min(float(settings.ai_task_timeout_seconds), budget.remaining())
        extend_probe(
            "llm",
            channel_id,
            probe_token,
            ttl=ttl,
            generation=channel.get("_generation"),
        )
    except AIDeadlineExceeded:
        raise
    except Exception:
        logger.debug("Unable to extend llm probe lease", exc_info=True)

def _record_llm_failure(exc: Exception, channel: dict, tried: set[str], rotated: set[str]) -> None:
    """At most one alternate credential per channel/request, within CallBudget.

    Only auth failures are credential scoped. A wrong model (404) or transport
    failure should advance to a different endpoint, not burn every key there.
    """
    from backend.channel_manager import reject_llm_key, report_error
    cid = channel["id"]
    if _extract_status_code(exc) in {401, 403} and "_key_index" in channel:
        has_sibling = reject_llm_key(channel)
        if has_sibling and cid not in rotated:
            rotated.add(cid)
            return
    else:
        report_error("llm", cid, channel.get("_probe_token"), generation=channel.get("_generation"))
    tried.add(cid)


class ResilientChatModel:
    """Drop-in replacement for ChatOpenAI with multi-channel auto-failover."""

    def __init__(self):
        self._bind_args: tuple = ()
        self._bind_kwargs: dict = {}
    def bind_tools(self, tools, **kwargs):
        """Return a new ResilientChatModel that binds tools on each underlying LLM."""
        bound = ResilientChatModel()
        bound._bind_args = (tools,)
        bound._bind_kwargs = kwargs
        return bound

    def _select_channel(self, tried: set[str]) -> dict | None:
        from backend.channel_manager import has_channels, get_next_channel
        if has_channels("llm"):
            skipped = set(tried)
            required = {"text"} | ({"tools"} if self._bind_args else set())
            while channel := get_next_channel("llm", skipped):
                capabilities = channel.get("capabilities")
                if capabilities is None or required.issubset(set(capabilities)):
                    return channel
                _release_unreported_probe("llm", channel)
                skipped.add(channel["id"])
            return None
        if "legacy" in tried:
            return None
        return {
            "id": "legacy", "name": "legacy", "model": get_effective("llm", "model"),
            "api_base": get_effective("llm", "api_base"), "api_key": get_effective("llm", "api_key"),
            "temperature": _resolve_temperature(get_effective("llm", "temperature")),
            "provider_max_tokens": settings.llm_provider_max_tokens,
            **ModelLimits().as_dict(), "reasoning_effort": get_effective("llm", "reasoning_effort"),
        }

    def _select_for_request(self, tried, messages, output_tokens=None):
        excluded = set(tried)
        rejected = None
        while channel := self._select_channel(excluded):
            try:
                self._validate_capabilities(messages, channel)
                validate_request(messages, channel, tools=self._bind_args[0] if self._bind_args else (), output_tokens=output_tokens)
                return channel
            except ContextBudgetExceeded as exc:
                rejected = exc
                _release_unreported_probe("llm", channel)
                excluded.add(channel["id"])
        if rejected:
            raise rejected
        return None

    def _make_and_bind(self, channel: dict) -> ChatOpenAI:
        llm = self._make_llm(channel)
        if self._bind_args:
            return llm.bind_tools(*self._bind_args, **self._bind_kwargs)
        return llm

    def _validate_capabilities(self, messages, channel):
        capabilities = channel.get("capabilities")
        if capabilities is None:
            return  # Older operator configurations retain their previous behavior.
        for message in messages:
            content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
            if isinstance(content, list) and any(isinstance(block, dict) and block.get("type") in {"image_url", "input_image"} for block in content):
                if "vision" not in capabilities:
                    raise ContextBudgetExceeded("此渠道未启用图片能力，请配置支持图片的渠道后再试")

    def _make_llm(self, channel: dict) -> ChatOpenAI:
        sync_c, async_c = _build_http_clients(channel.get("proxy", ""), timeout=_channel_timeout(channel))
        effort = _resolve_reasoning_effort(channel.get("reasoning_effort"))
        extra_body = {"reasoning_effort": effort} if effort else None
        return ChatOpenAI(
            model=channel.get("model", ""),
            api_key=channel.get("api_key", ""),
            base_url=channel.get("api_base", ""),
            **({"temperature": float(channel["temperature"])} if channel.get("temperature") is not None else {}),
            **provider_output_params(channel),
            max_retries=0,  # This wrapper alone owns retry/failover attempts.
            timeout=_resolve_request_timeout(),
            http_client=sync_c,
            http_async_client=async_c,
            default_headers=_CUSTOM_HEADERS,
            extra_body=extra_body,
        )

    def _bound_for_budget(self, channel: dict, budget: CallBudget):
        rem = min(float(settings.ai_task_timeout_seconds), budget.remaining())
        tok = _ATTEMPT_TIMEOUT.set(rem)
        try:
            return self._make_and_bind(channel)
        finally:
            _ATTEMPT_TIMEOUT.reset(tok)

    def invoke(self, messages, **kwargs):
        from backend.channel_manager import report_success
        from backend.utils.request_context import get_stage

        turn_budget = get_active_turn_budget()
        if turn_budget is not None:
            turn_budget.check_and_record_model_call(stage=get_stage() or "invoke")
        budget = CallBudget.start()
        tried: set[str] = set()
        rotated: set[str] = set()
        channel = self._select_for_request(tried, messages, kwargs.get("max_tokens"))
        while channel:
            probe_token = channel.get("_probe_token")
            for attempt in range(_MAX_SAME_CHANNEL_ATTEMPTS):
                try:
                    if turn_budget is not None:
                        turn_budget.check_cancelled()
                    budget.attempt()
                    started = time.perf_counter()
                    with attempt_trace(budget, channel, "invoke") as trace:
                        def execute():
                            trace.admitted()
                            _align_probe_if_needed(channel, budget)
                            return self._bound_for_budget(channel, budget).invoke(messages, **kwargs)
                        result = admission.run_sync(channel["id"], budget, execute)
                        trace.absorb(result)
                    report_success("llm", channel["id"], probe_token, generation=channel.get("_generation"), key_index=channel.get("_key_index"))
                    _record_usage(result, channel, "invoke", started)
                    return result
                except (AIDeadlineExceeded, AIQueueFull, ContextBudgetExceeded, TurnBudgetExceeded):
                    _release_unreported_probe("llm", channel)
                    raise
                except Exception as e:
                    _reraise_if_fatal(e, channel)
                    if attempt + 1 < _MAX_SAME_CHANNEL_ATTEMPTS and _is_transient_error(e):
                        logger.warning(
                            "LLM channel '%s' transient error (attempt %d/%d), retrying same channel: %s",
                            channel["name"], attempt + 1, _MAX_SAME_CHANNEL_ATTEMPTS,
                            _redact_channel_error(e, channel),
                        )
                        try:
                            if turn_budget is not None:
                                turn_budget.check_cancelled()
                            budget.backoff_sync(_SAME_CHANNEL_BACKOFF_SECONDS)
                            if turn_budget is not None:
                                turn_budget.check_cancelled()
                        except (AIDeadlineExceeded, TurnBudgetExceeded):
                            _release_unreported_probe("llm", channel)
                            raise
                        continue
                    logger.warning(
                        "LLM channel '%s' invoke failed: %s",
                        channel["name"], _redact_channel_error(e, channel),
                    )
                    _record_llm_failure(e, channel, tried, rotated)
                    break
            if turn_budget is not None:
                turn_budget.check_cancelled()
            channel = self._select_for_request(tried, messages, kwargs.get("max_tokens"))
        raise RuntimeError("All LLM channels exhausted")

    async def ainvoke(self, messages, **kwargs):
        from backend.channel_manager import report_success
        from backend.utils.request_context import get_stage

        turn_budget = get_active_turn_budget()
        if turn_budget is not None:
            turn_budget.check_and_record_model_call(stage=get_stage() or "ainvoke")
        budget = CallBudget.start()
        tried: set[str] = set()
        rotated: set[str] = set()
        channel = self._select_for_request(tried, messages, kwargs.get("max_tokens"))
        while channel:
            probe_token = channel.get("_probe_token")
            for attempt in range(_MAX_SAME_CHANNEL_ATTEMPTS):
                try:
                    if turn_budget is not None:
                        turn_budget.check_cancelled()
                    budget.attempt()
                    started = time.perf_counter()
                    with attempt_trace(budget, channel, "ainvoke") as trace:
                        admitted_user = await admission.acquire(channel["id"], budget)
                        try:
                            trace.admitted()
                            _align_probe_if_needed(channel, budget)
                            llm = self._bound_for_budget(channel, budget)
                            result = await budget.wait(llm.ainvoke(messages, **kwargs))
                            trace.absorb(result)
                        finally:
                            admission.release(channel["id"], admitted_user)
                    report_success("llm", channel["id"], probe_token, generation=channel.get("_generation"), key_index=channel.get("_key_index"))
                    _record_usage(result, channel, "ainvoke", started)
                    return result
                except (AIDeadlineExceeded, AIQueueFull, ContextBudgetExceeded, TurnBudgetExceeded, asyncio.CancelledError):
                    _release_unreported_probe("llm", channel)
                    raise
                except Exception as e:
                    _reraise_if_fatal(e, channel)
                    if attempt + 1 < _MAX_SAME_CHANNEL_ATTEMPTS and _is_transient_error(e):
                        logger.warning(
                            "LLM channel '%s' transient error (attempt %d/%d), retrying same channel: %s",
                            channel["name"], attempt + 1, _MAX_SAME_CHANNEL_ATTEMPTS,
                            _redact_channel_error(e, channel),
                        )
                        try:
                            if turn_budget is not None:
                                turn_budget.check_cancelled()
                            await budget.backoff(_SAME_CHANNEL_BACKOFF_SECONDS)
                            if turn_budget is not None:
                                turn_budget.check_cancelled()
                        except (AIDeadlineExceeded, TurnBudgetExceeded, asyncio.CancelledError):
                            _release_unreported_probe("llm", channel)
                            raise
                        continue
                    logger.warning(
                        "LLM channel '%s' ainvoke failed: %s",
                        channel["name"], _redact_channel_error(e, channel),
                    )
                    _record_llm_failure(e, channel, tried, rotated)
                    break
            if turn_budget is not None:
                turn_budget.check_cancelled()
            channel = self._select_for_request(tried, messages, kwargs.get("max_tokens"))
        raise RuntimeError("All LLM channels exhausted")

    async def astream(self, messages, **kwargs):
        from backend.channel_manager import report_success
        from backend.utils.request_context import get_stage

        turn_budget = get_active_turn_budget()
        if turn_budget is not None:
            turn_budget.check_and_record_model_call(stage=get_stage() or "astream")
        budget = CallBudget.start()
        tried: set[str] = set()
        rotated: set[str] = set()
        channel = self._select_for_request(tried, messages, kwargs.get("max_tokens"))
        while channel:
            probe_token = channel.get("_probe_token")
            for attempt in range(_MAX_SAME_CHANNEL_ATTEMPTS):
                committed = False
                started = time.perf_counter()
                last_probe_renew = 0.0
                try:
                    if turn_budget is not None:
                        turn_budget.check_cancelled()
                    budget.attempt()
                    with attempt_trace(budget, channel, "astream") as trace:
                        admitted_user = await admission.acquire(channel["id"], budget)
                        iterator = None
                        try:
                            trace.admitted()
                            _align_probe_if_needed(channel, budget)
                            llm = self._bound_for_budget(channel, budget)
                            iterator = llm.astream(messages, **kwargs).__aiter__()
                            while True:
                                if turn_budget is not None:
                                    turn_budget.check_cancelled()
                                try:
                                    chunk = await budget.wait(iterator.__anext__())
                                except StopAsyncIteration:
                                    break
                                if turn_budget is not None:
                                    turn_budget.check_cancelled()
                                now_mono = time.perf_counter()
                                if probe_token is not None and (not committed or now_mono - last_probe_renew >= 15.0):
                                    _align_probe_if_needed(channel, budget, force_renew=True)
                                    last_probe_renew = now_mono
                                trace.absorb(chunk)
                                committed = True
                                yield chunk
                        finally:
                            admission.release(channel["id"], admitted_user)
                            if iterator is not None and hasattr(iterator, "aclose"):
                                try:
                                    await iterator.aclose()
                                except Exception:
                                    logger.debug("Failed to close LLM stream iterator", exc_info=True)
                    if trace.usage:
                        _record_usage_fields(trace.usage, channel, "astream", started)
                    report_success("llm", channel["id"], probe_token, generation=channel.get("_generation"), key_index=channel.get("_key_index"))
                    return
                except (AIDeadlineExceeded, AIQueueFull, ContextBudgetExceeded, TurnBudgetExceeded, asyncio.CancelledError, GeneratorExit):
                    _release_unreported_probe("llm", channel)
                    raise
                except Exception as exc:
                    _reraise_if_fatal(exc, channel)
                    if not committed and attempt + 1 < _MAX_SAME_CHANNEL_ATTEMPTS and _is_transient_error(exc):
                        logger.warning(
                            "LLM channel '%s' transient stream error (attempt %d/%d), retrying same channel: %s",
                            channel["name"], attempt + 1, _MAX_SAME_CHANNEL_ATTEMPTS,
                            _redact_channel_error(exc, channel),
                        )
                        try:
                            if turn_budget is not None:
                                turn_budget.check_cancelled()
                            await budget.backoff(_SAME_CHANNEL_BACKOFF_SECONDS)
                            if turn_budget is not None:
                                turn_budget.check_cancelled()
                        except (AIDeadlineExceeded, TurnBudgetExceeded, asyncio.CancelledError):
                            _release_unreported_probe("llm", channel)
                            raise
                        continue
                    _record_llm_failure(exc, channel, tried, rotated)
                    if committed:
                        # Never append a second model's answer to already emitted text.
                        raise
                    logger.warning("LLM channel '%s' failed before first chunk: %s", channel["name"], _redact_channel_error(exc, channel))
                    break
            if turn_budget is not None:
                turn_budget.check_cancelled()
            channel = self._select_for_request(tried, messages, kwargs.get("max_tokens"))
        raise RuntimeError("All LLM channels exhausted")


# ── Public API (unchanged signatures) ──

def get_langchain_llm():
    """Primary then compatible backups; model settings are the only defaults."""
    return ResilientChatModel()


def get_llama_llm():
    """LlamaIndex shares the configured provider, retries and full request guard."""
    global _llama_llm_instance, _llama_config_version
    version = get_config_version()
    if _llama_llm_instance is None or _llama_config_version != version:
        from backend.llama_runtime import SharedLlamaLLM
        _llama_llm_instance = SharedLlamaLLM()
        _llama_config_version = version
    return _llama_llm_instance


def get_embedding():
    """Embedding model (singleton, auto-invalidates on config change).

    Fast-fail tuning, for the latency-sensitive QUERY path (1 text per call).
    """
    global _embedding_instance, _embedding_config_version
    ver = get_config_version()
    if _embedding_instance is None or _embedding_config_version != ver:
        from backend.embedding_runtime import bounded_embedding
        _embedding_instance = bounded_embedding(_create_embedding(for_index=False))
        _embedding_config_version = ver
    return _embedding_instance


def get_embedding_for_index():
    """Embedding model for background KB rebuilds (separate singleton).

    Long per-request timeout + extra retry for background rebuild calls; concurrent
    batches are submitted by indexer.py under the shared admission limits.
    Passed explicitly to VectorStoreIndex at build time so the query path keeps
    using the fast-fail get_embedding() instance.
    """
    global _embedding_index_instance, _embedding_index_config_version
    ver = get_config_version()
    if _embedding_index_instance is None or _embedding_index_config_version != ver:
        from backend.embedding_runtime import bounded_embedding
        _embedding_index_instance = bounded_embedding(_create_embedding(for_index=True), for_index=True)
        _embedding_index_config_version = ver
    return _embedding_index_instance


def _embedding_api_kwargs(for_index: bool, proxy: str = "") -> dict:
    """Shared OpenAIEmbedding kwargs for the API backend, per query/index profile."""
    if for_index:
        sync_c, async_c = _build_http_clients(proxy, timeout=_EMBED_INDEX_HTTP_TIMEOUT)
        return {
            "http_client": sync_c,
            "async_http_client": async_c,
            "embed_batch_size": _EMBED_BATCH_SIZE,
            "num_workers": _EMBED_NUM_WORKERS,
            "max_retries": 2,
            "timeout": _EMBED_INDEX_TIMEOUT_S,
        }
    sync_c, async_c = _build_http_clients(proxy, timeout=_EMBED_TIMEOUT)
    return {
        "http_client": sync_c,
        "async_http_client": async_c,
        "embed_batch_size": _EMBED_BATCH_SIZE,
        # Fail fast on the query path: cap the SDK's internal retry/backoff (default
        # max_retries=10 + tenacity) so a single query embed can't blow past the
        # outer retrieval timeout and leak threads. num_workers omitted (1 text).
        "max_retries": 1,
        "timeout": _EMBED_QUERY_TIMEOUT_S,
    }


def _create_local_embedding(local_path: str = "", local_model: str = ""):
    try:
        from llama_index.embeddings.huggingface import HuggingFaceEmbedding
    except ImportError as exc:
        raise RuntimeError(
            "Local embeddings require optional dependencies. "
            "Install `pip install -r requirements.local-embedding.txt` "
            "and a torch build that matches your environment."
        ) from exc

    target = local_path or local_model
    if not target:
        raise RuntimeError(
            "LOCAL_EMBEDDING_MODEL or LOCAL_EMBEDDING_PATH is required "
            "when EMBEDDING_BACKEND=local"
        )
    return HuggingFaceEmbedding(model_name=str(target))


def _embedding_channel_client(channel, for_index):
    from llama_index.embeddings.openai import OpenAIEmbedding
    from backend.embedding_space import endpoint

    kwargs = _embedding_api_kwargs(for_index, channel.get("proxy", ""))
    kwargs["max_retries"] = 0  # One shared failover policy, including sync and async SDKs.
    return OpenAIEmbedding(model_name=channel["api_model"].strip(), api_base=endpoint(channel),
                           api_key=channel.get("api_key") or "not-required", **kwargs)


def _create_embedding(for_index: bool = False):
    """Create a fresh embedding instance — channel-aware.

    ``for_index`` selects the background-rebuild profile (long timeout + retry)
    vs the default query profile (fast-fail). Index-batch concurrency is owned
    by indexer.py and constrained again by the shared admission layer.
    """
    from backend.config import settings
    from backend.channel_manager import get_all_channels
    from backend.embedding_router import RoutedEmbedding
    from backend.embedding_space import EmbeddingSpace

    primary = next((ch for ch in get_all_channels("embedding") if ch.get("enabled", True)), None)
    if primary is not None:
        space = EmbeddingSpace.for_channel(primary)
        if space is not None:
            return RoutedEmbedding(space, for_index=for_index, batch_size=_EMBED_BATCH_SIZE,
                                   workers=_EMBED_NUM_WORKERS if for_index else None)
        return _create_local_embedding(primary.get("local_path", ""), primary.get("local_model", ""))

    backend = get_effective("embedding", "backend") or ""
    api_base = get_effective("embedding", "api_base")
    api_key = get_effective("embedding", "api_key")

    if backend.strip().lower() == "api" or (not backend and (api_base or api_key)):
        from llama_index.embeddings.openai import OpenAIEmbedding
        model_name = get_effective("embedding", "api_model")
        if not model_name:
            raise RuntimeError("Embedding API model is required when backend=api")
        kwargs = {
            "model_name": model_name,
            "api_key": api_key,
            **_embedding_api_kwargs(for_index),
        }
        if api_base:
            kwargs["api_base"] = api_base
        return OpenAIEmbedding(**kwargs)
    else:
        local_path = get_effective("embedding", "local_path")
        local_model = get_effective("embedding", "local_model")

        if local_path:
            return _create_local_embedding(local_path=local_path)
        elif local_model:
            return _create_local_embedding(local_model=local_model)
        else:
            model_path = settings.local_embedding_model_path()
            model_name = settings.local_embedding_model_name()
            if model_path is not None:
                return _create_local_embedding(local_path=str(model_path))
            elif model_name:
                return _create_local_embedding(local_model=model_name)
            else:
                raise RuntimeError(
                    "LOCAL_EMBEDDING_MODEL or LOCAL_EMBEDDING_PATH is required "
                    "when EMBEDDING_BACKEND=local"
                )


def invalidate_singletons():
    """Force recreation of cached LLM/embedding instances on next call."""
    global _llama_llm_instance, _embedding_instance, _embedding_index_instance
    global _llama_config_version, _embedding_config_version, _embedding_index_config_version
    _llama_llm_instance = None
    _embedding_instance = None
    _embedding_index_instance = None
    _llama_config_version = -1
    _embedding_config_version = -1
    _embedding_index_config_version = -1

    # 记忆库向量后端单例也随配置失效（embedding 维度/通道变更后需重连）。
    try:
        from backend.vector_store import reset_vector_store
        reset_vector_store()
    except Exception:
        pass

    # 知识库 Qdrant 状态（client / 健康标志 / 维度缓存）一并失效，使换 embedding
    # 通道后维度校验与降级判定基于新配置。
    try:
        from backend.indexer import reset_qdrant_state
        reset_qdrant_state()
    except Exception:
        pass

    # 难度锚点矩阵缓存的是旧 embedding 维度，换通道后必须重载。
    try:
        from backend.graphs.difficulty_anchors import reset_anchor_cache
        reset_anchor_cache()
    except Exception:
        pass

    try:
        from llama_index.core import Settings as LlamaSettings
        LlamaSettings.llm = get_llama_llm()
        LlamaSettings.embed_model = get_embedding()
    except Exception:
        pass
