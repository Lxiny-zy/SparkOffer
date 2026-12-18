"""问答演练场 — 自由问答 + 长期记忆 + 背诵卡片式总结导出。"""

import asyncio
import base64
import json
import logging
import re
import threading
import time
import uuid
import weakref
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from pathlib import Path

from backend.config import settings
from backend.llm_provider import get_langchain_llm
from backend.storage import qa_sessions as store
from backend.context_assembler import ContextBudgetExceeded
from backend.prompts._common import escape_xml_tags
from backend.prompts.qa_arena import (
    QA_ARENA_SYSTEM,
    SUMMARY_SYSTEM,
    SUMMARY_USER_TEMPLATE,
)
from backend.utils import request_context
from backend.utils.files import atomic_write_text
from backend.utils.sse_helpers import (
    chunk_text as _chunk_text,
    chunk_reasoning as _chunk_reasoning,
    iter_chunks_with_idle,
    iter_llm_stream,
)

logger = logging.getLogger("uvicorn")
_LEADING_THINK_RE = re.compile(r"\A(?:\s*<think>[\s\S]*?</think>)+\s*", re.IGNORECASE)

_turn_locks: "weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock]" = (
    weakref.WeakValueDictionary()
)
_turn_locks_guard = threading.Lock()


def _get_turn_lock(user_id: str, session_id: str) -> asyncio.Lock:
    key = (user_id, session_id)
    with _turn_locks_guard:
        lock = _turn_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _turn_locks[key] = lock
        return lock

# ── Multimodal image attachments ──
# Uploaded images are saved as files under the per-user data dir (the DB stores
# only filenames, kept lean) and re-encoded to base64 data URLs when fed to the
# vision model — the model provider is external and can't fetch our auth-protected
# serve endpoint, so it must receive the bytes inline.

_IMAGE_EXT_BY_MIME = {
    "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif",
}
_MIME_BY_EXT = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "webp": "image/webp", "gif": "image/gif",
}
MAX_IMAGE_BYTES = 6 * 1024 * 1024   # 6MB per image
MAX_IMAGES_PER_MESSAGE = 4
# One request carries at most one message's worth of full-size attachments.
# Current-turn images have priority; historical turns are added newest-first
# and only as complete groups. This caps decoded payload at 24 MiB (about
# 32 MiB of retained base64 text), regardless of chat length.
MAX_REQUEST_IMAGE_BYTES = MAX_IMAGE_BYTES * MAX_IMAGES_PER_MESSAGE
MAX_IMAGE_BASE64_CHARS = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
MAX_USER_UPLOAD_BYTES = 128 * 1024 * 1024   # 128 MiB per-user total disk quota
MAX_USER_UPLOAD_FILES = 500                 # 500 images per-user total count quota
_DATA_URL_RE = re.compile(r"^data:(image/[\w.+-]+);base64,(.+)$", re.DOTALL)
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")

_upload_quota_locks: dict[str, threading.Lock] = {}
_upload_quota_locks_guard = threading.Lock()


class QAUploadQuotaExceededError(ValueError):
    """Raised when a user's qa_uploads directory exceeds its disk or file-count cap."""


def _get_upload_quota_lock(user_id: str) -> threading.Lock:
    with _upload_quota_locks_guard:
        lock = _upload_quota_locks.get(user_id)
        if lock is None:
            lock = threading.Lock()
            _upload_quota_locks[user_id] = lock
        return lock


def _user_qa_upload_usage(user_id: str) -> tuple[int, int]:
    root = (settings.user_data_dir(user_id) / "qa_uploads").resolve()
    if not root.exists():
        return 0, 0
    total_files = 0
    total_bytes = 0
    for item in root.rglob("*"):
        try:
            if item.is_file():
                total_files += 1
                total_bytes += item.stat().st_size
        except OSError:
            continue
    return total_files, total_bytes


def _enforce_upload_quota(existing_files: int, existing_bytes: int, add_files: int, add_bytes: int) -> None:
    if add_files <= 0:
        return
    if existing_files + add_files > MAX_USER_UPLOAD_FILES:
        raise QAUploadQuotaExceededError(
            f"问答附图数量已达上限（单用户最多 {MAX_USER_UPLOAD_FILES} 张），请清理历史会话图片后再上传"
        )
    if existing_bytes + add_bytes > MAX_USER_UPLOAD_BYTES:
        raise QAUploadQuotaExceededError(
            f"问答附图存储空间不足（单用户上限 {MAX_USER_UPLOAD_BYTES // (1024 * 1024)} MiB），请清理历史会话图片后再上传"
        )


