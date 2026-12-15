"""Deterministic tool policy, handoff fence, and bounded write receipts for the assistant."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import threading
from typing import Any, Literal

TurnPurpose = Literal["general", "review_only", "action_handoff"]
# TurnPurpose modes:
# - "general": standard assistant turn (reads + at most one action or navigate handoff).
# - "review_only": read-only review/analysis turn (denies non-read tools with READ_ONLY_TURN).
# - "action_handoff": action-oriented turn sharing the single-handoff fence (reads + at most
#   one action or navigate handoff; further non-read calls denied with WAITING_FOR_USER /
#   DUPLICATE_NAVIGATION).
ToolCategory = Literal["read", "navigate", "action"]

VALID_TOOL_CATEGORIES: frozenset[str] = frozenset({"read", "navigate", "action"})
POLICY_ERROR_CODES: frozenset[str] = frozenset({
    "READ_ONLY_TURN",
    "WAITING_FOR_USER",
    "DUPLICATE_NAVIGATION",
})
MAX_EVIDENCE_BYTES = 1024
MAX_POLICY_RECORDS = 32

# Canonical classification for all 19 assistant tools declared in backend/assistant.py:TOOLS.
TOOL_CATEGORIES: dict[str, ToolCategory] = {
    # Navigation
    "navigate": "navigate",
    # Side-effect actions
    "start_interview": "action",
    # Read-only query tools (17)
    "check_profile": "read",
    "search_history": "read",
    "list_topics": "read",
    "list_favorites": "read",
    "get_session_detail": "read",
    "get_score_trends": "read",
    "get_training_stats": "read",
    "search_favorites_detail": "read",
    "list_trained_topics": "read",
    "get_due_reviews": "read",
    "search_algorithm_cards": "read",
    "get_full_profile": "read",
    "search_knowledge_memory": "read",
    "get_session_transcript": "read",
    "get_weak_points_detail": "read",
    "query_knowledge_base": "read",
    "read_coach_guide": "read",
}

_RESULT_ONLY_EVIDENCE_FIELDS = ("action", "action_id", "state", "run_id", "session_id")
_RESULT_OR_ARG_EVIDENCE_FIELDS = ("mode", "topic", "path")


def register_tool_category(name: str, category: ToolCategory) -> None:
    """Register or update a tool's policy category."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Tool name must be a non-empty string")
    if category not in VALID_TOOL_CATEGORIES:
        raise ValueError(f"Unsupported tool category: {category!r}")
    TOOL_CATEGORIES[name.strip()] = category


def tool_category(name: str) -> ToolCategory:
    """Return the policy category for a tool, defaulting unknown tools conservatively to 'action'."""
    return TOOL_CATEGORIES.get(name, "action")


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    code: str = ""
    message: str = ""
    retryable: bool = False


@dataclass
class PolicyContext:
    purpose: TurnPurpose = "general"
    handoff_active: bool = False
    handoff_tool: str | None = None
    handoff_reason: str | None = None
    navigated: bool = False
    denials: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)
    _reserved_action_tool: str | None = field(default=None, init=False, repr=False, compare=False)
    _reserved_navigate: bool = field(default=False, init=False, repr=False, compare=False)

    def try_acquire(
        self,
        name: str,
        args: dict | None = None,
    ) -> tuple[PolicyDecision, Literal["action", "navigate"] | None]:
        """Atomically evaluate policy and reserve a side-effect/navigation slot."""
        with self._lock:
            decision = _evaluate_policy_unlocked(self, name, args or {})
            if not decision.allowed:
                if len(self.denials) < MAX_POLICY_RECORDS:
                    self.denials.append({
                        "tool": name,
                        "category": tool_category(name),
                        "code": decision.code,
                        "message": decision.message,
                    })
                return decision, None
            category = tool_category(name)
            if category == "action":
                self._reserved_action_tool = name
                return decision, "action"
            if category == "navigate":
                self._reserved_navigate = True
                return decision, "navigate"
            return decision, None

    def commit(
        self,
        name: str,
        args: dict | None,
        result: dict,
        reservation: Literal["action", "navigate"] | None,
    ) -> dict[str, Any] | None:
        """Commit handoff/navigation state and record bounded write evidence on success."""
        ev = extract_write_evidence(name, args or {}, result)
        with self._lock:
            category = tool_category(name)
            if reservation == "action" or category == "action":
                self._reserved_action_tool = None
                self.handoff_active = True
                self.handoff_tool = name
                self.handoff_reason = str(
                    result.get("state") or result.get("action") or "action_dispatched"
                )
                if result.get("action") == "navigate":
                    self.navigated = True
            if reservation == "navigate" or category == "navigate":
                self._reserved_navigate = False
                self.navigated = True
            if ev is not None and len(self.evidence) < MAX_POLICY_RECORDS:
                self.evidence.append(ev)
        return ev

    def release(self, reservation: Literal["action", "navigate"] | None) -> None:
        """Release a pre-reserved slot if execution failed before applying."""
        if reservation is None:
            return
        with self._lock:
            if reservation == "action":
                self._reserved_action_tool = None
            elif reservation == "navigate":
                self._reserved_navigate = False


