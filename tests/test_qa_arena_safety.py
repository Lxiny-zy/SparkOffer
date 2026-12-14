from types import SimpleNamespace

import pytest

import backend.storage.database as database
from backend import qa_arena
from backend.routers import qa_arena as qa_router
from backend.storage import qa_sessions


@pytest.fixture
def isolated_db(tmp_path):
    original_path = database.DB_PATH
    original_conn = getattr(database._local, "conn", None)
    database.DB_PATH = tmp_path / "qa-safety.db"
    database._local.conn = None
    database.init_all_tables()
    try:
        yield
    finally:
        temp_conn = getattr(database._local, "conn", None)
        if temp_conn is not None:
            temp_conn.close()
        database.DB_PATH = original_path
        database._local.conn = original_conn


@pytest.mark.parametrize("session_id", ["../..", "..\\.."])
def test_delete_session_images_refuses_path_traversal(monkeypatch, tmp_path, session_id):
    monkeypatch.setattr(qa_arena.settings, "base_dir", tmp_path)
    sentinel = tmp_path / "data" / "users" / "sentinel" / "keep.txt"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("keep", encoding="utf-8")

    qa_arena.delete_session_images(session_id, "a" * 32)

    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_clear_messages_fences_late_stream_write(isolated_db):
    session_id = qa_sessions.create_session("user-1", "race")["id"]
    version = qa_sessions.get_message_version(session_id, "user-1")
    assert version == 0
    assert qa_sessions.save_message(
        session_id,
        "user-1",
        "user",
        "question",
        expected_message_version=version,
    )

    assert qa_sessions.clear_messages(session_id, "user-1") is True
    assert qa_sessions.save_message(
        session_id,
        "user-1",
        "assistant",
        "late answer",
        expected_message_version=version,
    ) is False
    assert qa_sessions.load_messages(session_id, "user-1", limit=None) == []


def test_message_insert_requires_existing_parent_session(isolated_db):
    assert qa_sessions.save_message(
        "missing", "user-1", "assistant", "orphan"
    ) is False
    count = database.get_db().execute(
        "SELECT COUNT(*) FROM qa_messages"
    ).fetchone()[0]
    assert count == 0


def test_summary_lookup_never_falls_back_to_another_session(monkeypatch, tmp_path):
    monkeypatch.setattr(qa_arena.settings, "base_dir", tmp_path)
    notes = tmp_path / "data" / "qa_notes" / "user-1"
    notes.mkdir(parents=True)
    (notes / "2026-01-01-python-session-one.md").write_text(
        "session one", encoding="utf-8"
    )

    assert qa_arena.get_summary_file("session-two", "user-1") is None
    assert qa_arena.get_summary_file("session-one", "user-1") == (
        "session one",
        "2026-01-01-python-session-one.md",
    )


def test_summary_download_uses_utf8_extended_filename_parameter(monkeypatch):
    filename = "2026-01-01-算法面试-session-one.md"
    monkeypatch.setattr(qa_router.store, "get_session", lambda *_args: {"id": "session-one"})
    monkeypatch.setattr(qa_arena, "get_summary_file", lambda *_args: ("summary", filename))

    response = qa_router.download_summary("session-one", "user-1")

    disposition = response.headers["content-disposition"]
    assert 'filename="2026-01-01--session-one.md"' in disposition
    assert "filename*=UTF-8''" in disposition
    assert "%E7%AE%97%E6%B3%95%E9%9D%A2%E8%AF%95" in disposition
    disposition.encode("latin-1")


def test_oversized_base64_is_rejected_before_decode(monkeypatch):
    monkeypatch.setattr(qa_arena, "MAX_IMAGE_BASE64_CHARS", 4)

    def unexpected_decode(*_args, **_kwargs):
        raise AssertionError("oversized payload must not be decoded")

    monkeypatch.setattr(qa_arena.base64, "b64decode", unexpected_decode)

    assert qa_arena.save_uploaded_images(
        "session", "user", ["data:image/png;base64,AAAAA"]
    ) == []


def test_per_image_and_per_message_upload_caps_are_unchanged(monkeypatch, tmp_path):
    assert qa_arena.MAX_IMAGE_BYTES == 6 * 1024 * 1024
    assert qa_arena.MAX_IMAGES_PER_MESSAGE == 4
    monkeypatch.setattr(qa_arena, "MAX_IMAGE_BYTES", 3)
    monkeypatch.setattr(qa_arena, "MAX_IMAGES_PER_MESSAGE", 2)
    monkeypatch.setattr(qa_arena.settings, "base_dir", tmp_path)

    saved = qa_arena.save_uploaded_images("s", "u", [
        "data:image/png;base64,MTIzNA==",  # 4 bytes: over the test cap
        "data:image/png;base64,YQ==",      # accepted, within the first two
        "data:image/png;base64,Yg==",      # not processed: message cap is 2
    ])

    assert len(saved) == 1
    assert qa_arena.get_image_path("s", "u", saved[0]).read_bytes() == b"a"