def check_user_upload_quota(user_id: str, data_urls: list[str] | None) -> None:
    """Fast pre-check before starting an SSE stream so HTTP callers receive 413."""
    if not data_urls:
        return
    add_files = 0
    add_bytes = 0
    for url in data_urls[:MAX_IMAGES_PER_MESSAGE]:
        if not isinstance(url, str):
            continue
        m = _DATA_URL_RE.match(url)
        if not m or m.group(1).lower() not in _IMAGE_EXT_BY_MIME:
            continue
        encoded = m.group(2)
        if len(encoded) > MAX_IMAGE_BASE64_CHARS:
            continue
        est = _data_url_decoded_size(url)
        if 0 < est <= MAX_IMAGE_BYTES:
            add_files += 1
            add_bytes += est
    if add_files <= 0:
        return
    with _get_upload_quota_lock(user_id):
        existing_files, existing_bytes = _user_qa_upload_usage(user_id)
        _enforce_upload_quota(existing_files, existing_bytes, add_files, add_bytes)


def _session_upload_dir(user_id: str, session_id: str) -> Path:
    root = (settings.user_data_dir(user_id) / "qa_uploads").resolve()
    candidate = (root / session_id).resolve()
    if candidate == root or root not in candidate.parents:
        raise ValueError("Invalid QA session upload path")
    return candidate


def _qa_uploads_dir(user_id: str, session_id: str) -> Path:
    d = _session_upload_dir(user_id, session_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def delete_session_images(session_id: str, user_id: str) -> None:
    """Remove all uploaded images for a session — called when the session or its
    messages are deleted, so image files don't orphan on disk."""
    import shutil
    try:
        d = _session_upload_dir(user_id, session_id)
    except ValueError:
        logger.warning("Refusing to delete unsafe QA upload path for session %r", session_id)
        return
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)


def delete_uploaded_images(session_id: str, user_id: str, names: list[str]) -> None:
    try:
        directory = _session_upload_dir(user_id, session_id)
    except ValueError:
        return
    for name in names:
        if not _SAFE_NAME_RE.fullmatch(name):
            continue
        try:
            (directory / name).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Failed to remove orphaned QA image %s: %s", name, exc)


def save_uploaded_images(session_id: str, user_id: str, data_urls: list[str] | None) -> list[str]:
    """Decode base64 image data URLs, persist to disk, return the stored filenames.

    Silently skips entries that aren't a supported image data URL, fail to decode,
    or exceed the per-image size cap — a bad attachment never blocks the text turn.
    Raises QAUploadQuotaExceededError (a ValueError) when the user's total upload
    storage quota would be exceeded.
    """
    decoded: list[tuple[str, bytes]] = []
    for url in (data_urls or [])[:MAX_IMAGES_PER_MESSAGE]:
        if not isinstance(url, str):
            continue
        m = _DATA_URL_RE.match(url)
        if not m:
            continue
        ext = _IMAGE_EXT_BY_MIME.get(m.group(1).lower())
        if not ext:
            continue
        encoded = m.group(2)
        if len(encoded) > MAX_IMAGE_BASE64_CHARS:
            continue
        try:
            raw = base64.b64decode(encoded, validate=True)
        except Exception:
            continue
        if not raw or len(raw) > MAX_IMAGE_BYTES:
            continue
        decoded.append((ext, raw))

    if not decoded:
        return []

    saved: list[str] = []
    with _get_upload_quota_lock(user_id):
        existing_files, existing_bytes = _user_qa_upload_usage(user_id)
        _enforce_upload_quota(
            existing_files,
            existing_bytes,
            len(decoded),
            sum(len(raw) for _, raw in decoded),
        )
        target_dir = _qa_uploads_dir(user_id, session_id)
        for ext, raw in decoded:
            name = f"{uuid.uuid4().hex}.{ext}"
            try:
                (target_dir / name).write_bytes(raw)
            except OSError as e:
                logger.warning("Failed to persist QA image %s: %s", name, e)
                continue
            saved.append(name)
    return saved


def get_image_path(session_id: str, user_id: str, name: str) -> Path | None:
    """Resolve a stored image filename to its path. Returns None if the name is
    unsafe (path-traversal guard) or the file is missing."""
    if (
        not isinstance(name, str)
        or not name
        or name in {".", ".."}
        or name.startswith(".")
        or not _SAFE_NAME_RE.match(name)
    ):
        return None
    try:
        upload_dir = _session_upload_dir(user_id, session_id)
        p = upload_dir / name
    except ValueError:
        return None
    try:
        if p.is_symlink() or not p.is_file():
            return None
        resolved_dir = upload_dir.resolve()
        resolved_path = p.resolve()
    except OSError:
        return None
    if resolved_path.parent != resolved_dir:
        return None
    return p


