"""Unit tests for the SM-2 spaced-repetition core (backend/spaced_repetition.py).

``sm2_update`` is a pure function (no IO) — the single highest-value regression
target in the scheduler: a silent bug here corrupts every user's review interval
and downstream difficulty. ``update_weak_point_sr`` / ``get_due_reviews`` touch
profile IO, so we monkeypatch ``_load_profile`` / ``_save_profile`` to keep these
tests pure, fast, and filesystem-free.

All expected values below are hand-derived from the formulas in the module —
see the inline comments for the arithmetic.
"""
from datetime import date, timedelta


from backend import memory
from backend.routers import interview
from backend.spaced_repetition import (
    review_today_date,
    review_today_iso,
    sm2_update,
    update_weak_point_sr,
    get_due_reviews,
)


# ── sm2_update: score (0-10) → SM-2 quality (0-5) mapping ─────────────────────

def test_score_6_is_pass_boundary():
    # quality = int(6/2) = 3 → pass. reps 0 → first interval = 1 day.
    out = sm2_update({"repetitions": 0, "ease_factor": 2.5}, 6.0)
    assert out["repetitions"] == 1
    assert out["interval_days"] == 1


def test_score_5_is_fail_boundary():
    # quality = int(5/2) = 2 → fail → reset interval to 1, reps to 0.
    out = sm2_update({"repetitions": 4, "interval_days": 30, "ease_factor": 2.5}, 5.0)
    assert out["repetitions"] == 0
    assert out["interval_days"] == 1


# ── sm2_update: interval progression 1 → 3 → int(prev*ef) ─────────────────────

def test_interval_progression_first_three_passes():
    s = sm2_update({"repetitions": 0, "ease_factor": 2.5, "interval_days": 1}, 8.0)
    assert (s["interval_days"], s["repetitions"]) == (1, 1)   # reps 0 → 1 day
    s = sm2_update(s, 8.0)
    assert (s["interval_days"], s["repetitions"]) == (3, 2)   # reps 1 → 3 days
    s = sm2_update(s, 8.0)
    assert (s["interval_days"], s["repetitions"]) == (8, 3)   # round(3 * 2.5) = round(7.5) = 8


def test_fail_resets_repetitions_and_interval():
    out = sm2_update({"repetitions": 5, "interval_days": 60, "ease_factor": 2.8}, 2.0)
    assert out["repetitions"] == 0
    assert out["interval_days"] == 1


# ── sm2_update: ease factor update + 1.3 floor ────────────────────────────────

def test_ease_factor_increases_on_perfect_score():
    # quality 5 → delta = 0.1 - 0*(...) = +0.1
    out = sm2_update({"repetitions": 0, "ease_factor": 2.5}, 10.0)
    assert out["ease_factor"] == 2.6


def test_ease_factor_quality_4_is_neutral():
    # quality 4 → delta = 0.1 - 1*(0.08 + 1*0.02) = 0.1 - 0.10 = 0.0
    out = sm2_update({"repetitions": 0, "ease_factor": 2.5}, 8.0)
    assert out["ease_factor"] == 2.5


def test_ease_factor_clamped_at_1_3():
    # quality 0 → delta = 0.1 - 5*(0.08 + 5*0.02) = 0.1 - 0.9 = -0.8.
    # 1.3 - 0.8 = 0.5, must clamp up to the 1.3 floor.
    out = sm2_update({"repetitions": 0, "ease_factor": 1.3}, 0.0)
    assert out["ease_factor"] == 1.3


# ── sm2_update: next_review date ──────────────────────────────────────────────

def test_next_review_is_today_plus_interval():
    out = sm2_update({"repetitions": 1, "ease_factor": 2.5, "interval_days": 1}, 8.0)
    expected = (review_today_date() + timedelta(days=out["interval_days"])).isoformat()
    assert out["next_review"] == expected


# ── update_weak_point_sr: mastery contribution + EWMA ─────────────────────────

def _profile_with(weak_points):
    return {"weak_points": weak_points, "strong_points": []}


