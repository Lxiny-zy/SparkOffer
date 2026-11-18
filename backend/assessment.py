"""Keep score aggregation and missing-reference handling in ordinary code."""

import math


def reconcile_scores(scores, overall, questions, answers):
    """Only this request's answered, uniquely scored questions enter the mean."""
    answer_map = {str(a["question_id"]): str(a.get("answer") or "") for a in answers}
    grouped = {}
    for row in scores:
        grouped.setdefault(str(row.get("question_id")), []).append(row)
    final = []
    for question in questions:
        qid = str(question["id"])
        rows = grouped.get(qid, [])
        row = dict(rows[0]) if len(rows) == 1 else {}
        value = row.get("score")
        answered = bool(answer_map.get(qid, "").strip())
        valid = (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and 0 <= value <= 10
        )
        row.update(
            question_id=question["id"],
            difficulty=question.get("difficulty", 3),
            score=value if valid and answered and not row.get("skipped") else None,
            skipped=not answered,
        )
        if not answered or row["score"] is None:
            row["weak_point"] = None
        if not answered:
            row.update(
                assessment="未作答",
                faithfulness_score=None,
                answer_relevance_score=None,
            )
        final.append(row)
    values = [row["score"] for row in final if row["score"] is not None]
    summary = {
        **overall,
        "avg_score": round(sum(values) / len(values), 1) if values else None,
        "score_aggregation": {
            "scored": len(values),
            "answered": sum(
                bool(answer_map.get(str(q["id"]), "").strip()) for q in questions
            ),
            "total": len(questions),
        },
    }
    if not values:
        summary.update(new_weak_points=[], new_strong_points=[])
    return final, summary


def finalize_assessment(result, questions, answers, references):
    """Normalize a parsed score batch without imposing citation or rubric rules."""
    result = {**result, "scores": [dict(row) for row in result["scores"]]}
    for row in result["scores"]:
        if not references.get(str(row["question_id"])):
            row["faithfulness_score"] = None
    result["scores"], result["overall"] = reconcile_scores(
        result["scores"], result["overall"], questions, answers
    )
    return result