def _image_data_url(session_id: str, user_id: str, name: str) -> str | None:
    """Read a stored image with a race-safe byte cap and encode it for vision."""
    p = get_image_path(session_id, user_id, name)
    if not p:
        return None
    mime = _MIME_BY_EXT.get(p.suffix.lstrip(".").lower(), "image/png")
    try:
        expected_size = p.stat().st_size
        if expected_size <= 0 or expected_size > MAX_IMAGE_BYTES:
            return None
        # A bounded read is important even after stat(): an attacker or another
        # writer could replace/grow the file between stat and read_bytes().
        with p.open("rb") as stream:
            raw = stream.read(MAX_IMAGE_BYTES + 1)
    except OSError:
        return None
    if not raw or len(raw) != expected_size or len(raw) > MAX_IMAGE_BYTES:
        return None
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"


class QAImageUnavailableError(ValueError):
    """A referenced image could not be sent without changing message meaning."""


class QAImageBudgetError(ValueError):
    """The current user message cannot fit the per-request image budget."""


def _bounded_request_history(
    history: list[dict],
    prompt_images: list[str] | None,
    session_id: str,
    user_id: str,
) -> tuple[list[dict], list[str], int, int]:
    """Return a model-only history copy with a bounded image payload.

    The original DB-backed messages are never edited. Selected images are read
    and base64-encoded here (the caller runs this in a worker thread) so actual
    bytes, not a prior stat-only estimate, enforce the request budget. Current-turn attachments
    are all-or-nothing and take priority. Historical images are considered from
    newest to oldest, with each user's complete image group kept or omitted as
    a unit. Once a group does not fit, older groups are also omitted so image
    context remains a contiguous recent suffix. The return values are
    (history_copy_with_preloaded_data_urls, current_turn_data_urls,
    budget_omitted_count, unavailable_count).
    """
    current_images = list(prompt_images or [])
    current_data_urls = [_image_data_url(session_id, user_id, name) for name in current_images]
    if any(url is None for url in current_data_urls):
        raise QAImageUnavailableError("当前提问有图片无法读取，未向模型发送；请重新上传后重试")
    current_bytes = sum(_data_url_decoded_size(url) for url in current_data_urls if url is not None)
    if current_bytes > MAX_REQUEST_IMAGE_BYTES:
        raise QAImageBudgetError(
            f"当前提问的图片共 {current_bytes / (1024 * 1024):.1f} MiB，超过单次请求上限 "
            f"{MAX_REQUEST_IMAGE_BYTES // (1024 * 1024)} MiB；请减少图片后重试"
        )

    remaining = MAX_REQUEST_IMAGE_BYTES - current_bytes
    selected_by_index: dict[int, list[str]] = {}
    budget_omitted = 0
    unavailable = 0
    historical_groups = [
        (index, message.get("images"))
        for index, message in enumerate(history)
        if message.get("role") == "user" and isinstance(message.get("images"), list) and message["images"]
    ]
    stop_older_images = False
    for index, names in reversed(historical_groups):
        valid_names = [name for name in names if isinstance(name, str)]
        if len(valid_names) != len(names):
            unavailable += len(names)
            continue
        if not valid_names:
            continue
        if stop_older_images:
            budget_omitted += len(valid_names)
            continue
        data_urls = [_image_data_url(session_id, user_id, name) for name in valid_names]
        if any(url is None for url in data_urls):
            unavailable += len(valid_names)
            # Do not infer what a missing image contained. Continue to older
            # groups; the user-facing notice records the unavailable count.
            continue
        group_bytes = sum(_data_url_decoded_size(url) for url in data_urls if url is not None)
        if group_bytes > remaining:
            budget_omitted += len(valid_names)
            stop_older_images = True
            continue
        selected_by_index[index] = [url for url in data_urls if url is not None]
        remaining -= group_bytes

    model_history: list[dict] = []
    for index, message in enumerate(history):
        copied = dict(message)
        names = message.get("images") if message.get("role") == "user" else None
        if isinstance(names, list) and names:
            selected = selected_by_index.get(index, [])
            copied["images"] = selected
            omitted = len(names) - len(selected)
            if omitted:
                note = (
                    f"[系统说明：该历史消息的 {omitted} 张图片本次未发送给模型；"
                    "不要推测图片内容。原会话记录未被删除。]"
                )
                copied["content"] = f"{copied.get('content', '')}\n\n{note}".strip()
        model_history.append(copied)
    return model_history, [url for url in current_data_urls if url is not None], budget_omitted, unavailable


