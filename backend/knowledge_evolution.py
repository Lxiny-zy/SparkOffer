"""Knowledge evolution — auto-writeback from interviews + high-freq collection."""
import asyncio
from datetime import datetime, timezone
import hashlib
import logging
import re
import weakref
from pathlib import Path

from fastapi import HTTPException

from backend.config import settings
from backend.llm_provider import get_langchain_llm
from backend.seed_knowledge import (
    ensure_user_overlay_file,
    is_shared_seed_user,
    remove_tombstone_entry,
    topic_read_files,
    topic_write_dir,
    user_overlay_topic_dir,
)
from backend.utils.files import (
    atomic_write_text,
    exclusive_file_lock,
    file_mutation_lock_path,
)
from backend.utils.sse_helpers import chunk_text

logger = logging.getLogger("uvicorn")

# Keep each auto-evolution / QA deposit shard well under the 768 KiB inline JSON
# edit limit and 960 KiB single-file read cap so deposits stay editable in UI.
MAX_DEPOSIT_SHARD_BYTES = 700 * 1024

# Serializes read-modify-write append operations on knowledge / high-freq files
# per user (with OS-level exclusive_file_lock per file underneath). Sharding by
# user_id prevents one user's slow disk flush from stalling another user's tasks.
_writeback_lock: asyncio.Lock | None = None
_writeback_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


def _get_writeback_lock(user_id: str = "", path: Path | None = None) -> asyncio.Lock:
    if _writeback_lock is not None:
        return _writeback_lock
    key = user_id or (str(path.resolve(strict=False)) if path is not None else "__global__")
    lock = _writeback_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _writeback_locks[key] = lock
    return lock


def _append_sync(path: Path, block: str, marker: str = "") -> bool:
    """Read-dedup-write atomically. Return whether a new block was appended."""
    with exclusive_file_lock(file_mutation_lock_path(path)):
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        if marker and marker in existing:
            return False
        atomic_write_text(path, existing + block)
        return True


async def _append_atomic(path: Path, block: str, marker: str = "", *, user_id: str = "") -> bool:
    """Append ``block`` to ``path`` race-safe (lock) + crash-safe (atomic) + off-loop."""
    lock = _get_writeback_lock(user_id, path)
    async with lock:
        return await asyncio.to_thread(_append_sync, path, block, marker)


def _marker_exists_sync(path: Path, marker: str) -> bool:
    with exclusive_file_lock(file_mutation_lock_path(path)):
        return bool(
            marker
            and path.exists()
            and marker in path.read_text(encoding="utf-8")
        )


async def _marker_exists(path: Path, marker: str, *, user_id: str = "") -> bool:
    if not marker:
        return False
    lock = _get_writeback_lock(user_id, path)
    async with lock:
        return await asyncio.to_thread(_marker_exists_sync, path, marker)


def _operation_marker(operation_id: str | None) -> str:
    if not operation_id:
        return ""
    digest = hashlib.sha256(operation_id.encode("utf-8")).hexdigest()
    return f"<!-- session-sync-operation:{digest} -->"


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _shared_topic_entries(topic_dir: Path, user_id: str) -> list[tuple[str, Path]] | None:
    """Effective seed+overlay listing when ``topic_dir`` is a shared-seed overlay.

    Returns None for legacy users (and any directory that is not this user's
    overlay), whose deposit shards live only in ``topic_dir`` itself.
    """
    if not user_id or not is_shared_seed_user(user_id):
        return None
    if topic_dir != user_overlay_topic_dir(user_id, topic_dir.name):
        return None
    return topic_read_files(user_id, topic_dir.name)


def _is_read_only_shard(shard: Path, topic_dir: Path) -> bool:
    """A shard outside the write dir is an immutable shared seed file.

    Seed files are read without ``exclusive_file_lock``: the lock sidecar is
    created next to the file, which would write into ``data/knowledge``.
    """
    return shard.parent != topic_dir