def _evaluate_policy_unlocked(ctx: PolicyContext, name: str, args: dict) -> PolicyDecision:
    category = tool_category(name)

    if ctx.purpose not in ("general", "review_only", "action_handoff"):
        return PolicyDecision(
            allowed=False,
            code="READ_ONLY_TURN",
            message=f"未知的回合策略模式（{ctx.purpose!r}），已拒绝执行「{name}」（applied=false）。",
            retryable=False,
        )

    if ctx.purpose == "review_only" and category != "read":
        return PolicyDecision(
            allowed=False,
            code="READ_ONLY_TURN",
            message=(
                f"本轮为只读复盘/分析模式，禁止执行「{name}」等写入或页面跳转操作（applied=false）。"
                "请仅使用只读查询工具总结结论，并等待用户明确确认后再执行后续操作。"
            ),
            retryable=False,
        )

    if (ctx.handoff_active or ctx._reserved_action_tool is not None) and category != "read":
        active_tool = ctx.handoff_tool if ctx.handoff_active else ctx._reserved_action_tool
        tool_label = active_tool or "action"
        return PolicyDecision(
            allowed=False,
            code="WAITING_FOR_USER",
            message=(
                f"本轮已通过「{tool_label}」向用户交接操作请求，同轮不能继续执行「{name}」（applied=false）。"
                "请不要重复调用写操作，直接结束本轮回复并等待用户或客户端回执。"
            ),
            retryable=False,
        )

    if ctx.navigated or ctx._reserved_navigate:
        if name == "navigate" or category == "navigate":
            return PolicyDecision(
                allowed=False,
                code="DUPLICATE_NAVIGATION",
                message=(
                    "本轮已经发起过一次页面导航，不能在同一轮中重复跳转（applied=false）。"
                    "请直接基于已发起的导航结果回复用户，不要再次调用 navigate。"
                ),
                retryable=False,
            )
        if category != "read":
            return PolicyDecision(
                allowed=False,
                code="WAITING_FOR_USER",
                message=(
                    f"本轮已发起页面导航，正在等待客户端完成跳转，同轮不能继续执行「{name}」（applied=false）。"
                    "请不要在导航后继续调用写操作，直接基于已发起的导航结果回复用户。"
                ),
                retryable=False,
            )

    return PolicyDecision(allowed=True)


def enforce_tool_policy(
    ctx: PolicyContext | None,
    name: str,
    args: dict | None = None,
) -> PolicyDecision:
    """Deterministically evaluate whether a tool call is permitted under PolicyContext."""
    if ctx is None:
        return PolicyDecision(allowed=True)
    with ctx._lock:
        return _evaluate_policy_unlocked(ctx, name, args or {})


def policy_error_payload(decision: PolicyDecision) -> dict[str, Any]:
    """Build the standardized tool error payload for a denied policy decision."""
    return {
        "ok": False,
        "applied": False,
        "error": decision.code,
        "retryable": decision.retryable,
        "data": decision.message,
    }


def _json_byte_len(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    ellipsis = "..."
    if max_bytes <= len(ellipsis):
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    budget = max_bytes - len(ellipsis)
    return encoded[:budget].decode("utf-8", errors="ignore") + ellipsis


def extract_write_evidence(
    name: str,
    args: dict | None,
    result: dict | None,
) -> dict[str, Any] | None:
    """Build a bounded (<= 1024 UTF-8 bytes), factual server-side receipt for action/navigate tools."""
    category = tool_category(name)
    if category == "read":
        return None
    if not isinstance(result, dict) or result.get("ok") is False:
        return None

    safe_args = args if isinstance(args, dict) else {}
    receipt: dict[str, Any] = {
        "tool": name,
        "category": category,
        "applied": True,
    }

    for key in _RESULT_ONLY_EVIDENCE_FIELDS:
        val = result.get(key)
        if isinstance(val, (str, int, float, bool)) and val != "":
            receipt[key] = val

    for key in _RESULT_OR_ARG_EVIDENCE_FIELDS:
        val = result.get(key)
        if val is None or val == "":
            val = safe_args.get(key)
        if isinstance(val, (str, int, float, bool)) and val != "":
            receipt[key] = val

    if _json_byte_len(receipt) <= MAX_EVIDENCE_BYTES:
        return receipt

    receipt["truncated"] = True
    trimmable_keys = [
        k
        for k in ("topic", "path", "state", "mode", "action", "action_id", "run_id", "session_id")
        if k in receipt and isinstance(receipt[k], str)
    ]
    while _json_byte_len(receipt) > MAX_EVIDENCE_BYTES and trimmable_keys:
        longest_key = max(trimmable_keys, key=lambda k: len(receipt[k].encode("utf-8")))
        current_bytes = len(receipt[longest_key].encode("utf-8"))
        excess = _json_byte_len(receipt) - MAX_EVIDENCE_BYTES
        target_bytes = current_bytes - excess
        if target_bytes >= 16:
            receipt[longest_key] = _truncate_utf8(receipt[longest_key], target_bytes)
        else:
            receipt.pop(longest_key, None)
            trimmable_keys.remove(longest_key)

    if _json_byte_len(receipt) > MAX_EVIDENCE_BYTES and isinstance(receipt.get("tool"), str):
        excess = _json_byte_len(receipt) - MAX_EVIDENCE_BYTES
        current_bytes = len(receipt["tool"].encode("utf-8"))
        receipt["tool"] = _truncate_utf8(receipt["tool"], max(16, current_bytes - excess))

    return receipt