def _data_url_decoded_size(value: str) -> int:
    encoded = value.split(",", 1)[1]
    padding = len(encoded) - len(encoded.rstrip("="))
    return max(0, (len(encoded) * 3 // 4) - padding)


def _user_content(text: str, image_names: list[str] | None, session_id: str, user_id: str):
    """Build the LLM ``content`` value for a user turn.

    A plain string when there are no images (keeps the prompt-prefix cache
    friendly); otherwise an OpenAI-style multimodal parts list
    ``[{type:text}, {type:image_url}, ...]``. A missing referenced image is an
    error rather than a silent text-only fallback, which could change meaning.
    """
    if not image_names:
        return text
    parts: list[dict] = []
    if text:
        parts.append({"type": "text", "text": text})
    for name in image_names:
        # _bounded_request_history supplies already-validated data URLs. Keep
        # the filename branch for other internal callers, but never reread
        # selected image files on the async request path.
        url = name if name.startswith("data:image/") else _image_data_url(session_id, user_id, name)
        if not url:
            raise QAImageUnavailableError("会话图片无法读取，未向模型发送；请重新上传后重试")
        parts.append({"type": "image_url", "image_url": {"url": url}})
    if not text:
        # Image-only turn: a minimal neutral instruction so the model knows to read
        # the image, and so endpoints that reject a text-less content array accept it.
        parts.insert(0, {"type": "text", "text": "请看图片。"})
    return parts


def _build_model_messages(
    model_history: list[dict],
    memory_ctx: str,
    prompt: str,
    prompt_image_urls: list[str],
    session_id: str,
    user_id: str,
) -> list[dict]:
    """Assemble preloaded multimodal messages away from the event loop."""
    messages: list[dict] = [{"role": "system", "content": QA_ARENA_SYSTEM}]
    for message in model_history:
        content = (
            _user_content(message["content"], message.get("images"), session_id, user_id)
            if message["role"] == "user" and message.get("images")
            else message["content"]
        )
        messages.append({"role": message["role"], "content": content})
    if memory_ctx:
        messages.append({"role": "system", "content": memory_ctx})
    messages.append({
        "role": "user",
        "content": _user_content(prompt, prompt_image_urls, session_id, user_id),
    })
    return messages


async def _build_memory_context(user_message: str, user_id: str) -> str:
    """Retrieve long-term vector memory relevant to the current question."""
    if not user_message or not user_message.strip():
        return ""  # image-only turn: nothing to search on
    try:
        from backend.vector_memory import search_memory
        results = await search_memory(user_message, user_id, top_k=5)
    except Exception as e:
        logger.warning("Vector memory search failed (embedding may not be configured): %s", e)
        return ""
    if not results:
        return ""
    lines = []
    for r in results:
        lines.append(f"- [{r.get('topic', '未知')}] {r['content']}")
    return (
        "\n\n## 相关历史知识（来自你之前的学习记录）\n\n"
        + "\n".join(lines)
        + "\n\n如果上述知识与当前问题相关，可以自然融入回答中，但不要强行提及。"
    )


def _format_conversation(messages: list[dict]) -> str:
    return "\n\n".join("[{}] {}".format("用户" if m["role"] == "user" else "AI", m["content"]) for m in messages)


def _sanitize_filename(name: str) -> str:
    name = re.sub(r"[^\w\u4e00-\u9fff\-]", "-", name)
    name = re.sub(r"-{2,}", "-", name).strip("-")
    return name[:50]


def _extract_topic(content: str) -> str:
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("# ") and len(line) > 2:
            return line[2:].strip()
    return "技术问答总结"


IDLE_HEARTBEAT_SECONDS = 30


def _sse(payload: dict) -> str:
    """Serialize one SSE ``data:`` frame (ensure_ascii=False + trailing blank line)."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _stream_chat_answer(
    session_id: str, user_id: str, history: list[dict], prompt: str,
    prompt_images: list[str] | None = None,
    *,
    message_version: int,
    replace_previous: bool = False,
    keep_previous_on_error: bool = False,
) -> AsyncGenerator[str, None]:
    """Core QA streaming, shared by first-send and regenerate.

    ``history`` is the prior conversation (NOT including ``prompt``); ``prompt`` is the
    current user question to answer, with ``prompt_images`` its attached image filenames.
    Persists the assistant reply itself so callers stay thin. Three mutually-exclusive
    terminal states:
      - non-empty content, clean finish     → save assistant + ``done``
      - non-empty content, mid-stream error → save partial  + ``error`` + terminal ``done``
      - empty content (any reason)          → persist nothing + ``error`` + terminal ``done``

    Regenerate passes ``replace_previous`` so a finished answer swaps out the old reply
    in one transaction. With ``keep_previous_on_error`` (there is an old reply), a
    mid-stream error keeps the old reply instead of a partial new one.

    Emits ``stage`` events (memory → thinking → answering) and ``reasoning`` deltas so the
    front end can show progress and the SSE stream never goes byte-silent during a long
    reasoning phase (which a proxy would otherwise time out → blank reply).
    """
    try:
        request_context.set_stage("prepare")
        try:
            model_history, prompt_image_urls, budget_omitted, unavailable_images = await asyncio.to_thread(
                _bounded_request_history, history, prompt_images, session_id, user_id,
            )
        except (QAImageUnavailableError, QAImageBudgetError) as exc:
            yield _sse({"type": "error", "message": str(exc)})
            return

        image_notice = ""
        if budget_omitted or unavailable_images:
            details = []
            if budget_omitted:
                details.append(f"{budget_omitted} 张因预算未发送")
            if unavailable_images:
                details.append(f"{unavailable_images} 张因文件不可用未发送")
            image_notice = (
                f"；本次模型请求图片上限 {MAX_REQUEST_IMAGE_BYTES // (1024 * 1024)} MiB，"
                f"历史图片{', '.join(details)}；会话记录未被删除"
            )

        # Stage 1 — memory retrieval. Emit the marker first so the UI shows progress while the
        # (possibly slow) vector search runs, instead of a frozen spinner.
        request_context.set_stage("memory")
        yield _sse({"type": "stage", "stage": "memory", "message": f"正在检索相关记忆…{image_notice}"})
        memory_ctx = await _build_memory_context(prompt, user_id)

        # Keep QA_ARENA_SYSTEM as a STABLE prefix so the channel's automatic prompt-prefix
        # cache can hit across turns. Dynamic retrieved memory
        # must NOT be concatenated onto the system message — that would change the prefix
        # every turn and defeat caching. They go in as separate messages after the prefix.
        try:
            # Preserve all user/assistant turns in a model-only copy. Disk reads and
            # base64 payload assembly are not permitted to block the SSE event loop.
            lc_messages = await asyncio.to_thread(
                _build_model_messages,
                model_history,
                memory_ctx,
                prompt,
                prompt_image_urls,
                session_id,
                user_id,
            )
        except QAImageUnavailableError as exc:
            yield _sse({"type": "error", "message": str(exc)})
            return

        # Stage 2 — model call. A reasoning model can "think" for a long time before any visible
        # answer token; we stream that thinking (see _chunk_reasoning) to keep the SSE connection
        # alive past proxy idle timeouts AND to show the user progress.
        request_context.set_stage("thinking")
        yield _sse({"type": "stage", "stage": "thinking", "message": f"正在思考…{image_notice}"})

        content = ""
        had_reasoning = False
        answering = False
        stream_error = False
        try:
            llm = get_langchain_llm()
            aiter = llm.astream(lc_messages).__aiter__()
            last_beat = time.monotonic()
            async for _kind, chunk in iter_chunks_with_idle(aiter, IDLE_HEARTBEAT_SECONDS):
                if _kind == "idle":
                    # No chunk for IDLE_HEARTBEAT_SECONDS — upstream is genuinely silent (deep
                    # reasoning with no streamed trace, or a stalled relay). Ping to keep the
                    # proxy from closing the idle connection; the read itself stays in flight.
                    last_beat = time.monotonic()
                    yield _sse({"type": "ping"})
                    continue
                emitted = False
                reasoning = _chunk_reasoning(chunk)
                if reasoning:
                    had_reasoning = True
                    emitted = True
                    yield _sse({"type": "reasoning", "content": reasoning})
                token = _chunk_text(chunk)
                if token:
                    if not answering:
                        answering = True
                        request_context.set_stage("answering")
                        yield _sse({"type": "stage", "stage": "answering", "message": "正在作答…"})
                    content += token
                    emitted = True
                    yield _sse({"type": "token", "content": token})
                if emitted:
                    last_beat = time.monotonic()
                elif time.monotonic() - last_beat >= IDLE_HEARTBEAT_SECONDS:
                    last_beat = time.monotonic()
                    yield _sse({"type": "ping"})
        except ContextBudgetExceeded as exc:
            yield _sse({"type": "error", "message": str(exc)})
            return
        except Exception as e:
            # astream can't fail over once the first chunk is out, so a mid-stream drop
            # propagates here. Whatever streamed before the drop is preserved below.
            logger.error("QA arena LLM call failed: %s", e)
            stream_error = True

        content = content.strip()

        # Empty completion — channel cooldown/failover, content filter, a reasoning model
        # that produced no visible answer, or a provider that streamed content in a field we
        # don't read. The backend call "succeeded" yet there is nothing to show. Don't persist
        # a blank turn or send a silent ``done`` (which renders an empty bubble): surface a
        # retry so the user can regenerate — a fresh attempt / channel often succeeds. Mirrors
        # the guard already on the summary path.
        kept_note = "（原回答已保留）" if keep_previous_on_error else ""
        if not content:
            logger.warning(
                "QA arena produced empty content for session %s (had_reasoning=%s, stream_error=%s)",
                session_id, had_reasoning, stream_error,
            )
            msg = (
                "模型只输出了思考过程、没有给出正文，请点击重新生成"
                if had_reasoning
                else "模型暂时无响应，请点击重新生成"
            )
            yield _sse({"type": "error", "message": msg + kept_note})
            return

        if stream_error and keep_previous_on_error:
            # A partial regeneration must not replace a reply the user already had.
            yield _sse({"type": "error", "message": "重新生成被中断" + kept_note})
            return

        request_context.set_stage("persist")
        # Persist whatever we got (full or partial) so a reload shows it and regenerate can
        # cleanly replace it.
        if replace_previous:
            persisted = await asyncio.to_thread(
                store.replace_last_assistant_message,
                session_id,
                user_id,
                content,
                expected_message_version=message_version,
            )
        else:
            persisted = await asyncio.to_thread(
                store.save_message,
                session_id,
                user_id,
                "assistant",
                content,
                expected_message_version=message_version,
            )
        if not persisted:
            yield _sse({
                "type": "error",
                "message": "会话已被清空或删除，当前回答未保存",
            })
            return

        if stream_error:
            yield _sse({"type": "error", "message": "回复被中断，可能不完整，请点击重新生成"})
        else:
            yield _sse({"type": "done"})

        # Lightweight profile evolution: track QA activity for learning insights.
        # Runs after the stream via to_thread so it never blocks the event loop.
        try:
            from backend.memory import update_profile_realtime
            await asyncio.to_thread(
                update_profile_realtime,
                mode="qa_arena",
                topic=None,
                user_id=user_id,
                score_entry={"score": None, "question": prompt[:80]},
            )
        except Exception:
            pass  # Non-critical, don't break the chat flow
    finally:
        request_context.set_stage("")


async def _stream_qa_chat_unlocked(
    session_id: str, message: str, user_id: str, images: list[str] | None = None,
) -> AsyncGenerator[str, None]:
    """Stream SSE events for a new QA arena chat turn (saves the user message).

    ``images`` is an optional list of base64 image data URLs; they're persisted to
    disk and the stored filenames are attached to the user message + fed to the
    vision model.
    """
    # Full history: the rolling-summary covered cursor indexes from message 0, and
    # the compression + token-budget layers below already bound what reaches the LLM.
    request_context.set_stage("prepare")
    try:
        message_version = await asyncio.to_thread(store.get_message_version, session_id, user_id)
        if message_version is None:
            yield _sse({"type": "error", "message": "会话不存在"})
            return
        history = await asyncio.to_thread(store.load_messages, session_id, user_id, None)
        try:
            image_names = await asyncio.to_thread(save_uploaded_images, session_id, user_id, images)
        except QAUploadQuotaExceededError as exc:
            yield _sse({"type": "error", "message": str(exc)})
            return
        saved_user_msg = await asyncio.to_thread(
            store.save_message,
            session_id,
            user_id,
            "user",
            message,
            images=image_names,
            expected_message_version=message_version,
        )
        if not saved_user_msg:
            await asyncio.to_thread(delete_uploaded_images, session_id, user_id, image_names)
            yield _sse({"type": "error", "message": "会话已被清空或删除"})
            return

        # Auto-title on first user message
        if not history:
            title = message[:20].strip() or ("图片提问" if image_names else "新对话")
            if len(message) > 20:
                title += "..."
            await asyncio.to_thread(store.update_session_title, session_id, user_id, title)
    finally:
        request_context.set_stage("")

    async for event in _stream_chat_answer(
        session_id,
        user_id,
        history,
        message,
        image_names,
        message_version=message_version,
    ):
        yield event


async def stream_qa_chat(
    session_id: str, message: str, user_id: str, images: list[str] | None = None,
) -> AsyncGenerator[str, None]:
    """Serialize a complete user/assistant turn for one persisted session."""
    async with _get_turn_lock(user_id, session_id):
        async for event in _stream_qa_chat_unlocked(
            session_id, message, user_id, images,
        ):
            yield event


async def _stream_qa_regenerate_unlocked(
    session_id: str, user_id: str
) -> AsyncGenerator[str, None]:
    """Re-answer the last user question, replacing any prior broken/partial/empty reply.

    The user message is NOT re-saved. The trailing assistant message (if any) stays
    in place until the new answer finishes, then is swapped out in one transaction,
    so a failed regeneration never loses the reply the user already had. Shares the
    same context window as ``stream_qa_chat`` so the regenerated answer sees the same
    history — including any images attached to that last user turn.
    """
    request_context.set_stage("prepare")
    try:
        message_version = await asyncio.to_thread(store.get_message_version, session_id, user_id)
        if message_version is None:
            yield _sse({"type": "error", "message": "会话不存在"})
            return
        messages = await asyncio.to_thread(store.load_messages, session_id, user_id, None)
        if not await asyncio.to_thread(store.message_version_is_current, session_id, user_id, message_version):
            yield _sse({"type": "error", "message": "会话已被清空或删除"})
            return
    finally:
        request_context.set_stage("")
    had_previous = bool(messages) and messages[-1]["role"] == "assistant"
    if had_previous:
        messages = messages[:-1]
    if not messages or messages[-1]["role"] != "user":
        yield f"data: {json.dumps({'type': 'error', 'message': '没有可重新生成的提问'}, ensure_ascii=False)}\n\n"
        return
    prompt = messages[-1]["content"]
    prompt_images = messages[-1].get("images") or []
    history = messages[:-1]
    async for event in _stream_chat_answer(
        session_id,
        user_id,
        history,
        prompt,
        prompt_images,
        message_version=message_version,
        replace_previous=True,
        keep_previous_on_error=had_previous,
    ):
        yield event


async def stream_qa_regenerate(
    session_id: str, user_id: str,
) -> AsyncGenerator[str, None]:
    """Regenerate atomically with respect to normal chat turns and retries."""
    async with _get_turn_lock(user_id, session_id):
        async for event in _stream_qa_regenerate_unlocked(session_id, user_id):
            yield event


def _qa_notes_dirs(user_id: str) -> tuple[Path, Path]:
    """Return (canonical_notes_dir, legacy_notes_dir) for a user."""
    return (
        settings.user_data_dir(user_id) / "qa_notes",
        settings.base_dir / "data" / "qa_notes" / user_id,
    )


def _write_summary_file(user_id: str, filename: str, content: str) -> None:
    if not _SAFE_NAME_RE.match(filename):
        raise ValueError(f"Unsafe QA summary filename: {filename!r}")
    notes_dir, _legacy = _qa_notes_dirs(user_id)
    notes_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(notes_dir / filename, content)


def delete_session_notes(session_id: str, user_id: str) -> int:
    """Remove persisted QA summary markdown files for one session from both
    canonical (`data/users/<uid>/qa_notes`) and legacy (`data/qa_notes/<uid>`)."""
    if not isinstance(session_id, str) or not _SAFE_NAME_RE.match(session_id):
        return 0
    if not isinstance(user_id, str) or not _SAFE_NAME_RE.match(user_id):
        return 0
    suffix = f"-{session_id}.md"
    removed = 0
    for notes_dir in _qa_notes_dirs(user_id):
        try:
            resolved_dir = notes_dir.resolve()
        except OSError:
            continue
        if not resolved_dir.is_dir():
            continue
        for candidate in resolved_dir.glob("*.md"):
            if not candidate.name.endswith(suffix) or candidate.is_symlink():
                continue
            try:
                resolved_file = candidate.resolve()
                if resolved_dir not in resolved_file.parents:
                    continue
                resolved_file.unlink()
                removed += 1
            except OSError:
                continue
    return removed


async def stream_generate_summary(
    session_id: str, user_id: str,
) -> AsyncGenerator[str, None]:
    """Summarize the full conversation using the shared model configuration."""
    try:
        request_context.set_stage("summary_prepare")
        message_version = await asyncio.to_thread(store.get_message_version, session_id, user_id)
        if message_version is None:
            yield _sse({"type": "error", "message": "会话不存在"})
            return
        messages = await asyncio.to_thread(store.load_messages, session_id, user_id, None)
        if len(messages) < 2:
            yield f"data: {json.dumps({'type': 'error', 'message': '对话内容太少，无法生成总结'}, ensure_ascii=False)}\n\n"
            return

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        yield f"data: {json.dumps({'type': 'progress', 'message': '正在分析对话内容...'}, ensure_ascii=False)}\n\n"

        conversation = _format_conversation(messages)

        prompt_text = SUMMARY_USER_TEMPLATE.format(
            conversation=escape_xml_tags(conversation, ("conversation",)),
            date=today,
        )

        request_context.set_stage("summary_generate")
        content = ""
        try:
            llm = get_langchain_llm()
            chars_since_heartbeat = 0
            async for _kind, delta in iter_llm_stream(
                llm,
                [
                    {"role": "system", "content": SUMMARY_SYSTEM},
                    {"role": "user", "content": prompt_text},
                ],
                idle_timeout=IDLE_HEARTBEAT_SECONDS,
            ):
                if _kind == "idle":
                    yield f"data: {json.dumps({'type': 'ping'})}\n\n"
                elif _kind == "reasoning":
                    yield f"data: {json.dumps({'type': 'progress', 'message': '正在生成知识卡片...（思考中）'}, ensure_ascii=False)}\n\n"
                elif _kind == "token":
                    content += delta
                    chars_since_heartbeat += len(delta)
                    if chars_since_heartbeat >= 200:
                        yield f"data: {json.dumps({'type': 'progress', 'message': f'正在生成知识卡片... ({len(content)} 字)'}, ensure_ascii=False)}\n\n"
                        chars_since_heartbeat = 0
        except ContextBudgetExceeded as exc:
            yield _sse({"type": "error", "message": str(exc)})
            return
        except Exception as e:
            logger.error("Summary generation failed: %s", e)
            yield f"data: {json.dumps({'type': 'error', 'message': '生成失败，请稍后重试'}, ensure_ascii=False)}\n\n"
            return

        content = _LEADING_THINK_RE.sub("", content).strip()
        if content.lower().startswith("<think>"):
            content = ""
        if content.startswith("```"):
            content = re.sub(r"^```\w*\n?", "", content)
            content = re.sub(r"\n?```\s*$", "", content)
        content = content.strip()

        # Model occasionally returns an empty completion (transient channel cooldown/failover)
        # without raising — don't persist a blank card or send an empty "complete"; surface a retry.
        if not content:
            logger.warning("Summary generation produced empty content for session %s", session_id)
            yield f"data: {json.dumps({'type': 'error', 'message': '生成结果为空，请重试（模型可能临时无响应）'}, ensure_ascii=False)}\n\n"
            return

        request_context.set_stage("summary_persist")
        topic = _extract_topic(content)
        safe_topic = _sanitize_filename(topic)
        # Session id in the filename so get_summary_file can resolve THIS session's
        # card instead of whichever card was written most recently.
        filename = f"{today}-{safe_topic}-{session_id}.md"

        if not await asyncio.to_thread(store.message_version_is_current, session_id, user_id, message_version):
            yield _sse({"type": "error", "message": "会话已被清空或删除，总结未保存"})
            return

        await asyncio.to_thread(_write_summary_file, user_id, filename, content)

        try:
            from backend.embedding_tasks import schedule_session_memory_index
            schedule_session_memory_index(
                session_id=session_id, topic=topic, summary=content[:4000],
                weak_points=[], user_id=user_id, insight_text="",
            )
        except Exception as e:
            logger.warning("Failed to schedule QA summary indexing: %s", e)

        result = {"content": content, "filename": filename, "topic": topic}
        yield f"data: {json.dumps({'type': 'complete', 'data': result}, ensure_ascii=False)}\n\n"
        yield f"data: {json.dumps({'type': 'done'})}\n\n"
    finally:
        request_context.set_stage("")


def get_summary_file(session_id: str, user_id: str) -> tuple[str, str] | None:
    """Find the most recent summary file for a session across canonical and legacy dirs."""
    if not isinstance(session_id, str) or not _SAFE_NAME_RE.match(session_id):
        return None
    suffix = f"-{session_id}.md"
    candidates: list[Path] = []
    for notes_dir in _qa_notes_dirs(user_id):
        if not notes_dir.exists() or not notes_dir.is_dir():
            continue
        candidates.extend(
            f for f in notes_dir.glob("*.md")
            if f.name.endswith(suffix) and not f.is_symlink()
        )
    if not candidates:
        return None
    candidates.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    f = candidates[0]
    return f.read_text(encoding="utf-8"), f.name
