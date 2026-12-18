"""Profile, topics, and history routes."""
import asyncio
import logging
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, Field

from backend.config import settings
from backend.indexer import (
    _touch_context_revision, filter_enabled_topics, index_mutation_lock,
    invalidate_topic_index, is_topic_enabled, load_topics, topics_transaction,
)
from backend.utils.files import atomic_write_text, file_mutation_lock_path
from backend.memory import get_profile, _load_profile, profile_transaction
from backend.seed_knowledge import (
    _tombstone_path,
    clear_topic_tombstones,
    is_shared_seed_user,
    list_seed_dir_names,
    resolve_user_topic_file,
    topic_write_dir,
)
from backend.storage.database import get_db
from backend.storage.sessions import (
    get_session, list_sessions, list_sessions_by_topic,
    delete_session, list_distinct_topics, save_drill_progress,
)
from backend.storage.knowledge_cards import delete_topic_cards
from backend.auth import get_current_user
from backend.models import DrillProgressRequest

router = APIRouter(prefix="/api")
logger = logging.getLogger("uvicorn")


class TopicCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    icon: str = Field(default="", max_length=100)
    key: str = Field(default="", max_length=100)
    enabled: bool = Field(default=True, strict=True)


class TopicUpdateRequest(BaseModel):
    enabled: bool | None = Field(default=None, strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    icon: str | None = Field(default=None, max_length=100)


class TopicBatchEnabledRequest(BaseModel):
    enabled: bool = Field(strict=True)
    keys: list[str] | None = Field(default=None, max_length=500)


_WINDOWS_RESERVED_TOPIC_KEYS = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})
MAX_TOPICS_PER_USER = 100
_KNOWLEDGE_QUOTA_EXTS = frozenset({".md", ".txt", ".pdf", ".py"})
_BUILTIN_TOPIC_NAMES = {"resume_gaps": "简历补充知识"}
_RESUME_PHASE_PROGRESS = {
    "greeting": "1/5 开场破冰",
    "self_intro": "2/5 自我介绍",
    "technical": "3/5 技术考察",
    "tech_probe": "3/5 技术考察",
    "project_deep_dive": "4/5 项目深挖",
    "reverse_qa": "5/5 候选人反问",
    "candidate_qa": "5/5 候选人反问",
}


def _format_resume_progress(
    phase: object, *, is_finished: bool = False, reviewed: bool = False,
) -> str:
    raw = getattr(phase, "value", phase)
    phase_str = str(raw).strip().lower() if raw is not None else ""
    if "." in phase_str:
        phase_str = phase_str.rsplit(".", 1)[-1]
    if reviewed or is_finished or phase_str == "end":
        return "5/5 面试结束"
    return _RESUME_PHASE_PROGRESS.get(phase_str, "1/5 开场破冰")


def _resolve_topic_names(user_id: str, profile: dict | None = None) -> dict[str, str]:
    """Merge built-in, archived (deleted), and live topic key -> display-name maps."""
    prof = profile if isinstance(profile, dict) else _load_profile(user_id)
    archived = prof.get("archived_topic_names") if isinstance(prof, dict) else None
    archived_map = {
        str(k): str(v)
        for k, v in (archived.items() if isinstance(archived, dict) else ())
        if isinstance(k, str) and isinstance(v, str) and v.strip()
    }
    live_map = {
        k: v.get("name", k)
        for k, v in load_topics(user_id).items()
        if isinstance(v, dict)
    }
    return {**_BUILTIN_TOPIC_NAMES, **archived_map, **live_map}


def _tenant_knowledge_root(user_id: str) -> Path:
    """Root of tenant-owned knowledge files.

    Shared-seed users own only their overlay (the seed is read-only and shared);
    legacy users own their private knowledge tree.
    """
    if is_shared_seed_user(user_id):
        return settings.user_data_dir(user_id) / "knowledge_overlay"
    return settings.user_knowledge_path(user_id)


