"""Bounded negative-control probe for OpenAI-compatible ``reasoning_effort``.

Many OpenAI-compatible relay gateways silently ignore unknown parameters and
return HTTP 200. Probing ``low`` / ``medium`` / ``high`` directly cannot tell
whether the parameter took effect or was dropped.

This module implements a two-step bounded probe:
1. Negative control: send ``reasoning_effort = INVALID_EFFORT``.
   - Explicit parameter rejection (``unsupported_parameter`` / ``extra_forbidden`` /
     unrecognized parameter) -> ``unsupported`` (stop after 1 request).
   - HTTP 200 without error -> ``unknown`` (gateway likely ignores the parameter;
     stop after 1 request).
   - Explicit value rejection (``invalid_value`` / ``unsupported_value`` / invalid
     enum value) -> negative control passed; the gateway actively parses the field.
2. Positive effort probe (only after negative control passes): test ``low``,
   ``medium``, and ``high`` and return the accepted values.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx

from backend.llm_provider import _normalize_proxy_url
from backend.utils.outbound import (
    OutboundTargetError,
    _host_ips,
    _is_public_ip,
    redact_url_credentials,
    validate_probe_targets,
)
from backend.utils.safe_logging import redact_secrets

INVALID_EFFORT = "sparkoffer_invalid_effort_probe"
PROBE_EFFORTS: tuple[str, ...] = ("low", "medium", "high")
PROBE_TIMEOUT_SECONDS = 15.0
PROBE_MAX_TOKENS = 16
_MAX_DETAIL_CHARS = 240

_PARAM_UNSUPPORTED_CODES = frozenset({
    "unsupported_parameter",
    "unknown_parameter",
    "extra_forbidden",
})
_VALUE_REJECTED_CODES = frozenset({
    "invalid_value",
    "unsupported_value",
    "literal_error",
    "enum",
})
_PARAM_UNSUPPORTED_MARKERS = (
    "unrecognized",
    "unknown parameter",
    "extra_forbidden",
    "extra inputs are not permitted",
    "unsupported parameter",
    "unknown field",
    "unexpected keyword",
    "does not accept",
)
_VALUE_REJECTED_MARKERS = (
    INVALID_EFFORT.lower(),
    "must be one of",
    "expected one of",
    "allowed values",
    "supported values",
    "valid values",
    "input should be",
    "invalid value",
    "invalid_value",
    "unsupported value",
    "unsupported_value",
    "enum",
)


def _collect_secrets(api_key: str, proxy: str) -> list[str]:
    secrets: list[str] = []
    for raw in (api_key, proxy):
        value = (raw or "").strip()
        if not value:
            continue
        secrets.append(value)
        try:
            parsed = urlsplit(value)
            for cred in (parsed.username, parsed.password):
                if cred:
                    secrets.append(cred)
        except ValueError:
            pass
    return secrets


def _safe_detail(text: object, secrets: list[str]) -> str:
    raw = str(text or "")
    for secret in secrets:
        safe_url = redact_url_credentials(secret)
        if safe_url != secret:
            raw = raw.replace(safe_url, "[redacted-url]")
    cleaned = redact_secrets(raw, secrets)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > _MAX_DETAIL_CHARS:
        return cleaned[: _MAX_DETAIL_CHARS - 3] + "..."
    return cleaned


def _chat_completions_url(api_base: str) -> str:
    trimmed = api_base.rstrip("/")
    if trimmed.endswith("/chat/completions"):
        return trimmed
    return f"{trimmed}/chat/completions"


def _parse_json_body(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except Exception:
        return None


def _extract_error_info(resp: httpx.Response, data: Any = None) -> tuple[str, str, str]:
    """Return ``(code, param, message)`` from an OpenAI-compatible error payload."""
    if data is None:
        data = _parse_json_body(resp)
    code = ""
    param = ""
    message = ""

    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            code = str(err.get("code") or err.get("type") or "")
            param = str(err.get("param") or "")
            message = str(err.get("message") or "")
        elif isinstance(err, str):
            message = err

        if not message:
            detail = data.get("detail")
            if isinstance(detail, list) and detail:
                preferred = None
                for item in detail:
                    if not isinstance(item, dict):
                        continue
                    loc_text = ".".join(str(part) for part in (item.get("loc") or ()))
                    msg_text = str(item.get("msg") or "")
                    if "reasoning" in loc_text.lower() or "reasoning" in msg_text.lower():
                        preferred = item
                        break
                selected = preferred or (detail[0] if isinstance(detail[0], dict) else None)
                if isinstance(selected, dict):
                    code = code or str(selected.get("type") or "")
                    param = param or ".".join(str(part) for part in (selected.get("loc") or ()))
                    message = str(selected.get("msg") or "")
                else:
                    message = "; ".join(str(item) for item in detail)
            elif isinstance(detail, str):
                message = detail

        if not message and isinstance(data.get("message"), str):
            message = data["message"]

    if not message:
        message = resp.text[:400] if getattr(resp, "text", None) else f"HTTP {resp.status_code}"
    return code, param, message


def _classify_negative_control_error(code: str, param: str, message: str) -> str:
    """Classify a 400/422 negative-control error response.

    Returns one of: ``"unsupported"``, ``"rejected_value"``, ``"unknown"``, or
    ``"unrelated"`` (error did not refer to ``reasoning`` / ``reasoning_effort``).
    """
    code_l = code.strip().lower()
    param_l = param.strip().lower()
    msg_l = message.strip().lower()

    mentions_reasoning = (
        "reasoning" in param_l
        or "reasoning" in msg_l
        or INVALID_EFFORT.lower() in msg_l
    )
    if not mentions_reasoning:
        return "unrelated"

    if code_l in _PARAM_UNSUPPORTED_CODES:
        return "unsupported"

    if any(marker in msg_l for marker in _PARAM_UNSUPPORTED_MARKERS):
        return "unsupported"

    if "not supported" in msg_l or (
        "unsupported" in msg_l
        and "unsupported value" not in msg_l
        and "unsupported_value" not in msg_l
    ):
        return "unsupported"

    if code_l in _VALUE_REJECTED_CODES:
        return "rejected_value"

    if any(marker in msg_l for marker in _VALUE_REJECTED_MARKERS):
        return "rejected_value"

    return "unknown"


def _is_max_completion_tokens_rejection(param: str, message: str) -> bool:
    combined = f"{param} {message}".lower()
    return "max_completion_tokens" in combined and "reasoning" not in combined


def _is_min_token_budget_rejection(code: str, param: str, message: str) -> bool:
    combined = f"{code} {param} {message}".lower()
    mentions_limit = any(
        token in combined for token in ("max_tokens", "max_completion_tokens", "budget")
    )
    mentions_min = any(
        hint in combined
        for hint in ("minimum", "at least", "too small", "too low", "greater than", ">=", "min_")
    )
    return mentions_limit and mentions_min


def _is_http_error_envelope(resp: httpx.Response, data: Any) -> bool:
    return resp.status_code in (400, 422) or (
        resp.status_code == 200 and isinstance(data, dict) and bool(data.get("error"))
    )


def _is_reasoning_related_error(code: str, param: str, message: str) -> bool:
    code_l = code.strip().lower()
    param_l = param.strip().lower()
    msg_l = message.strip().lower()
    return (
        code_l in _VALUE_REJECTED_CODES
        or code_l in _PARAM_UNSUPPORTED_CODES
        or "reasoning" in param_l
        or "reasoning" in msg_l
    )


def _is_valid_completion_response(resp: httpx.Response, data: Any) -> bool:
    if resp.status_code != 200:
        return False
    if isinstance(data, dict) and data.get("error"):
        return False
    return True


def _build_payload(
    api_model: str,
    effort: str,
    token_limit_key: str,
    max_tokens: int = PROBE_MAX_TOKENS,
) -> dict[str, Any]:
    return {
        "model": api_model,
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "reasoning_effort": effort,
        token_limit_key: max_tokens,
        "stream": False,
    }


def _http_failure_detail(resp: httpx.Response, data: Any, secrets: list[str]) -> str:
    _code, _param, message = _extract_error_info(resp, data)
    safe_msg = _safe_detail(message, secrets)
    if safe_msg and not safe_msg.startswith(f"HTTP {resp.status_code}"):
        return _safe_detail(f"HTTP {resp.status_code}: {safe_msg}", secrets)
    return f"HTTP {resp.status_code}"


class _ProbePublicOnlyNetworkBackend(httpcore.AsyncNetworkBackend):
    """Connect-time SSRF guard preventing DNS rebinding TOCTOU on direct probes."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend, *, resolver=None) -> None:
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