def _list_deposit_shards(topic_dir: Path, base_stem: str, user_id: str = "") -> list[Path]:
    """Return existing deposit shards in numeric order: stem.md, stem_2.md, ...

    For shared-seed users the listing is the effective view (seed shards not
    tombstoned, overridden by overlay shards), so returned paths may be seed
    files that callers must treat as read-only.
    """
    primary = topic_dir / f"{base_stem}.md"
    shard_re = re.compile(rf"^{re.escape(base_stem)}_(\d+)\.md$")
    shared = _shared_topic_entries(topic_dir, user_id)
    if shared is not None:
        shared_numbered: list[tuple[int, Path]] = []
        for relative, path in shared:
            if relative == primary.name:
                shared_numbered.append((1, path))
                continue
            m = shard_re.match(relative)
            if m and int(m.group(1)) >= 2:
                shared_numbered.append((int(m.group(1)), path))
        shared_numbered.sort(key=lambda item: item[0])
        return [p for _, p in shared_numbered]
    if not topic_dir.exists():
        return [primary] if primary.exists() else []
    numbered: list[tuple[int, Path]] = []
    if primary.exists():
        numbered.append((1, primary))
    for entry in topic_dir.iterdir():
        if not entry.is_file() or entry.is_symlink():
            continue
        m = shard_re.match(entry.name)
        if m:
            idx = int(m.group(1))
            if idx >= 2:
                numbered.append((idx, entry))
    numbered.sort(key=lambda item: item[0])
    return [p for _, p in numbered]


def _marker_exists_in_shards_sync(
    topic_dir: Path, base_stem: str, marker: str, user_id: str = "",
) -> bool:
    if not marker:
        return False
    for shard in _list_deposit_shards(topic_dir, base_stem, user_id):
        if _is_read_only_shard(shard, topic_dir):
            if marker in shard.read_text(encoding="utf-8"):
                return True
        elif _marker_exists_sync(shard, marker):
            return True
    return False


async def _marker_exists_in_shards(
    topic_dir: Path, base_stem: str, marker: str, *, user_id: str = "",
) -> bool:
    if not marker:
        return False
    lock = _get_writeback_lock(user_id, topic_dir / f"{base_stem}.md")
    async with lock:
        return await asyncio.to_thread(
            _marker_exists_in_shards_sync, topic_dir, base_stem, marker, user_id,
        )


def _append_sharded_deposit_sync(
    topic_dir: Path,
    base_stem: str,
    block: str,
    *,
    user_id: str,
    marker: str = "",
    dedup_text: str = "",
) -> tuple[bool, Path, bool]:
    """Append ``block`` into an active shard <= MAX_DEPOSIT_SHARD_BYTES under quota.

    Returns ``(appended, shard, copied_from_seed)``. ``copied_from_seed`` is
    True when the active shard was an immutable shared seed file that had to
    be copied into the tenant overlay (and tombstoned) before the append; the
    whole overlay file is then new to the index, not just ``block``.
    """
    from backend.routers.knowledge import _check_knowledge_quota

    topic_dir.mkdir(parents=True, exist_ok=True)
    shards = _list_deposit_shards(topic_dir, base_stem, user_id)
    for shard in shards:
        if _is_read_only_shard(shard, topic_dir):
            existing = shard.read_text(encoding="utf-8")
            if (marker and marker in existing) or (dedup_text and dedup_text in existing):
                return False, shard, False
            continue
        with exclusive_file_lock(file_mutation_lock_path(shard)):
            existing = shard.read_text(encoding="utf-8") if shard.exists() else ""
            if (marker and marker in existing) or (dedup_text and dedup_text in existing):
                return False, shard, False

    block_bytes = len(block.encode("utf-8"))
    if shards:
        candidate = shards[-1]
        try:
            existing_size = candidate.stat().st_size
        except OSError:
            existing_size = 0
        if existing_size > 0 and existing_size + block_bytes > MAX_DEPOSIT_SHARD_BYTES:
            shard_re = re.compile(rf"^{re.escape(base_stem)}_(\d+)\.md$")
            max_idx = 1
            for s in shards:
                m = shard_re.match(s.name)
                if m:
                    max_idx = max(max_idx, int(m.group(1)))
            candidate = topic_dir / f"{base_stem}_{max_idx + 1}.md"
    else:
        candidate = topic_dir / f"{base_stem}.md"

    copied_from_seed = False
    if _is_read_only_shard(candidate, topic_dir):
        # Copy-on-write: never append into data/knowledge. Check quota for the
        # copied seed bytes plus the block before publishing the overlay copy.
        seed_bytes = candidate.stat().st_size
        _check_knowledge_quota(
            user_id,
            delta_bytes=seed_bytes + block_bytes,
            delta_files=1,
        )
        candidate = ensure_user_overlay_file(user_id, topic_dir.name, candidate.name)
        copied_from_seed = True

    try:
        with exclusive_file_lock(file_mutation_lock_path(candidate)):
            exists = candidate.exists()
            existing = candidate.read_text(encoding="utf-8") if exists else ""
            if (marker and marker in existing) or (dedup_text and dedup_text in existing):
                return False, candidate, copied_from_seed
            _check_knowledge_quota(
                user_id,
                delta_bytes=block_bytes,
                delta_files=0 if exists else 1,
            )
            atomic_write_text(candidate, existing + block)
            return True, candidate, copied_from_seed
    except Exception:
        if copied_from_seed:
            candidate.unlink(missing_ok=True)
            remove_tombstone_entry(user_id, topic_dir.name, candidate.name)
        raise


