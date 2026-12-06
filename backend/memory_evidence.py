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
        fields = ("point", "topic", "times_seen", "improved", "last_seen", "mastery")
        if old and all(point.get(key) == old.get(key) for key in fields):
            continue
        observations = point.setdefault("evidence", [])
        key = operation_id or f"observation:{now}"
        if any(item.get("operation_id") == key for item in observations):
            continue
        # This alias comes only from the locked before-snapshot of this exact
        # entity, not an LLM's proposed wording or another point's history.
        previous = {}
        if (old.get("id") == point["id"] and isinstance(old.get("point"), str) and old["point"].strip()
                and (old["point"] != point.get("point") or old.get("topic") != point.get("topic"))):
            previous = {"previous_point": old["point"], "previous_topic": old.get("topic")}
        observations.append({"operation_id": key, "source": "training", "session_id": session_id,
                             "mode": mode, "observed_at": now, "point": point.get("point"), "topic": point.get("topic"), **previous,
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
    if not isinstance(content, str):
        return content
    folded_content = content.strip().casefold()
    disputed = [point for point in profile.get("weak_points", [])
                if isinstance(point, dict) and point.get("review_status") == "disputed"
                and (not topic or point.get("topic") == topic)]
    for point in disputed:
        aliases = []
        if isinstance(point.get("point"), str) and point["point"].strip():
            aliases.append(point["point"].strip())
        for rev in point.get("user_reviews", []) or []:
            if isinstance(rev, dict) and rev.get("disputed") is True and isinstance(rev.get("point"), str) and rev["point"].strip():
                aliases.append(rev["point"].strip())
        for alias in aliases:
            folded_alias = alias.casefold()
            if folded_content == folded_alias:
                return None
            if folded_alias in folded_content:
                return "[历史记录中有用户已标记不准确的判断，不作为当前能力结论] " + content
    return content


class WeakVectorView:
    """Resolve derived vector claims against one tenant's current profile snapshot."""

    def __init__(self, profile, *, operation_id=None):
        self.points = {}
        self.owners = {}
        self.historical = {}
        self.committed = {}
        for point in profile.get("weak_points", []):
            if not isinstance(point, dict) or not isinstance(point.get("id"), str):
                continue
            pid, current = point["id"], self._text(point.get("point"))
            topic = point.get("topic") or None
            if not pid or not current:
                continue
            self.points[pid] = point
            aliases = {(topic, current)}
            for field in ("evidence", "user_reviews"):
                items = point.get(field)
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict) or not (label := self._text(item.get("point"))):
                        continue
                    observation_topic = (item.get("topic", topic) or None) if field == "evidence" else topic
                    aliases.add((observation_topic, label))
                    if field == "evidence" and (old := self._text(item.get("previous_point"))):
                        aliases.add((item.get("previous_topic") or None, old))
                    if (field == "evidence" and operation_id and item.get("operation_id") == operation_id
                            and observation_topic == topic and label == current and active_weak_point(point)):
                        self.committed[pid] = point
            for scope, label in aliases:
                self.owners.setdefault((scope, label), set()).add(pid)
                if scope != topic or label != current or not active_weak_point(point):
                    self.historical.setdefault(scope, set()).add(label)

    @staticmethod
    def _text(value):
        return value.strip().casefold() if isinstance(value, str) else ""

    def resolve(self, content, topic, metadata):
        """A stale bound row never falls back to another entity by wording."""
        label = self._text(content)
        if not label or metadata.get("weak_point_binding") == "unresolved":
            return None
        if "weak_point_id" in metadata:
            pid = metadata["weak_point_id"]
            if not isinstance(pid, str) or not pid:
                return None
        else:
            # Legacy rows have no attributable ID. Only a unique exact label
            # in the *same* topic, with no competing historical owner, qualifies.
            owners = self.owners.get((topic or None, label), set())
            if len(owners) != 1:
                return None
            pid = next(iter(owners))
        point = self.points.get(pid)
        if (point and active_weak_point(point) and (point.get("topic") or None) == (topic or None)
                and self._text(point.get("point")) == label):
            return point
        return None

    def history_text(self, content, topic):
        # Do not drop a whole session or compare text across topics. Its vector
        # represents a historical artifact, not proof of the user's current state.
        label = self._text(content)
        if any(old in label for old in self.historical.get(topic or None, ())):
            return "[历史记录，所含旧判断不作为当前薄弱点] " + content
        return content
