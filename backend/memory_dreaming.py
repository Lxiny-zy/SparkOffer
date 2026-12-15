"""Bounded, evidence-linked consolidation of completed topic-drill sessions."""
from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import json
import logging
import re
from datetime import datetime, timezone

from backend.config import settings
from backend.prompts._common import escape_xml_tags
from backend.prompts.memory import DREAM_MEMORY_PROMPT
from backend.utils import request_context
from backend.utils.sse_helpers import chunk_text

logger = logging.getLogger("uvicorn")

MIN_DREAM_SESSIONS = 2
SCHEDULE_AFTER_SESSIONS = 3
MAX_SOURCE_SESSIONS = 8
MAX_ITEMS = 5
MAX_PENDING_DREAMS = 16
MAX_TOPIC_REVIEWS = 48
MAX_MEMORY_TOPICS = 32

_ALLOWED_CATEGORIES = {
    "recurring_gap",
    "effective_strategy",
    "progress_pattern",
}
_DREAM_QUEUE: asyncio.Queue | None = None
_DREAM_WORKER: asyncio.Task | None = None
_DREAM_PENDING: dict[str, tuple[str, str, str]] = {}
_DREAM_ACTIVE: set[str] = set()
_DREAM_RERUN: dict[str, tuple[str, str, str]] = {}


def _source_hash(sources: list[dict]) -> str:
    payload = json.dumps(sources, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normalized_quote(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:24]


def _anchor(item: dict) -> dict:
    return {"category": item.get("category"), "claim": item["claim"],
            "evidence": copy.deepcopy((item.get("evidence") or [])[:6])}


def _review_ledger(dream: dict) -> dict:
    if not isinstance(dream, dict):
        return {}
    previous = dream.get("reviews")
    ledger = copy.deepcopy(previous) if isinstance(previous, dict) else {}
    for item in dream.get("items") or []:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("claim"), str):
            continue
        key = item["id"]
        if key not in ledger and item.get("review_status") in {"accepted", "disputed"}:
            ledger[key] = {"status": item["review_status"], "note": item.get("user_note", ""),
                           "history": copy.deepcopy((item.get("user_reviews") or [])[-20:]),
                           "updated_at": dream.get("updated_at", "")}
        if isinstance(ledger.get(key), dict) and "anchor" not in ledger[key]:
            # Upgrade a v1 decision while its evidence is still available.
            ledger[key]["anchor"] = _anchor(item)
    return ledger


