"""extract_complete_objects is the incremental parser behind question-by-question
SSE rendering and the JSON-salvage path of every question generator, so a
regression here silently drops or duplicates questions."""
import json

from backend.utils.stream_parser import extract_complete_objects


def test_complete_array_yields_all_objects():
    objs, _ = extract_complete_objects('[{"id": 1}, {"id": 2}]')
    assert objs == [{"id": 1}, {"id": 2}]


def test_truncated_tail_keeps_only_closed_objects_and_returns_remainder():
    objs, rest = extract_complete_objects('[{"id": 1}, {"id": 2, "q": "Wha')
    assert objs == [{"id": 1}]
    assert rest == '{"id": 2, "q": "Wha'


def test_braces_and_escaped_quotes_inside_strings_do_not_split_objects():
    payload = [{"q": 'use {} and "quotes" \\ here', "a": "}{"}, {"id": 2}]
    objs, _ = extract_complete_objects(json.dumps(payload))
    assert objs == payload


def test_nested_objects_are_returned_whole():
    payload = [{"id": 1, "meta": {"tags": [{"k": "v"}]}}]
    objs, _ = extract_complete_objects(json.dumps(payload))
    assert objs == payload


def test_markdown_code_fence_is_stripped():
    objs, _ = extract_complete_objects('```json\n[{"id": 1}]\n```')
    assert objs == [{"id": 1}]


def test_leading_prose_before_array_is_skipped():
    objs, _ = extract_complete_objects('Here are the questions:\n[{"id": 1}]')
    assert objs == [{"id": 1}]


def test_no_array_yet_returns_input_unchanged():
    text = "Thinking about the questions"
    assert extract_complete_objects(text) == ([], text)


def test_invalid_object_is_skipped_but_later_objects_survive():
    objs, _ = extract_complete_objects('[{"id": 1,}, {"id": 2}]')
    assert objs == [{"id": 2}]


def test_streaming_prefixes_are_monotonic():
    """Callers emit objects[emitted_count:] on each chunk, so a longer prefix
    must never yield fewer objects or reorder earlier ones."""
    full = json.dumps([{"id": i, "q": f"question {{{i}}}"} for i in range(1, 6)])
    previous: list[dict] = []
    for end in range(1, len(full) + 1):
        objs, _ = extract_complete_objects(full[:end])
        assert objs[: len(previous)] == previous
        previous = objs
    assert [o["id"] for o in previous] == [1, 2, 3, 4, 5]
