"""Stable observation identities and user review, separate from mastery scores."""
import copy
import math
import uuid
from datetime import datetime, timezone


def active_weak_point(point: dict) -> bool:
    return not point.get("improved") and point.get("review_status") != "disputed"


def ensure_identities(profile, user_id):
    seen = set()
    for index, point in enumerate(profile.get("weak_points", [])):
        if not isinstance(point, dict):
            continue
        if not point.get("id") or point["id"] in seen:
            identity = f"{user_id}|{point.get('topic')}|{point.get('first_seen')}|{point.get('point')}|{index}"
            point["id"] = uuid.uuid5(uuid.NAMESPACE_URL, identity).hex
        seen.add(point["id"])


def snapshot_points(profile):
    return {point["id"]: copy.deepcopy(point) for point in profile.get("weak_points", []) if isinstance(point, dict) and point.get("id")}


def score_evidence(questions, scores, topic):
    """Link only unambiguous question IDs; never infer a question from its order."""
    by_id = {}
    for question in questions:
        by_id.setdefault(str(question.get("id")), []).append(question)
    result = []
    for row in scores:
        matches = by_id.get(str(row.get("question_id")), [])
        score = row.get("score")
        if len(matches) != 1 or row.get("skipped") or isinstance(score, bool) or not isinstance(score, (int, float)):
            continue
        if not math.isfinite(score) or not 0 <= score <= 10 or not isinstance(row.get("weak_point"), str):
            continue
        result.append({"question_id": matches[0]["id"], "score": score,
                       "difficulty": row.get("difficulty", matches[0].get("difficulty")),
                       "assessment": str(row.get("assessment") or "")[:4000],
                       "weak_point": row["weak_point"].strip(), "topic": topic})
    return result


def record_observations(profile, before, user_id, operation_id, mode, now, question_evidence=()):
    ensure_identities(profile, user_id)
    session_id = None
    if operation_id and operation_id.startswith("session-sync:"):
        session_id = operation_id.split(":", 2)[1]
    for point in profile.get("weak_points", []):
        old = before.get(point["id"], {})
        fields = ("point", "times_seen", "improved", "last_seen", "mastery")
        if old and all(point.get(key) == old.get(key) for key in fields):
            continue
        observations = point.setdefault("evidence", [])
        key = operation_id or f"observation:{now}"
        if any(item.get("operation_id") == key for item in observations):
            continue
        observations.append({"operation_id": key, "source": "training", "session_id": session_id,
                             "mode": mode, "observed_at": now, "point": point.get("point"),
                             "rule_version": "memory-observation-v2",
                             "questions": [entry for entry in question_evidence
                                           if entry["topic"] == point.get("topic") and entry["weak_point"].casefold() == str(point.get("point", "")).strip().casefold()]})


def review_point(user_id, point_id, *, disputed, note, expected_point):
    from backend.memory import profile_transaction
    with profile_transaction(user_id) as profile:
        ensure_identities(profile, user_id)
        point = next((item for item in profile.get("weak_points", []) if item.get("id") == point_id), None)
        if point is None:
            raise LookupError("薄弱点不存在")
        if point.get("point") != expected_point:
            raise ValueError("该条反馈已更新，请刷新后核对")
        point["review_status"] = "disputed" if disputed else "accepted"
        point["user_note"] = note.strip()
        point.setdefault("user_reviews", []).append({"source": "user_correction", "disputed": disputed,
            "note": note.strip(), "point": point["point"], "at": datetime.now(timezone.utc).isoformat()})
    return point


def reviewed_memory_text(content, topic, profile):
    """Respect corrections immediately; stale vector rows stay historical evidence.

    Exact disputed weak-point hits are excluded; larger historical summaries
    containing the observation are retained with its current review status.
    """
    disputed = [point for point in profile.get("weak_points", [])
                if point.get("review_status") == "disputed" and point.get("point")
                and (not topic or point.get("topic") == topic)]
    for point in disputed:
        if content.strip() == point["point"].strip():
            return None
        if point["point"] in content:
            return "[历史记录中有用户已标记不准确的判断，不作为当前能力结论] " + content
    return content