def _enforce_topic_creation_quota(user_id: str, delta_bytes: int, delta_files: int = 1) -> None:
    """Enforce per-user knowledge upload byte and file quotas before creating README.md."""
    byte_limit = settings.knowledge_upload_quota_bytes
    file_limit = settings.knowledge_upload_max_files_per_user
    size = max(0, delta_bytes)
    count = max(0, delta_files)
    detail = "操作将超过个人知识库的容量或文件数上限"
    if size > byte_limit or count > file_limit:
        raise HTTPException(413, detail)
    root = _tenant_knowledge_root(user_id)
    if not root.exists():
        return
    for directory, _, files in os.walk(root):
        for filename in files:
            path = Path(directory) / filename
            if path.suffix.lower() not in _KNOWLEDGE_QUOTA_EXTS or path.is_symlink():
                continue
            try:
                size += path.stat().st_size
            except FileNotFoundError:
                continue
            count += 1
            if size > byte_limit or count > file_limit:
                raise HTTPException(413, detail)


# ── Topics ──

@router.get("/topics")
def get_topics(user_id: str = Depends(get_current_user)):
    return load_topics(user_id)


@router.post("/topics")
def create_topic(body: TopicCreateRequest, user_id: str = Depends(get_current_user)):
    if isinstance(body, BaseModel):
        raw_name, raw_icon, raw_key = body.name, body.icon, body.key
        enabled = body.enabled
    elif isinstance(body, dict):
        # Preserve direct unit-call compatibility; FastAPI always supplies the
        # validated model above.
        raw_name = body.get("name", "")
        raw_icon = body.get("icon", "")
        raw_key = body.get("key", "")
        raw_enabled = body.get("enabled", True)
        if not isinstance(raw_enabled, bool):
            raise HTTPException(422, "enabled must be a boolean")
        enabled = raw_enabled
    else:
        raise HTTPException(422, "request body must be an object")
    if not isinstance(raw_name, str) or not isinstance(raw_icon, str) or not isinstance(raw_key, str):
        raise HTTPException(422, "name, icon, and key must be strings")
    if len(raw_name) > 200 or len(raw_icon) > 100 or len(raw_key) > 100:
        raise HTTPException(422, "name, icon, or key is too long")
    name = raw_name.strip()
    icon = raw_icon.strip()
    if not name:
        raise HTTPException(400, "name is required")

    seed_dirs = {seed_name.casefold(): seed_name for seed_name in list_seed_dir_names()}
    raw_trimmed = raw_key.strip()
    key = re.sub(r"[^a-zA-Z0-9_-]", "", raw_trimmed)
    if not key:
        key = uuid.uuid4().hex[:8]
        while key.casefold() in seed_dirs:
            key = uuid.uuid4().hex[:8]
    elif key.casefold() in seed_dirs and (
        raw_trimmed != key or key != seed_dirs[key.casefold()]
    ):
        raise HTTPException(
            409,
            f"Topic directory '{key}' collides with built-in seed directory '{seed_dirs[key.casefold()]}'",
        )
    if key.casefold() in _WINDOWS_RESERVED_TOPIC_KEYS:
        raise HTTPException(400, f"Topic key '{key}' is reserved")

    readme_content = f"# {name}\n"
    dir_name = key
    # Shared-seed users' tenant files live in the overlay; the indexer and the
    # knowledge router never read their (empty) private knowledge tree.
    topic_dir = topic_write_dir(user_id, dir_name)
    created_dir = False
    try:
        with topics_transaction(user_id) as topics:
            key_folded = key.casefold()
            if key in topics or any(k.casefold() == key_folded for k in topics):
                raise HTTPException(409, f"Topic '{key}' already exists")
            if len(topics) >= MAX_TOPICS_PER_USER:
                raise HTTPException(
                    400,
                    f"Maximum number of topics ({MAX_TOPICS_PER_USER}) reached",
                )
            readme = topic_dir / "README.md"
            # A visible seed README (re-created built-in dir) must not be shadowed.
            write_readme = not readme.exists() and not (
                is_shared_seed_user(user_id)
                and resolve_user_topic_file(user_id, dir_name, "README.md") is not None
            )
            if write_readme:
                _enforce_topic_creation_quota(
                    user_id, len(readme_content.encode("utf-8")), delta_files=1,
                )
            if not topic_dir.exists():
                topic_dir.mkdir(parents=True, exist_ok=False)
                created_dir = True
            if write_readme:
                atomic_write_text(readme, readme_content)
            topics[key] = {"name": name, "icon": icon, "dir": dir_name, "enabled": enabled}
    except Exception:
        if created_dir and topic_dir.exists():
            shutil.rmtree(topic_dir, ignore_errors=True)
        raise

    return {"ok": True, "key": key, "enabled": enabled}


