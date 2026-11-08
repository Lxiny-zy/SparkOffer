"""Owned status and event subscription for detached training generation."""
import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.auth import get_current_user
from backend.storage import ai_runs
from backend.storage.database import get_db
from backend.training_runs import launch
from backend.utils.sse_helpers import sse_event, streaming_response

router = APIRouter(prefix="/api/training-runs", tags=["training-runs"])


async def durable_response(user_id, kind, payload, request_key=None, action_id=None):
    if action_id:
        row = await asyncio.to_thread(lambda: get_db().execute("SELECT * FROM assistant_actions WHERE action_id=? AND user_id=?", (action_id, user_id)).fetchone())
        if row is None:
            raise HTTPException(404, "训练动作不存在")
        if kind != "interview" or payload.get("mode") != row["mode"] or payload.get("topic") != row["topic"]:
            raise HTTPException(409, "训练参数与助手动作不一致")
        request_key = f"action:{action_id}"
    # The caller supplies only the idempotency identity; run ownership always
    # comes from auth. Never use an inbound request_id as a creation key.
    if not action_id:
        request_key = (f"workspace:{payload['task_id']}" if kind == "workspace"
                       else f"client:{kind}:{request_key or uuid.uuid4().hex}")
    clean_payload = {key: value for key, value in payload.items() if key not in {"request_key", "action_id"}}
    try:
        run = await asyncio.to_thread(ai_runs.create_run, user_id, request_key, kind, clean_payload)
    except ai_runs.RunConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    launch(run["run_id"], user_id)
    return streaming_response(observe(run["run_id"], user_id))


async def observe(run_id, user_id, after=0):
    yield sse_event({"type": "run", "run_id": run_id})
    while True:
        replay = await asyncio.to_thread(ai_runs.read_replay, run_id, user_id, after)
        if not replay:
            yield sse_event({"type": "error", "message": "训练任务不存在"})
            return
        run = replay["run"]
        if run["status"] == "deleted":
            yield sse_event({"type": "error", "message": "该训练记录已删除"})
            return
        if replay["reset"]:
            yield sse_event({"type": "snapshot", "data": replay["snapshot"], "run_id": run_id,
                             "event_seq": replay["cursor"], "attempt": replay["attempt"]})
        else:
            for event in replay["events"]:
                if event.get("type") not in {"complete", "done", "error"}:
                    yield sse_event(event)
        after = replay["cursor"]
        if run["status"] == "succeeded":
            yield sse_event({"type": "snapshot", "data": replay["snapshot"], "run_id": run_id,
                             "event_seq": after, "attempt": replay["attempt"]})
            yield sse_event({"type": "complete", "data": run["result"], "run_id": run_id})
            yield sse_event({"type": "done", "run_id": run_id, **(run["result"] or {})})
            return
        if run["status"] in {"failed", "interrupted", "deleted"}:
            yield sse_event({"type": "error", "message": run["error"] or "本次训练准备未完成", "run_id": run_id})
            return
        yield sse_event({"type": "progress", "message": "正在排队准备训练" if run["status"] == "queued" else "训练准备中，可离开页面后继续查看"})
        await asyncio.sleep(1)


@router.get("")
def list_runs(user_id: str = Depends(get_current_user)):
    rows = get_db().execute("SELECT run_id FROM ai_runs WHERE user_id=? ORDER BY created_at DESC, rowid DESC LIMIT 20", (user_id,)).fetchall()
    return {"items": [ai_runs.get_run(row["run_id"], user_id) for row in rows]}


@router.get("/{run_id}")
def run_status(run_id: str, user_id: str = Depends(get_current_user)):
    run = ai_runs.get_run(run_id, user_id)
    if not run:
        raise HTTPException(404, "训练任务不存在")
    return run


@router.get("/{run_id}/events")
async def run_events(run_id: str, after: int = Query(default=0, ge=0), user_id: str = Depends(get_current_user)):
    if not await asyncio.to_thread(ai_runs.get_run, run_id, user_id):
        raise HTTPException(404, "训练任务不存在")
    return streaming_response(observe(run_id, user_id, after))


@router.get("/{run_id}/replay")
def run_replay(run_id: str, after: int = Query(default=0, ge=0), user_id: str = Depends(get_current_user)):
    replay = ai_runs.read_replay(run_id, user_id, after)
    if replay is None:
        raise HTTPException(404, "训练任务不存在")
    return replay


@router.post("/{run_id}/retry")
async def retry_run(run_id: str, user_id: str = Depends(get_current_user)):
    try:
        run = await asyncio.to_thread(ai_runs.retry, run_id, user_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ai_runs.RunConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    launch(run_id, user_id)
    return run
