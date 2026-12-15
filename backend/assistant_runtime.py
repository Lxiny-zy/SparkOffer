"""Bounded tool execution and server-side validation for the assistant."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from pydantic import ConfigDict, Field, ValidationError, create_model, model_validator

from backend.ai_runtime import TurnBudgetExceeded, get_active_turn_budget

from backend.assistant_policy import (
    PolicyContext,
    extract_write_evidence,
    policy_error_payload,
    tool_category,
)

logger = logging.getLogger("uvicorn")

MAX_TOOL_ROUNDS = 3
MAX_TOOLS_PER_ROUND = 4
TOOL_CONCURRENCY = 2
TOOL_TIMEOUT_SECONDS = 65.0


def build_tool_validators(tools: list[dict]) -> dict:
    """Derive validators from the same flat schema sent to the model."""
    validators = {}
    for item in tools:
        fn = item["function"]
        schema = fn["parameters"]
        fields = {}
        props = schema.get("properties", {})
        required_set = set(schema.get("required", []))
        optional_str_fields = frozenset(
            name
            for name, spec in props.items()
            if spec.get("type") == "string" and name not in required_set
        )
        for name, spec in props.items():
            kind = {"string": str, "boolean": bool, "integer": int}[spec["type"]]
            if "enum" in spec:
                kind = Literal[tuple(spec["enum"])]
            required = name in required_set
            options = {"min_length": 1, "max_length": 4096} if spec["type"] == "string" and "enum" not in spec else {}
            fields[name] = (kind if required else kind | None, Field(... if required else None, **options))

        validators_ns: dict[str, Any] = {}
        if optional_str_fields:
            @model_validator(mode="before")
            @classmethod
            def _normalize_empty_optional_strings(cls, data: Any, _opt=optional_str_fields) -> Any:
                if not isinstance(data, dict):
                    return data
                updated = None
                for key in _opt:
                    if key in data and isinstance(data[key], str) and not data[key].strip():
                        if updated is None:
                            updated = dict(data)
                        updated[key] = None
                return updated if updated is not None else data

            validators_ns["_normalize_empty_optional_strings"] = _normalize_empty_optional_strings

        validators[fn["name"]] = create_model(
            fn["name"] + "Arguments",
            __config__=ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True),
            __validators__=validators_ns or None,
            **fields,
        )
    return validators


def tool_error(code: str, message: str, *, retryable: bool = False) -> dict:
    return {
        "ok": False,
        "applied": False,
        "error": code,
        "retryable": retryable,
        "data": message,
    }


def _format_validation_guidance(tool_name: str, exc: ValidationError) -> str:
    """Build self-correcting argument guidance naming failing fields without leaking raw values."""
    fields: list[str] = []
    missing_fields: list[str] = []
    extra_fields: list[str] = []
    for err in exc.errors():
        loc = err.get("loc") or ()
        field_name = ".".join(str(part) for part in loc if part is not None)[:64]
        if field_name:
            if field_name not in fields and len(fields) < 5:
                fields.append(field_name)
            err_type = str(err.get("type") or "")
            if err_type == "missing" and field_name not in missing_fields and len(missing_fields) < 5:
                missing_fields.append(field_name)
            elif err_type == "extra_forbidden" and field_name not in extra_fields and len(extra_fields) < 5:
                extra_fields.append(field_name)

    hints: list[str] = []
    if missing_fields:
        hints.append(f"缺少必填字段: {', '.join(missing_fields)}")
    if extra_fields:
        hints.append(f"包含未定义字段: {', '.join(extra_fields)}")
    if not hints and fields:
        hints.append(f"涉及字段: {', '.join(fields)}")

    if hints:
        detail = "；".join(hints)
        return (
            f"工具 {tool_name} 参数不符合定义（{detail}）。"
            "请严格对照工具参数 schema 修正字段名、类型、枚举值和必填项后重试。"
        )
    return (
        f"工具 {tool_name} 参数不符合定义：请传入符合 schema 的 JSON 对象并检查字段、类型和必填项。"
    )


async def execute_checked(
    call: dict,
    user_id: str,
    validators: dict,
    execute,
    semaphore,
    *,
    policy_ctx: PolicyContext | None = None,
) -> dict:
    name = call.get("name", "")
    validator = validators.get(name)
    if validator is None:
        safe_name = str(name)[:64] if isinstance(name, str) else ""
        label = f"「{safe_name}」" if safe_name else ""
        return tool_error(
            "unknown_tool",
            f"工具{label}不存在，请仅从已提供的工具列表中选择后重试。",
        )
    try:
        args = validator.model_validate(call.get("args")).model_dump(exclude_none=True)
    except ValidationError as exc:
        return tool_error("invalid_arguments", _format_validation_guidance(name, exc))
    if name == "start_interview" and args.get("mode") == "topic_drill" and not args.get("topic"):
        return tool_error(
            "invalid_arguments",
            "专项训练需要明确的 topic 参数，请先调用 list_topics 查询可用领域后再调用 start_interview。",
        )

    reservation = None
    if policy_ctx is not None:
        decision, reservation = policy_ctx.try_acquire(name, args)
        if not decision.allowed:
            return policy_error_payload(decision)

    tb = get_active_turn_budget()
    if tb is not None:
        try:
            tb.check_and_record_tool_call(name)
        except TurnBudgetExceeded as exc:
            if policy_ctx is not None and reservation is not None:
                policy_ctx.release(reservation)
            if exc.code == "TURN_CANCELLED":
                raise
            return tool_error(exc.code, str(exc), retryable=False)

    committed = False
    try:
        async with semaphore:
            result = await asyncio.wait_for(execute(name, args, user_id), TOOL_TIMEOUT_SECONDS)
        if not isinstance(result, dict):
            raise TypeError("tool result must be a dict")
        merged = {"ok": True, **result}
        category = tool_category(name)
        if merged.get("ok"):
            if category != "read":
                if policy_ctx is not None:
                    evidence = policy_ctx.commit(name, args, merged, reservation)
                    committed = True
                else:
                    evidence = extract_write_evidence(name, args, merged)
                merged["applied"] = True
                if evidence is not None:
                    merged["evidence"] = evidence
            else:
                committed = True
        else:
            merged.setdefault("applied", False)
        return merged
    except TimeoutError:
        return tool_error("tool_timeout", "工具执行超时，可稍后重试。", retryable=True)
    except Exception as exc:
        # Provider exception text can contain credentials or uploaded content.
        logger.warning("Assistant tool %s failed (%s)", name, type(exc).__name__)
        return tool_error("tool_failed", "工具执行失败，可稍后重试。", retryable=True)
    finally:
        if policy_ctx is not None and reservation is not None and not committed:
            policy_ctx.release(reservation)