def _patch_profile(monkeypatch, profile):
    monkeypatch.setattr("backend.spaced_repetition._load_profile", lambda uid: profile)
    monkeypatch.setattr("backend.spaced_repetition._save_profile", lambda p, uid: None)


def test_mastery_contribution_first_time(monkeypatch):
    prof = _profile_with([{"point": "对 gil 理解不深", "topic": "python"}])
    _patch_profile(monkeypatch, prof)
    update_weak_point_sr("python", " 对 GIL 理解不深 ", 10.0, "u", difficulty=5)
    # contribution = (5/5)*(10/10)*100 = 100; no prior mastery → round(100)
    assert prof["weak_points"][0]["mastery"] == 100


def test_mastery_ewma_blend(monkeypatch):
    prof = _profile_with([{"point": "gil", "topic": "python", "mastery": 50}])
    _patch_profile(monkeypatch, prof)
    update_weak_point_sr("python", "gil", 10.0, "u", difficulty=5)
    # 0.7*50 + 0.3*100 = 65
    assert prof["weak_points"][0]["mastery"] == 65


def test_only_unique_exact_label_can_credit_a_weak_point(monkeypatch):
    prof = _profile_with([
        {"point": "gil 释放时机", "topic": "python"},
        {"point": "gil", "topic": "python"},
        {"point": "asyncio 调度", "topic": "python"},
    ])
    _patch_profile(monkeypatch, prof)
    update_weak_point_sr("python", "gil", 8.0, "u", difficulty=3)
    assert "mastery" not in prof["weak_points"][0]
    assert "mastery" in prof["weak_points"][1]
    assert "mastery" not in prof["weak_points"][2]


def test_ordinary_drill_sr_is_per_session_per_point_and_replay_safe(monkeypatch):
    from backend.spaced_repetition import apply_drill_session_sr

    prof = _profile_with([{"point": label, "topic": "python"}
                          for label in ("GIL", "GIL contention", "Locks", "DUP", "dup")])
    prof["weak_points"][0]["id"] = "frozen-gil-id"
    _patch_profile(monkeypatch, prof)

    def row(qid, label, score):
        return {"question_id": qid, "weak_point": label, "score": score, "difficulty": 3,
                **({"weak_point_id": "frozen-gil-id"} if label.strip().lower() == "gil" else {})}

    observations = [row(1, "gil", 9), row(2, "GIL ", 8), row(3, " Gil", 7), row(4, "locks", 4),
                    row(5, "dup", 9), row(6, "contention", 8), row(7, "gil", 0), row("7", "gil", 0)]
    for attempt in (observations, list(reversed(observations))):
        apply_drill_session_sr("python", "u", "s1", attempt, [])
    gil, near, lock, *ambiguous = prof["weak_points"]
    assert gil["attempts"] == gil["sr"]["consecutive_high"] == 1 and gil["sr"]["last_score"] == 8
    assert not gil.get("improved") and [r["question_id"] for r in gil["evidence"][0]["questions"]] == [1, 2, 3]
    assert lock["attempts"] == 1 and lock["sr"]["last_score"] == 4
    assert all("sr" not in wp for wp in [near, *ambiguous])
    for sid in ("s2", "s3"):
        apply_drill_session_sr("python", "u", sid, observations, [])
    assert gil["improved"] and gil["sr"]["consecutive_high"] == 3 and gil["attempts"] == 3


def test_preupgrade_partial_drill_sr_does_not_recredit_an_old_substring_match(monkeypatch):
    from backend.spaced_repetition import apply_drill_session_sr

    prof = _profile_with([{"point": "GIL contention", "topic": "python", "attempts": 1},
                          {"point": "Locks", "topic": "python"}])
    _patch_profile(monkeypatch, prof)
    prof["_applied_operations"] = {"old-q1": {"applied_at": "previous"}}
    rows = [{"question_id": i, "weak_point": label, "score": 4, "difficulty": 3}
            for i, label in enumerate(("GIL", "GIL contention", "Locks"))]
    apply_drill_session_sr("python", "u", "partly-applied", rows, [("old-q1", "GIL")])
    assert prof["weak_points"][0]["attempts"] == 1 and "sr" not in prof["weak_points"][0]
    assert prof["weak_points"][1]["attempts"] == 1


