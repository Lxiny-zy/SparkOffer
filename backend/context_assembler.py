"""Full-request capacity checks. Preserve content; never pre-truncate evidence.

Token counts are approximate admission estimates, not measured provider usage.
All model limits come from model_limits; unrelated channels do not share limits.
"""
from __future__ import annotations

import logging
import json

logger = logging.getLogger("uvicorn")

class ContextBudgetExceeded(ValueError):
    """Required context cannot fit; callers must ask for shorter input."""


def request_tokens(messages, tools=()) -> int:
    """Estimate the complete serialized request, including tool calls and images.

    Images reserve a configurable estimate; base64 bytes are not text tokens.
    Compatible providers have different image policies. In particular, "low"
    does not universally mean 85 tokens. Estimates are never reported as usage.
    """
    def content_tokens(content):
        if isinstance(content, str):
            return count_tokens(content)
        if isinstance(content, list):
            total = 0
            for block in content:
                if isinstance(block, dict) and block.get("type") in {"image_url", "input_image"}:
                    from backend.config import settings
                    image = block.get("image_url", {})
                    detail = (image.get("detail") if isinstance(image, dict) else None) or block.get("detail")
                    total += settings.image_low_detail_token_estimate if detail == "low" else settings.image_input_token_estimate
                else:
                    total += count_tokens(json.dumps(block, ensure_ascii=False, default=str))
            return total
        return count_tokens(json.dumps(content, ensure_ascii=False, default=str))

    total = 8
    for message in messages:
        if isinstance(message, dict):
            content = message.get("content", "")
            extra = {key: value for key, value in message.items() if key != "content"}
        else:
            content = getattr(message, "content", "")
            extra = {"role": getattr(message, "type", ""), "tool_calls": getattr(message, "tool_calls", None),
                     "tool_call_id": getattr(message, "tool_call_id", None), "additional": getattr(message, "additional_kwargs", {})}
        total += content_tokens(content) + count_tokens(json.dumps(extra, ensure_ascii=False, default=str)) + 8
    if tools:
        total += count_tokens(json.dumps(tools, ensure_ascii=False, default=str)) + 32
    return total


def validate_request(messages, channel: dict, *, tools=(), output_tokens: int | None = None) -> dict:
    """Final guard for every selected channel, including failover to smaller windows."""
    from backend.model_limits import ModelLimits
    limits = ModelLimits.from_channel(channel)
    window = limits.context_window
    if output_tokens is None:
        reserve = limits.max_output_tokens
        raw_provider_limit = channel.get("provider_max_tokens")
        if raw_provider_limit is not None and not isinstance(raw_provider_limit, bool):
            try:
                parsed_provider_limit = int(raw_provider_limit)
            except (TypeError, ValueError):
                parsed_provider_limit = 0
            if parsed_provider_limit > 0:
                reserve = min(reserve, parsed_provider_limit)
    else:
        reserve = output_tokens
    try:
        budget = limits.input_budget(reserve)
    except ValueError as exc:
        raise ContextBudgetExceeded(str(exc)) from exc
    used = request_tokens(messages, tools)
    if used > budget:
        raise ContextBudgetExceeded("完整请求超出模型上下文预算，请缩短输入或增加可用上下文窗口")
    return {"budget": budget, "used": used, "output_reserved": reserve, "window": window}


# ── Token counting ──

_encoder = None
_encoder_tried = False


def _get_encoder():
    global _encoder, _encoder_tried
    if _encoder_tried:
        return _encoder
    _encoder_tried = True
    try:
        import tiktoken
        _encoder = tiktoken.get_encoding("cl100k_base")
    except Exception as e:  # tiktoken missing or model data unreachable
        logger.warning("tiktoken unavailable; context budgeting uses char heuristic: %s", e)
        _encoder = None
    return _encoder


def _heuristic_tokens(text: str) -> int:
    """CJK-aware fallback when tiktoken is absent.

    Biased to slightly OVER-count (CJK at ~1 token/char, ASCII at ~3.5 chars/
    token) so a missing tokenizer degrades toward "trim a bit early", never
    toward overflowing the real window.
    """
    cjk = 0
    other = 0
    for ch in text:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7A3:
            cjk += 1
        else:
            other += 1
    return int(cjk * 1.05 + other / 3.5) + 1


def count_tokens(text: str) -> int:
    """Approximate admission count; don't retain megabyte prompts in an LRU."""
    if not text:
        return 0
    encoder = _get_encoder()
    if encoder is not None:
        try:
            return len(encoder.encode(text))
        except Exception:
            pass
    return _heuristic_tokens(text)


# ── Budget resolution ──

def resolve_input_budget(reserve_output: int | None = None) -> int:
    """Capacity of the primary declared model, never unrelated channel extrema.

    Full context is assembled once. Provider admission skips a smaller backup
    that cannot accept it; it does not silently shorten the same request.
    """
    from backend.channel_manager import get_all_channels
    from backend.model_limits import ModelLimits
    candidates = sorted((ch for ch in get_all_channels("llm") if ch.get("enabled", True)
                         and (ch.get("capabilities") is None or "text" in ch["capabilities"])),
                        key=lambda ch: ch.get("priority", 1))
    limits = ModelLimits.from_channel(candidates[0] if candidates else {})
    try:
        return limits.input_budget(reserve_output)
    except ValueError as exc:
        raise ContextBudgetExceeded(str(exc)) from exc


def pack_tool_messages(messages: list[dict], tools: list[dict], budget: int) -> tuple[list[dict], dict]:
    """Keep tool-call/result groups and history intact; report true overflow."""
    used = request_tokens(messages, tools)
    if used > budget:
        raise ContextBudgetExceeded("完整对话与工具结果超出模型容量，请新建会话或调整资料范围")
    return list(messages), {"budget": budget, "used": used, "dropped": 0, "trimmed_tool_results": 0}
