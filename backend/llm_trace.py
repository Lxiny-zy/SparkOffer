"""One fault-isolated execution record per admitted/provider attempt."""
import asyncio
import time
import uuid
from contextlib import contextmanager

from backend.storage import llm_attempts
from backend.utils import request_context


class Attempt:
    def __init__(self):
        self.id = uuid.uuid4().hex
        self.started = time.perf_counter()
        self.queue_ms = None
        self.first_output_ms = None
        self.usage = {}

    def admitted(self):
        self.queue_ms = (time.perf_counter() - self.started) * 1000

    def absorb(self, response):
        try:
            from backend.llm_provider import _extract_usage
            from backend.utils.sse_helpers import chunk_text
            if self.first_output_ms is None and (chunk_text(response) or getattr(response, "tool_calls", None) or getattr(response, "tool_call_chunks", None)):
                self.first_output_ms = (time.perf_counter() - self.started) * 1000
            self.usage.update({key: value for key, value in _extract_usage(response).items() if value is not None})
        except Exception:
            pass


@contextmanager
def attempt_trace(budget, channel, kind):
    trace = Attempt()
    try:
        from backend.trace_versions import attempt_versions
        versions = attempt_versions(channel)
    except Exception:
        versions = {}  # Missing provenance is unknown, never a failed model call.
    try:
        llm_attempts.start_attempt(
            attempt_id=trace.id, call_id=budget.call_id, run_id=request_context.get_run_id() or budget.call_id,
            request_id=request_context.get_request_id(), user_id=request_context.get_user_id(),
            session_id=request_context.get_session_id(), route=request_context.get_route(), stage=request_context.get_stage(),
            channel=channel.get("name", ""), model=channel.get("model", ""), call_kind=kind, attempt_number=budget.attempts,
            **versions,
        )
    except Exception:
        pass
    status, error_type = "succeeded", ""
    try:
        yield trace
    except (GeneratorExit, asyncio.CancelledError):
        status, error_type = "cancelled", "Cancelled"
        raise
    except BaseException as exc:
        status, error_type = "failed", type(exc).__name__
        raise
    finally:
        try:
            llm_attempts.finish_attempt(trace.id, status=status, error_type=error_type, queue_ms=trace.queue_ms,
                first_output_ms=trace.first_output_ms, latency_ms=(time.perf_counter() - trace.started) * 1000, usage=trace.usage)
        except Exception:
            pass
