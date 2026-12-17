"""AI assistant routes — chat, history, welcome."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from backend.assistant_policy import TurnPurpose
from backend.auth import get_current_user

router = APIRouter(prefix="/api")


@router.get("/assistant/turns")
def assistant_turn_list(user_id: str = Depends(get_current_user)):
    from backend.storage.assistant_turns import list_recent
    return {"items": list_recent(user_id)}


@router.get("/assistant/turns/{turn_id}")
def assistant_turn_detail(turn_id: str, user_id: str = Depends(get_current_user)):
    from backend.storage.assistant_turns import detail
    result = detail(turn_id,user_id)
    if result is None:
        raise HTTPException(404,"执行记录不存在")
    return result


@router.post("/assistant/turns/{turn_id}/steps/{step_id}/retry")
async def assistant_step_retry(turn_id: str, step_id: str, user_id: str = Depends(get_current_user)):
    import asyncio
    import time
    from backend import ai_runtime
    from backend.assistant import (
        TOOL_VALIDATORS,
        _execute_tool,
        _get_assistant_turn_lock,
        _turn_context_ledger,
        _turn_tool_call_id,
    )
    from backend.assistant_runtime import TOOL_CONCURRENCY, execute_checked
    from backend.assistant_skills_loader import TURN_RESOURCE_CHAR_BUDGET, TurnContextLedger
    from backend.config import settings
    from backend.storage import assistant_turns
    from backend.utils import request_context

    prev_run = request_context.get_run_id()
    deadline_token = ai_runtime.bind_deadline(settings.ai_task_timeout_seconds)
    new_turn: str | None = None
    status = "interrupted"
    finished = False
    ledger = TurnContextLedger(char_budget=TURN_RESOURCE_CHAR_BUDGET)
    try:
        async with asyncio.timeout(settings.ai_task_timeout_seconds):
            async with _get_assistant_turn_lock(user_id):
                try:
                    tool, args = assistant_turns.retry_arguments(turn_id, step_id, user_id)
                except LookupError as exc:
                    raise HTTPException(404, str(exc)) from exc
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                # A fresh read under current user scope; no cached historical results
                # are fed to a new model turn and no side-effecting tool is retried.
                new_turn = assistant_turns.create(user_id)
                request_context.set_run_id(new_turn)
                assistant_turns.start_step(
                    new_turn, user_id, "retry", tool, args, retry_of=f"{turn_id}/{step_id}",
                )
                prev_ledger = _turn_context_ledger.get()
                prev_call_id = _turn_tool_call_id.get()
                _turn_context_ledger.set(ledger)
                _turn_tool_call_id.set("retry")
                try:
                    started = time.monotonic()
                    result = await execute_checked(
                        {"name": tool, "args": args},
                        user_id,
                        TOOL_VALIDATORS,
                        _execute_tool,
                        asyncio.Semaphore(TOOL_CONCURRENCY),
                    )
                finally:
                    _turn_tool_call_id.set(prev_call_id)
                    _turn_context_ledger.set(prev_ledger)
                if not assistant_turns.complete_step(
                    new_turn, user_id, "retry", result, (time.monotonic() - started) * 1000,
                ):
                    raise HTTPException(409, "执行记录已清除")
                status = "completed" if result["ok"] else "failed"
                if ledger.total_characters > 0 or ledger.budget_exceeded:
                    assistant_turns.record_context_loads(
                        new_turn, user_id, ledger.to_metadata(),
                    )
                assistant_turns.finish(new_turn, user_id, status)
                finished = True
                return assistant_turns.detail(new_turn, user_id)
    except (ai_runtime.AIDeadlineExceeded, TimeoutError) as exc:
        status = "timed_out"
        raise HTTPException(504, "本轮处理超时，尚未全部完成，请稍后重试。") from exc
    finally:
        if new_turn is not None and not finished:
            if ledger.total_characters > 0 or ledger.budget_exceeded:
                try:
                    assistant_turns.record_context_loads(
                        new_turn, user_id, ledger.to_metadata(),
                    )
                except Exception:
                    pass
            assistant_turns.finish(new_turn, user_id, status)
        request_context.set_run_id(prev_run)
        try:
            ai_runtime.reset_deadline(deadline_token)
        except ValueError:
            pass


class ActionResultRequest(BaseModel):
    succeeded: bool = Field(strict=True)
    session_id: str | None = Field(default=None, max_length=64)


@router.post("/assistant/actions/{action_id}/result")
def assistant_action_result(action_id: str, req: ActionResultRequest, user_id: str = Depends(get_current_user)):
    from backend.storage.assistant_actions import record_result
    try:
        return record_result(action_id, user_id, req.succeeded, req.session_id)
    except LookupError:
        raise HTTPException(404, "Action not found")
    except ValueError:
        raise HTTPException(409, "执行结果与动作不一致，请检查训练历史。")


class AssistantHistoryMessage(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)

    @field_validator("content")
    @classmethod
    def strip_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("content must not be blank")
        return value


class AssistantChatRequest(BaseModel):
    message: str | None = Field(default=None, max_length=100_000)
    messages: list[AssistantHistoryMessage] = Field(
        default_factory=list, max_length=200,
    )
    turn_purpose: TurnPurpose = "general"

    @field_validator("message")
    @classmethod
    def strip_message(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("message must not be blank")
        return value

    @model_validator(mode="after")
    def require_message(self):
        if self.message is None and not self.messages:
            raise ValueError("message or messages is required")
        return self


@router.post("/assistant/chat")
async def assistant_chat(
    req: AssistantChatRequest,
    user_id: str = Depends(get_current_user),
):
    from backend.assistant import stream_assistant_chat
    from backend.utils.sse_helpers import streaming_response

    # New format: {message: "text"} — server loads history
    # Legacy format: {messages: [...]} — extract last user message
    message = req.message
    if message is None:
        message = req.messages[-1].content

    return streaming_response(
        stream_assistant_chat(message, user_id, turn_purpose=req.turn_purpose)
    )


@router.get("/assistant/history")
async def assistant_history(user_id: str = Depends(get_current_user)):
    from backend.storage.assistant_chats import load_history
    return {"messages": load_history(user_id, limit=50)}


@router.delete("/assistant/history")
async def assistant_clear_history(user_id: str = Depends(get_current_user)):
    from backend.storage.assistant_chats import clear_history
    clear_history(user_id)
    return {"ok": True}


@router.get("/assistant/welcome")
async def assistant_welcome(user_id: str = Depends(get_current_user)):
    from backend.assistant import generate_welcome_back
    message = generate_welcome_back(user_id)
    return {"message": message}
