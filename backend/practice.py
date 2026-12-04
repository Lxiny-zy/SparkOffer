"""A selected practice focus and a side-by-side view of past answers."""


def resolve_target(user_id, point_id, topic):
    from backend.memory import _load_profile_with_history

    point = next(
        (
            p
            for p in _load_profile_with_history(user_id).get("weak_points", [])
            if p.get("id") == point_id
        ),
        None,
    )
    if point is None:
        raise LookupError("复练目标不存在")
    if point.get("topic") != topic:
        raise ValueError("复练目标与所选领域不一致")
    baseline = next(
        (
            item
            for item in reversed(point.get("evidence", []))
            if item.get("session_id")
        ),
        {},
    )
    return {
        "weak_point_id": point_id,
        "point": point["point"],
        "topic": topic,
        "baseline_session_id": baseline.get("session_id"),
        "baseline_question_ids": [
            q["question_id"] for q in baseline.get("questions", [])
        ],
    }


def comparison(session_id, user_id):
    from backend.storage.sessions import get_session

    current = get_session(session_id, user_id=user_id)
    if current is None:
        raise LookupError("训练记录不存在")
    target = (current.get("meta") or {}).get("practice_target")
    if not target:
        return {"target": None}
    baseline = (
        get_session(target["baseline_session_id"], user_id=user_id)
        if target.get("baseline_session_id")
        else None
    )
    from backend.routers.interview import _answers_from_transcript

    def rows(session, ids=None):
        if not session:
            return []
        answers = {
            str(a["question_id"]): a["answer"]
            for a in _answers_from_transcript(
                session.get("questions", []), session.get("transcript", [])
            )
        }
        scores = {str(s["question_id"]): s for s in session.get("scores", [])}
        return [
            {
                "question": q,
                "answer": answers.get(str(q["id"]), ""),
                "score": scores.get(str(q["id"])),
            }
            for q in session.get("questions", [])
            if ids is None or str(q["id"]) in ids
        ]

    ids = {str(i) for i in target.get("baseline_question_ids", [])} or None
    return {
        "target": target,
        "before": rows(baseline, ids),
        "after": rows(current),
        "baseline_available": baseline is not None,
        "note": "题目和难度可能不同，可以结合两次回答与点评查看变化。",
    }