def _same_citation(a: dict, b: dict) -> bool:
    if not all(isinstance(c, dict) and isinstance(c.get("quote"), str) for c in (a, b)):
        return False
    if a.get("session_id") != b.get("session_id") or str(a.get("question_id")) != str(b.get("question_id")):
        return False
    x, y = (_normalized_quote(c.get("quote") or "") for c in (a, b))
    if not x or not y:
        return False
    if x in y or y in x:
        return True
    # Quotes of the same passage may start/end a few characters apart. Do not
    # match another question or a disjoint passage from the same answer.
    minimum = max(12, (min(len(x), len(y)) + 1) // 2)
    return any(x[-n:] == y[:n] or y[-n:] == x[:n] for n in range(minimum, min(len(x), len(y)) + 1))


def _resolve_item(item: dict, ledger: dict) -> dict:
    """Reconcile model output against *reviewed passages*, never a whole session."""
    item = dict(item)
    citations = item.get("evidence") or []
    old_hash = _digest([item["category"], _normalized_quote(item["claim"])])
    overlaps: dict[str, set[int]] = {}
    disputes = {}
    for key, review in ledger.items():
        if not isinstance(review, dict):
            continue
        anchor = review.get("anchor") or {}
        refs = anchor.get("evidence") or []
        hits = {i for i, citation in enumerate(citations) if any(_same_citation(citation, ref) for ref in refs)}
        if not refs and key in (old_hash, item["id"]):
            hits = set(range(len(citations)))  # opaque v1: exact original identity only
        if hits:
            overlaps[key] = hits
            if review.get("status") == "disputed":
                disputes[key] = hits

    denied = set().union(*disputes.values()) if disputes else set()
    independent = [c for i, c in enumerate(citations) if i not in denied]
    selected = None
    if disputes and len({c["session_id"] for c in independent}) < MIN_DREAM_SESSIONS:
        selected = max(disputes, key=lambda k: (len(disputes[k]), k))
    else:
        if denied:
            item["evidence"] = independent  # do not reuse disputed passages as fresh support
        for key, hits in sorted(overlaps.items()):
            review = ledger[key]
            anchor = review.get("anchor") or {}
            if review.get("status") == "accepted" and (
                anchor.get("claim", item["claim"]) == item["claim"] and
                len({citations[i]["session_id"] for i in hits - denied}) >= MIN_DREAM_SESSIONS
            ):
                selected = key
                break

    if selected is not None:
        review = ledger[selected]
        # The decision and the text to which the user actually responded stay
        # together. In particular a paraphrase must not silently become approved.
        if review["status"] == "disputed":
            item.update(review.get("anchor") or {})
        item.update(id=selected, review_status=review["status"], user_note=review.get("note", ""),
                    user_reviews=copy.deepcopy(review.get("history", [])))
    else:
        item["review_status"] = "candidate"
        if denied:
            item["id"] = _observation_id(item)
    return item


def _observation_id(item: dict) -> str:
    citations = sorted((c["session_id"], str(c["question_id"]), _normalized_quote(c["quote"])) for c in item["evidence"])
    return _digest([item["category"], _normalized_quote(item["claim"]), citations])


def validate_dream_items(value, sources: list[dict]) -> list[dict]:
    """Accept only bounded claims with verbatim quotes from distinct source sessions."""
    items = value.get("items") if isinstance(value, dict) else None
    if not isinstance(items, list):
        return []

    source_by_question = {}
    for session in sources:
        if not isinstance(session, dict) or not isinstance(session.get("evidence"), list):
            continue
        session_id = session.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            continue
        for row in session["evidence"]:
            if not isinstance(row, dict) or row.get("question_id") is None:
                continue
            source_by_question[(session_id, str(row["question_id"]))] = row

    accepted = []
    seen_claims = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        category = item.get("category")
        claim = item.get("claim")
        evidence = item.get("evidence")
        if (not isinstance(category, str) or category not in _ALLOWED_CATEGORIES
                or not isinstance(claim, str) or not 12 <= len(claim.strip()) <= 240
                or not isinstance(evidence, list)):
            continue

        normalized_claim = _normalized_quote(claim)
        if not normalized_claim or normalized_claim in seen_claims:
            continue

        checked = []
        seen_sources = set()
        for citation in evidence[:8]:
            if not isinstance(citation, dict):
                continue
            session_id = citation.get("session_id")
            question_id = citation.get("question_id")
            quote = citation.get("quote")
            if (not isinstance(session_id, str) or question_id is None
                    or not isinstance(quote, str) or not 12 <= len(quote.strip()) <= 240):
                continue
            source_key = (session_id, str(question_id))
            source = source_by_question.get(source_key)
            if source is None or source_key in seen_sources:
                continue
            if _normalized_quote(quote) not in _normalized_quote(source.get("answer", "")):
                continue
            seen_sources.add(source_key)
            checked.append({
                "session_id": session_id,
                "question_id": source["question_id"],
                "quote": quote.strip(),
                "score": source.get("score"),
            })

        if len({row["session_id"] for row in checked}) < MIN_DREAM_SESSIONS:
            continue

        retained = checked[:6]
        if len({row["session_id"] for row in retained}) < MIN_DREAM_SESSIONS:
            retained[-1] = next(row for row in checked if row["session_id"] != retained[0]["session_id"])
        candidate = {
            "category": category,
            "claim": claim.strip(),
            "evidence": retained,
        }
        candidate["id"] = _observation_id(candidate)
        accepted.append(candidate)
        seen_claims.add(normalized_claim)
        if len(accepted) >= MAX_ITEMS:
            break
    return accepted


def render_topic_dream_memory(profile: dict, topic: str, *, limit: int = 4) -> list[str]:
    """Render a small topic-specific memory view with source references."""
    dreams = profile.get("topic_memories")
    if not isinstance(dreams, dict):
        return []
    dream = dreams.get(topic)
    if not isinstance(dream, dict) or not isinstance(dream.get("items"), list):
        return []

    from backend.memory_evidence import reviewed_memory_text

    labels = {
        "recurring_gap": "反复出现的知识缺口",
        "effective_strategy": "有效作答策略",
        "progress_pattern": "跨次训练变化",
    }
    reviews = _review_ledger(dream)
    rendered = []
    for item in dream["items"]:
        if not isinstance(item, dict):
            continue
        claim = item.get("claim")
        category = item.get("category")
        evidence = item.get("evidence")
        if (not isinstance(claim, str) or category not in labels
                or not isinstance(evidence, list) or not isinstance(item.get("id"), str)
                or not all(isinstance(c, dict) for c in evidence)):
            continue
        review = reviews.get(item.get("id"), {})
        status = review.get("status", item.get("review_status", "candidate")) if isinstance(review, dict) else item.get("review_status", "candidate")
        if status == "disputed":
            continue
        resolved = _resolve_item(item, reviews)
        if resolved["review_status"] == "disputed":
            continue  # a sibling item may have been disputed since publication
        evidence = resolved["evidence"]
        reviewed = reviewed_memory_text(claim, topic, profile)
        if reviewed != claim:
            continue
        refs = []
        seen = set()
        for row in evidence:
            if not isinstance(row, dict):
                continue
            session_id = row.get("session_id")
            question_id = row.get("question_id")
            if not isinstance(session_id, str) or question_id is None or session_id in seen:
                continue
            seen.add(session_id)
            refs.append(f"{session_id}/Q{question_id}")
            if len(refs) == 3:
                break
        if len(seen) < MIN_DREAM_SESSIONS:
            continue
        qualifier = "用户已核对" if status == "accepted" else "需本轮重新验证"
        rendered.append(f"[历史观察：{labels[category]}，{qualifier}] {claim}（来源：{'; '.join(refs)}）")
        if len(rendered) >= limit:
            break
    return rendered


async def consolidate_topic_memory(user_id: str, topic: str, *, llm=None) -> dict:
    """Consolidate recent completed answers; source data remains authoritative."""
    from backend.memory import _load_profile, _parse_json_safe, profile_transaction
    from backend.storage.sessions import list_topic_memory_sources

    sources = await asyncio.to_thread(
        list_topic_memory_sources, topic, user_id=user_id,
        limit=MAX_SOURCE_SESSIONS,
    )
    evidence_sessions = [session for session in sources if session.get("evidence")]
    if len(evidence_sessions) < MIN_DREAM_SESSIONS:
        return {"status": "insufficient_evidence", "items": 0}

    source_hash = _source_hash(sources)
    profile_snapshot = await asyncio.to_thread(_load_profile, user_id)
    existing_memories = profile_snapshot.get("topic_memories")
    existing = existing_memories.get(topic, {}) if isinstance(existing_memories, dict) else {}
    if isinstance(existing, dict) and existing.get("source_hash") == source_hash:
        return {"status": "unchanged", "items": len(existing.get("items") or [])}
    if (isinstance(existing_memories, dict) and topic not in existing_memories
            and len(existing_memories) >= MAX_MEMORY_TOPICS and all(_review_ledger(d) for d in existing_memories.values())):
        return {"status": "reviewed_topics_full", "items": 0}

    if llm is None:
        from backend.llm_provider import get_langchain_llm
        llm = get_langchain_llm()

    evidence_json = json.dumps(sources, ensure_ascii=False, separators=(",", ":"))
    base_hash = existing.get("source_hash") if isinstance(existing, dict) else None
    disputed = [r["anchor"]["claim"] for r in _review_ledger(existing if isinstance(existing, dict) else {}).values()
                if isinstance(r, dict) and r.get("status") == "disputed" and (r.get("anchor") or {}).get("claim")]
    prompt = DREAM_MEMORY_PROMPT.format(
        topic=topic,
        training_evidence=escape_xml_tags(evidence_json, ("training_evidence", "disputed_observations")),
        disputed_claims=escape_xml_tags(
            json.dumps(disputed[:MAX_TOPIC_REVIEWS], ensure_ascii=False),
            ("training_evidence", "disputed_observations"),
        ),
    )
    response = await llm.ainvoke([
        {"role": "system", "content": "你是证据约束的记忆整理器。只按 schema 提交可核验的候选观察。"},
        {"role": "user", "content": prompt},
    ])
    content = chunk_text(response)
    if not content.strip():
        return {"status": "invalid_response", "items": 0}
    try:
        draft = _parse_json_safe(content)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {"status": "invalid_response", "items": 0}
    items = validate_dream_items(draft, sources)

    current_sources = await asyncio.to_thread(
        list_topic_memory_sources, topic, user_id=user_id,
        limit=MAX_SOURCE_SESSIONS,
    )
    if _source_hash(current_sources) != source_hash:
        return {"status": "stale_sources", "items": 0}

    source_sessions = [session["session_id"] for session in sources if session.get("session_id")]
    newest = sources[0] if sources else {}
    updated_at = datetime.now(timezone.utc).isoformat()
    from backend.memory import ProfileTransactionAbort

    def _apply_consolidation() -> dict:
        early_result: dict | None = None
        applied_items = 0
        with profile_transaction(user_id) as profile:
            topic_memories = profile.setdefault("topic_memories", {})
            if not isinstance(topic_memories, dict):
                topic_memories = {}
                profile["topic_memories"] = topic_memories
            current = topic_memories.get(topic)
            if isinstance(current, dict) and current.get("source_hash") == source_hash:
                early_result = {"status": "unchanged", "items": len(current.get("items") or [])}
                raise ProfileTransactionAbort
            if (current.get("source_hash") if isinstance(current, dict) else None) != base_hash:
                early_result = {"status": "stale_sources", "items": 0}
                raise ProfileTransactionAbort
            from backend.memory_evidence import reviewed_memory_text
            safe_items = [
                item for item in items
                if reviewed_memory_text(item["claim"], topic, profile) == item["claim"]
            ]
            # The model call was deliberately outside the file lock. Read the
            # ledger again *inside* the publication transaction, not from the
            # earlier snapshot, so late disputes/explicit restores win.
            review_ledger = _review_ledger(current if isinstance(current, dict) else {})
            resolved = (_resolve_item(item, review_ledger) for item in safe_items)
            safe_items = list({item["id"]: item for item in resolved}.values())
            if topic not in topic_memories and len(topic_memories) >= MAX_MEMORY_TOPICS:
                evictable = [key for key, value in topic_memories.items() if not _review_ledger(value or {})]
                if not evictable:
                    early_result = {"status": "reviewed_topics_full", "items": 0}
                    raise ProfileTransactionAbort
                oldest = min(evictable, key=lambda key: ((topic_memories[key] or {}).get("updated_at") or "", key))
                del topic_memories[oldest]
            topic_memories[topic] = {
                "schema": "evidence-dream-v1",
                "source_hash": source_hash,
                "source_sessions": source_sessions,
                "source_cutoff": {
                    "created_at": newest.get("created_at"),
                    "session_id": newest.get("session_id"),
                },
                "updated_at": updated_at,
                "items": safe_items,
                "reviews": review_ledger,
            }
            applied_items = len(safe_items)
        if early_result is not None:
            return early_result
        return {"status": "consolidated", "items": applied_items, "source_sessions": len(source_sessions)}

    return await asyncio.to_thread(_apply_consolidation)


def review_topic_memory(
    user_id: str,
    topic: str,
    memory_id: str,
    *,
    status: str,
    note: str,
    expected_claim: str,
) -> dict:
    """Record a user's decision while preserving the underlying evidence."""
    from backend.memory import profile_transaction

    if status not in {"accepted", "disputed"}:
        raise ValueError("记忆审核状态无效")
    with profile_transaction(user_id) as profile:
        dreams = profile.get("topic_memories")
        dream = dreams.get(topic) if isinstance(dreams, dict) else None
        if not isinstance(dream, dict):
            raise KeyError("主题记忆不存在")
        items = dream.get("items")
        reviews = _review_ledger(dream)
        item = next((row for row in items or []
                     if isinstance(row, dict) and row.get("id") == memory_id), None)
        previous = reviews.get(memory_id) or {}
        if item is None and previous.get("anchor"):
            # An explicit decision may arrive just after the item left the
            # eight-session window. It still targets the same reviewed text.
            item = {**copy.deepcopy(previous["anchor"]), "id": memory_id,
                    "user_reviews": copy.deepcopy(previous.get("history") or [])}
        if item is None and previous and status == "accepted":
            # If a v1 item had already left the window before the upgrade, the
            # exact legacy review hash can still verify an explicit restore.
            for category in _ALLOWED_CATEGORIES:
                if _digest([category, _normalized_quote(expected_claim)]) == memory_id:
                    item = {"id": memory_id, "category": category, "claim": expected_claim,
                            "evidence": [], "user_reviews": copy.deepcopy(previous.get("history") or [])}
                    break
        if item is None:
            raise KeyError("记忆观察不存在")
        if item.get("claim") != expected_claim:
            raise ValueError("该条记忆已更新，请刷新后核对")

        if memory_id not in reviews and len(reviews) >= MAX_TOPIC_REVIEWS:
            # Never evict a dispute and later treat the same evidence as new.
            # Accepted decisions no longer present in the current view can be
            # forgotten as endorsements (they then return as candidates).
            visible_ids = {i.get("id") for i in items or [] if isinstance(i, dict)}
            evictable = [k for k, v in reviews.items() if isinstance(v, dict) and v.get("status") == "accepted" and k not in visible_ids]
            if not evictable:
                raise ValueError("该主题的审核记录已满，旧争议未被覆盖")
            del reviews[min(evictable, key=lambda k: (reviews[k].get("updated_at") or "", k))]
        note = note.strip()[:500]
        now = datetime.now(timezone.utc).isoformat()
        item["review_status"] = status
        item["user_note"] = note
        history = item.setdefault("user_reviews", [])
        if not isinstance(history, list):
            history = []
        history.append({"status": status, "note": note, "at": now})
        item["user_reviews"] = history[-20:]

        reviews[memory_id] = {
            "status": status,
            "note": note,
            "history": copy.deepcopy(item["user_reviews"]),
            "updated_at": now,
            "anchor": copy.deepcopy(previous.get("anchor") or _anchor(item)),
        }
        dream["reviews"] = reviews
        if status == "disputed":
            # A single model response may already contain a paraphrase alongside
            # the original. Apply the same decision to the stored profile view
            # immediately instead of waiting three more sessions for a rebuild.
            projected = {}
            for row in items or []:
                if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                    continue
                updated = row
                if row["id"] != memory_id and isinstance(row.get("claim"), str) and row.get("evidence"):
                    updated = _resolve_item(row, reviews)
                projected[updated["id"]] = updated
            dream["items"] = list(projected.values())
        return copy.deepcopy(item)


async def _consolidate_if_due(user_id: str, topic: str) -> dict:
    from backend.memory import _load_profile
    from backend.storage.sessions import count_completed_topic_sessions_since

    profile = await asyncio.to_thread(_load_profile, user_id)
    dreams = profile.get("topic_memories")
    current = dreams.get(topic, {}) if isinstance(dreams, dict) else {}
    if isinstance(current, dict) and current.get("source_cutoff"):
        cutoff = current["source_cutoff"]
        new_sessions = await asyncio.to_thread(
            count_completed_topic_sessions_since,
            topic,
            user_id=user_id,
            created_at=cutoff.get("created_at"),
            session_id=cutoff.get("session_id"),
        )
        if new_sessions < SCHEDULE_AFTER_SESSIONS:
            return {"status": "not_due", "items": 0}
    else:
        completed = await asyncio.to_thread(
            count_completed_topic_sessions_since, topic, user_id=user_id,
        )
        if completed < SCHEDULE_AFTER_SESSIONS:
            return {"status": "not_due", "items": 0}
    return await consolidate_topic_memory(user_id, topic)


async def _memory_dream_worker() -> None:
    from backend.ai_runtime import bind_deadline, reset_deadline

    while True:
        queue = _DREAM_QUEUE
        if queue is None:
            return
        key = await queue.get()
        job = _DREAM_PENDING.pop(key, None)
        if job is None:
            queue.task_done()
            continue
        _DREAM_ACTIVE.add(key)
        user_id, topic, origin = job
        tokens = request_context.bind(
            request_id=origin or request_context.new_request_id(),
            user_id=user_id,
            route="",
            stage="bg:memory_dream",
        )
        deadline_token = bind_deadline(settings.ai_task_timeout_seconds)
        try:
            result = await _consolidate_if_due(user_id, topic)
            logger.info("Memory dream %s: status=%s items=%s", key, result["status"], result["items"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Memory dream %s failed: %s", key, type(exc).__name__)
        finally:
            reset_deadline(deadline_token)
            request_context.unbind(tokens)
            _DREAM_ACTIVE.discard(key)
            queue.task_done()
            rerun = _DREAM_RERUN.pop(key, None)
            if rerun:
                if queue.full():
                    logger.warning("Memory dream follow-up dropped because the queue is full")
                else:
                    _DREAM_PENDING[key] = rerun
                    queue.put_nowait(key)


async def start_memory_dream_worker() -> None:
    global _DREAM_QUEUE, _DREAM_WORKER
    if _DREAM_WORKER is not None and not _DREAM_WORKER.done():
        return
    _DREAM_QUEUE = asyncio.Queue(maxsize=MAX_PENDING_DREAMS)
    _DREAM_PENDING.clear()
    _DREAM_ACTIVE.clear()
    _DREAM_RERUN.clear()
    _DREAM_WORKER = asyncio.create_task(
        _memory_dream_worker(), context=contextvars.Context(),
    )


async def stop_memory_dream_worker() -> None:
    global _DREAM_QUEUE, _DREAM_WORKER
    worker = _DREAM_WORKER
    if worker is not None and not worker.done():
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    if _DREAM_QUEUE is not None:
        while True:
            try:
                _DREAM_QUEUE.get_nowait()
            except asyncio.QueueEmpty:
                break
            _DREAM_QUEUE.task_done()
    _DREAM_QUEUE = None
    _DREAM_WORKER = None
    _DREAM_PENDING.clear()
    _DREAM_ACTIVE.clear()
    _DREAM_RERUN.clear()


def schedule_topic_memory_dream(user_id: str, topic: str) -> bool:
    """Queue one low-volume consolidation after a synced topic-drill session."""
    if not user_id or not isinstance(topic, str) or not topic.strip():
        return False
    queue = _DREAM_QUEUE
    if queue is None or _DREAM_WORKER is None or _DREAM_WORKER.done():
        return False
    origin = request_context.get_request_id() or request_context.new_request_id()
    key = hashlib.sha256(f"{user_id}\0{topic}".encode()).hexdigest()[:24]
    job = (user_id, topic, origin)
    if key in _DREAM_ACTIVE:
        _DREAM_RERUN[key] = job
        return True
    if key in _DREAM_PENDING:
        return False
    if queue.full():
        logger.warning("Memory dream queue full; skipped one consolidation request")
        return False
    _DREAM_PENDING[key] = job
    queue.put_nowait(key)
    return True