async def _append_sharded_deposit(
    topic_dir: Path,
    base_stem: str,
    block: str,
    *,
    user_id: str,
    marker: str = "",
    dedup_text: str = "",
) -> tuple[bool, Path, bool]:
    from backend.routers.knowledge import _get_user_knowledge_lock

    user_lock = _get_user_knowledge_lock(user_id)
    write_lock = _get_writeback_lock(user_id, topic_dir / f"{base_stem}.md")
    async with user_lock:
        async with write_lock:
            return await asyncio.to_thread(
                _append_sharded_deposit_sync,
                topic_dir,
                base_stem,
                block,
                user_id=user_id,
                marker=marker,
                dedup_text=dedup_text,
            )


def _schedule_copied_seed_rebuild(topic: str, user_id: str) -> None:
    """Reconcile a copy-on-write overlay file from its durable source.

    An incremental insert would embed only the new fragment while the copied
    seed text now lives under a tombstoned path; the manifest-based rebuild
    re-reads the effective seed+overlay view instead (same as a UI edit).
    """
    from backend.embedding_tasks import schedule_index_rebuild
    from backend.indexer import evict_topic_cache

    evict_topic_cache(topic, user_id)
    schedule_index_rebuild(topic, user_id)

from backend.prompts.knowledge_evolution import KNOWLEDGE_EXTRACT_PROMPT as _EXTRACT_PROMPT  # prompt 已集中到 prompts/


