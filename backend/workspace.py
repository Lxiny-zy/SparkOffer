"""Explainable daily recommendations built from existing training signals."""
from collections import Counter
from datetime import date
from backend.memory_evidence import active_weak_point
from backend import spaced_repetition as _sr


def recommend_tasks(topics: dict, profile: dict, target: dict | None, day: date | None = None, minutes: int = 60):
    if day is None:
        day = _sr.review_today_date()
    elif isinstance(day, str):
        day = date.fromisoformat(day)
    due = Counter()
    weak = Counter()
    for point in profile.get("weak_points", []):
        topic = point.get("topic")
        if not active_weak_point(point) or topic not in topics:
            continue
        weak[topic] += 1
        if (point.get("sr") or {}).get("next_review", "2000-01-01") <= day.isoformat():
            due[topic] += 1

    candidates = []
    if target:
        remaining = (date.fromisoformat(target["interview_date"]) - day).days if target.get("interview_date") else None
        reason = "根据已保存的岗位要求与匹配分析进行定向训练"
        if remaining is not None and 0 <= remaining <= 7:
            reason = f"距离面试还有 {remaining} 天，优先验证岗位核心要求"
        candidates.append({
            "kind": "jd_prep", "topic": None, "title": f"{target['position']} · 定向训练",
            "reason": reason, "estimated_minutes": 30, "priority": 130 if remaining is not None and 0 <= remaining <= 7 else 95,
            "target": target, "target_version": target["version"],
        })
    mastery = profile.get("topic_mastery") or {}
    focus_text = " ".join(str(item.get("area", "")) for item in ((target or {}).get("preview") or {}).get("focus_areas", []))
    for topic, info in sorted(topics.items()):
        name = info.get("name", topic)
        score = (mastery.get(topic) or {}).get("score")
        known_score = isinstance(score, (float, int)) and not isinstance(score, bool)
        related = bool(target and (name.casefold() in focus_text.casefold() or topic.casefold() in focus_text.casefold()))
        priority = 20 + (20 if related else 0) + min(weak[topic], 5) * 3
        reason = "尚无领域评分，先建立一次训练基线"
        if known_score:
            priority += (100 - max(0, min(100, score))) / 5
            reason = f"当前领域掌握度 {score:g}/100，补充新的作答证据"
        if due[topic]:
            priority += 80
            reason = f"{due[topic]} 个薄弱点已到复习时间，优先检验掌握情况"
        if related:
            reason += "；与目标岗位考察点相关"
        candidates.append({
            "kind": "topic_drill", "topic": topic, "title": f"{name} · {'到期复习' if due[topic] else '专项训练'}",
            "reason": reason, "estimated_minutes": 30, "priority": priority,
            "target": target, "target_version": target["version"] if target else None,
        })
    candidates.sort(key=lambda item: -item["priority"])
    result = []
    total = 0
    for item in candidates:
        remaining = minutes - total
        if item["kind"] == "topic_drill":
            count = 15 if minutes >= 90 and remaining >= 45 else 10 if remaining >= 30 else 5
            item = {**item, "question_count": count, "estimated_minutes": count * 3,
                    "training_format": "quick" if count == 5 else "deep" if count == 15 else "standard"}
        if item["estimated_minutes"] > remaining:
            continue
        result.append(item)
        total += item["estimated_minutes"]
        if len(result) == 6 or minutes - total < 15:
            break
    return result