def test_history_image_budget_keeps_current_and_recent_turns_atomically(monkeypatch, tmp_path):
    paths = {}
    for name, payload in {"old.png": b"old", "recent.png": b"new!", "current.png": b"now!"}.items():
        path = tmp_path / name
        path.write_bytes(payload)
        paths[name] = path
    monkeypatch.setattr(qa_arena, "get_image_path", lambda _sid, _uid, name: paths.get(name))
    monkeypatch.setattr(qa_arena, "MAX_REQUEST_IMAGE_BYTES", 8)
    history = [
        {"role": "user", "content": "older question", "images": ["old.png"]},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "recent question", "images": ["recent.png"]},
    ]

    bounded, current_urls, omitted, unavailable = qa_arena._bounded_request_history(
        history, ["current.png"], "s", "u"
    )

    assert omitted == 1 and unavailable == 0
    assert current_urls == ["data:image/png;base64,bm93IQ=="]
    assert bounded[0]["images"] == []
    assert "1 张图片本次未发送给模型" in bounded[0]["content"]
    assert bounded[2]["images"] == ["data:image/png;base64,bmV3IQ=="]
    # This is a model-only view; attachment metadata in persisted history stays intact.
    assert history[0]["images"] == ["old.png"]
    assert history[2]["images"] == ["recent.png"]


def test_qa_stream_exposes_omitted_history_images_to_user(monkeypatch, tmp_path):
    import asyncio
    import json

    paths = {}
    for name, payload in {"old.png": b"old", "recent.png": b"new!"}.items():
        path = tmp_path / name
        path.write_bytes(payload)
        paths[name] = path
    monkeypatch.setattr(qa_arena, "get_image_path", lambda _sid, _uid, name: paths.get(name))
    monkeypatch.setattr(qa_arena, "MAX_REQUEST_IMAGE_BYTES", 4)
    monkeypatch.setattr(qa_arena, "_build_memory_context", lambda *_args: _empty_async_string())
    monkeypatch.setattr(qa_arena.store, "save_message", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(qa_arena, "_chunk_text", lambda chunk: chunk.content)
    monkeypatch.setattr(qa_arena, "_chunk_reasoning", lambda _chunk: "")
    monkeypatch.setattr(qa_arena, "get_langchain_llm", lambda: _FakeQAStream())
    from backend import memory
    monkeypatch.setattr(memory, "update_profile_realtime", lambda **_kwargs: None)
    captured = []
    monkeypatch.setattr(_FakeQAStream, "captured", captured, raising=False)

    history = [
        {"role": "user", "content": "older question", "images": ["old.png"]},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "recent question", "images": ["recent.png"]},
    ]

    async def run():
        return [frame async for frame in qa_arena._stream_chat_answer(
            "s", "u", history, "current", message_version=0,
        )]

    frames = asyncio.run(run())
    events = [json.loads(frame.removeprefix("data: ")) for frame in frames if frame.startswith("data: ")]
    messages = captured[0]
    assert any(
        event.get("type") == "stage"
        and "1 张因预算未发送" in event.get("message", "")
        and "会话记录未被删除" in event.get("message", "")
        for event in events
    )
    assert "不要推测图片内容" in messages[1]["content"]
    assert "image_url" in [part["type"] for part in messages[3]["content"]]
    assert history[0]["images"] == ["old.png"]


async def _empty_async_string():
    return ""


class _FakeQAStream:
    captured = []

    async def astream(self, messages):
        self.captured.append(messages)
        yield SimpleNamespace(content="answer")


def test_current_images_must_be_readable_before_model_call(monkeypatch):
    monkeypatch.setattr(qa_arena, "get_image_path", lambda *_args: None)
    with pytest.raises(qa_arena.QAImageUnavailableError, match="当前提问有图片无法读取"):
        qa_arena._bounded_request_history([], ["missing.png"], "s", "u")


def test_current_images_over_request_budget_are_rejected(monkeypatch, tmp_path):
    path = tmp_path / "oversized-current.png"
    path.write_bytes(b"four")
    monkeypatch.setattr(qa_arena, "get_image_path", lambda *_args: path)
    monkeypatch.setattr(qa_arena, "MAX_REQUEST_IMAGE_BYTES", 3)

    with pytest.raises(qa_arena.QAImageBudgetError, match="超过单次请求上限"):
        qa_arena._bounded_request_history([], ["current.png"], "s", "u")


def test_image_data_url_enforces_actual_read_size(monkeypatch, tmp_path):
    path = tmp_path / "growing.png"
    path.write_bytes(b"four")
    monkeypatch.setattr(qa_arena, "MAX_IMAGE_BYTES", 3)
    monkeypatch.setattr(qa_arena, "get_image_path", lambda *_args: path)

    assert qa_arena._image_data_url("s", "u", "growing.png") is None