async def extract_and_writeback(
    topic: str, questions: list, answers: list, scores: list, user_id: str,
    operation_id: str | None = None,
)-> bool:
    """Extract knowledge from Q&A and append to topic knowledge base."""
    try:
        worthy = []
        for i, s in enumerate(scores):
            if i >= len(questions):
                break
            from backend.rag_metrics import clamp_score_0_10
            score_val = clamp_score_0_10(s.get("score")) if isinstance(s, dict) else None
            if score_val is None:
                continue
            if score_val >= 7 or score_val < 6:
                q_text = questions[i].get("question", str(questions[i])) if isinstance(questions[i], dict) else str(questions[i])
                raw_answer = answers[i] if i < len(answers) else "(未作答)"
                a_text = raw_answer.get("answer", "") if isinstance(raw_answer, dict) else raw_answer
                assessment = s.get("assessment", "") if isinstance(s, dict) else ""
                worthy.append(
                    f"Q: {q_text}\nA: {a_text}\n得分: {score_val}\n评价: {assessment}"
                )

        if not worthy:
            return True

        topics = _get_topic_dir(topic, user_id)
        if not topics:
            return False

        operation_marker = _operation_marker(operation_id)
        if await _marker_exists_in_shards(topics, "自动沉淀", operation_marker, user_id=user_id):
            # The append may have committed before its incremental index task
            # was queued. Make the source file authoritative on recovery.
            from backend.indexer import mark_topic_index_dirty
            await asyncio.to_thread(mark_topic_index_dirty, topic, user_id)
            return True

        qa_text = "\n\n---\n\n".join(worthy)
        llm = get_langchain_llm()
        from langchain_core.messages import HumanMessage
        response = await llm.ainvoke([HumanMessage(content=_EXTRACT_PROMPT.format(qa_text=qa_text))])
        extracted = chunk_text(response).strip()
        if not extracted or len(extracted) < 20:
            return True

        header = (
            f"\n\n---\n\n<!-- 自动沉淀 {_utc_stamp()} -->"
            f"{operation_marker}\n\n"
        )
        appended, target, copied_from_seed = await _append_sharded_deposit(
            topics,
            "自动沉淀",
            header + extracted + "\n",
            user_id=user_id,
            marker=operation_marker,
        )
        if not appended:
            from backend.indexer import mark_topic_index_dirty
            await asyncio.to_thread(mark_topic_index_dirty, topic, user_id)
            return True
        if copied_from_seed:
            _schedule_copied_seed_rebuild(topic, user_id)
            logger.info("Knowledge writeback: %d items -> %s", len(worthy), target)
            return True

        # Background embedding: only embed the new knowledge content (incremental insert).
        # No full rebuild — the new .md content is the only thing that changed,
        # and incremental_insert_to_index handles it efficiently.
        from backend.embedding_tasks import schedule_incremental_insert
        if target.name == "自动沉淀.md":
            schedule_incremental_insert(topic, user_id, extracted)
        else:
            schedule_incremental_insert(topic, user_id, extracted, source=target.stem)
        logger.info("Knowledge writeback: %d items -> %s", len(worthy), target)
        return True
    except Exception as e:
        logger.warning(f"Knowledge writeback failed for {topic}: {e}")
        return False


async def collect_high_freq(
    topic: str, questions: list, scores: list, user_id: str,
    operation_id: str | None = None,
)-> bool:
    """Collect low-scoring questions into high-freq bank for future review."""
    try:
        low_score_items = []
        for i, s in enumerate(scores):
            if i >= len(questions):
                break
            from backend.rag_metrics import clamp_score_0_10
            score_val = clamp_score_0_10(s.get("score")) if isinstance(s, dict) else None
            if score_val is None:
                continue
            if score_val < 6:
                q_text = questions[i].get("question", str(questions[i])) if isinstance(questions[i], dict) else str(questions[i])
                assessment = s.get("assessment", "") if isinstance(s, dict) else ""
                low_score_items.append((q_text, score_val, assessment))

        if not low_score_items:
            return True

        high_freq_dir = settings.user_high_freq_path(user_id)
        filepath = high_freq_dir / f"{topic}.md"
        operation_marker = _operation_marker(operation_id)
        if await _marker_exists(filepath, operation_marker, user_id=user_id):
            return True

        lines = [
            f"\n\n<!-- {_utc_stamp()} -->"
            f"{operation_marker}"
        ]
        for q, score, assessment in low_score_items:
            lines.append(f"\n## Q: {q}\n得分: {score}\n评估: {assessment}\n---")

        appended = await _append_atomic(
            filepath, "\n".join(lines) + "\n", operation_marker, user_id=user_id,
        )
        if not appended:
            return True
        logger.info("High-freq collection: %d items -> %s", len(low_score_items), filepath)
        return True
    except Exception as e:
        logger.warning(f"High-freq collection failed for {topic}: {e}")
        return False


