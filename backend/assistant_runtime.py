"""Bounded tool execution and server-side validation for the assistant."""
from __future__ import annotations

import asyncio
import logging
from typing import Literal

from pydantic import ConfigDict, Field, ValidationError, create_model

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
        for name, spec in schema.get("properties", {}).items():
            kind = {"string": str, "boolean": bool}[spec["type"]]
            if "enum" in spec:
                kind = Literal[tuple(spec["enum"])]
            required = name in schema.get("required", [])
            options = {"min_length": 1, "max_length": 4096} if spec["type"] == "string" and "enum" not in spec else {}
            fields[name] = (kind if required else kind | None, Field(... if required else None, **options))
        validators[fn["name"]] = create_model(
            fn["name"] + "Arguments",
            __config__=ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True),
            **fields,
        )
    return validators


def tool_error(code: str, message: str, *, retryable: bool = False) -> dict:
    return {"ok": False, "error": code, "retryable": retryable, "data": message}


async def execute_checked(call: dict, user_id: str, validators: dict, execute, semaphore) -> dict:
    name = call.get("name", "")
    validator = validators.get(name)
    if validator is None:
        return tool_error("unknown_tool", "工具不存在，请选择已提供的工具。")
    try:
        args = validator.model_validate(call.get("args")).model_dump(exclude_none=True)
    except ValidationError:
        return tool_error("invalid_arguments", "参数不符合工具定义，请检查字段、类型和必填项。")
    if name == "start_interview" and args.get("mode") == "topic_drill" and not args.get("topic"):
        return tool_error("invalid_arguments", "专项训练需要明确的 topic，请先查询可用领域。")
    try:
        async with semaphore:
            result = await asyncio.wait_for(execute(name, args, user_id), TOOL_TIMEOUT_SECONDS)
        return {"ok": True, **result}
    except TimeoutError:
        return tool_error("tool_timeout", "工具执行超时，可稍后重试。", retryable=True)
    except Exception as exc:
        # Provider exception text can contain credentials or uploaded content.
        logger.warning("Assistant tool %s failed (%s)", name, type(exc).__name__)
        return tool_error("tool_failed", "工具执行失败，可稍后重试。", retryable=True)
