"""Job targets and the daily training workspace."""
import asyncio
import contextlib
import json
import time
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from backend.auth import get_current_user
from backend.indexer import load_topics, filter_enabled_topics, is_topic_enabled
from backend.memory import get_profile
from backend.storage import workspace as store
from backend.utils.durable_task import finish_durable
from backend.utils.sse_helpers import streaming_response, sse_event
from backend.workspace import recommend_tasks

router = APIRouter(prefix="/api")


class TargetInput(BaseModel):
    company: str = Field(default="", max_length=200)
    position: str = Field(min_length=1, max_length=200)
    jd_text: str = Field(min_length=50, max_length=200_000)
    interview_date: date | None = None
    daily_minutes: int = Field(default=30, ge=15, le=180)
    use_resume: bool = True
    preview: dict | None = None
    version: int | None = Field(default=None, ge=1)

    @field_validator("company", "position", "jd_text", mode="before")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("preview")
    @classmethod
    def validate_preview(cls, value):
        if value is None:
            return None
        if len(json.dumps(value, ensure_ascii=False)) > 100_000:
            raise ValueError("Analysis is too large")
        for key in ("focus_areas", "likely_question_groups", "question_blueprint"):
            if key in value and (not isinstance(value[key], list) or not all(isinstance(item, dict) for item in value[key])):
                raise ValueError(f"Invalid {key}")
        if "prep_priorities" in value and (not isinstance(value["prep_priorities"], list) or not all(isinstance(item, str) for item in value["prep_priorities"])):
            raise ValueError("Invalid prep_priorities")
        if "resume_alignment" in value and not isinstance(value["resume_alignment"], dict):
            raise ValueError("Invalid resume_alignment")
        return value


class CurrentTargetInput(BaseModel):
    target_id: str | None = Field(default=None, max_length=64)


class ArchiveInput(BaseModel):
    archived: bool


class PlanInput(BaseModel):
    day: date
    minutes: int = Field(default=30, ge=15, le=180)
    target_id: str | None = Field(default=None, max_length=64)
    target_version: int | None = Field(default=None, ge=1)


class TaskInput(BaseModel):
    status: Literal["planned", "skipped"]


def require_target(user_id: str, target_id: str):
    target = store.get_target(user_id, target_id)
    if not target:
        raise HTTPException(404, "目标岗位不存在。")
    return target


@router.get("/job-targets")
def targets(user_id: str = Depends(get_current_user)):
    return {"items": store.list_targets(user_id)}


@router.post("/job-targets")
def create_target(body: TargetInput, user_id: str = Depends(get_current_user)):
    try:
        return store.save_target(user_id, body.model_dump(mode="json", exclude={"version"}))
    except store.WorkspaceConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.put("/job-targets/current")
def current_target(body: CurrentTargetInput, user_id: str = Depends(get_current_user)):
    if body.target_id:
        require_target(user_id, body.target_id)
    try:
        store.set_current_target(user_id, body.target_id)
    except store.WorkspaceConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"target_id": body.target_id}


@router.get("/job-targets/{target_id}")
def target_detail(target_id: str, user_id: str = Depends(get_current_user)):
    return {**require_target(user_id, target_id), "recent_sessions": store.recent_sessions(user_id, target_id)}


@router.put("/job-targets/{target_id}")
def update_target(target_id: str, body: TargetInput, user_id: str = Depends(get_current_user)):
    require_target(user_id, target_id)
    if body.version is None:
        raise HTTPException(422, "更新岗位时需要版本号。")
    try:
        return store.save_target(user_id, body.model_dump(mode="json", exclude={"version"}), target_id, body.version)
    except store.WorkspaceConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.patch("/job-targets/{target_id}/archive")
def archive(target_id: str, body: ArchiveInput, user_id: str = Depends(get_current_user)):
    require_target(user_id, target_id)
    store.archive_target(user_id, target_id, body.archived)
    return require_target(user_id, target_id)


@router.get("/workspace")
def workspace(day: date = Query(...), user_id: str = Depends(get_current_user)):
    items = store.list_targets(user_id)
    current = next((item for item in items if item["is_current"]), None)
    target = store.get_target(user_id, current["id"]) if current else None
    topics = load_topics(user_id)
    profile = get_profile(user_id)
    plan = store.get_plan(user_id, day.isoformat(), store.plan_scope(target))
    return {
        "targets": items, "target": target, "plan": plan,
        "topics": topics, "profile": profile, "recent_sessions": store.recent_sessions(user_id),
    }