@router.put("/topics/enabled")
def batch_update_topics_enabled(
    body: TopicBatchEnabledRequest,
    user_id: str = Depends(get_current_user),
):
    """Enable or disable training participation for all or selected topics."""
    if body.keys is not None and not body.keys:
        return {"ok": True, "topics": load_topics(user_id)}
    target_keys = set(body.keys) if body.keys is not None else None
    with topics_transaction(user_id) as topics:
        for key, info in topics.items():
            if target_keys is not None and key not in target_keys:
                continue
            if isinstance(info, dict):
                info["enabled"] = body.enabled
        snapshot = {
            k: ({**v, "enabled": is_topic_enabled(v)} if isinstance(v, dict) else v)
            for k, v in topics.items()
        }
    return {"ok": True, "topics": snapshot}


@router.patch("/topics/{key}")
def update_topic(
    key: str,
    body: TopicUpdateRequest,
    user_id: str = Depends(get_current_user),
):
    """Update a topic's training participation flag or display metadata."""
    name_changed = False
    with topics_transaction(user_id) as topics:
        if key not in topics or not isinstance(topics[key], dict):
            raise HTTPException(404, f"Topic '{key}' not found")
        info = topics[key]
        if body.name is not None:
            name = body.name.strip()
            if not name:
                raise HTTPException(400, "name cannot be empty")
            if info.get("name") != name:
                info["name"] = name
                name_changed = True
        if body.icon is not None:
            icon = body.icon.strip()
            if info.get("icon") != icon:
                info["icon"] = icon
        if body.enabled is not None:
            if is_topic_enabled(info) != body.enabled:
                info["enabled"] = body.enabled
        updated = {**info, "enabled": is_topic_enabled(info)}
    if name_changed:
        _touch_context_revision(key, user_id)
    return {"ok": True, "key": key, "topic": updated}


@router.delete("/topics/{key}")
def delete_topic(key: str, user_id: str = Depends(get_current_user)):
    # Shared-seed users: only the tenant overlay is moved/removed; the shared
    # read-only seed under data/knowledge is never resolved here.
    knowledge_root = _tenant_knowledge_root(user_id).resolve()
    tombstone = knowledge_root / f".topic-delete-{uuid.uuid4().hex}"
    topic_dir = None
    dir_name: str | None = None
    orig_tombstone: Path | None = None
    staged_tombstone: Path | None = None
    moved = False
    deleted_display_name: str | None = None
    with index_mutation_lock(key, user_id):
        try:
            with topics_transaction(user_id) as topics:
                if key not in topics:
                    raise HTTPException(404, f"Topic '{key}' not found")
                topic_info = topics[key]
                deleted_display_name = (
                    str(topic_info.get("name") or key).strip() or key
                    if isinstance(topic_info, dict)
                    else key
                )
                dir_name = topic_info["dir"]
                topic_dir = (knowledge_root / dir_name).resolve()
                if topic_dir == knowledge_root or knowledge_root not in topic_dir.parents:
                    raise HTTPException(400, "Invalid topic directory")
                if topic_dir.exists():
                    os.replace(topic_dir, tombstone)
                    moved = True
                candidate_tombstone = _tombstone_path(user_id, dir_name)
                if candidate_tombstone.exists() or candidate_tombstone.is_symlink():
                    orig_tombstone = candidate_tombstone
                    staged_tombstone = candidate_tombstone.with_name(
                        f".{dir_name}.json.delete-{uuid.uuid4().hex}"
                    )
                    os.replace(orig_tombstone, staged_tombstone)
                # Drop persisted state while the source can still be restored
                # if invalidation or topics.json persistence fails.
                invalidate_topic_index(key, user_id, strict=True, keep_revision=False)
                delete_topic_cards(user_id=user_id, topic=key)
                conn = get_db()
                if conn.in_transaction:
                    conn.rollback()
                with conn:
                    for table in ("pending_index_rebuilds", "question_embeddings"):
                        has_tbl = conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                            (table,),
                        ).fetchone()
                        if has_tbl:
                            conn.execute(
                                f'DELETE FROM "{table}" WHERE user_id = ? AND topic = ?',
                                (user_id, key),
                            )
                with profile_transaction(user_id, include_history=False) as prof:
                    archived = prof.setdefault("archived_topic_names", {})
                    if not isinstance(archived, dict):
                        archived = {}
                        prof["archived_topic_names"] = archived
                    archived[key] = deleted_display_name
                del topics[key]
        except Exception:
            if (
                moved
                and topic_dir is not None
                and tombstone.exists()
                and not topic_dir.exists()
            ):
                os.replace(tombstone, topic_dir)
            if (
                staged_tombstone is not None
                and orig_tombstone is not None
                and staged_tombstone.exists()
                and not orig_tombstone.exists()
            ):
                os.replace(staged_tombstone, orig_tombstone)
            raise

    if staged_tombstone is not None:
        try:
            if staged_tombstone.exists() or staged_tombstone.is_symlink():
                staged_tombstone.unlink()
        except OSError as exc:
            logger.warning("Unable to remove staged tombstone file %s: %s", staged_tombstone, exc)
    if dir_name is not None:
        clear_topic_tombstones(user_id, dir_name)

    high_freq_file = settings.user_high_freq_path(user_id) / f"{key}.md"
    for target in (high_freq_file, file_mutation_lock_path(high_freq_file)):
        try:
            if target.exists() or target.is_symlink():
                target.unlink()
        except OSError as exc:
            logger.warning("Unable to remove deleted topic high_freq artifact %s: %s", target, exc)

    if tombstone.exists():
        try:
            shutil.rmtree(tombstone)
        except OSError as exc:
            logger.warning("Unable to remove deleted topic staging dir %s: %s", tombstone, exc)
    return {"ok": True}


