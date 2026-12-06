"""Detached, bounded training workers; browser disconnects only stop observation."""
import asyncio
import contextlib
import contextvars
import json
import logging

from backend.config import settings
from backend.ai_runtime import bind_deadline, reset_deadline
from backend.storage import ai_runs
from backend.utils import request_context

logger = logging.getLogger("uvicorn")
_CLAIM = contextvars.ContextVar("training_run_claim", default=None)
_tasks: dict[str, asyncio.Task] = {}
_workers = asyncio.Semaphore(2)


def current_claim():
    return _CLAIM.get()


def is_active(run_id: str) -> bool:
    existing = _tasks.get(run_id)
    return existing is not None and not existing.done()


def launch(run_id, user_id):
    existing = _tasks.get(run_id)
    if existing is not None and not existing.done():
        return
    # A queued job gets its own budget when admitted, not the observer's
    # nearly-expired deadline. Capture only correlation, never request leases.
    origin = request_context.get_request_id() or request_context.new_request_id()
    task = asyncio.create_task(execute(run_id, user_id, origin), context=contextvars.Context())
    _tasks[run_id] = task
    def finished(done):
        if _tasks.get(run_id) is done:
            _tasks.pop(run_id, None)
        if not done.cancelled() and done.exception():
            logger.error("Training worker stopped: %s", type(done.exception()).__name__)
    task.add_done_callback(finished)


async def execute(run_id, user_id, origin=""):
    async with _workers:
        run = await asyncio.to_thread(ai_runs.get_run, run_id, user_id, private=True)
        if not run or run["status"] != "queued":
            return
        token = await asyncio.to_thread(ai_runs.claim, run_id, user_id, settings.ai_task_timeout_seconds + 30)
        if not token:
            return
        claim_context = _CLAIM.set((run_id, user_id, token))
        req_id = origin or request_context.new_request_id()
        context = request_context.bind(
            run_id=run_id, user_id=user_id, request_id=req_id, stage="bg:training_run", session_id="",
        )
        deadline = bind_deadline(settings.ai_task_timeout_seconds)
        result = None
        error = None
        try:
            async with asyncio.timeout(settings.ai_task_timeout_seconds):
                response = await dispatch(run["kind"], run["payload"], user_id)
                if isinstance(response, dict):
                    result = response
                else:
                    async with contextlib.aclosing(response.body_iterator) as body_iter:
                        async for frame in body_iter:
                            if isinstance(frame, bytes):
                                frame = frame.decode()
                            if not frame.startswith("data: "):
                                continue
                            event = json.loads(frame[6:])
                            if event.get("type") not in {"ping", "token", "content", "reasoning"}:
                                await asyncio.to_thread(ai_runs.append_event, run_id, user_id, token, event)
                            if event.get("type") == "complete":
                                result = event.get("data")
                            if event.get("type") == "error":
                                error = event.get("message", "训练准备失败")
                if error or not result:
                    raise RuntimeError("generation did not complete")
        except asyncio.CancelledError:
            # Startup recovery reconciles a committed session. Never mark a
            # cancelled sync worker safe to replay while it may still finish.
            raise
        except Exception as exc:
            logger.warning("Training run %s failed (%s)", run_id, type(exc).__name__)
            finished_failed = await asyncio.to_thread(
                ai_runs.finish,
                run_id,
                user_id,
                token,
                error=error or "训练准备未完成，请检查训练记录后重试。",
            )
            if finished_failed and run["request_key"].startswith("action:"):
                from backend.storage.assistant_actions import record_result
                try:
                    await asyncio.to_thread(record_result, run["request_key"][7:], user_id, False, None)
                except Exception as receipt_exc:
                    logger.warning("Action failure receipt skipped for run %s (%s)", run_id, type(receipt_exc).__name__)
        else:
            try:
                finished = await asyncio.to_thread(ai_runs.finish, run_id, user_id, token, result=result)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Training run %s result commit failed (%s)", run_id, type(exc).__name__)
                finished_failed = await asyncio.to_thread(
                    ai_runs.finish,
                    run_id,
                    user_id,
                    token,
                    error="训练结果保存未完成，请检查训练记录后重试。",
                )
                if finished_failed and run["request_key"].startswith("action:"):
                    from backend.storage.assistant_actions import record_result
                    try:
                        await asyncio.to_thread(record_result, run["request_key"][7:], user_id, False, None)
                    except Exception as receipt_exc:
                        logger.warning("Action failure receipt skipped for run %s (%s)", run_id, type(receipt_exc).__name__)
                finished = False
            if finished and run["request_key"].startswith("action:"):
                from backend.storage.assistant_actions import record_result
                try:
                    await asyncio.to_thread(record_result, run["request_key"][7:], user_id, True, result["session_id"])
                except Exception as exc:
                    logger.warning("Action receipt pending for run %s (%s)", run_id, type(exc).__name__)
        finally:
            reset_deadline(deadline)
            request_context.unbind(context)
            _CLAIM.reset(claim_context)


async def dispatch(kind, payload, user_id):
    if kind == "interview":
        from backend.models import StartInterviewRequest
        from backend.routers.interview import start_interview
        return await start_interview(StartInterviewRequest.model_validate(payload), user_id)
    if kind == "workspace":
        from backend.routers.workspace import start_task
        return await start_task(payload["task_id"], user_id)
    if kind == "job_prep":
        from backend.models import JobPrepStartRequest
        from backend.routers.job_prep import build_job_prep_response
        return await build_job_prep_response(JobPrepStartRequest.model_validate(payload), user_id)
    raise ValueError("unknown training kind")


async def recover():
    for run in await asyncio.to_thread(ai_runs.recover):
        launch(run["run_id"], run["user_id"])


async def stop():
    tasks = list(_tasks.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