def _get_topic_dir(topic: str, user_id: str) -> Path | None:
    """Get the directory where tenant writes for a topic land.

    Shared-seed users write into their overlay (the indexer reads seed +
    overlay); legacy users keep their private knowledge tree.
    """
    from backend.indexer import get_topic_map
    topic_map = get_topic_map(user_id)
    if topic not in topic_map:
        return None
    return topic_write_dir(user_id, topic_map[topic])


def _resolve_topic_key(raw: str, topics: dict) -> str:
    """Map an LLM topic answer to a real topic key, tolerant of case / name / extra text.

    The classifier is told to return a key, but models often return the display name,
    a different case, or a short phrase. Resolution order: exact key/name token
    (case-insensitive) → display name contained in the answer → a sufficiently long key
    contained in the answer (len ≥ 4, so a short key like 'go' can't match 'good').
    Returns "" for no match or an explicit NONE.
    """
    if not raw:
        return ""
    raw = raw.strip()
    if raw.lower() == "none":
        return ""
    lower_key = {k.lower(): k for k in topics}
    lower_name = {str(v.get("name", "")).strip().lower(): k for k, v in topics.items() if v.get("name")}
    tokens = [raw] + [t.strip("`\"' .：:，,。、") for t in raw.replace("\n", " ").split()]
    for t in tokens:
        tl = t.lower()
        if tl in lower_key:
            return lower_key[tl]
        if tl in lower_name:
            return lower_name[tl]
    low = raw.lower()
    for nl, k in lower_name.items():
        if nl and nl in low:
            return k
    for kl, k in lower_key.items():
        if len(kl) >= 4 and kl in low:
            return k
    return ""