# ── Profile ──

class WeakPointReview(BaseModel):
    disputed: bool = Field(strict=True)
    note: str = Field(default="", max_length=2000)
    expected_point: str = Field(min_length=1, max_length=100_000)


class TopicMemoryReview(BaseModel):
    status: Literal["accepted", "disputed"]
    note: str = Field(default="", max_length=2000)
    expected_claim: str = Field(min_length=1, max_length=240)


class ActivitySample(BaseModel):
    phase: str = Field(pattern="^(training|review)$")
    bucket: int = Field(strict=True, ge=0)
    active_ms: int = Field(strict=True, ge=0, le=15000)


class ReflectionInput(BaseModel):
    note: str = Field(default="", max_length=4000)
    acknowledged: bool = Field(strict=True)


@router.get("/learning/summary")
def learning_summary(user_id: str = Depends(get_current_user)):
    from backend.storage.learning_activity import summary
    return summary(user_id)


@router.get("/interview/session/{session_id}/learning")
def learning_detail(session_id: str, user_id: str = Depends(get_current_user)):
    from backend.storage.learning_activity import session_activity
    try:
        return session_activity(session_id, user_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/interview/session/{session_id}/activity")
def activity_sample(session_id: str, body: ActivitySample, user_id: str = Depends(get_current_user)):
    from backend.storage.learning_activity import record_activity
    try:
        record_activity(session_id, user_id, body.phase, body.bucket, body.active_ms)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True}


@router.put("/interview/session/{session_id}/reflection")
def reflection(session_id: str, body: ReflectionInput, user_id: str = Depends(get_current_user)):
    from backend.storage.learning_activity import save_reflection
    try:
        return save_reflection(session_id, user_id, body.note, body.acknowledged)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/profile/weak-points/{point_id}/review")
def review_weak_point(point_id: str, body: WeakPointReview, user_id: str = Depends(get_current_user)):
    from backend.memory_evidence import review_point
    try:
        return review_point(user_id, point_id, disputed=body.disputed, note=body.note, expected_point=body.expected_point)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/profile/topic-memories/{topic}/{memory_id}/review")
