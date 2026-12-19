"""个性化记忆系统 — 跨面试用户画像。

设计哲学：
- 文件即真相（OpenClaw）：profile.json 可人工编辑
- 两阶段提取（Mem0）：Extract → Update，不无脑追加
- 向量召回（embedding）：语义搜索历史洞察
"""
import asyncio
import copy
import hashlib
import json
import logging
import math
import re
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from langchain_core.messages import SystemMessage, HumanMessage

from backend.config import settings
from backend.llm_provider import get_langchain_llm
from backend.memory_evidence import ensure_identities, active_weak_point, snapshot_points as snapshot_evidence_points, record_observations
from backend.utils.files import (
    atomic_write_text,
    exclusive_file_lock,
    file_mutation_lock_path,
)
from backend.storage.profile_history_archive import (
    DISPUTED_OBSERVATIONS,
    archive_profile_history,
    compact_profile_history,
    has_uncompacted_history,
    load_profile_history,
    merge_profile_history,
    publish_profile_history_batch,
)

logger = logging.getLogger("uvicorn")

# Per-user file locks to prevent concurrent read-modify-write races on profile.json
_profile_locks: dict[str, threading.Lock] = {}
_profile_locks_lock = threading.Lock()

# Operation records live in the profile so a session retry can fence a
# side-effect even after the session-level marker write was interrupted.
# Keep the map bounded: it is a recovery journal, not an unbounded audit log.
_PROFILE_OPERATIONS_KEY = "_applied_operations"
_PROFILE_OPERATIONS_LIMIT = 512
_PROFILE_OPERATION_PRUNE_GRACE = timedelta(days=1)
_PROFILE_HISTORY_BATCH_KEY = "_profile_history_batch"


def _get_profile_lock(user_id: str) -> threading.Lock:
    """Get or create a per-user lock for profile file operations."""
    with _profile_locks_lock:
        if user_id not in _profile_locks:
            _profile_locks[user_id] = threading.Lock()
        return _profile_locks[user_id]

# ── Profile Schema ──

DEFAULT_PROFILE = {
    "name": "",
    "target_role": "通用 Agent 工程师（Python 或 Java 后端方向）",
    "updated_at": "",

    # 技术掌握度 (topic → {level: 1-5, notes: str})
    "topic_mastery": {},

    # 薄弱点 (list of {point, topic, first_seen, last_seen, times_seen, improved})
    "weak_points": [],

    # 强项 (list of {point, topic, first_seen})
    "strong_points": [],

    # 表达与沟通特征
    "communication": {
        "style": "",        # e.g. "回答偏短，缺少具体例子"
        "habits": [],       # e.g. ["紧张时语速加快", "喜欢用类比解释"]
        "suggestions": [],  # e.g. ["多用 STAR 法描述项目"]
    },

    # 答题思维模式
    "thinking_patterns": {
        "strengths": [],    # e.g. ["能用类比解释抽象概念", "项目描述有数据支撑"]
        "gaps": [],         # e.g. ["对比类问题缺乏结构", "被追问 why 时容易卡住"]
    },

    # 用户偏好（助手交互风格）
    "preferences": {
        "response_style": "",       # "简洁" / "详细" / ""
        "preferred_difficulty": "",  # "简单" / "中等" / "困难" / ""
        "focus_topics": [],         # 用户主动要求关注的主题
        "interview_pace": "",       # "快" / "慢" / ""
        "feedback_style": "",       # "直接" / "鼓励型" / ""
        "custom_notes": [],         # 自由格式的用户偏好备注
    },

    # 面试统计
    "stats": {
        "total_sessions": 0,
        "resume_sessions": 0,
        "drill_sessions": 0,
        "job_prep_sessions": 0,
        "avg_score": None,
        "score_history": [],  # [{date, mode, topic, avg_score}]
    },
}

from backend.prompts._common import escape_xml_tags
from backend.prompts.memory import EXTRACT_PROMPT  # noqa: E402  (提取 prompt 已集中到 prompts/)
from backend.utils.sse_helpers import chunk_text  # noqa: E402


# ── Per-user path helpers ──

def _profile_path(user_id: str) -> Path:
    return settings.user_profile_dir(user_id) / "profile.json"


def _insights_dir(user_id: str) -> Path:
    return settings.user_profile_dir(user_id) / "insights"


def _load_profile_unlocked(user_id: str) -> dict:
    path = _profile_path(user_id)
    if path.exists():
        profile = json.loads(path.read_text(encoding="utf-8"))
        ensure_identities(profile, user_id)
        return profile
    # deepcopy, not .copy(): a shallow copy shares DEFAULT_PROFILE's nested
    # lists/dicts (weak_points, strong_points, topic_mastery, ...). Mutating a
    # new user's profile would then leak into the global default and bleed
    # into the next new user's "empty" profile.
    return copy.deepcopy(DEFAULT_PROFILE)


def _load_profile_with_history_unlocked(user_id: str) -> dict:
    """Load the JSON projection plus every archived weak-point history row.

    The current JSON arrays are merged by event identity and exact payload, so
    hand-edited/new projection entries remain visible until the next durable
    archive write. The archived copy is never allowed to erase a JSON addition.
    """
    profile = _load_profile_unlocked(user_id)
    batch_id = profile.get(_PROFILE_HISTORY_BATCH_KEY)
    archived = load_profile_history(user_id, published_batch_id=batch_id)
    # A token in the atomically replaced profile is proof that the batch was
    # published even if the process died before its finalize update.
    if batch_id:
        publish_profile_history_batch(user_id, batch_id)
    return merge_profile_history(profile, archived)


def _load_profile(user_id: str) -> dict:
    """Load user profile with file lock protection.

    NOTE: this only protects the single read. Any read-modify-write sequence
    must go through profile_transaction() instead — load + mutate + save with
    separate lock acquisitions loses concurrent updates (last writer wins).
    """
    lock = _get_profile_lock(user_id)
    with lock:
        return _load_profile_unlocked(user_id)


def _load_profile_with_history(user_id: str) -> dict:
    """Read the complete evidence view for alias/idempotency consumers."""
    # Keep the JSON generation stable while selecting its archive view. A plain
    # atomic file read followed by a DB read could straddle a concurrent writer
    # and pair an old JSON projection with rows published by a newer generation.
    lock = _get_profile_lock(user_id)
    with lock, exclusive_file_lock(file_mutation_lock_path(_profile_path(user_id))):
        return _load_profile_with_history_unlocked(user_id)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _review_today_iso() -> str:
    """Calendar study/review date (YYYY-MM-DD) in APP_TIMEZONE."""
    from backend.spaced_repetition import review_today_iso
    return review_today_iso()


_NON_TOPIC_PLACEHOLDERS = frozenset({
    "综合", "通用", "无", "未知", "其他领域",
    "general", "none", "null", "unknown", "n/a",
    "jd_prep", "jd 备面", "岗位定向", "简历面试", "resume",
    "当前训练领域 key", "当前训练领域", "当前领域", "相关领域", "所属领域",
})


def _load_topic_catalog(user_id: str | None) -> tuple[dict, bool]:
    """Return (topics_map, catalog_configured) for canonicalizing point topics."""
    if not user_id:
        return {}, False
    try:
        from backend.indexer import load_topics
        topics_map = load_topics(user_id)
    except Exception:
        topics_map = {}
    if not isinstance(topics_map, dict):
        topics_map = {}
    catalog_configured = bool(topics_map)
    if not catalog_configured:
        try:
            catalog_configured = settings.user_topics_path(user_id).exists()
        except Exception:
            catalog_configured = False
    return topics_map, catalog_configured


def _canonicalize_point_topic(
    raw_topic: object,
    user_id: str | None = None,
    *,
    topics_map: dict | None = None,
    catalog_configured: bool | None = None,
) -> str:
    """Map raw LLM/caller topic labels onto canonical topic keys or '' (general).

    Prevents non-catalog strings (e.g. JD position titles like '字节跳动 Agent 工程师'
    or unmatched lowercase names) from becoming un-graduatable drill weak points.
    """
    raw = _clean_text(raw_topic)
    if not raw:
        return ""
    folded = raw.casefold()
    if folded in _NON_TOPIC_PLACEHOLDERS:
        return ""

    if topics_map is None and user_id:
        topics_map, catalog_configured = _load_topic_catalog(user_id)
    elif catalog_configured is None:
        catalog_configured = bool(topics_map)

    if topics_map:
        if raw in topics_map:
            return raw
        for key in topics_map:
            if isinstance(key, str) and key.casefold() == folded:
                return key
        for key, info in topics_map.items():
            if isinstance(info, dict) and _clean_text(info.get("name")).casefold() == folded:
                return key
        return ""

    if catalog_configured:
        return ""

    # Synthetic unit-test user with no topics.json on disk: preserve clean topic
    # slugs ('redis', 'sql', 'python', 'other') while rejecting free-form job titles.
    if len(raw) > 40 or any(ch.isspace() for ch in raw) or any(tok in raw for tok in ("工程师", "开发", "专家", "实习")):
        return ""
    return raw