@router.post("/workspace/plan")
def plan(body: PlanInput, user_id: str = Depends(get_current_user)):
    target = require_target(user_id, body.target_id) if body.target_id else None
    if target and (target["status"] != "active" or target["version"] != body.target_version):
        raise HTTPException(409, "岗位已更新，请刷新后重新安排。")
    scope = store.plan_scope(target)
    existing = store.get_plan(user_id, body.day.isoformat(), scope)
    existing_tasks = (existing or {}).get("tasks") or []
    all_skipped = bool(existing_tasks) and all(
        task.get("status") == "skipped" for task in existing_tasks
    )
    if existing and not all_skipped:
        return existing
    candidates = recommend_tasks(
        filter_enabled_topics(load_topics(user_id)),
        get_profile(user_id),
        target,
        body.day,
        body.minutes,
    )
    if not candidates:
        raise HTTPException(400, "请先添加目标岗位或在知识库中启用至少一个训练领域。")
    if existing and all_skipped and existing.get("id"):
        with store.write_tx(store.get_db(), immediate=True) as conn:
            deletable = conn.execute(
                "SELECT 1 FROM training_plans "
                "WHERE id = ? AND user_id = ? "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM training_tasks "
                "  WHERE plan_id = training_plans.id "
                "    AND (skipped = 0 OR session_id IS NOT NULL "
                "         OR (claim_token IS NOT NULL AND COALESCE(claim_until, 0) > ?))"
                ")",
                (existing["id"], user_id, time.time()),
            ).fetchone()
            if deletable is not None:
                conn.execute(
                    "DELETE FROM training_tasks WHERE plan_id = ? AND user_id = ?",
                    (existing["id"], user_id),
                )
                conn.execute(
                    "DELETE FROM training_plans WHERE id = ? AND user_id = ?",
                    (existing["id"], user_id),
                )
    return store.create_plan(user_id, body.day.isoformat(), scope, body.minutes, candidates)


@router.patch("/workspace/tasks/{task_id}")
def update_task(task_id: str, body: TaskInput, user_id: str = Depends(get_current_user)):
    if not store.get_task(user_id, task_id):
        raise HTTPException(404, "训练任务不存在。")
    try:
        return store.skip_task(user_id, task_id, body.status == "skipped")
    except store.WorkspaceConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/workspace/tasks/{task_id}/start")
async def start_task(task_id: str, user_id: str = Depends(get_current_user)):
    task = await asyncio.to_thread(store.get_task, user_id, task_id, private=True)
    if not task:
        raise HTTPException(404, "训练任务不存在。")
    if task["session_id"]:
        return {"session_id": task["session_id"], "status": task["status"]}
    if task["kind"] == "topic_drill":
        topics = await asyncio.to_thread(load_topics, user_id)
        if task["topic"] not in topics:
            raise HTTPException(409, "训练领域已移除，请跳过此任务。")
        if not is_topic_enabled(topics[task["topic"]]):
            raise HTTPException(409, "该训练领域已在知识库中停用，请先启用或跳过此任务。")
    from backend.training_runs import current_claim
    if current_claim() is None:
        from backend.routers.training_runs import durable_response
        return await durable_response(user_id, "workspace", {"task_id": task_id}, f"workspace:{task_id}")
    if task["kind"] == "jd_prep" and not task.get("target"):
        raise HTTPException(409, "任务缺少岗位快照，请重新安排")
    try:
        token = await asyncio.to_thread(store.claim_task, user_id, task_id)
    except store.WorkspaceConflict as exc:
        raise HTTPException(409, str(exc)) from exc

    async def generate():
        try:
            meta = {**store.target_meta(task.get("target")), "training_task_id": task_id}
            if task["kind"] == "topic_drill":
                from backend.graphs.drill_pipeline import DrillPipeline
                pipeline = DrillPipeline(task["topic"], user_id, task_claim=(task_id, token), session_meta=meta, question_count=task.get("question_count", 10))
                async for event in pipeline.run():
                    yield event
            else:
                from backend.models import JobPrepStartRequest
                from backend.routers.job_prep import build_job_prep_response
                target = task["target"]
                request = JobPrepStartRequest(
                    jd_text=target["jd_text"], company=target["company"], position=target["position"],
                    use_resume=target["use_resume"], preview_data=target.get("preview"),
                )
                response = await build_job_prep_response(request, user_id, task_claim=(task_id, token), session_meta=meta)
                async with contextlib.aclosing(response.body_iterator) as events:
                    async for event in events:
                        yield event
        except asyncio.CancelledError:
            raise
        except Exception:
            import logging
            logging.getLogger("uvicorn").exception("Daily task generation failed")
            yield sse_event({"type": "error", "message": "训练生成失败，请刷新任务后重试。"})
        finally:
            await finish_durable(asyncio.to_thread(store.release_task, user_id, task_id, token))

    return streaming_response(generate())
