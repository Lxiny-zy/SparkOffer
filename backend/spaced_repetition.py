"""间隔重复系统 — SM-2 算法。

为每个薄弱点维护复习调度：
- 答对了 → 间隔拉长（1天 → 3天 → 7天 → ...）
- 答错了 → 间隔重置到 1 天
- 每次出题时优先出"到期需要复习"的知识点
"""
import os
from datetime import date, datetime, timedelta, timezone
from contextlib import contextmanager
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.memory_evidence import active_weak_point
from backend import memory as _memory
from backend.memory import (
    _get_applied_operation,
    _load_profile,
    _record_applied_operation,
    _save_profile,
    ProfileTransactionAbort,
)


_STDLIB_DATE = date
_DEFAULT_REVIEW_TIMEZONE = "Asia/Shanghai"
_FALLBACK_REVIEW_TZ = timezone(timedelta(hours=8))


def review_timezone():
    """Return the configured study/review calendar timezone (defaults to Asia/Shanghai)."""
    tz_name = (os.environ.get("APP_TIMEZONE") or _DEFAULT_REVIEW_TIMEZONE).strip() or _DEFAULT_REVIEW_TIMEZONE
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return _FALLBACK_REVIEW_TZ


def review_today_date() -> date:
    """Calendar date for SM-2 due/next_review and daily study tracking.

    Honors unit-test monkeypatches when ``spaced_repetition.date`` is replaced.
    """
    if date is not _STDLIB_DATE:
        return date.today()
    return datetime.now(review_timezone()).date()


def review_today_iso() -> str:
    """YYYY-MM-DD calendar date string in ``APP_TIMEZONE``."""
    return review_today_date().isoformat()


@contextmanager
def _profile_transaction(user_id: str):
    """Use the locked production transaction, while keeping old unit monkeypatches useful."""
    if _load_profile is _memory._load_profile and _save_profile is _memory._save_profile:
        with _memory.profile_transaction(user_id) as profile:
            yield profile
        return

    profile = _load_profile(user_id)
    try:
        yield profile
    except ProfileTransactionAbort:
        return
    _save_profile(profile, user_id)


def sm2_update(sr_state: dict, score_0_10: float) -> dict:
    """SM-2 algorithm update.

    Args:
        sr_state: Current spaced repetition state {interval_days, ease_factor, repetitions, ...}
        score_0_10: Score on 0-10 scale (mapped to SM-2 quality 0-5)

    Returns:
        Updated SR state dict
    """
    # Map 0-10 to SM-2 quality 0-5
    quality = min(5, int(score_0_10 / 2))
    ef = sr_state.get("ease_factor", 2.5)
    reps = sr_state.get("repetitions", 0)

    if quality >= 3:  # Pass
        if reps == 0:
            interval = 1
        elif reps == 1:
            # Deliberately more aggressive than SM-2's standard 6 days — interview
            # prep wants the second review sooner.
            interval = 3
        else:
            # round() not int(): truncation systematically biased intervals down,
            # which over-schedules reviews.
            interval = round(sr_state.get("interval_days", 1) * ef)
        reps += 1
    else:  # Fail — reset
        interval = 1
        reps = 0

    # Update ease factor (never below 1.3)
    ef = max(1.3, ef + (0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)))

    return {
        "interval_days": interval,
        "ease_factor": round(ef, 2),
        "repetitions": reps,
        "next_review": (review_today_date() + timedelta(days=interval)).isoformat(),
        "last_score": score_0_10,
    }


def get_due_reviews(user_id: str, topic: str = None) -> list[dict]:
    """Get weak points that are due for review.

    Returns list of weak_point dicts sorted by ease_factor (hardest first).
    """
    profile = _load_profile(user_id)
    today = review_today_iso()
    due = []

    for wp in profile.get("weak_points", []):
        if not active_weak_point(wp):
            continue
        if topic and wp.get("topic") != topic:
            continue
        sr = wp.get("sr", {})
        next_review = sr.get("next_review", "2000-01-01")
        if next_review <= today:
            due.append(wp)

    # Hardest first (lowest ease_factor)
    due.sort(key=lambda x: x.get("sr", {}).get("ease_factor", 2.5))
    return due