def _parse_utc_iso(value: object) -> datetime:
    if not isinstance(value, str):
        raise TypeError("expected ISO timestamp string")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _save_profile_unlocked(profile: dict, user_id: str):
    ensure_identities(profile, user_id)
    path = _profile_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    profile["updated_at"] = _utc_now_iso()
    # Finalize the batch attested by the current JSON before replacing its
    # token. Then stage a fresh durable archive batch, write its token together
    # with the compact projection, and finally mark it published. If JSON
    # replacement fails, staged rows are hidden; if finalize fails after the
    # replace, the new token makes them readable on the next load.
    previous_batch = profile.get(_PROFILE_HISTORY_BATCH_KEY)
    if previous_batch:
        publish_profile_history_batch(user_id, previous_batch)
    batch_id = archive_profile_history(
        user_id, profile, previous_batch_id=previous_batch,
    )
    if batch_id:
        profile[_PROFILE_HISTORY_BATCH_KEY] = batch_id
    else:
        profile.pop(_PROFILE_HISTORY_BATCH_KEY, None)
    compact = compact_profile_history(profile)
    data = json.dumps(compact, ensure_ascii=False, indent=2)

    atomic_write_text(path, data)
    if batch_id and batch_id != previous_batch:
        publish_profile_history_batch(user_id, batch_id)


def _save_profile(profile: dict, user_id: str):
    """Save user profile atomically with file lock protection.

    Uses write-to-temp-then-rename pattern to prevent corruption
    if the process crashes mid-write. See _load_profile's note: prefer
    profile_transaction() for read-modify-write sequences.
    """
    lock = _get_profile_lock(user_id)
    with lock:
        with exclusive_file_lock(file_mutation_lock_path(_profile_path(user_id))):
            batch_id = profile.get(_PROFILE_HISTORY_BATCH_KEY)
            archived = load_profile_history(user_id, published_batch_id=batch_id)
            if batch_id:
                publish_profile_history_batch(user_id, batch_id)
            full = merge_profile_history(profile, archived)
            _save_profile_unlocked(full, user_id)


class ProfileTransactionAbort(Exception):
    """Raise inside a profile_transaction block to exit without saving."""


@contextmanager
def profile_transaction(user_id: str, *, include_history: bool = True):
    """Hold the per-user lock across an entire read-modify-write.

    Yields the freshly loaded profile and saves it on normal exit, so two
    concurrent updaters can't both load v0 and overwrite each other's writes.
    The body must be synchronous and fast (no awaits, no LLM/embedding calls)
    — resolve anything slow against a snapshot BEFORE entering, then re-apply
    to the fresh profile inside.

    When ``include_history=False`` (used by lightweight counter-only updates
    that do not read or mutate weak-point history), skips SQLite archive loads
    and staging unless the hot JSON contains uncompacted overflow rows.
    """
    lock = _get_profile_lock(user_id)
    with lock:
        path = _profile_path(user_id)
        with exclusive_file_lock(file_mutation_lock_path(path)):
            if not include_history:
                hot_profile = _load_profile_unlocked(user_id)
                if not has_uncompacted_history(hot_profile):
                    try:
                        yield hot_profile
                    except ProfileTransactionAbort:
                        return
                    if not has_uncompacted_history(hot_profile):
                        ensure_identities(hot_profile, user_id)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        hot_profile["updated_at"] = _utc_now_iso()
                        atomic_write_text(
                            path, json.dumps(hot_profile, ensure_ascii=False, indent=2),
                        )
                        return
            profile = _load_profile_with_history_unlocked(user_id)
            try:
                yield profile
            except ProfileTransactionAbort:
                return
            _save_profile_unlocked(profile, user_id)


def _get_applied_operation(profile: dict, operation_id: str | None) -> dict | None:
    """Return one durable operation record, if it has already been applied."""
    if not operation_id:
        return None
    operations = profile.get(_PROFILE_OPERATIONS_KEY)
    if not isinstance(operations, dict):
        return None
    record = operations.get(operation_id)
    return record if isinstance(record, dict) else None


def _record_applied_operation(
    profile: dict,
    operation_id: str | None,
    *,
    result: dict | None = None,
) -> None:
    """Record a completed operation while the profile transaction is locked."""
    if not operation_id:
        return
    operations = profile.setdefault(_PROFILE_OPERATIONS_KEY, {})
    if not isinstance(operations, dict):
        operations = {}
        profile[_PROFILE_OPERATIONS_KEY] = operations
    # Re-inserting moves a retried record to the newest end of the bounded map.
    operations.pop(operation_id, None)
    record = {"applied_at": _utc_now_iso()}
    if result is not None:
        record["result"] = copy.deepcopy(result)
    operations[operation_id] = record
    _prune_confirmed_operations(operations)


def _prune_confirmed_operations(operations: dict) -> None:
    """Bound old confirmed records without ever evicting recovery markers."""
    if len(operations) <= _PROFILE_OPERATIONS_LIMIT:
        return
    cutoff = _utc_now() - _PROFILE_OPERATION_PRUNE_GRACE
    for operation_id, record in list(operations.items()):
        if len(operations) <= _PROFILE_OPERATIONS_LIMIT:
            break
        if not isinstance(record, dict):
            continue
        confirmed_at = record.get("confirmed_at")
        if not isinstance(confirmed_at, str):
            continue
        try:
            confirmed_time = _parse_utc_iso(confirmed_at)
        except (ValueError, TypeError):
            continue
        if confirmed_time <= cutoff:
            operations.pop(operation_id, None)


def confirm_profile_session_operations(user_id: str, session_id: str) -> int:
    """Mark target records GC-eligible only after the session is fully synced."""
    prefix = f"session-sync:{session_id}:"
    confirmed = 0
    now = _utc_now_iso()
    with profile_transaction(user_id) as profile:
        operations = profile.get(_PROFILE_OPERATIONS_KEY)
        if not isinstance(operations, dict):
            raise ProfileTransactionAbort
        for operation_id, record in operations.items():
            if operation_id.startswith(prefix) and isinstance(record, dict):
                if "confirmed_at" not in record:
                    record["confirmed_at"] = now
                    confirmed += 1
        before_prune = len(operations)
        _prune_confirmed_operations(operations)
        if not confirmed and len(operations) == before_prune:
            raise ProfileTransactionAbort
    return confirmed


def _profile_operation_result(user_id: str, operation_id: str | None) -> dict | None:
    """Read a stored operation result without exposing the journal publicly."""
    if not operation_id:
        return None
    record = _get_applied_operation(_load_profile(user_id), operation_id)
    if not record or "result" not in record:
        return None
    result = record.get("result")
    # A legacy malformed result still belongs to the journal winner. Treat it
    # as an empty extraction instead of falling back to a race loser's payload.
    return copy.deepcopy(result) if isinstance(result, dict) else {}