async def ingest_qa_card_to_knowledge(
    card_content: str,
    user_id: str,
    *,
    idempotency_marker: str | None = None,
    claim_token: str | None = None,
) -> dict:
    """Promote a QA-arena knowledge card into the RAG knowledge base (user-confirmed).

    Unlike drill writeback (score-gated), a free-chat summary has no quality signal, so we
    gate on (1) explicit user action — the caller is a button — and (2) an LLM "factualize"
    pass that drops uncertain/personal/chat-bound content. The result lands in a separate,
    provenance-marked file (用户沉淀_qa.md) under the classified topic, then is incrementally
    embedded so future RAG retrieval can use it. Returns {ok, topic, reason}.
    """
    from langchain_core.messages import HumanMessage
    from backend.indexer import load_topics, filter_enabled_topics
    from backend.prompts.knowledge import QA_TOPIC_CLASSIFY_PROMPT, QA_KNOWLEDGE_CLEAN_PROMPT

    card_content = (card_content or "").strip()
    if len(card_content) < 20:
        return {"ok": False, "topic": None, "reason": "卡片内容过少，未收录"}

    topics = load_topics(user_id)
    if not topics:
        return {"ok": False, "topic": None, "reason": "暂无可用知识库主题"}

    marker = (
        idempotency_marker
        if idempotency_marker and re.fullmatch(r"[a-f0-9]{64}", idempotency_marker)
        else None
    )
    plan = None
    if marker and claim_token:
        from backend.storage.qa_sessions import get_ingest_plan

        plan = get_ingest_plan(user_id, marker, claim_token)

    if plan is not None:
        key, cleaned = plan
        if key not in topics:
            return {
                "ok": False,
                "topic": None,
                "reason": "原收录主题已不存在，未继续写入",
            }
    else:
        # 1) Classify into one existing enabled topic. Persist the resulting write plan
        # before touching disk so a crash/retry cannot drift into another topic.
        enabled_topics = filter_enabled_topics(topics)
        if not enabled_topics:
            return {"ok": False, "topic": None, "reason": "暂无已启用的知识库领域，请先在知识库中启用"}
        classify_llm = get_langchain_llm()
        topic_list = "\n".join(
            f"- {k}: {v.get('name', k)}" for k, v in enabled_topics.items()
        )
        try:
            resp = await classify_llm.ainvoke([HumanMessage(
                content=QA_TOPIC_CLASSIFY_PROMPT.format(
                    topics=topic_list,
                    card=card_content,
                )
            )])
            raw_key = chunk_text(resp).strip()
        except Exception as e:
            logger.warning("QA card topic classify failed: %s", e)
            return {"ok": False, "topic": None, "reason": "主题分类失败，请重试"}

        key = _resolve_topic_key(raw_key, enabled_topics)
        if not key:
            return {
                "ok": False,
                "topic": None,
                "reason": "这张卡片与现有知识库主题都不太匹配，未收录",
            }

        # 2) Factualize before it becomes retrieval knowledge.
        clean_llm = get_langchain_llm()
        try:
            resp2 = await clean_llm.ainvoke([HumanMessage(
                content=QA_KNOWLEDGE_CLEAN_PROMPT.format(
                    card=card_content
                )
            )])
            cleaned = chunk_text(resp2).strip()
        except Exception as e:
            logger.warning("QA card clean failed: %s", e)
            return {"ok": False, "topic": None, "reason": "清洗失败，请重试"}

        if not cleaned or cleaned.upper() == "NONE" or len(cleaned) < 20:
            return {
                "ok": False,
                "topic": None,
                "reason": "卡片中没有适合长期收录的确定知识，未收录",
            }

    # 3) write to a provenance-marked, QA-specific file under the topic dir.
    topic_dir = _get_topic_dir(key, user_id)
    if topic_dir is None:
        return {"ok": False, "topic": None, "reason": "主题目录不存在，未收录"}
    if marker and claim_token:
        from backend.storage.qa_sessions import save_ingest_plan

        # Re-persisting an existing plan also refreshes and fences the lease.
        # If a stale session was deleted while this worker was paused, the
        # token-scoped update fails before the knowledge file can be touched.
        if not save_ingest_plan(
            user_id, marker, claim_token, key, cleaned,
        ):
            raise RuntimeError("QA ingest lease changed before write plan persisted")

    marker_comment = f"<!-- qa-ingest-id:{marker} -->" if marker else ""
    header = (
        f"\n\n---\n\n<!-- 问答演练场收录 {_utc_stamp()} -->"
        f"{marker_comment}\n\n"
    )
    try:
        appended, target, copied_from_seed = await _append_sharded_deposit(
            topic_dir,
            "用户沉淀_qa",
            header + cleaned + "\n",
            user_id=user_id,
            marker=marker_comment,
            dedup_text=cleaned,
        )
    except HTTPException as exc:
        if exc.status_code == 413:
            return {"ok": False, "topic": None, "reason": str(exc.detail)}
        raise
    if not appended:
        # A prior worker may have crashed after the durable append but before
        # enqueueing the incremental insert. Invalidating the fingerprint makes
        # the source file authoritative again without risking a duplicate
        # incremental node when the first insert actually did finish.
        from backend.indexer import mark_topic_index_dirty
        await asyncio.to_thread(mark_topic_index_dirty, key, user_id)
        return {"ok": True, "topic": topics[key].get("name", key), "reason": "该内容已在知识库中"}

    if copied_from_seed:
        _schedule_copied_seed_rebuild(key, user_id)
        logger.info("QA card ingested into knowledge base: topic=%s user=%s (%d chars)", key, user_id, len(cleaned))
        return {"ok": True, "topic": topics[key].get("name", key), "reason": "已收录"}

    # 4) incremental embed so RAG retrieval can use it without a full rebuild.
    from backend.embedding_tasks import schedule_incremental_insert
    source_tag = "qa_ingest" if target.name == "用户沉淀_qa.md" else target.stem
    schedule_incremental_insert(key, user_id, cleaned, source=source_tag)
    logger.info("QA card ingested into knowledge base: topic=%s user=%s (%d chars)", key, user_id, len(cleaned))
    return {"ok": True, "topic": topics[key].get("name", key), "reason": "已收录"}