def _point_key(text: str) -> str:
    return " ".join(text.split()).casefold() if isinstance(text, str) else ""


def _apply_point_observation(profile, wp, score, difficulty, operation_id, question_evidence, match_method):
    """Apply one session's observation to ONE resolved point inside the profile lock."""
    # contribution ∈ [0, 100] — caps difficulty at 5 and score at 10.
    diff_clamped = max(1, min(5, int(difficulty)))
    score_clamped = max(0.0, min(10.0, float(score)))
    contribution = (diff_clamped / 5.0) * (score_clamped / 10.0) * 100.0

    prev_sr = wp.get("sr", {})
    new_sr = sm2_update(prev_sr, score_clamped)
    # Graduation requires 3 *consecutive* scores >= 7. Legacy SR entries
    # did not store consecutive_high. `repetitions` counts SM-2 passes
    # (score >= 6), NOT high scores (>= 7), so it must NOT be used as the
    # high-streak baseline — that would let a long run of mediocre passes
    # graduate a weak point on its first real high score. Credit at most
    # the single known last score so graduation still needs fresh highs.
    prev_high = prev_sr.get("consecutive_high")
    if prev_high is None:
        # ``last_score`` may be present but None (init_sr_for_existing_points
        # writes it that way): ``.get(..., 0)`` would return None, not 0.
        last_score = prev_sr.get("last_score")
        prev_high = 1 if last_score is not None and last_score >= 7 else 0
    new_sr["consecutive_high"] = (int(prev_high) + 1) if score_clamped >= 7 else 0
    wp["sr"] = new_sr

    prev_mastery = wp.get("mastery")
    if prev_mastery is None:
        wp["mastery"] = round(contribution)
    else:
        wp["mastery"] = round(0.7 * float(prev_mastery) + 0.3 * contribution)
    wp["attempts"] = int(wp.get("attempts", 0)) + 1
    now_iso = datetime.now(timezone.utc).isoformat()
    if question_evidence and operation_id and operation_id.startswith("session-sync:"):
        wp.setdefault("evidence", []).append({
            "operation_id": operation_id, "source": "training", "mode": "topic_drill",
            "session_id": operation_id.split(":", 2)[1],
            "observed_at": now_iso, "point": wp["point"],
            "rule_version": "sr-ewma-v1", "match_method": match_method,
            "questions": question_evidence if isinstance(question_evidence,list) else [question_evidence],
        })

    if wp["sr"].get("consecutive_high", 0) >= 3:
        wp["improved"] = True
        wp["improved_at"] = now_iso
        wp["improved_reason"] = "spaced_repetition_mastery"
        strong = profile.setdefault("strong_points", [])
        marker = f"已掌握: {wp['point']}"
        # Dedup: repeated graduations (or replayed history) must not pile
        # up duplicate "已掌握" entries — matches memory.py's merge guard.
        if not any(isinstance(sp, dict) and sp.get("point") == marker for sp in strong):
            strong.append({
                "point": marker,
                "topic": wp.get("topic", ""),
                "first_seen": now_iso,
            })


def update_weak_point_sr(topic: str, point_text: str, score: float, user_id: str,
                         difficulty: int = 3, operation_id: str | None = None,
                         question_evidence: dict | list[dict] | None = None,
                         point_id: str | None = None):
    """Update a stable target, or one unique, exact active label on legacy calls."""
    key = _point_key(point_text)
    if not point_id and not key:
        return False
    applied = False
    with _profile_transaction(user_id) as profile:
        if _get_applied_operation(profile, operation_id) is not None:
            raise ProfileTransactionAbort
        matches = [wp for wp in profile.get("weak_points", []) if isinstance(wp, dict)
                   and active_weak_point(wp) and (not topic or wp.get("topic") == topic)
                   and (wp.get("id") == point_id if point_id else _point_key(wp.get("point")) == key)]
        if len(matches) == 1:
            _apply_point_observation(profile, matches[0], score, difficulty, operation_id,
                                     question_evidence, "stable_id" if point_id else "exact_text")
            applied = True
        if not applied and not operation_id:
            raise ProfileTransactionAbort
        _record_applied_operation(profile, operation_id)
    return applied