def _finite_number(value):
    """Return a JSON-safe finite number, or ``None`` for malformed input."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return value if math.isfinite(value) else None
        except OverflowError:
            return None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None
    return None


def _clamp(number: int | float, low: float, high: float) -> int | float:
    if number < low:
        return low
    if number > high:
        return high
    return number


def _clean_text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clean_string_list(value) -> list[str]:
    """Normalize a string list while retaining useful scalar LLM output."""
    values = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [item.strip() for item in values if isinstance(item, str) and item.strip()]


def _normalize_points(
    value,
    topic: str | None = None,
    *,
    user_id: str | None = None,
    topics_map: dict | None = None,
    catalog_configured: bool | None = None,
) -> list:
    """Keep valid point fields, canonicalize topics when catalog context is given,
    and discard malformed JSON elements."""
    if isinstance(value, (str, dict)):
        values = [value]
    elif isinstance(value, list):
        values = value
    else:
        return []

    canonicalize = user_id is not None or topics_map is not None
    if canonicalize and topics_map is None and user_id:
        topics_map, catalog_configured = _load_topic_catalog(user_id)

    fallback_topic = (
        _canonicalize_point_topic(
            topic, user_id, topics_map=topics_map, catalog_configured=catalog_configured,
        )
        if canonicalize
        else (_clean_text(topic) or "")
    )

    normalized = []
    for item in values:
        if isinstance(item, str):
            point = _clean_text(item)
            if point:
                normalized.append(point)
            continue
        if not isinstance(item, dict):
            continue
        point = _clean_text(item.get("point"))
        if not point:
            continue
        clean = copy.deepcopy(item)
        clean["point"] = point
        if "topic" in clean:
            clean_topic = _clean_text(clean.get("topic"))
            if clean_topic:
                if canonicalize:
                    resolved = _canonicalize_point_topic(
                        clean_topic,
                        user_id,
                        topics_map=topics_map,
                        catalog_configured=catalog_configured,
                    )
                    clean["topic"] = resolved if resolved else fallback_topic
                else:
                    clean["topic"] = clean_topic
            elif fallback_topic:
                clean["topic"] = fallback_topic
            elif topic and not canonicalize:
                clean["topic"] = topic
            else:
                clean.pop("topic", None)
        normalized.append(clean)
    return normalized


def _normalize_mastery(value) -> dict:
    if not isinstance(value, dict):
        return {}

    def clean_entry(entry):
        if not isinstance(entry, dict):
            return None
        clean = copy.deepcopy(entry)
        for key in ("score", "level"):
            if key in clean:
                number = _finite_number(clean[key])
                if number is None:
                    clean.pop(key, None)
                else:
                    clean[key] = _clamp(number, 0.0, 100.0) if key == "score" else number
        if "notes" in clean:
            notes = _clean_text(clean["notes"])
            if notes:
                clean["notes"] = notes
            else:
                clean.pop("notes", None)
        return clean

    # Backward-compatible single-topic shape: {score, notes}.
    if any(key in value for key in ("score", "level", "notes")):
        entry = clean_entry(value)
        return entry or {}

    result = {}
    for key, entry in value.items():
        if not isinstance(key, str) or not key.strip():
            continue
        clean = clean_entry(entry)
        if clean is not None:
            result[key] = clean
    return result


def _normalize_observations(value, *, fields: tuple[str, ...]) -> dict:
    if not isinstance(value, dict):
        return {}
    result = copy.deepcopy(value)
    for field in fields:
        if field not in result:
            continue
        if field.endswith("_update") or field == "style_update":
            text = _clean_text(result[field])
            if text:
                result[field] = text
            else:
                result.pop(field, None)
        else:
            result[field] = _clean_string_list(result[field])
    return result


def _normalize_dimension_scores(value) -> dict:
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, score in value.items():
        if not isinstance(key, str) or not key.strip():
            continue
        number = _finite_number(score)
        if number is not None:
            result[key] = _clamp(number, 0.0, 10.0)
    return result


def _normalize_extraction(value, topic: str | None = None) -> dict:
    """Sanitize extraction fields before profile markers or artifact writes."""
    source = value if isinstance(value, dict) else {}
    result = copy.deepcopy(source)
    if "session_summary" in source:
        result["session_summary"] = _clean_text(source.get("session_summary"))
    if "weak_points" in source:
        result["weak_points"] = _normalize_points(source.get("weak_points"), topic)
    if "strong_points" in source:
        result["strong_points"] = _normalize_points(source.get("strong_points"), topic)
    if "topic_mastery" in source:
        result["topic_mastery"] = _normalize_mastery(source.get("topic_mastery"))
    if "communication_observations" in source:
        result["communication_observations"] = _normalize_observations(
            source.get("communication_observations"),
            fields=("style_update", "new_habits", "new_suggestions"),
        )
    if "communication" in source:
        result["communication"] = _normalize_observations(
            source.get("communication"),
            fields=("style_update", "new_habits", "new_suggestions"),
        )
    if "thinking_patterns" in source:
        result["thinking_patterns"] = _normalize_observations(
            source.get("thinking_patterns"),
            fields=("new_strengths", "new_gaps"),
        )
    if "dimension_scores" in source:
        result["dimension_scores"] = _normalize_dimension_scores(source.get("dimension_scores"))
    if "avg_score" in source:
        avg = _finite_number(source.get("avg_score"))
        result["avg_score"] = _clamp(avg, 0.0, 10.0) if avg is not None else None
    return result


def _normalized_operation_result(
    value,
    *,
    topic: str | None,
    session_summary: str,
    weak_points: list,
    strong_points: list,
    topic_mastery: dict,
    communication: dict,
    thinking_patterns: dict | None,
    avg_score,
    dimension_scores: dict | None,
):
    """Normalize a cached extraction while preserving absent optional fields."""
    if value is None and not any((session_summary, weak_points, strong_points,
                                 topic_mastery, communication, thinking_patterns,
                                 avg_score is not None, dimension_scores)):
        return None
    source = value if isinstance(value, dict) else {}
    result = _normalize_extraction(source, topic)
    candidates = {
        "session_summary": session_summary,
        "weak_points": weak_points,
        "strong_points": strong_points,
        "topic_mastery": topic_mastery,
        "communication_observations": communication,
        "thinking_patterns": thinking_patterns or {},
        "avg_score": avg_score,
        "dimension_scores": dimension_scores or {},
    }
    for key, candidate in candidates.items():
        if key in source or candidate not in ("", [], {}, None):
            result[key] = copy.deepcopy(candidate)
    return result


def _point_text(point) -> str:
    if isinstance(point, str):
        return _clean_text(point)
    if isinstance(point, dict):
        return _clean_text(point.get("point"))
    return ""


def _point_topic(point, fallback: str | None = None) -> str:
    if isinstance(point, dict):
        topic = _clean_text(point.get("topic"))
        if topic:
            return topic
    return fallback or ""


def _operation_artifact_payload(
    user_id: str,
    operation_id: str | None,
    topic: str | None,
    *,
    fallback_summary: str,
    fallback_weak_points: list,
    fallback_strong_points: list,
) -> tuple[str, list, list]:
    """Prefer the journal winner's extraction over a concurrent caller's data."""
    winner = _profile_operation_result(user_id, operation_id)
    if winner is None:
        return fallback_summary, fallback_weak_points, fallback_strong_points
    extraction = _normalize_extraction(winner, topic)
    return (
        extraction.get("session_summary", ""),
        extraction.get("weak_points", []),
        extraction.get("strong_points", []),
    )


def _save_insight(mode: str, topic: str | None, summary: str, raw_extraction: dict,
                  user_id: str, operation_id: str | None = None) -> bool:
    """Append one crash-atomic, operation-idempotent daily insight."""
    ins_dir = _insights_dir(user_id)
    ins_dir.mkdir(parents=True, exist_ok=True)
    topic = _clean_text(topic) or None
    summary = _clean_text(summary)
    extraction = _normalize_extraction(raw_extraction, topic)
    weak_points = extraction.get("weak_points", [])
    strong_points = extraction.get("strong_points", [])
    marker = ""
    if operation_id:
        digest = hashlib.sha256(operation_id.encode("utf-8")).hexdigest()
        marker = f"<!-- profile-operation:{digest} -->\n"

    # Every daily file participates in one operation journal. A retry can run
    # after midnight, so both marker lookup and append must share a directory
    # lock rather than independent per-day locks.
    with exclusive_file_lock(file_mutation_lock_path(ins_dir)):
        if marker:
            for insight_path in ins_dir.glob("*.md"):
                if not insight_path.is_file():
                    continue
                existing = insight_path.read_text(encoding="utf-8", errors="replace")
                if marker in existing:
                    return False

        now = _utc_now()
        path = ins_dir / f"{now:%Y-%m-%d}.md"
        existing = (
            path.read_text(encoding="utf-8", errors="replace")
            if path.exists()
            else ""
        )
        entry = f"\n{marker}## {now:%H:%M} | {mode} | {topic or '综合'}\n\n{summary}\n"

        rendered_weak = [
            (_point_text(point), _point_topic(point, topic))
            for point in weak_points
            if _point_text(point)
        ]
        if rendered_weak:
            entry += "\n**薄弱点:**\n"
            for point, point_topic in rendered_weak:
                entry += f"- {point} ({point_topic})\n"

        rendered_strong = [
            (_point_text(point), _point_topic(point, topic))
            for point in strong_points
            if _point_text(point)
        ]
        if rendered_strong:
            entry += "\n**亮点:**\n"
            for point, point_topic in rendered_strong:
                entry += f"- {point} ({point_topic})\n"

        entry += "\n---\n"
        atomic_write_text(path, existing + entry)
    return True


async def _ensure_profile_artifacts(
    *,
    mode: str,
    topic: str | None,
    session_summary: str,
    weak_points: list[dict],
    strong_points: list[dict],
    user_id: str,
    operation_id: str | None,
) -> None:
    """Finish derived profile artifacts before the session step is committed."""
    topic = _clean_text(topic) or None
    session_summary = _clean_text(session_summary)
    weak_points = _normalize_points(weak_points, topic)
    strong_points = _normalize_points(strong_points, topic)
    await asyncio.to_thread(
        _save_insight,
        mode,
        topic,
        session_summary,
        {"weak_points": weak_points, "strong_points": strong_points},
        user_id,
        operation_id,
    )

    if operation_id:
        # A stable session id makes retries upserts in both vector backends.
        # Record durable sync intent before writing so a crash or transient
        # failure leaves a recoverable outbox row; clear on completion.
        from backend.storage import memory_sync_outbox
        from backend.vector_memory import index_session_memory

        outbox_hash = await asyncio.to_thread(
            memory_sync_outbox.mark_pending,
            user_id,
            operation_id,
            {
                "topic": topic,
                "summary": session_summary,
                "weak_points": weak_points,
                "strong_points": strong_points,
                "insight_text": "",
            },
            operation_id=operation_id,
            topic=topic or "",
        )
        try:
            await index_session_memory(
                session_id=operation_id,
                topic=topic,
                summary=session_summary,
                weak_points=weak_points,
                strong_points=strong_points,
                insight_text="",
                user_id=user_id,
                require_complete=True,
            )
        except Exception as exc:
            if outbox_hash:
                await asyncio.to_thread(
                    memory_sync_outbox.record_failure,
                    user_id,
                    operation_id,
                    f"{type(exc).__name__}: {exc}",
                    expected_hash=outbox_hash,
                )
            raise
        if outbox_hash:
            await asyncio.to_thread(
                memory_sync_outbox.clear_pending,
                user_id,
                operation_id,
                expected_hash=outbox_hash,
            )
        return

    from backend.embedding_tasks import schedule_session_memory_index
    schedule_session_memory_index(
        session_id=None,
        topic=topic,
        summary=session_summary,
        weak_points=weak_points,
        strong_points=strong_points,
        insight_text="",
        user_id=user_id,
    )


def get_profile(user_id: str) -> dict:
    profile = _load_profile(user_id)
    # The operation journal is an internal recovery detail and should not be
    # rendered by profile APIs or included in assistant context.
    profile.pop(_PROFILE_OPERATIONS_KEY, None)
    profile.pop(_PROFILE_HISTORY_BATCH_KEY, None)
    return profile


def get_topic_context_for_drill(topic: str, user_id: str) -> dict:
    """Get personalized context for drill question generation."""
    from backend.storage.sessions import list_recent_drill_questions

    profile = _load_profile(user_id)

    mastery = profile.get("topic_mastery", {}).get(topic, {})
    # profile.json is hand-editable — "score": null must degrade to the level
    # fallback, not flow None into downstream numeric comparisons.
    mastery_score = mastery.get("score")
    if mastery_score is None:
        mastery_score = (mastery.get("level") or 0) * 20
    mastery_notes = mastery.get("notes", "新领域，暂无历史数据" if mastery_score == 0 else "")
    mastery_info = f"{mastery_score}/100 — {mastery_notes}"

    # Weak points for this topic
    topic_weak = [
        w["point"] for w in profile.get("weak_points", [])
        if w.get("topic") == topic and active_weak_point(w)
    ]

    # An issued question was seen even if the user hasn't answered it. Score
    # history measures mastery and isn't the source of published question text.
    recent_questions = list_recent_drill_questions(topic, user_id=user_id)

    # Keep the compact, cross-session memory view ahead of episodic retrieval.
    past_insights = []
    try:
        from backend.memory_dreaming import render_topic_dream_memory
        past_insights.extend(render_topic_dream_memory(profile, topic))
    except Exception:
        pass

    try:
        from backend.vector_memory import search_memory_sync
        results = search_memory_sync(
            query=f"{topic} 面试薄弱点 常见错误",
            chunk_types=["session_summary", "insight"],
            topic=topic,
            user_id=user_id,
            top_k=3,
        )
        past_insights.extend(r["content"] for r in results if r["score"] > 0.3)
    except Exception:
        pass  # vector table may not exist yet

    return {
        "mastery_info": mastery_info,
        "mastery_score": mastery_score,
        "weak_points": topic_weak,
        "recent_questions": recent_questions,
        "past_insights": past_insights,
    }


def update_profile_realtime(
    mode: str,
    topic: str | None,
    user_id: str,
    score_entry: dict | None = None,
    weak_point: str | None = None,
):
    """Lightweight per-answer profile update — no LLM call, just save the data."""
    now = _utc_now_iso()
    raw_entry_score = _finite_number(score_entry.get("score")) if score_entry else None
    canon_topic = _canonicalize_point_topic(topic, user_id) if topic else ""
    history_topic = canon_topic or (None if topic is None else (_clean_text(topic) or None))

    # Fast path for QA Arena / Resume chat turns that only increment total_answers:
    # skip SQLite archive roundtrips when neither score nor weak_point is present.
    if not weak_point and raw_entry_score is None:
        with profile_transaction(user_id, include_history=False) as profile:
            profile.setdefault("stats", {}).setdefault("total_answers", 0)
            profile["stats"]["total_answers"] = profile["stats"].get("total_answers", 0) + 1
        return

    # Resolve the semantic match against a snapshot BEFORE taking the lock — the
    # embedding call can take seconds and must not stall other profile writers.
    # Failure here must not lose the score entry below, so degrade to "no match"
    # (worst case: a near-duplicate weak point gets appended).
    # This read also participates in dispute-alias and slow-decision fencing;
    # those decisions must see archived reviews, not only the hot JSON window.
    snapshot = _load_profile_with_history(user_id) if weak_point else {}
    match_ref = None
    if weak_point:
        from backend.vector_memory import find_similar_weak_point_sync
        candidates = _merge_candidates(snapshot, {canon_topic})
        if candidates and not _inactive_exact(snapshot, weak_point, canon_topic):
            try:
                idx = find_similar_weak_point_sync(weak_point, candidates, user_id=user_id)
                if type(idx) is int and 0 <= idx < len(candidates):
                    match_ref = candidates[idx]
            except Exception as exc:
                logger.warning("weak point semantic match failed (%s)", type(exc).__name__)

    study_date = _review_today_iso()
    with profile_transaction(user_id) as profile:
        # Record score
        before_points = snapshot_evidence_points(profile)
        if score_entry and raw_entry_score is not None:
            clamped_entry_score = _clamp(raw_entry_score, 0.0, 10.0)
            history = profile.setdefault("stats", {}).setdefault("score_history", [])
            history.append({
                "date": study_date,
                "mode": mode,
                "topic": history_topic,
                "avg_score": clamped_entry_score,
                "question": score_entry.get("question", "")[:80],
                "assessment": score_entry.get("assessment", ""),
            })
            # Cap score_history at 100 entries
            if len(history) > 100:
                history[:] = history[-100:]
            # Rolling average ("is not None", not truthiness: a 0-score answer
            # must drag the average down, not be silently excluded from it)
            recent = [h["avg_score"] for h in history[-30:] if h.get("avg_score") is not None]
            if recent:
                profile["stats"]["avg_score"] = round(sum(recent) / len(recent), 1)

        if weak_point:
            session = (score_entry or {}).get("session_id")
            source = session if isinstance(session, str) and session.strip() else None
            evidence = [{**(score_entry or {}), "topic": canon_topic, "weak_point": weak_point}]
            if not _handle_inactive_observation(profile, snapshot, weak_point, canon_topic, now, source, evidence):
                if match_ref is None or _live_merge_target(profile, match_ref):
                    _add_or_bump(
                        profile, weak_point, canon_topic, now, match_ref,
                        initial_score=raw_entry_score,
                    )

        # Track that we have activity (for profile page display)
        record_observations(profile, before_points, user_id, None, mode, now)
        profile.setdefault("stats", {}).setdefault("total_answers", 0)
        profile["stats"]["total_answers"] = profile["stats"].get("total_answers", 0) + 1


def get_profile_summary(user_id: str) -> str:
    """Generate a concise summary for injection into interviewer prompts."""
    profile = _load_profile(user_id)

    parts = []
    if profile.get("weak_points"):
        active_weak = [w for w in profile["weak_points"] if active_weak_point(w)]
        if active_weak:
            points = ", ".join(w["point"] for w in active_weak[:8])
            parts.append(f"已知薄弱点: {points}")

    if profile.get("strong_points"):
        points = ", ".join(s["point"] for s in profile["strong_points"][:5])
        parts.append(f"强项: {points}")

    if profile.get("communication", {}).get("style"):
        parts.append(f"沟通风格: {profile['communication']['style']}")

    tp = profile.get("thinking_patterns", {})
    if tp.get("gaps"):
        parts.append(f"思维短板: {', '.join(tp['gaps'][:5])}")
    if tp.get("strengths"):
        parts.append(f"思维优势: {', '.join(tp['strengths'][:5])}")

    if profile.get("stats", {}).get("total_sessions"):
        stats = profile["stats"]
        parts.append(f"已完成 {stats['total_sessions']} 次模拟面试")

    if profile.get("topic_mastery"):
        def _fmt_mastery(v: object) -> object:
            if not isinstance(v, dict):
                return "-"
            val = v.get("score")
            if val is None and v.get("level") is not None:
                val = v.get("level") * 20
            return val if val is not None else "-"

        mastery = ", ".join(
            f"{t}: {_fmt_mastery(v)}/100"
            for t, v in profile["topic_mastery"].items()
        )
        parts.append(f"掌握度: {mastery}")

    # 用户偏好
    prefs = profile.get("preferences", {})
    pref_parts = []
    if prefs.get("response_style"):
        pref_parts.append(f"回复风格={prefs['response_style']}")
    if prefs.get("preferred_difficulty"):
        pref_parts.append(f"偏好难度={prefs['preferred_difficulty']}")
    if prefs.get("focus_topics"):
        pref_parts.append(f"重点关注={'/'.join(prefs['focus_topics'])}")
    if prefs.get("interview_pace"):
        pref_parts.append(f"面试节奏={prefs['interview_pace']}")
    if prefs.get("feedback_style"):
        pref_parts.append(f"反馈风格={prefs['feedback_style']}")
    if pref_parts:
        parts.append(f"用户偏好: {', '.join(pref_parts)}")

    return "\n".join(parts) if parts else "新用户，暂无历史数据"


def get_profile_summary_for_drill(user_id: str) -> str:
    """Concise summary for drill question generation — only cross-topic info."""
    profile = _load_profile(user_id)
    parts = []

    if profile.get("communication", {}).get("style"):
        parts.append(f"沟通风格: {profile['communication']['style']}")

    tp = profile.get("thinking_patterns", {})
    if tp.get("gaps"):
        parts.append(f"思维短板: {', '.join(tp['gaps'][:5])}")
    if tp.get("strengths"):
        parts.append(f"思维优势: {', '.join(tp['strengths'][:5])}")

    if profile.get("stats", {}).get("total_sessions"):
        parts.append(f"已完成 {profile['stats']['total_sessions']} 次模拟面试")

    return "\n".join(parts) if parts else "新用户，暂无历史数据"


# ── Mem0-style LLM profile update ──

def _parse_json_safe(content) -> dict | list:
    """Parse JSON from LLM response, handling <think> blocks, fences, list blocks, and trailing prose."""
    from backend.graphs.topic_drill import _parse_json_response

    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = chunk_text(type("_Chunk", (), {"content": content})())
    else:
        text = chunk_text(content)
    return _parse_json_response(text)


def _weak_key(text):
    return " ".join(text.split()).casefold() if isinstance(text, str) else ""


def _merge_candidates(profile, topics):
    return [p for p in profile.get("weak_points", []) if isinstance(p, dict) and p.get("id")
            and (p.get("topic") or "") in topics and active_weak_point(p)]


def _same_review_state(a, b):
    return all(a.get(k) == b.get(k) for k in ("id", "topic", "point", "review_status", "user_reviews", "improved"))


def _live_merge_target(profile, original):
    """Never retarget a slow decision by array position or mutable display text."""
    return next((p for p in profile.get("weak_points", []) if active_weak_point(p)
                 and _same_review_state(p, original)), None)


def _inactive_exact(profile, text, topic):
    key = _weak_key(text)
    if not key:
        return []
    matches = []
    for p in profile.get("weak_points", []):
        if not isinstance(p, dict) or active_weak_point(p) or (p.get("topic") or "") != topic:
            continue
        # Older versions could rewrite the label *after* the user disputed it.
        # The review still records which words the user actually challenged.
        aliases = {_weak_key(p.get("point"))}
        if p.get("review_status") == "disputed":
            aliases.update(_weak_key(r.get("point")) for r in p.get("user_reviews", [])
                           if isinstance(r, dict) and r.get("disputed") is True)
        if key in aliases:
            matches.append(p)
    return matches


def _add_or_bump(profile, text, topic, now, ref=None, *, initial_score: float | None = None):
    points = profile.setdefault("weak_points", [])
    if not _weak_key(text) or _inactive_exact(profile, text, topic):
        return
    exact = [p for p in points if (p.get("topic") or "") == topic and _weak_key(p.get("point")) == _weak_key(text)]
    if len(exact) > 1:
        return
    target = _live_merge_target(profile, ref) if ref is not None else next(iter(exact), None)
    if ref is not None and target is None:
        return  # stale semantic decision: don't append a surrogate for the reviewed/deleted item
    if target is not None:
        target["times_seen"] = target.get("times_seen", 1) + 1
        target["last_seen"] = now
    else:
        if initial_score is not None:
            from backend.spaced_repetition import sm2_update
            clamped = _clamp(float(initial_score), 0.0, 10.0)
            sr_state = sm2_update({}, clamped)
            sr_state["consecutive_high"] = 1 if clamped >= 7 else 0
        else:
            sr_state = {
                "interval_days": 1,
                "ease_factor": 2.5,
                "repetitions": 0,
                "consecutive_high": 0,
                "last_score": None,
                "next_review": _review_today_iso(),
            }
        points.append({
            "point": text,
            "topic": topic,
            "first_seen": now,
            "last_seen": now,
            "times_seen": 1,
            "improved": False,
            "mastery": 20,
            "attempts": 0,
            "sr": sr_state,
        })


def _handle_inactive_observation(profile, snapshot, text, topic, now, source, evidence):
    """Inactive labels are not model-editable. Only fresh, attributable failures matter."""
    closed = _inactive_exact(profile, text, topic)
    previous = _inactive_exact(snapshot, text, topic)
    if not closed and not previous:
        return False
    if not topic or not source or len(closed) != 1 or len(previous) != 1 or not _same_review_state(closed[0], previous[0]):
        return True  # ambiguous or user changed the state since the model read it
    point = closed[0]
    if any(p is not point and (p.get("topic") or "") == topic and _weak_key(p.get("point")) == _weak_key(text)
           for p in profile.get("weak_points", []) if isinstance(p, dict)):
        return True  # the evidence text also names a different live point
    if any(item.get("session_id") == source for item in [*point.get("evidence", []), *point.get("lifecycle_history", [])]):
        return True
    rows = []
    seen = set()
    ambiguous = set()
    for row in evidence:
        if not isinstance(row, dict) or row.get("skipped") or row.get("topic") != topic:
            continue
        score, qid = row.get("score"), row.get("question_id")
        if (not isinstance(score, (float, int)) or isinstance(score, bool) or not 0 <= score < 6
                or type(qid) not in (str, int) or not str(qid).strip() or _weak_key(row.get("weak_point")) != _weak_key(text)):
            continue
        if row.get("weak_point_id") and row["weak_point_id"] != point["id"]:
            continue
        key = str(qid)
        if key in seen:
            ambiguous.add(key)
        seen.add(key)
        rows.append({"question_id": qid, "score": score})
    rows = [r for r in rows if str(r["question_id"]) not in ambiguous]
    if not rows:
        return True
    if point.get("review_status") == "disputed":
        # A new scored occurrence is evidence, not permission to undo the user's
        # decision. Keep it separate from the immutable point and its counters.
        history = profile.setdefault(DISPUTED_OBSERVATIONS, {}).setdefault(point["id"], [])
        if not any(h.get("session_id") == source for h in history):
            history.append({"session_id": source, "questions": rows, "observed_at": now})
        return True
    if not point.get("improved"):
        return True
    old_sr = point.get("sr") or {}
    transition = {"event": "reopened", "at": now, "session_id": source,
        "questions": rows, "previous_sr": copy.deepcopy(old_sr), "improved_at": point.pop("improved_at", None),
        "improved_reason": point.pop("improved_reason", None)}
    point.setdefault("lifecycle_history", []).append(transition)
    point.update(improved=False, times_seen=point.get("times_seen", 1) + 1, last_seen=now,
                 sr={"interval_days": 1, "ease_factor": old_sr.get("ease_factor", 2.5), "repetitions": 0,
                     "consecutive_high": 0, "last_score": min(r["score"] for r in rows), "next_review": _review_today_iso()})
    marker = f"已掌握: {point['point']}"
    if transition["improved_reason"] == "spaced_repetition_mastery":
        prior = [p for p in profile.get("strong_points", []) if isinstance(p, dict)
                 and p.get("point") == marker and p.get("topic") == topic]
        if prior:
            transition["graduation_markers"] = prior
            profile["strong_points"] = [p for p in profile["strong_points"] if p not in prior]
    return True


def _apply_memory_ops(profile: dict, ops: dict, topic: str | None, now: str,
                      index_points, weak_scopes, strong_scopes, allowed_adds, source_texts=None,
                      *, topics_map: dict | None = None, catalog_configured: bool | None = None):
    """Execute LLM-decided ADD/UPDATE/NOOP operations on profile.

    Indices select stable-ID snapshots, not mutable profile positions.
    Weak-point graduation is intentionally excluded here so graduation strictly
    obeys the 3-streak SM-2 rule in spaced_repetition.py (see CLAUDE.md).
    """
    weak_points = profile.setdefault("weak_points", [])
    if not isinstance(weak_points, list):
        weak_points = []
        profile["weak_points"] = weak_points

    def _coerce_index(value) -> int | None:
        # LLMs frequently serialize JSON indexes as strings. Accept only
        # canonical finite integer values; booleans/floats are never valid
        # positions and must not reach range comparisons below.
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            text = value.strip()
            if text and (text.isdigit() or (text.startswith("-") and text[1:].isdigit())):
                try:
                    return int(text)
                except ValueError:
                    return None
        return None

    def _resolve(raw_idx, scopes):
        idx = _coerce_index(raw_idx)
        if idx is None or not 0 <= idx < len(index_points):
            return None
        orig = index_points[idx]
        return _live_merge_target(profile, orig) if (orig.get("topic") or "") in scopes else None

    # Keep the domains of the prompt as well as those still eligible to commit.
    # A concurrent dispute can remove one domain from allowed_adds; that must
    # not retroactively turn a mixed-domain decision into a single-domain one.
    mixed_weak = len(weak_scopes | {t for t, _ in (source_texts or {})}) > 1
    accounted = set()
    needs_scoped_fallback = False
    for op in ops.get("weak_point_ops", []):
        action = op.get("action", "NOOP")
        if action == "ADD":
            point = op.get("point")
            raw_scope = _point_topic(op, topic)
            scope = (
                _canonicalize_point_topic(
                    raw_scope, topics_map=topics_map, catalog_configured=catalog_configured,
                )
                if (topics_map is not None or catalog_configured is not None)
                else raw_scope
            )
            if not scope and (scope, _weak_key(point)) not in allowed_adds:
                scoped = [t for t, key in allowed_adds if key == _weak_key(point)]
                if len(scoped) == 1:
                    scope = scoped[0]
            if (scope, _weak_key(point)) in allowed_adds:
                _add_or_bump(profile, point, scope, now)
                accounted.add((scope, _weak_key(point)))
        elif action == "UPDATE":
            wp = _resolve(op.get("index"), weak_scopes)
            if wp is not None:
                scope = wp.get("topic") or ""
                if mixed_weak:
                    # An index identifies a target, not the new fact that
                    # supplied the observation. The legacy UPDATE format has
                    # no source index. Never use its self-declared topic as
                    # proof: the source text must have one actual input scope.
                    key = _weak_key(op.get("new_point") or wp.get("point"))
                    origins = {t for t, text in allowed_adds if text == key}
                    if origins != {scope}:
                        needs_scoped_fallback = True
                        continue
                    if (scope, key) in accounted:
                        continue
                if op.get("topic"):
                    op_topic = _canonicalize_point_topic(
                        op["topic"], topics_map=topics_map, catalog_configured=catalog_configured,
                    )
                    if op_topic != scope:
                        continue
                if op.get("new_point") and (_inactive_exact(profile, op["new_point"], scope) or any(
                    other is not wp and (other.get("topic") or "") == scope
                    and _weak_key(other.get("point")) == _weak_key(op["new_point"]) for other in weak_points)):
                    continue
                if op.get("new_point"):
                    wp["point"] = op["new_point"]
                wp["times_seen"] = wp.get("times_seen", 1) + 1
                wp["last_seen"] = now
                if mixed_weak:
                    accounted.add((scope, key))

    if needs_scoped_fallback:
        # Keep unmapped incoming observations in their *input* topics. No
        # speculative rename, duplicate record, or extra count for a NOOP.
        for t, key in sorted(allowed_adds - accounted):
            if not any((p.get("topic") or "") == t and _weak_key(p.get("point")) == key for p in weak_points):
                _add_or_bump(profile, (source_texts or {}).get((t, key), key), t, now)

    # Note: LLM `improvements` (IMPROVE) is intentionally ignored — weak-point
    # graduation strictly requires 3 consecutive SM-2 scores >= 7 (see CLAUDE.md).

    strong_points = profile.setdefault("strong_points", [])
    if not isinstance(strong_points, list):
        strong_points = []
        profile["strong_points"] = strong_points
    existing_strong = {
        s.get("point") for s in strong_points
        if isinstance(s, dict) and isinstance(s.get("point"), str)
    }
    for op in ops.get("strong_point_ops", []):
        if op.get("action") == "ADD" and op.get("point") and op["point"] not in existing_strong:
            raw_sp_topic = op.get("topic", topic or "")
            sp_topic = (
                _canonicalize_point_topic(
                    raw_sp_topic, topics_map=topics_map, catalog_configured=catalog_configured,
                )
                if (topics_map is not None or catalog_configured is not None)
                else raw_sp_topic
            )
            strong_points.append({
                "point": op["point"],
                "topic": sp_topic,
                "first_seen": now,
            })
            existing_strong.add(op["point"])


async def _resolve_new_weak_points(snapshot, new_weak, topic, user_id):
    """Resolve semantic candidates outside the lock, only within the same active topic."""
    from backend.vector_memory import find_similar_weak_point
    resolved = []
    for finding in new_weak:
        point, scope = _point_text(finding), _point_topic(finding, topic)
        candidates = _merge_candidates(snapshot, {scope})
        ref = None
        if candidates:
            try:
                idx = await find_similar_weak_point(point, candidates, user_id=user_id)
                if type(idx) is int and 0 <= idx < len(candidates):
                    ref = candidates[idx]
            except Exception as exc:
                logger.warning("weak point semantic match failed (%s)", type(exc).__name__)
        resolved.append((point, ref, scope))
    return resolved


def _apply_deterministic_update(profile, resolved, new_strong, topic, now,
                                *, topics_map: dict | None = None, catalog_configured: bool | None = None):
    for text, ref, scope in resolved:
        _add_or_bump(profile, text, scope, now, ref)

    for sp in new_strong:
        sp_text = sp.get("point", sp) if isinstance(sp, dict) else str(sp)
        # A strength in the same topic is not evidence that an arbitrary weak
        # point improved. Graduation remains tied to its own SR observations.
        existing = {s["point"] for s in profile.get("strong_points", []) if isinstance(s, dict) and "point" in s}
        if sp_text not in existing:
            raw_sp_topic = sp.get("topic") if isinstance(sp, dict) else (topic or "")
            sp_topic = (
                _canonicalize_point_topic(
                    raw_sp_topic, topics_map=topics_map, catalog_configured=catalog_configured,
                )
                if (topics_map is not None or catalog_configured is not None)
                else (raw_sp_topic or "")
            )
            profile.setdefault("strong_points", []).append({
                "point": sp_text,
                "topic": sp_topic,
                "first_seen": now,
            })


def _update_mastery(profile: dict, topic: str | None, mastery_data: dict, now: str,
                    session_weight: float = 0.7) -> set[str]:
    """Update topic mastery (0-100 scale). Snapshots previous_topic_mastery only
    for topics actually mutated in this update so unrelated deltas survive."""
    if not mastery_data:
        return set()
    # {score, notes} → single topic; {topic_key: {score, notes}} → multi-topic
    if "score" in mastery_data or "level" in mastery_data:
        if not topic:
            return set()
        entries = {topic: mastery_data}
    else:
        entries = mastery_data

    mutated: set[str] = set()
    current_map = profile.setdefault("topic_mastery", {})
    prev_map = profile.setdefault("previous_topic_mastery", {})
    if not isinstance(prev_map, dict):
        prev_map = {}
        profile["previous_topic_mastery"] = prev_map

    for t, data in entries.items():
        if not isinstance(data, dict):
            continue
        had_existing = t in current_map and isinstance(current_map.get(t), dict)
        prior_snapshot = copy.deepcopy(current_map[t]) if had_existing else None
        existing = current_map.setdefault(t, {})
        new_score = _finite_number(data.get("score"))
        changed = False
        if new_score is not None:
            new_score = _clamp(new_score, 0.0, 100.0)
            # Backward compat: convert old Lv1-5 to 0-100
            old_raw = _finite_number(existing.get("score"))
            if old_raw is None:
                old_level = _finite_number(existing.get("level"))
                old_raw = (old_level * 20) if old_level is not None else 0.0
            old_score = _clamp(old_raw, 0.0, 100.0)
            merged = _clamp(
                round(old_score * (1 - session_weight) + new_score * session_weight, 1),
                0.0,
                100.0,
            )
            existing["score"] = merged
            existing.pop("level", None)
            changed = True
        if data.get("notes"):
            existing["notes"] = data["notes"]
            changed = True
        if changed:
            if prior_snapshot is not None:
                prev_map[t] = prior_snapshot
            existing["last_assessed"] = now
            mutated.add(t)
    return mutated


def _update_communication(profile: dict, comm: dict):
    """Append communication observations."""
    if not comm:
        return
    if comm.get("style_update"):
        profile.setdefault("communication", {})["style"] = comm["style_update"]
    for habit in comm.get("new_habits", []):
        habits = profile.setdefault("communication", {}).setdefault("habits", [])
        if habit not in habits:
            habits.append(habit)
    for sug in comm.get("new_suggestions", []):
        suggestions = profile.setdefault("communication", {}).setdefault("suggestions", [])
        if sug not in suggestions:
            suggestions.append(sug)


def _update_thinking_patterns(profile: dict, patterns: dict):
    """Append thinking pattern observations."""
    if not patterns:
        return
    tp = profile.setdefault("thinking_patterns", {"strengths": [], "gaps": []})
    for s in patterns.get("new_strengths", []):
        if s not in tp["strengths"]:
            tp["strengths"].append(s)
    for g in patterns.get("new_gaps", []):
        if g not in tp["gaps"]:
            tp["gaps"].append(g)


def _update_stats(
    profile: dict, mode: str, topic: str | None, avg_score: float | None,
    now: str, answer_count: int = 0, dimension_scores: dict | None = None,
):
    """Update session statistics with per-mode averages."""
    stats = profile.setdefault("stats", {})
    stats["total_sessions"] = stats.get("total_sessions", 0) + 1
    if mode == "resume":
        stats["resume_sessions"] = stats.get("resume_sessions", 0) + 1
    elif mode == "topic_drill":
        stats["drill_sessions"] = stats.get("drill_sessions", 0) + 1
    elif mode == "jd_prep":
        stats["job_prep_sessions"] = stats.get("job_prep_sessions", 0) + 1

    if answer_count:
        stats["total_answers"] = stats.get("total_answers", 0) + answer_count

    # "is not None", not truthiness: a 0-score session must still be recorded
    # and pull the averages down instead of being silently skipped.
    if avg_score is not None:
        avg_score = _clamp(avg_score, 0.0, 10.0)
        history = stats.setdefault("score_history", [])
        entry = {"date": _review_today_iso(), "mode": mode, "topic": topic, "avg_score": avg_score}
        if dimension_scores:
            entry["dimension_scores"] = dimension_scores
        history.append(entry)
        # Cap score_history at 100 entries
        if len(history) > 100:
            history[:] = history[-100:]

        # Per-mode rolling averages
        drill_scores = [h["avg_score"] for h in history if h.get("mode") == "topic_drill" and h.get("avg_score") is not None][-20:]
        resume_scores = [h["avg_score"] for h in history if h.get("mode") == "resume" and h.get("avg_score") is not None][-10:]
        job_prep_scores = [h["avg_score"] for h in history if h.get("mode") == "jd_prep" and h.get("avg_score") is not None][-10:]

        if drill_scores:
            stats["drill_avg_score"] = round(sum(drill_scores) / len(drill_scores), 1)
        if resume_scores:
            stats["resume_avg_score"] = round(sum(resume_scores) / len(resume_scores), 1)
        if job_prep_scores:
            stats["job_prep_avg_score"] = round(sum(job_prep_scores) / len(job_prep_scores), 1)

        all_recent = [h["avg_score"] for h in history if h.get("avg_score") is not None][-30:]
        if all_recent:
            stats["avg_score"] = round(sum(all_recent) / len(all_recent), 1)


async def llm_update_profile(
    mode: str,
    topic: str | None,
    new_weak_points: list[dict],
    new_strong_points: list[dict],
    topic_mastery: dict,
    communication: dict,
    user_id: str,
    thinking_patterns: dict | None = None,
    session_summary: str = "",
    avg_score: float | None = None,
    answer_count: int = 0,
    session_weight: float = 0.7,
    dimension_scores: dict | None = None,
    operation_id: str | None = None,
    operation_result: dict | None = None,
    question_evidence: list | None = None,
) -> bool:
    """Mem0-style profile update: LLM decides ADD/UPDATE/NOOP for each fact."""
    from backend.prompts.interviewer import PROFILE_UPDATE_PROMPT

    topics_map, catalog_configured = await asyncio.to_thread(_load_topic_catalog, user_id)
    raw_topic = _clean_text(topic) or None
    canon_session_topic = (
        _canonicalize_point_topic(
            raw_topic, user_id, topics_map=topics_map, catalog_configured=catalog_configured,
        ) or None
    ) if raw_topic else None
    topic = canon_session_topic
    session_summary = _clean_text(session_summary)
    new_weak_points = _normalize_points(
        new_weak_points, topic,
        user_id=user_id, topics_map=topics_map, catalog_configured=catalog_configured,
    )
    new_strong_points = _normalize_points(
        new_strong_points, topic,
        user_id=user_id, topics_map=topics_map, catalog_configured=catalog_configured,
    )
    topic_mastery = _normalize_mastery(topic_mastery)
    if topics_map and topic_mastery and not any(k in topic_mastery for k in ("score", "level", "notes")):
        canon_mastery = {}
        for raw_key, entry in topic_mastery.items():
            resolved_key = _canonicalize_point_topic(
                raw_key, user_id, topics_map=topics_map, catalog_configured=catalog_configured,
            )
            if resolved_key:
                canon_mastery[resolved_key] = entry
        topic_mastery = canon_mastery
    communication = _normalize_observations(
        communication,
        fields=("style_update", "new_habits", "new_suggestions"),
    )
    thinking_patterns = _normalize_observations(
        thinking_patterns,
        fields=("new_strengths", "new_gaps"),
    )
    avg_score = _finite_number(avg_score)
    if avg_score is not None:
        avg_score = _clamp(avg_score, 0.0, 10.0)
    dimension_scores = _normalize_dimension_scores(dimension_scores)
    session_weight = _finite_number(session_weight)
    if session_weight is None:
        session_weight = 0.7
    else:
        session_weight = min(1.0, max(0.0, session_weight))
    operation_result = _normalized_operation_result(
        operation_result,
        topic=topic,
        session_summary=session_summary,
        weak_points=new_weak_points,
        strong_points=new_strong_points,
        topic_mastery=topic_mastery,
        communication=communication,
        thinking_patterns=thinking_patterns,
        avg_score=avg_score,
        dimension_scores=dimension_scores,
    )

    # Snapshot for prompt formatting + index remapping. The LLM call below can
    # take tens of seconds; the profile is re-read fresh inside the transaction
    # so concurrent realtime updates landing meanwhile aren't overwritten.
    # _inactive_exact and _same_review_state depend on the complete dispute
    # alias/review history while the LLM call is outside the profile lock.
    snapshot = await asyncio.to_thread(_load_profile_with_history, user_id)
    if _get_applied_operation(snapshot, operation_id) is not None:
        artifact_summary, artifact_weak, artifact_strong = await asyncio.to_thread(
            _operation_artifact_payload,
            user_id,
            operation_id,
            topic,
            fallback_summary=session_summary,
            fallback_weak_points=new_weak_points,
            fallback_strong_points=new_strong_points,
        )
        await _ensure_profile_artifacts(
            mode=mode,
            topic=topic,
            session_summary=artifact_summary,
            weak_points=artifact_weak,
            strong_points=artifact_strong,
            user_id=user_id,
            operation_id=operation_id,
        )
        return False
    now = _utc_now_iso()

    # ── LLM-based update for weak/strong points (slow part — OUTSIDE the lock) ──
    # Inactive labels never enter the model's action space, even as proposed
    # ADDs. New attributable evidence for them is handled under lock below.
    editable_facts = [p for p in new_weak_points
                      if not _inactive_exact(snapshot, _point_text(p), _point_topic(p, topic))]
    weak_scopes = {_point_topic(p, topic) for p in editable_facts}
    strong_scopes = {_point_topic(p, topic) for p in new_strong_points}
    snapshot_points = _merge_candidates(snapshot, weak_scopes | strong_scopes)
    has_new_facts = bool(editable_facts or new_strong_points)
    ops: dict | None = None
    resolved_fallback: list | None = None

    if has_new_facts:
        # Format existing points with indices for LLM reference
        existing_weak_lines = []
        for i, wp in enumerate(snapshot_points):
            status = "已改善" if wp.get("improved") else f"出现{wp.get('times_seen', 1)}次"
            existing_weak_lines.append(
                f"[{i}] {wp['point']} (领域: {wp.get('topic', '?')}, {status})"
            )
        existing_strong_lines = []
        for i, sp in enumerate(snapshot.get("strong_points", [])):
            existing_strong_lines.append(f"[{i}] {sp['point']} (领域: {sp.get('topic', '?')})")

        new_weak_lines = []
        for wp in editable_facts:
            point = wp.get("point", wp) if isinstance(wp, dict) else str(wp)
            t = wp.get("topic", topic) if isinstance(wp, dict) else topic
            new_weak_lines.append(f"- {point} (领域: {t})")
        new_strong_lines = []
        for sp in new_strong_points:
            point = sp.get("point", sp) if isinstance(sp, dict) else str(sp)
            t = sp.get("topic", topic) if isinstance(sp, dict) else topic
            new_strong_lines.append(f"- {point} (领域: {t})")

        prompt = PROFILE_UPDATE_PROMPT.format(
            existing_weak="\n".join(existing_weak_lines) or "暂无",
            existing_strong="\n".join(existing_strong_lines) or "暂无",
            new_weak="\n".join(new_weak_lines) or "暂无",
            new_strong="\n".join(new_strong_lines) or "暂无",
        )

        llm = get_langchain_llm()
        messages = [
            SystemMessage(content="你是画像更新引擎。只返回 JSON。"),
            HumanMessage(content=prompt),
        ]
        response = await llm.ainvoke(messages)

        try:
            from backend.artifact_validation import validate_or_repair
            from backend.artifacts import MemoryOperations
            artifact = await validate_or_repair(chunk_text(response),
                lambda value: MemoryOperations.model_validate(value).model_dump(exclude_none=True),
                MemoryOperations.model_json_schema(), llm=llm, context=messages)
            ops = artifact.value
        except Exception as e:
            logger.warning("Profile operation format validation failed (%s), falling back to deterministic", type(e).__name__)
            resolved_fallback = await _resolve_new_weak_points(
                snapshot, editable_facts, topic, user_id,
            )

    # ── Apply everything to a FRESH profile under the lock (fast, off event loop) ──
    def _commit_profile_update() -> bool:
        committed = False
        with profile_transaction(user_id) as profile:
            # Another worker may finish while this one waits on the LLM. This check
            # and the marker write are protected by the same profile transaction.
            if _get_applied_operation(profile, operation_id) is not None:
                raise ProfileTransactionAbort
            before_points = snapshot_evidence_points(profile)
            source = (operation_id.split(":", 2)[1] if operation_id and operation_id.startswith("session-sync:") else None)
            evidence = question_evidence or []
            signals = {(_point_topic(p, topic), _weak_key(_point_text(p))) for p in new_weak_points}
            signals.update((e["topic"], _weak_key(e.get("weak_point"))) for e in evidence
                           if isinstance(e, dict) and isinstance(e.get("topic"), str) and e.get("weak_point"))
            guarded = {(t, text) for t, text in signals if _handle_inactive_observation(
                profile, snapshot, text, t, now, source, evidence)}
            allowed_adds = {(_point_topic(p, topic), _weak_key(_point_text(p))) for p in editable_facts} - guarded
            if ops is not None:
                source_texts = {(_point_topic(p, topic), _weak_key(_point_text(p))): _point_text(p) for p in editable_facts}
                _apply_memory_ops(
                    profile, ops, topic, now, snapshot_points,
                    {t for t, _ in allowed_adds}, strong_scopes, allowed_adds, source_texts,
                    topics_map=topics_map, catalog_configured=catalog_configured,
                )
            elif resolved_fallback is not None:
                current_fallback = [(p, ref, t) for p, ref, t in resolved_fallback if (t, _weak_key(p)) in allowed_adds]
                _apply_deterministic_update(
                    profile, current_fallback, new_strong_points, topic, now,
                    topics_map=topics_map, catalog_configured=catalog_configured,
                )
            record_observations(profile, before_points, user_id, operation_id, mode, now, question_evidence or ())

            # Deterministic updates for mastery / communication / thinking / stats
            # (_update_mastery snapshots previous_topic_mastery only for topics it mutates)
            _update_mastery(profile, topic, topic_mastery, now, session_weight)
            _update_communication(profile, communication)
            _update_thinking_patterns(profile, thinking_patterns)
            _update_stats(profile, mode, topic, avg_score, now, answer_count, dimension_scores)
            _record_applied_operation(
                profile, operation_id, result=operation_result,
            )
            committed = True
        return committed

    applied = await asyncio.to_thread(_commit_profile_update)

    if not applied:
        artifact_summary, artifact_weak, artifact_strong = await asyncio.to_thread(
            _operation_artifact_payload,
            user_id,
            operation_id,
            topic,
            fallback_summary=session_summary,
            fallback_weak_points=new_weak_points,
            fallback_strong_points=new_strong_points,
        )
        await _ensure_profile_artifacts(
            mode=mode,
            topic=topic,
            session_summary=artifact_summary,
            weak_points=artifact_weak,
            strong_points=artifact_strong,
            user_id=user_id,
            operation_id=operation_id,
        )
        return False

    await _ensure_profile_artifacts(
        mode=mode,
        topic=topic,
        session_summary=session_summary,
        weak_points=new_weak_points,
        strong_points=new_strong_points,
        user_id=user_id,
        operation_id=operation_id,
    )
    return True


async def update_profile_after_interview(
    mode: str,
    topic: str | None,
    messages: list,
    user_id: str,
    scores: list[dict] | None = None,
    operation_id: str | None = None,
) -> dict:
    """Mem0-style two-stage pipeline: Extract → Update."""
    profile = await asyncio.to_thread(_load_profile, user_id)
    operation = _get_applied_operation(profile, operation_id)
    if operation is not None:
        # Re-read through the journal helper so this branch and the
        # llm_update_profile race-loser branches share winner semantics.
        result = await asyncio.to_thread(_profile_operation_result, user_id, operation_id)
        extraction = _normalize_extraction(result, topic)
        await _ensure_profile_artifacts(
            mode=mode,
            topic=topic,
            session_summary=extraction.get("session_summary", ""),
            weak_points=extraction.get("weak_points", []),
            strong_points=extraction.get("strong_points", []),
            user_id=user_id,
            operation_id=operation_id,
        )
        return extraction
    llm = get_langchain_llm()

    # ── Stage 1: Extract insights ──
    transcript_lines = []
    for msg in messages:
        if hasattr(msg, "content"):
            if isinstance(msg, HumanMessage):
                transcript_lines.append(f"候选人: {msg.content}")
            elif hasattr(msg, "content") and not isinstance(msg, SystemMessage):
                transcript_lines.append(f"面试官: {msg.content}")

    score_text = ""
    if scores:
        score_text = "\n".join(
            f"- Q: {s.get('question', '?')} → {s.get('score') if s.get('score') is not None else '-'}/10 ({s.get('assessment', '')})"
            for s in scores
        )

    # The extractor needs current facts, not historical evidence, dispute
    # ledgers, or the results of earlier model consolidation. Feeding those
    # back as a "current profile" can turn a correction into a fresh finding.
    profile_context = {key: profile[key] for key in DEFAULT_PROFILE
                       if key != "weak_points" and key in profile}
    profile_context["weak_points"] = [
        {key: point[key] for key in ("point", "topic", "times_seen", "mastery") if key in point}
        for point in profile.get("weak_points", []) if isinstance(point, dict) and active_weak_point(point)
    ]
    extract_msg = EXTRACT_PROMPT.format(
        current_profile=json.dumps(profile_context, ensure_ascii=False),
        mode=mode,
        topic=topic or "综合",
        transcript=escape_xml_tags("\n".join(transcript_lines), ("transcript",)),
        scores=score_text or "无",
    )

    response = await llm.ainvoke([
        SystemMessage(content="你是面试分析引擎。只返回 JSON。"),
        HumanMessage(content=extract_msg),
    ])

    raw_extract = chunk_text(response)
    try:
        extraction = _parse_json_safe(raw_extract)
    except json.JSONDecodeError:
        extraction = None
    if not isinstance(extraction, dict):
        repair_prompt = (
            "你上一次返回的面试洞察提取结果不是合法的 JSON 对象。\n"
            "请严格修复并只返回一个合法的 JSON 对象（不要 markdown 代码块或额外解释），"
            "包含字段：weak_points, strong_points, topic_mastery, "
            "communication_observations, thinking_patterns, session_summary, "
            "dimension_scores, avg_score。\n\n"
            f"原始输出如下：\n{raw_extract[:4000]}"
        )
        repair_response = await llm.ainvoke([
            SystemMessage(content="你是 JSON 修复器。只返回一个合法的 JSON 对象。"),
            HumanMessage(content=repair_prompt),
        ])
        raw_repaired = chunk_text(repair_response)
        try:
            extraction = _parse_json_safe(raw_repaired)
        except json.JSONDecodeError as exc:
            raise ValueError("Failed to extract valid JSON from profile analysis response") from exc
        if not isinstance(extraction, dict):
            raise ValueError("Profile extraction response must be a JSON object")

    # An LLM can return syntactically valid JSON with malformed field shapes.
    # Normalize before llm_update_profile writes its durable operation marker,
    # so every cached retry remains safe to replay into insight/vector artifacts.
    extraction = _normalize_extraction(extraction, topic)

    # ── Stage 2: LLM-based Update (Mem0 style) ──
    applied = await llm_update_profile(
        mode=mode,
        topic=topic,
        new_weak_points=extraction.get("weak_points", []),
        new_strong_points=extraction.get("strong_points", []),
        topic_mastery=extraction.get("topic_mastery", {}),
        communication=extraction.get("communication_observations", {}),
        user_id=user_id,
        thinking_patterns=extraction.get("thinking_patterns"),
        session_summary=extraction.get("session_summary", ""),
        avg_score=extraction.get("avg_score"),
        dimension_scores=extraction.get("dimension_scores"),
        operation_id=operation_id,
        operation_result=extraction,
    )

    if not applied and operation_id:
        stored_result = await asyncio.to_thread(_profile_operation_result, user_id, operation_id)
        if stored_result is not None:
            return _normalize_extraction(stored_result, topic)

    return extraction