def review_topic_memory_route(
    topic: str,
    memory_id: str,
    body: TopicMemoryReview,
    user_id: str = Depends(get_current_user),
):
    from backend.memory_dreaming import review_topic_memory
    try:
        return review_topic_memory(
            user_id,
            topic,
            memory_id,
            status=body.status,
            note=body.note,
            expected_claim=body.expected_claim,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

@router.get("/profile")
def get_user_profile(user_id: str = Depends(get_current_user)):
    profile = get_profile(user_id)
    if not profile:
        return profile
    # Profile stores topic *keys* (e.g. the hash key of a manually-created topic).
    # Attach a key→display-name map so the frontend renders 「大厂题库」 instead of
    # `cb8f7fc8`. Shallow-copied into the response so the stored profile isn't mutated.
    names = _resolve_topic_names(user_id, profile)
    return {**profile, "topic_names": names}


@router.get("/profile/export")
def export_user_profile(user_id: str = Depends(get_current_user)):
    from datetime import datetime as _dt
    profile = get_profile(user_id)
    if not profile:
        return {"markdown": "# SparkOffer 学习画像\n\n暂无训练数据。", "filename": "profile.md"}

    # key→display-name：画像里存的是 topic key，导出时映射成可读名称。
    names = _resolve_topic_names(user_id, profile)

    lines = [
        "# SparkOffer 学习画像",
        f"导出时间: {_dt.now().strftime('%Y-%m-%d %H:%M')}",
        "",
    ]

    stats = profile.get("stats", {})
    raw_overall_avg = stats.get("avg_score")
    lines.append("## 训练统计")
    lines.append(f"- 总训练次数: {stats.get('total_sessions', 0)}")
    lines.append(f"- 简历面试: {stats.get('resume_sessions', 0)} 次")
    lines.append(f"- 专项训练: {stats.get('drill_sessions', 0)} 次")
    lines.append(f"- JD 备面: {stats.get('job_prep_sessions', 0)} 次")
    lines.append(f"- 综合均分: {raw_overall_avg if raw_overall_avg is not None else '-'}")
    lines.append("")

    mastery = profile.get("topic_mastery", {})
    if mastery:
        lines.append("## 领域掌握度")
        lines.append("| 领域 | 分数 | 等级 |")
        lines.append("|------|------|------|")
        for topic_name, data in sorted(mastery.items(), key=lambda x: x[1].get("score", 0), reverse=True):
            lines.append(f"| {names.get(topic_name, topic_name)} | {data.get('score', 0)} | L{data.get('level', '?')} |")
        lines.append("")

    weak = profile.get("weak_points", [])
    if weak:
        from backend.memory_evidence import active_weak_point
        active = [w for w in weak if active_weak_point(w)]
        disputed = [w for w in weak if w.get("review_status") == "disputed"]
        improved = [w for w in weak if w.get("improved")]
        if active:
            lines.append("## 当前薄弱点")
            for w in active:
                point = w.get("point", str(w)) if isinstance(w, dict) else str(w)
                topic_key = w.get("topic", "") if isinstance(w, dict) else ""
                topic_tag = f" ({names.get(topic_key, topic_key)})" if topic_key else ""
                lines.append(f"- {point}{topic_tag}")
            lines.append("")
        if improved:
            lines.append("## 已改善的薄弱点")
            for w in improved:
                point = w.get("point", str(w)) if isinstance(w, dict) else str(w)
                lines.append(f"- ~~{point}~~")
            lines.append("")
        if disputed:
            lines.append("## 用户标记不准确的历史判断")
            for w in disputed:
                lines.append(f"- {w['point']}（已暂停训练建议，原始评分保留）")
            lines.append("")

    strong = profile.get("strong_points", [])
    if strong:
        lines.append("## 强项")
        for s in strong:
            point = s.get("point", str(s)) if isinstance(s, dict) else str(s)
            lines.append(f"- {point}")
        lines.append("")

    comm = profile.get("communication", {})
    if comm.get("style") or comm.get("habits") or comm.get("suggestions"):
        lines.append("## 沟通与表达")
        if comm.get("style"):
            lines.append(f"**风格:** {comm['style']}")
        if comm.get("habits"):
            lines.append(f"**习惯:** {', '.join(comm['habits'])}")
        if comm.get("suggestions"):
            lines.append(f"**建议:** {', '.join(comm['suggestions'])}")
        lines.append("")

    tp = profile.get("thinking_patterns", {})
    if tp.get("strengths") or tp.get("gaps"):
        lines.append("## 思维模式")
        if tp.get("strengths"):
            lines.append("**优势:**")
            for s in tp["strengths"]:
                lines.append(f"- {s}")
        if tp.get("gaps"):
            lines.append("**待提升:**")
            for g in tp["gaps"]:
                lines.append(f"- {g}")
        lines.append("")

    history = stats.get("score_history", [])
    if history:
        mode_labels = {
            "resume": "简历面试",
            "topic_drill": "专项训练",
            "jd_prep": "JD 备面",
            "job_prep": "JD 备面",
        }
        lines.append("## 得分历史")
        lines.append("| 日期 | 模式 | 领域 | 得分 |")
        lines.append("|------|------|------|------|")
        for h in history[-20:]:
            topic_key = h.get("topic") or "-"
            topic_label = "-" if topic_key == "-" else names.get(topic_key, topic_key)
            raw_mode = h.get("mode") or "-"
            mode_label = mode_labels.get(raw_mode, raw_mode)
            raw_avg = h.get("avg_score")
            avg_label = raw_avg if raw_avg is not None else "-"
            lines.append(f"| {(h.get('date') or '?')[:10]} | {mode_label} | {topic_label} | {avg_label} |")
        lines.append("")

    return {"markdown": "\n".join(lines), "filename": f"sparkoffer-profile-{_dt.now().strftime('%Y%m%d')}.md"}


@router.get("/profile/due-reviews")
def get_due_reviews_endpoint(topic: str = None, user_id: str = Depends(get_current_user)):
    from backend.spaced_repetition import get_due_reviews as _get_due
    due = _get_due(user_id, topic)
    if topic is None:
        enabled_keys = set(filter_enabled_topics(load_topics(user_id)))
        due = [wp for wp in due if wp.get("topic") in enabled_keys]
    return due


@router.get("/interview/session/{session_id}/comparison")
def practice_comparison(session_id: str, user_id: str = Depends(get_current_user)):
    from backend.practice import comparison
    try:
        return comparison(session_id, user_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/profile/topic/{topic}/history")
def get_topic_history(topic: str, user_id: str = Depends(get_current_user)):
    return list_sessions_by_topic(topic, user_id=user_id)


@router.post("/profile/topic/{topic}/retrospective")
def generate_retrospective(topic: str, user_id: str = Depends(get_current_user)):
    import re
    from backend.prompts._common import escape_xml_tags
    from backend.prompts.interviewer import (
        TOPIC_RETROSPECTIVE_SYSTEM,
        TOPIC_RETROSPECTIVE_USER,
    )
    from backend.utils.request_context import set_stage
    from langchain_core.messages import SystemMessage, HumanMessage

    sessions = list_sessions_by_topic(topic, user_id=user_id)
    if not sessions:
        raise HTTPException(400, "该领域暂无训练记录")

    profile = _load_profile(user_id)
    topic_display = _resolve_topic_names(user_id, profile)
    raw_topic_name = topic_display.get(topic, topic)
    topic_name = re.sub(r"[\r\n]+", " ", str(raw_topic_name or topic)).strip()[:120] or "未知领域"
    mastery = profile.get("topic_mastery", {}).get(topic, {})

    # Short-circuit if the cached retrospective is already up-to-date (no newer sessions).
    retrospective_at = mastery.get("retrospective_at")
    if retrospective_at:
        def _parse_utc_dt(value: str | None) -> datetime | None:
            if not value:
                return None
            try:
                dt = datetime.fromisoformat(value)
            except ValueError:
                return None
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)

        retrospective_dt = _parse_utc_dt(retrospective_at)
        session_update_times = [
            dt for dt in (_parse_utc_dt(s.get("updated_at") or s.get("created_at")) for s in sessions)
            if dt is not None
        ]
        newest_session_at = max(session_update_times, default=None)
        if retrospective_dt and newest_session_at and newest_session_at <= retrospective_dt:
            # No new data since last retrospective: return cached result immediately.
            from backend.utils.sse_helpers import streaming_response, sse_event
            cached_retrospective = mastery.get("retrospective", "")
            async def _cached():
                yield sse_event({"type": "complete", "data": {
                    "topic": topic, "topic_name": topic_name,
                    "retrospective": cached_retrospective, "session_count": len(sessions),
                }})
                yield sse_event({"type": "done"})
            return streaming_response(_cached())

    history_lines = []
    for s in sessions:
        date = s["created_at"][:10]
        scores = s.get("scores", [])
        valid_scores = [sc for sc in scores if isinstance(sc.get("score"), (int, float))]
        avg = round(sum(sc["score"] for sc in valid_scores) / len(valid_scores), 1) if valid_scores else None

        review = s.get("review") or ""
        summary_part = review.split("## 逐题复盘")[0].strip()

        score_lines = []
        for sc in valid_scores:
            line = f"- Q{sc.get('question_id', '?')}: {sc['score']}/10"
            if sc.get("assessment"):
                line += f" — {sc['assessment']}"
            score_lines.append(line)

        total_questions = len(s.get("questions") or []) or 10
        history_lines.append(
            f"### {date} (答题 {len(valid_scores)}/{total_questions}, 平均 "
            f"{avg if avg is not None else '无'}/10)\n"
            f"{summary_part}\n"
            + ("\n".join(score_lines) + "\n" if score_lines else "")
        )

    mastery_score = mastery.get("score", mastery.get("level", 0) * 20)
    mastery_text = f"{mastery_score}/100 — {mastery.get('notes', '')}" if mastery_score > 0 else "暂无评估"

    user_prompt = TOPIC_RETROSPECTIVE_USER.format(
        topic_name=topic_name,
        mastery_info=escape_xml_tags(mastery_text, ("mastery", "history")),
        session_history=escape_xml_tags("\n".join(history_lines), ("mastery", "history")),
    )

    from backend.utils.sse_helpers import stream_llm_sse, streaming_response, sse_event

    lc_messages = [
        SystemMessage(content=TOPIC_RETROSPECTIVE_SYSTEM),
        HumanMessage(content=user_prompt),
    ]
    session_count = len(sessions)

    async def _gen():
        set_stage("profile:retrospective")
        try:
            retrospective = ""
            async for kind, value in stream_llm_sse(lc_messages, progress_prefix="正在生成回顾报告"):
                if kind == "sse":
                    yield value
                elif kind == "error":
                    return  # LLM failed — keep the previously cached retrospective
                else:
                    retrospective = value.strip()

            if not retrospective:
                yield sse_event({"type": "error", "message": "生成内容为空，请稍后重试。"})
                return

            # Re-read under the lock off the event loop: the pre-stream `profile`
            # snapshot is minutes old by now and saving it would clobber concurrent
            # updates; retrospective_at uses UTC to match SQLite session timestamps.
            def _save_retrospective() -> None:
                with profile_transaction(user_id, include_history=False) as fresh:
                    fresh.setdefault("topic_mastery", {}).setdefault(topic, {})["retrospective"] = retrospective
                    fresh["topic_mastery"][topic]["retrospective_at"] = datetime.now(timezone.utc).isoformat()

            await asyncio.to_thread(_save_retrospective)

            yield sse_event({"type": "complete", "data": {
                "topic": topic, "topic_name": topic_name,
                "retrospective": retrospective, "session_count": session_count,
            }})
            yield sse_event({"type": "done"})
        finally:
            set_stage("")

    return streaming_response(_gen())


# ── History ──

@router.get("/interview/review/{session_id}")
def get_review(session_id: str, user_id: str = Depends(get_current_user)):
    session = get_session(session_id, user_id=user_id)
    if not session:
        raise HTTPException(404, "Session not found.")
    if not session.get("review"):
        raise HTTPException(400, "Interview not yet reviewed.")
    key = session.get("topic")
    if key:
        names = _resolve_topic_names(user_id)
        session = {**session, "topic_name": names.get(key, key)}
    return session


@router.get("/interview/history")
def get_history(
    limit: int = Query(default=20, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    mode: str | None = Query(default=None, max_length=100),
    topic: str | None = Query(default=None, max_length=200),
    status: str = Query(default="completed", pattern="^(completed|in_progress|all)$"),
    user_id: str = Depends(get_current_user),
):
    result = list_sessions(
        user_id=user_id, limit=limit, offset=offset,
        mode=mode, topic=topic, status=status,
    )
    # Sessions persist the topic *key* — a hash like `cb8f7fc8` for a manually
    # created module. Attach the display name so 时光机 renders 「大厂题库」 instead
    # of the hash. Mirrors get_user_profile()'s topic_names handling; `topic`
    # stays the key for any key-based consumer.
    names = _resolve_topic_names(user_id)
    for item in result.get("items", []):
        key = item.get("topic")
        if key:
            item["topic_name"] = names.get(key, key)
    return result


@router.get("/interview/session/{session_id}")
async def get_interview_session(session_id: str, user_id: str = Depends(get_current_user)):
    """Full session state for resuming an in-progress drill / job_prep / resume."""
    session = await asyncio.to_thread(get_session, session_id, user_id=user_id)
    if not session:
        raise HTTPException(404, "Session not found.")
    raw_meta = session.get("meta")
    if (
        session.get("mode") == "resume"
        and isinstance(raw_meta, dict)
        and raw_meta.get("initialization_status") == "pending"
    ):
        raise HTTPException(status_code=404, detail="Session not found.")
    session = dict(session)
    topic_key = session.get("topic")
    if topic_key:
        names = await asyncio.to_thread(_resolve_topic_names, user_id)
        session["topic_name"] = names.get(topic_key, topic_key)
    mode = session.get("mode")
    # Completed sessions (review written) are read-only history: do NOT
    # re-populate live_store, or /interview/end could re-evaluate them and
    # overwrite the original review + double-count profile/SR stats.
    if session.get("review"):
        if mode == "resume":
            session["progress"] = _format_resume_progress(None, reviewed=True)
        return session
    # Re-populate live_store if the backend has been restarted since session start
    from backend.live_store import drill_sessions, job_prep_sessions, save_live
    if mode == "resume":
        meta = session.get("meta", {}) or {}
        if "resume_phase" in meta and "resume_is_finished" in meta:
            raw_phase = getattr(meta.get("resume_phase"), "value", meta.get("resume_phase"))
            is_done = bool(meta.get("resume_is_finished"))
            session["resume_state"] = {
                "phase": raw_phase,
                "is_finished": is_done,
            }
            session["progress"] = _format_resume_progress(raw_phase, is_finished=is_done)
        else:
            try:
                from backend.graphs.resume_interview import compile_resume_interview

                def _load_resume_state():
                    graph = compile_resume_interview(user_id)
                    snapshot = graph.get_state({
                        "configurable": {"thread_id": session_id},
                    })
                    values = getattr(snapshot, "values", None) or {}
                    if not values.get("messages") and values.get("phase") is None:
                        # The sessions row survived but its checkpoint is gone
                        # (deleted checkpoints.db / cleaned thread). Chatting
                        # against an empty checkpoint would re-run init from
                        # START — surface it as unrecoverable instead.
                        return {
                            "phase": None,
                            "is_finished": False,
                            "recoverable": False,
                        }
                    raw_phase = getattr(values.get("phase"), "value", values.get("phase"))
                    is_done = bool(values.get("is_finished"))
                    return {
                        "phase": raw_phase,
                        "is_finished": is_done,
                        "recoverable": True,
                    }

                resume_state = await asyncio.to_thread(_load_resume_state)
                session["resume_state"] = resume_state
                session["progress"] = _format_resume_progress(
                    resume_state.get("phase"),
                    is_finished=bool(resume_state.get("is_finished")),
                )
            except Exception as exc:
                logger.warning(
                    "Could not restore resume graph state for %s: %s",
                    session_id,
                    exc,
                )
                raise HTTPException(
                    503,
                    "Resume interview state is temporarily unavailable.",
                ) from exc
    if mode == "topic_drill" and session_id not in drill_sessions:
        save_live(drill_sessions, session_id, "drill", user_id, {
            "topic": session.get("topic"),
            "questions": session.get("questions", []),
            "user_id": user_id,
        })
    elif mode == "jd_prep" and session_id not in job_prep_sessions:
        meta = session.get("meta", {}) or {}
        save_live(job_prep_sessions, session_id, "job_prep", user_id, {
            "questions": session.get("questions", []),
            "preview": meta.get("preview", {}),
            "meta": meta,
            "user_id": user_id,
        })
    return session


@router.post("/interview/session/{session_id}/progress")
async def save_session_progress(
    session_id: str, body: DrillProgressRequest,
    user_id: str = Depends(get_current_user),
):
    """Persist mid-drill progress (current_index, partial_answers, hints) to meta.progress."""
    import asyncio
    ok = await asyncio.to_thread(
        save_drill_progress,
        session_id,
        body.current_index,
        body.partial_answers,
        body.hints,
        user_id=user_id,
    )
    if not ok:
        raise HTTPException(404, "Session not found.")
    return {"ok": True}


@router.delete("/interview/session/{session_id}")
def delete_session_endpoint(session_id: str, user_id: str = Depends(get_current_user)):
    deleted = delete_session(session_id, user_id=user_id)
    if not deleted:
        raise HTTPException(404, "Session not found.")
    # Evict any in-memory live copy so the deleted session can't be continued
    # from the process cache (the SQLite live_sessions row is already gone).
    from backend.live_store import algorithm_sessions, drill_sessions, graphs, job_prep_sessions
    for store in (graphs, drill_sessions, job_prep_sessions, algorithm_sessions):
        store.pop(session_id, None)
    return {"ok": True}


@router.get("/interview/topics")
def get_interview_topics(user_id: str = Depends(get_current_user)):
    # Return {key, name} so the 时光机 filter shows 「大厂题库」 while still filtering
    # by the stored topic key (a hash for manually-created modules).
    keys = list_distinct_topics(user_id=user_id)
    names = _resolve_topic_names(user_id)
    return [{"key": k, "name": names.get(k, k)} for k in keys]
