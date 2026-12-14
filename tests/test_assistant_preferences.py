"""Preference extraction must not turn a complaint into its opposite."""
from uuid import uuid4

import pytest

from backend import assistant, memory


@pytest.mark.parametrize(
    ("message", "key", "initial", "expected"),
    [
        ("你回答怎么这么详细？", "response_style", "简洁", "简洁"),
        ("回复不要那么详细", "response_style", "简洁", "简洁"),
        ("题目别太难", "preferred_difficulty", "简单", "简单"),
        ("你反馈太直接了", "feedback_style", "鼓励型", "鼓励型"),
        ("节奏不要这么快", "interview_pace", "慢", "慢"),
    ],
)
def test_complaints_and_negated_requests_do_not_overwrite_preferences(
    message, key, initial, expected
):
    user_id = f"assistant-preference-{uuid4().hex}"
    with memory.profile_transaction(user_id) as profile:
        profile["preferences"][key] = initial

    assistant._extract_and_update_preferences(message, user_id)

    assert memory._load_profile(user_id)["preferences"][key] == expected


@pytest.mark.parametrize(
    ("message", "key", "expected"),
    [
        ("请以后回答简洁一点", "response_style", "简洁"),
        ("回答详细一些", "response_style", "详细"),
        ("希望题目难一点", "preferred_difficulty", "困难"),
        ("反馈直接一点", "feedback_style", "直接"),
        ("希望节奏慢一些", "interview_pace", "慢"),
    ],
)
def test_explicit_positive_preferences_are_still_saved(message, key, expected):
    user_id = f"assistant-preference-{uuid4().hex}"

    assistant._extract_and_update_preferences(message, user_id)

    assert memory._load_profile(user_id)["preferences"][key] == expected


@pytest.mark.parametrize(
    "message",
    [
        "不要重点练习 Redis，先聊算法",
        "不想专注复习系统设计",
        "不用重点练习 Redis",
        "别总是重点训练 MySQL",
    ],
)
def test_negated_focus_topic_is_not_saved(message):
    user_id = f"assistant-preference-{uuid4().hex}"

    assistant._extract_and_update_preferences(message, user_id)

    assert memory._load_profile(user_id)["preferences"]["focus_topics"] == []


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("重点练习 Redis，顺便聊聊别的", ["Redis"]),
        ("专注复习 MySQL 索引。明天再看别的", ["MySQL 索引"]),
        ("不要重点练习 Redis，重点练习操作系统", ["操作系统"]),
    ],
)
def test_focus_topic_stops_at_clause_delimiters(message, expected):
    user_id = f"assistant-preference-{uuid4().hex}"

    assistant._extract_and_update_preferences(message, user_id)

    assert memory._load_profile(user_id)["preferences"]["focus_topics"] == expected