def test_topic_filter_skips_other_topics(monkeypatch):
    prof = _profile_with([{"point": "gil", "topic": "java"}])
    saved = []
    monkeypatch.setattr("backend.spaced_repetition._load_profile", lambda uid: prof)
    monkeypatch.setattr("backend.spaced_repetition._save_profile", lambda p, uid: saved.append(p))
    result = update_weak_point_sr("python", "gil", 8.0, "u", difficulty=3)
    assert result is False
    assert saved == []  # nothing matched → no write


# ── update_weak_point_sr: graduation after 3 consecutive high scores ─────────

def test_operation_id_prevents_reapplying_sr_update(monkeypatch):
    prof = _profile_with([{"point": "gil", "topic": "python"}])
    _patch_profile(monkeypatch, prof)

    first = update_weak_point_sr(
        "python", "gil", 8.0, "u", difficulty=3,
        operation_id="session-sync:s1:sr:0:1",
    )
    second = update_weak_point_sr(
        "python", "gil", 8.0, "u", difficulty=3,
        operation_id="session-sync:s1:sr:0:1",
    )

    assert first is True
    assert second is False
    assert prof["weak_points"][0]["attempts"] == 1
    assert prof["weak_points"][0]["sr"]["repetitions"] == 1
    assert list(prof["_applied_operations"]) == ["session-sync:s1:sr:0:1"]


def test_reordered_scores_with_numeric_string_ids_do_not_reapply_sr(monkeypatch):
    prof = _profile_with([
        {"point": "alpha", "topic": "python"},
        {"point": "beta", "topic": "python"},
    ])
    _patch_profile(monkeypatch, prof)
    questions = [
        {"id": 1, "question": "first"},
        {"id": 2, "question": "second"},
    ]
    first_scores = [
        {"question_id": 1, "weak_point": "alpha", "score": 8.0},
        {"question_id": 2, "weak_point": "beta", "score": 8.0},
    ]
    retry_scores = [
        {"question_id": "2", "weak_point": "beta", "score": 8.0},
        {"question_id": "1", "weak_point": "alpha", "score": 8.0},
    ]
    operation_ids = []

    for score_rows in (first_scores, retry_scores):
        pass_ids = []
        for index, row in enumerate(score_rows):
            operation_id = interview._sr_operation_id(
                "reordered", row, questions, index,
            )
            pass_ids.append(operation_id)
            update_weak_point_sr(
                "python",
                row["weak_point"],
                row["score"],
                "u",
                operation_id=operation_id,
            )
        operation_ids.append(set(pass_ids))

    assert operation_ids[0] == operation_ids[1]
    assert [wp["attempts"] for wp in prof["weak_points"]] == [1, 1]
    assert [wp["sr"]["repetitions"] for wp in prof["weak_points"]] == [1, 1]
    assert set(prof["_applied_operations"]) == operation_ids[0]


def test_unconfirmed_sr_operations_survive_journal_soft_limit(monkeypatch):
    prof = _profile_with([])
    prof["_applied_operations"] = {
        "old-confirmed": {
            "applied_at": "2000-01-01T00:00:00",
            "confirmed_at": "2000-01-01T00:00:00",
        },
    }
    _patch_profile(monkeypatch, prof)
    pending_ids = {
        f"session-sync:pending-{index}:sr"
        for index in range(memory._PROFILE_OPERATIONS_LIMIT + 1)
    }

    for operation_id in pending_ids:
        update_weak_point_sr(
            "python", "missing", 8.0, "u", operation_id=operation_id,
        )

    operations = prof["_applied_operations"]
    assert "old-confirmed" not in operations
    assert set(operations) == pending_ids
    assert len(operations) > memory._PROFILE_OPERATIONS_LIMIT