def _build_default_probe_client(
    proxy_url: str | None = None,
    *,
    timeout: float = PROBE_TIMEOUT_SECONDS,
    resolver=None,
) -> httpx.AsyncClient:
    normalized_proxy = _normalize_proxy_url(proxy_url) if proxy_url else None
    transport = httpx.AsyncHTTPTransport(
        proxy=normalized_proxy,
        trust_env=False,
    )
    pool = getattr(transport, "_pool", None)
    inner_backend = getattr(pool, "_network_backend", None)
    if pool is not None and inner_backend is not None:
        pool._network_backend = _ProbePublicOnlyNetworkBackend(
            inner_backend, resolver=resolver,
        )
    return httpx.AsyncClient(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    )


async def probe_reasoning_effort(
    *,
    api_base: str,
    api_key: str,
    api_model: str,
    proxy: str = "",
    client: httpx.AsyncClient | None = None,
    client_factory: Callable[..., httpx.AsyncClient] | None = None,
    resolver=None,
) -> dict[str, Any]:
    """Probe whether an OpenAI-compatible endpoint honors ``reasoning_effort``."""
    base = (api_base or "").strip()
    model = (api_model or "").strip()
    key = str(api_key or "").strip()
    proxy_url = (proxy or "").strip()
    normalized_proxy_url = _normalize_proxy_url(proxy_url) if proxy_url else ""
    secrets = _collect_secrets(key, proxy_url)
    if normalized_proxy_url and normalized_proxy_url not in secrets:
        secrets.extend(_collect_secrets("", normalized_proxy_url))

    if not base:
        return {"status": "failed", "values": [], "requests": 0, "detail": "API Base URL 不能为空"}
    if not model:
        return {"status": "failed", "values": [], "requests": 0, "detail": "模型名称不能为空"}

    try:
        validate_probe_targets(base, proxy=proxy_url, resolver=resolver)
    except OutboundTargetError as exc:
        return {
            "status": "failed",
            "values": [],
            "requests": 0,
            "detail": _safe_detail(exc, secrets),
        }

    url = _chat_completions_url(base)
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    requests_made = 0
    token_limit_key = "max_completion_tokens"
    token_limit_value = PROBE_MAX_TOKENS
    budget_retried = False

    async def _send(
        active_client: httpx.AsyncClient,
        effort: str,
        limit_key: str,
        limit_value: int,
    ) -> httpx.Response:
        nonlocal requests_made
        requests_made += 1
        return await active_client.post(
            url,
            headers=headers,
            json=_build_payload(model, effort, limit_key, limit_value),
            timeout=PROBE_TIMEOUT_SECONDS,
        )

    async def _run(active_client: httpx.AsyncClient) -> dict[str, Any]:
        nonlocal token_limit_key, token_limit_value, budget_retried

        # Step 1: Negative control with an intentionally invalid effort value.
        try:
            resp = await _send(active_client, INVALID_EFFORT, token_limit_key, token_limit_value)
        except Exception as exc:
            return {
                "status": "failed",
                "values": [],
                "requests": requests_made,
                "detail": _safe_detail(exc, secrets) or "网络请求失败",
            }

        data = _parse_json_body(resp)

        # Compatibility fallback for legacy gateways that only accept max_tokens.
        if _is_http_error_envelope(resp, data):
            _code, _param, _msg = _extract_error_info(resp, data)
            if _is_max_completion_tokens_rejection(_param, _msg):
                token_limit_key = "max_tokens"
                try:
                    resp = await _send(
                        active_client, INVALID_EFFORT, token_limit_key, token_limit_value
                    )
                except Exception as exc:
                    return {
                        "status": "failed",
                        "values": [],
                        "requests": requests_made,
                        "detail": _safe_detail(exc, secrets) or "网络请求失败",
                    }
                data = _parse_json_body(resp)

        if _is_valid_completion_response(resp, data):
            return {
                "status": "unknown",
                "values": [],
                "requests": requests_made,
                "detail": "接口未拒绝非法思考强度值，可能静默忽略了 reasoning_effort 参数，无法可靠识别",
            }

        # Some proxies return HTTP 200 with a JSON {"error": ...} envelope.
        if resp.status_code in (200, 400, 422):
            code, param, message = _extract_error_info(resp, data)
            verdict = _classify_negative_control_error(code, param, message)
            if verdict == "unsupported":
                return {
                    "status": "unsupported",
                    "values": [],
                    "requests": requests_made,
                    "detail": "接口明确拒绝 reasoning_effort 参数",
                }
            if verdict == "unknown":
                safe_msg = _safe_detail(message, secrets)
                return {
                    "status": "unknown",
                    "values": [],
                    "requests": requests_made,
                    "detail": _safe_detail(
                        f"接口返回了与 reasoning_effort 相关的错误，但无法判定是否支持：{safe_msg}",
                        secrets,
                    ),
                }
            if verdict == "unrelated":
                return {
                    "status": "failed",
                    "values": [],
                    "requests": requests_made,
                    "detail": _http_failure_detail(resp, data, secrets),
                }
            # verdict == "rejected_value" -> negative control passed; continue to Step 2.
        else:
            return {
                "status": "failed",
                "values": [],
                "requests": requests_made,
                "detail": _http_failure_detail(resp, data, secrets),
            }

        # Step 2: Probe standard effort levels only after negative control passed.
        supported_values: list[str] = []
        for effort in PROBE_EFFORTS:
            try:
                effort_resp = await _send(
                    active_client, effort, token_limit_key, token_limit_value
                )
            except Exception as exc:
                return {
                    "status": "failed",
                    "values": supported_values,
                    "requests": requests_made,
                    "detail": _safe_detail(exc, secrets) or "探测档位时网络请求失败",
                }
            effort_data = _parse_json_body(effort_resp)

            if _is_http_error_envelope(effort_resp, effort_data):
                code, param, msg = _extract_error_info(effort_resp, effort_data)
                if (
                    token_limit_key == "max_completion_tokens"
                    and _is_max_completion_tokens_rejection(param, msg)
                ):
                    token_limit_key = "max_tokens"
                    try:
                        effort_resp = await _send(
                            active_client, effort, token_limit_key, token_limit_value
                        )
                    except Exception as exc:
                        return {
                            "status": "failed",
                            "values": supported_values,
                            "requests": requests_made,
                            "detail": _safe_detail(exc, secrets) or "探测档位时网络请求失败",
                        }
                    effort_data = _parse_json_body(effort_resp)
                    if _is_http_error_envelope(effort_resp, effort_data):
                        code, param, msg = _extract_error_info(effort_resp, effort_data)

                if (
                    _is_http_error_envelope(effort_resp, effort_data)
                    and not budget_retried
                    and _is_min_token_budget_rejection(code, param, msg)
                ):
                    budget_retried = True
                    token_limit_value = 1024
                    try:
                        effort_resp = await _send(
                            active_client, effort, token_limit_key, token_limit_value
                        )
                    except Exception as exc:
                        return {
                            "status": "failed",
                            "values": supported_values,
                            "requests": requests_made,
                            "detail": _safe_detail(exc, secrets) or "探测档位时网络请求失败",
                        }
                    effort_data = _parse_json_body(effort_resp)

            if _is_valid_completion_response(effort_resp, effort_data):
                supported_values.append(effort)
            elif _is_http_error_envelope(effort_resp, effort_data):
                code, param, msg = _extract_error_info(effort_resp, effort_data)
                if _is_reasoning_related_error(code, param, msg):
                    continue
                return {
                    "status": "failed",
                    "values": supported_values,
                    "requests": requests_made,
                    "detail": _http_failure_detail(effort_resp, effort_data, secrets),
                }
            else:
                return {
                    "status": "failed",
                    "values": supported_values,
                    "requests": requests_made,
                    "detail": _http_failure_detail(effort_resp, effort_data, secrets),
                }

        if supported_values:
            joined = " / ".join(supported_values)
            return {
                "status": "supported",
                "values": supported_values,
                "requests": requests_made,
                "detail": f"已通过负对照验证，支持思考强度：{joined}",
            }
        return {
            "status": "unsupported",
            "values": [],
            "requests": requests_made,
            "detail": "接口校验了 reasoning_effort 参数，但 low / medium / high 均未通过",
        }

    if client is not None:
        return await _run(client)

    try:
        owned_client = (
            client_factory(normalized_proxy_url or None, timeout=PROBE_TIMEOUT_SECONDS)
            if client_factory is not None
            else _build_default_probe_client(
                normalized_proxy_url or None,
                timeout=PROBE_TIMEOUT_SECONDS,
                resolver=resolver,
            )
        )
        async with owned_client as active_client:
            return await _run(active_client)
    except Exception as exc:
        return {
            "status": "failed",
            "values": [],
            "requests": requests_made,
            "detail": _safe_detail(exc, secrets) or "网络请求失败",
        }
