"""One bounded correction followed by full validation; no transport retries here."""
from dataclasses import dataclass
import asyncio
import json

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from backend.config import settings
from backend.ai_runtime import bind_deadline, reset_deadline
from backend.prompts.artifacts import ARTIFACT_REPAIR_PROMPT, ARTIFACT_REPAIR_SYSTEM
from backend.utils.request_context import stage
from backend.utils.sse_helpers import chunk_text

ARTIFACT_SCHEMA_VERSION = "artifacts-v1"


@dataclass
class ValidatedArtifact:
    value: object
    repaired: bool = False


def parse_json(raw):
    # Import lazily: topic_drill is also a consumer of this helper.
    from backend.graphs.topic_drill import _parse_json_response
    return _parse_json_response(raw)


async def validate_or_repair(raw: str, validate, schema: dict, *, llm, context=(), timeout=None):
    """Valid outputs incur no extra call; invalid outputs get one correction.

    Validation errors are reduced to paths/codes so their repr cannot duplicate
    sensitive inputs. Cancellation and provider failures are never interpreted
    as a format error. The caller owns business fallback and persistence.
    """
    try:
        return ValidatedArtifact(validate(parse_json(raw)))
    except (ValueError, TypeError, KeyError) as exc:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Empty model output cannot be format-repaired") from exc
        errors = ([{"path": list(error["loc"]), "type": error["type"]}
                   for error in exc.errors(include_input=False, include_context=False)[:12]]
                  if isinstance(exc, ValidationError) else [{"type": type(exc).__name__}])
    prompt = ARTIFACT_REPAIR_PROMPT.format(schema=json.dumps(schema, ensure_ascii=False),
                                         errors=json.dumps(errors, ensure_ascii=False), raw=raw)
    timeout = settings.ai_task_timeout_seconds if timeout is None else timeout
    token = bind_deadline(timeout)
    try:
        with stage("artifact:format-repair"):
            async with asyncio.timeout(timeout):
                response = await llm.ainvoke([*context, SystemMessage(content=ARTIFACT_REPAIR_SYSTEM), HumanMessage(content=prompt)])
        # Deliberately outside a retry loop: an invalid second response fails.
        return ValidatedArtifact(validate(parse_json(chunk_text(response))), repaired=True)
    finally:
        reset_deadline(token)