def test_graduation_after_third_pass_with_high_score(monkeypatch):
    prof = _profile_with([{
        "point": "gil", "topic": "python",
        "sr": {
            "repetitions": 2,
            "interval_days": 3,
            "ease_factor": 2.5,
            "consecutive_high": 2,
            "last_score": 8.0,
        },
    }])
    _patch_profile(monkeypatch, prof)
    update_weak_point_sr("python", "gil", 8.0, "u", difficulty=3)
    wp = prof["weak_points"][0]
    assert wp.get("improved") is True
    assert any("已掌握" in sp["point"] for sp in prof["strong_points"])


def test_no_graduation_when_score_below_7(monkeypatch):
    prof = _profile_with([{
        "point": "gil", "topic": "python",
        "sr": {"repetitions": 2, "interval_days": 3, "ease_factor": 2.5},
    }])
    _patch_profile(monkeypatch, prof)
    update_weak_point_sr("python", "gil", 6.0, "u", difficulty=3)  # pass (q=3) but 6 < 7
    wp = prof["weak_points"][0]
    assert wp.get("improved") is not True
    assert wp["sr"]["repetitions"] == 3  # reps still advanced


# ── get_due_reviews: filtering + hardest-first ordering ───────────────────────

def test_due_reviews_filters_and_sorts_hardest_first(monkeypatch):
    today = review_today_iso()
    future = (review_today_date() + timedelta(days=10)).isoformat()
    prof = {"weak_points": [
        {"point": "due-easy", "topic": "python", "sr": {"next_review": today, "ease_factor": 2.8}},
        {"point": "due-hard", "topic": "python", "sr": {"next_review": today, "ease_factor": 1.4}},
        {"point": "not-due", "topic": "python", "sr": {"next_review": future, "ease_factor": 2.0}},
        {"point": "graduated", "topic": "python", "improved": True,
         "sr": {"next_review": today, "ease_factor": 1.5}},
    ]}
    monkeypatch.setattr("backend.spaced_repetition._load_profile", lambda uid: prof)
    due = get_due_reviews("u", topic="python")
    points = [wp["point"] for wp in due]
    # not-due excluded, graduated excluded; lowest ease_factor (hardest) first.
    assert points == ["due-hard", "due-easy"]


def test_due_reviews_topic_filter(monkeypatch):
    today = review_today_iso()
    prof = {"weak_points": [
        {"point": "py", "topic": "python", "sr": {"next_review": today, "ease_factor": 2.0}},
        {"point": "jv", "topic": "java", "sr": {"next_review": today, "ease_factor": 2.0}},
    ]}
    monkeypatch.setattr("backend.spaced_repetition._load_profile", lambda uid: prof)
    due = get_due_reviews("u", topic="java")
    assert [wp["point"] for wp in due] == ["jv"]


# ── regression: init_sr_for_existing_points → update_weak_point_sr ───────────

def test_update_after_init_does_not_crash_on_null_last_score(monkeypatch):
    """init writes ``last_score: None``; the next update must treat it as no
    history. Before the fix, ``.get("last_score", 0) >= 7`` returned None and
    raised TypeError, failing every drill sync for that topic (found in
    production: every weak point of the main account was in this state)."""
    from backend.spaced_repetition import init_sr_for_existing_points

    prof = {"weak_points": [
        {"point": "GIL 与多线程", "topic": "python"},
        # Shape already persisted in production by the old init (no consecutive_high).
        {"point": "缓存一致性", "topic": "python",
         "sr": {"interval_days": 1, "ease_factor": 2.5, "repetitions": 0,
                "next_review": date.today().isoformat(), "last_score": None}},
    ]}
    monkeypatch.setattr("backend.spaced_repetition._load_profile", lambda uid: prof)
    monkeypatch.setattr("backend.spaced_repetition._save_profile", lambda p, uid: None)

    init_sr_for_existing_points("u")
    assert prof["weak_points"][0]["sr"]["consecutive_high"] == 0

    assert update_weak_point_sr("python", "GIL 与多线程", 8.0, "u")
    assert update_weak_point_sr("python", "缓存一致性", 8.0, "u")
    assert [wp["sr"]["consecutive_high"] for wp in prof["weak_points"]] == [1, 1]