def apply_drill_session_sr(topic, user_id, session_id, evidence, legacy_operations):
    """Publish at most one observation per stable point in a non-targeted drill.

    The SQLite SR step can be retried after the profile file was published. All
    point updates and the batch marker share a single atomic profile write.
    """
    from collections import Counter, defaultdict
    from backend.memory_evidence import ensure_identities

    if not evidence:
        return
    operation = f"session-sync:{session_id}:sr:batch"
    with _profile_transaction(user_id) as profile:
        if _get_applied_operation(profile, operation) is not None:
            raise ProfileTransactionAbort
        ensure_identities(profile, user_id)
        by_label = defaultdict(list)
        by_id = {}
        for wp in profile.get("weak_points", []):
            if isinstance(wp, dict) and active_weak_point(wp) and wp.get("topic") == topic:
                by_label[_point_key(wp.get("point"))].append(wp)
                by_id[wp["id"]] = wp
        # When a pre-upgrade per-question sync got interrupted, it may already
        # have credited multiple points via substring matching. Keep that credit
        # without adding another observation to any possibly touched point.
        old_labels = [label for op, label in legacy_operations if label and _get_applied_operation(profile, op) is not None]
        legacy_labels = {_point_key(s) for s in old_labels}
        question_counts = Counter(str(row["question_id"]) for row in evidence)
        groups = defaultdict(list)
        for row in evidence:
            key = _point_key(row.get("weak_point"))
            if row.get("weak_point_id"):
                wp = by_id.get(row["weak_point_id"])  # deleted/disputed/replaced: no text fallback
            else:
                row_score = max(0.0, min(10.0, float(row["score"])))
                wp = by_label[key][0] if row_score < 6 and key and len(by_label[key]) == 1 else None
            target_key = key or (_point_key(wp.get("point")) if wp else "")
            legacy_hit = bool(target_key) and any(
                bool(label) and (label in target_key or target_key in label)
                for label in legacy_labels
            )
            if wp and question_counts[str(row["question_id"])] == 1 and not legacy_hit:
                groups[wp["id"]].append(row)
        for point_id, rows in groups.items():
            wp = by_id[point_id]
            score = sum(row["score"] for row in rows) / len(rows)
            difficulty = round(sum(row.get("difficulty") or 3 for row in rows) / len(rows))
            method = "stable_id" if all(r.get("weak_point_id") for r in rows) else "exact_text"
            _apply_point_observation(profile, wp, score, difficulty, operation, rows, method)
        _record_applied_operation(profile, operation)


def init_sr_for_existing_points(user_id: str):
    """Initialize SR state + mastery/attempts defaults for legacy weak points."""
    with _profile_transaction(user_id) as profile:
        changed = False

        # Topic-level mastery is used as the initial per-WP mastery for legacy
        # entries that pre-date the per-WP field.
        topic_mastery = profile.get("topic_mastery", {})

        for wp in profile.get("weak_points", []):
            if not active_weak_point(wp):
                continue
            if "sr" not in wp:
                wp["sr"] = {
                    "interval_days": 1,
                    "ease_factor": 2.5,
                    "repetitions": 0,
                    "next_review": review_today_iso(),
                    "last_score": None,
                    "consecutive_high": 0,
                }
                changed = True
            if "mastery" not in wp:
                tm = topic_mastery.get(wp.get("topic", ""), {})
                tm_dict = tm if isinstance(tm, dict) else {}
                raw_score = tm_dict.get("score")
                if raw_score is None:
                    raw_score = int((tm_dict.get("level") or 0) * 20) or 20
                wp["mastery"] = int(raw_score)  # 20 = "未证明" 默认值
                changed = True
            if "attempts" not in wp:
                wp["attempts"] = int(wp.get("times_seen", 1))
                changed = True

        if not changed:
            raise ProfileTransactionAbort  # nothing to migrate — skip the save
