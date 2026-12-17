"""知识训练卡片持久化 + SM-2 复习调度 (SQLite).

知识训练场生成的卡片落库于此。每张卡的 id 是确定性 kt-hash（topic|title|来源），
所以重复生成同一张卡是 INSERT OR IGNORE 的空操作（精确去重）。熟悉度标记驱动
SM-2 间隔重复：到期（next_review <= 今天）的卡进入「到期复习」队列，遗忘曲线由此生效。
"""
from collections.abc import Collection
from datetime import datetime, timezone
import json
import uuid

from backend.storage.database import get_db, write_tx
from backend import spaced_repetition as _sr
from backend.spaced_repetition import sm2_update

# 三档熟悉度 → 0-10 分，喂给 SM-2（quality = min(5, score//2)）：
#   已掌握 → 9（quality 4，间隔拉长）
#   模糊   → 6（quality 3，勉强 pass，短间隔）
#   不会   → 2（quality 1，判错，重置到 1 天）
FAMILIARITY_SCORE = {"known": 9.0, "uncertain": 6.0, "unknown": 2.0}


def _parse_follow_ups(raw) -> list[dict]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict) and item.get("id")]


def _row_to_dict(row) -> dict:
    d = dict(row)
    d["tags"] = json.loads(d.get("tags") or "[]")
    d["source_refs"] = json.loads(d.get("source_refs") or "[]")
    d["sr_state"] = json.loads(d.get("sr_state") or "{}")
    d["resume_link"] = json.loads(d.get("resume_link") or "null")
    d["follow_ups"] = _parse_follow_ups(d.get("follow_ups"))
    d["review_source"] = "self_report"
    return d


def _first_ref(source_refs: list) -> tuple[str, str]:
    if source_refs and isinstance(source_refs[0], dict):
        ref = source_refs[0]
        return (ref.get("filename", "") or "", ref.get("header_path", "") or "")
    return ("", "")


def upsert_cards(user_id: str, topic: str, depth: str, cards: list[dict]) -> list[dict]:
    """Persist generated cards (exact dedup via PRIMARY KEY). Existing cards keep
    their SRS state untouched. Returns the stored rows for all given ids, so the
    caller can return cards with their current familiarity / due state.

    A card's own ``topic`` wins over the ``topic`` argument (resume-aggregated
    batches mix topics). When a resume-generated card hits an existing scattered
    card, the existing row only gains the resume link it was missing — its
    content and review history are never overwritten."""
    if not cards:
        return []
    ids = []
    with write_tx(get_db()) as conn:
        for card in cards:
            cid = card.get("id")
            if not cid:
                continue
            ids.append(cid)
            src_file, src_header = _first_ref(card.get("source_refs") or [])
            link = card.get("resume_link") or None
            conn.execute(
                "INSERT INTO knowledge_cards "
                "(id, user_id, topic, title, knowledge, example, question, answer, "
                " mnemonic, tags, source_refs, source_file, source_header, depth, "
                " resume_point_id, resume_link) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, id) DO UPDATE SET "
                " resume_point_id = excluded.resume_point_id, "
                " resume_link = excluded.resume_link, "
                " updated_at = CURRENT_TIMESTAMP "
                "WHERE COALESCE(knowledge_cards.resume_point_id, '') = '' "
                "  AND excluded.resume_point_id <> ''",
                (
                    cid, user_id, card.get("topic") or topic,
                    card.get("title", ""), card.get("knowledge", ""),
                    card.get("example", ""), card.get("question", ""), card.get("answer", ""),
                    card.get("mnemonic", ""),
                    json.dumps(card.get("tags") or [], ensure_ascii=False),
                    json.dumps(card.get("source_refs") or [], ensure_ascii=False),
                    src_file, src_header, depth,
                    (link or {}).get("point_id", "") if link else "",
                    json.dumps(link, ensure_ascii=False) if link else "",
                ),
            )
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    rows = get_db().execute(
        f"SELECT * FROM knowledge_cards WHERE user_id = ? AND id IN ({placeholders})",
        [user_id, *ids],
    ).fetchall()
    by_id = {r["id"]: _row_to_dict(r) for r in rows}
    # Preserve the generation order of `cards`.
    return [by_id[cid] for cid in ids if cid in by_id]


CARD_ORIGINS = {"resume"}


def _normalize_topics_filter(topics: Collection[str] | None) -> list[str] | None:
    if topics is None:
        return None
    return sorted({t for t in topics if isinstance(t, str) and t})


def list_cards(
    *, user_id: str, topic: str | None = None, topics: Collection[str] | None = None,
    familiarity: str | None = None, depth: str | None = None,
    due_only: bool = False, origin: str | None = None,
    limit: int = 200, offset: int = 0,
) -> dict:
    """List cards. ``origin="resume"`` keeps only resume-linked cards (any topic)."""
    if origin is not None and origin not in CARD_ORIGINS:
        raise ValueError(f"unknown card origin: {origin}")
    topic_list = _normalize_topics_filter(topics)
    if topic_list is not None and not topic_list:
        return {"items": [], "total": 0}
    conn = get_db()
    where = ["user_id = ?"]
    params: list = [user_id]
    if topic:
        where.append("topic = ?")
        params.append(topic)
    if topic_list is not None:
        placeholders = ",".join("?" for _ in topic_list)
        where.append(f"topic IN ({placeholders})")
        params.extend(topic_list)
    if origin == "resume":
        where.append("COALESCE(resume_point_id, '') <> ''")
    if familiarity:
        where.append("familiarity = ?")
        params.append(familiarity)
    if depth:
        where.append("COALESCE(NULLIF(depth, ''), 'understand') = ?")
        params.append(depth)
    if due_only:
        where.append("next_review IS NOT NULL AND next_review <= ?")
        params.append(_sr.review_today_iso())
    where_sql = " AND ".join(where)
    total = conn.execute(
        f"SELECT COUNT(*) FROM knowledge_cards WHERE {where_sql}", params
    ).fetchone()[0]
    # Due cards first by due date; otherwise newest first.
    order = "next_review ASC" if due_only else "created_at DESC"
    rows = conn.execute(
        f"SELECT * FROM knowledge_cards WHERE {where_sql} ORDER BY {order} LIMIT ? OFFSET ?",
        params + [limit, offset],
    ).fetchall()
    return {"items": [_row_to_dict(r) for r in rows], "total": total}


def get_due_cards(
    *, user_id: str, topic: str | None = None, topics: Collection[str] | None = None,
    origin: str | None = None, limit: int = 50,
) -> list[dict]:
    return list_cards(
        user_id=user_id, topic=topic, topics=topics, origin=origin, due_only=True, limit=limit,
    )["items"]


def record_review(*, user_id: str, card_id: str, familiarity: str) -> dict | None:
    """Apply a familiarity mark to a card: update SM-2 state + next_review.
    Returns the updated card dict, or None if the card doesn't exist."""
    if familiarity not in FAMILIARITY_SCORE:
        raise ValueError(f"unknown familiarity: {familiarity}")
    today_iso = _sr.review_today_iso()
    with write_tx(get_db(), immediate=True) as conn:
        row = conn.execute(
            "SELECT * FROM knowledge_cards WHERE user_id = ? AND id = ?",
            (user_id, card_id),
        ).fetchone()
        if row is None:
            return None
        # Repeating the mark the card already has before it is due again (a retry
        # after a lost response, or a second click) is not a new review: applying
        # SM-2 again would push the interval forward twice for one recall.
        if (
            row["familiarity"] == familiarity
            and row["next_review"]
            and str(row["next_review"]) > today_iso
        ):
            return _row_to_dict(row)
        sr_state = json.loads(row["sr_state"] or "{}")
        new_sr = sm2_update(sr_state, FAMILIARITY_SCORE[familiarity])
        conn.execute(
            "UPDATE knowledge_cards SET familiarity = ?, sr_state = ?, next_review = ?, "
            "review_count = review_count + 1, last_reviewed_at = CURRENT_TIMESTAMP, "
            "updated_at = CURRENT_TIMESTAMP WHERE user_id = ? AND id = ?",
            (
                familiarity, json.dumps(new_sr, ensure_ascii=False),
                new_sr.get("next_review"), user_id, card_id,
            ),
        )
        updated = conn.execute(
            "SELECT * FROM knowledge_cards WHERE user_id = ? AND id = ?",
            (user_id, card_id),
        ).fetchone()
        return _row_to_dict(updated)


def _coverage_refs(
    source_refs: str | None,
    source_file: str | None,
    source_header: str | None,
) -> list[tuple[str, str, str | None]]:
    """Read source coverage, retaining compatibility with pre-section-id rows."""
    try:
        refs = json.loads(source_refs or "[]")
    except (TypeError, ValueError):
        refs = []
    out: list[tuple[str, str, str | None]] = []
    if isinstance(refs, list):
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            filename = str(ref.get("filename") or "").strip()
            header = str(ref.get("header_path") or "").strip()
            if filename and header:
                section_id = str(ref.get("section_id") or "").strip() or None
                key = (filename, header, section_id)
                if key not in out:
                    out.append(key)
    if not out:
        filename = str(source_file or "").strip()
        header = str(source_header or "").strip()
        if filename or header:
            out.append((filename, header, None))
    return out


def get_card(*, user_id: str, card_id: str) -> dict | None:
    row = get_db().execute(
        "SELECT * FROM knowledge_cards WHERE user_id = ? AND id = ?",
        (user_id, card_id),
    ).fetchone()
    return _row_to_dict(row) if row is not None else None


def append_card_followup(
    *, user_id: str, card_id: str, question: str, answer: str, max_items: int = 12,
) -> tuple[dict, dict] | None:
    """Atomically append one follow-up Q&A note to a card, keeping the latest ``max_items``."""
    entry = {
        "id": f"fu-{uuid.uuid4().hex[:8]}",
        "question": question.strip(),
        "answer": answer.strip(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    with write_tx(get_db(), immediate=True) as conn:
        row = conn.execute(
            "SELECT * FROM knowledge_cards WHERE user_id = ? AND id = ?",
            (user_id, card_id),
        ).fetchone()
        if row is None:
            return None
        items = _parse_follow_ups(row["follow_ups"])
        items.append(entry)
        if max_items > 0 and len(items) > max_items:
            items = items[-max_items:]
        conn.execute(
            "UPDATE knowledge_cards SET follow_ups = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE user_id = ? AND id = ?",
            (json.dumps(items, ensure_ascii=False), user_id, card_id),
        )
        updated = conn.execute(
            "SELECT * FROM knowledge_cards WHERE user_id = ? AND id = ?",
            (user_id, card_id),
        ).fetchone()
        return entry, _row_to_dict(updated)


def delete_card_followup(
    *, user_id: str, card_id: str, followup_id: str,
) -> tuple[dict | None, bool]:
    """Delete one follow-up Q&A note from a card. Returns ``(updated_card, deleted)``."""
    with write_tx(get_db(), immediate=True) as conn:
        row = conn.execute(
            "SELECT * FROM knowledge_cards WHERE user_id = ? AND id = ?",
            (user_id, card_id),
        ).fetchone()
        if row is None:
            return None, False
        items = _parse_follow_ups(row["follow_ups"])
        kept = [item for item in items if item.get("id") != followup_id]
        if len(kept) == len(items):
            return _row_to_dict(row), False
        conn.execute(
            "UPDATE knowledge_cards SET follow_ups = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE user_id = ? AND id = ?",
            (json.dumps(kept, ensure_ascii=False), user_id, card_id),
        )
        updated = conn.execute(
            "SELECT * FROM knowledge_cards WHERE user_id = ? AND id = ?",
            (user_id, card_id),
        ).fetchone()
        return _row_to_dict(updated), True


def covered_section_keys(user_id: str, topic: str, *, depth: str | None = None) -> set[tuple[str, ...]]:
    """Coverage keys for one topic: exact IDs for new cards, old path pairs otherwise.

    When ``depth`` is provided, only cards of that depth mark a section covered so
    users can progress from ``basic`` to ``understand`` to ``interview_expression``
    on the same knowledge sections.
    """
    conn = get_db()
    sql = (
        "SELECT source_file, source_header, source_refs FROM knowledge_cards "
        "WHERE user_id = ? AND topic = ?"
    )
    params: list = [user_id, topic]
    if depth:
        sql += " AND COALESCE(NULLIF(depth, ''), 'understand') = ?"
        params.append(depth)
    rows = conn.execute(sql, params).fetchall()
    keys: set[tuple[str, ...]] = set()
    for row in rows:
        for filename, header, section_id in _coverage_refs(
            row["source_refs"], row["source_file"], row["source_header"],
        ):
            key = (filename, header, section_id) if section_id else (filename, header)
            keys.add(key)
    return keys


def covered_section_keys_all(user_id: str, *, depth: str | None = None) -> set[tuple[str, ...]]:
    """Coverage across topics, exact by section ID for new cards.

    When ``depth`` is provided, restricts coverage to cards generated at that depth.
    """
    conn = get_db()
    sql = "SELECT topic, source_file, source_header, source_refs FROM knowledge_cards WHERE user_id = ?"
    params: list = [user_id]
    if depth:
        sql += " AND COALESCE(NULLIF(depth, ''), 'understand') = ?"
        params.append(depth)
    rows = conn.execute(sql, params).fetchall()
    keys: set[tuple[str, ...]] = set()
    for row in rows:
        topic = row["topic"] or ""
        for filename, header, section_id in _coverage_refs(
            row["source_refs"], row["source_file"], row["source_header"],
        ):
            base = (topic, filename, header)
            keys.add((*base, section_id) if section_id else base)
    return keys


def resume_point_stats(
    user_id: str, topics: Collection[str] | None = None,
) -> dict[str, dict[str, int]]:
    """Per resume knowledge point: generated / mastered / due card counts."""
    topic_list = _normalize_topics_filter(topics)
    if topic_list is not None and not topic_list:
        return {}
    conn = get_db()
    where = ["user_id = ?", "COALESCE(resume_point_id, '') <> ''"]
    params: list = [_sr.review_today_iso(), user_id]
    if topic_list is not None:
        placeholders = ",".join("?" for _ in topic_list)
        where.append(f"topic IN ({placeholders})")
        params.extend(topic_list)
    where_sql = " AND ".join(where)
    rows = conn.execute(
        "SELECT resume_point_id AS pid, COUNT(*) AS total, "
        " SUM(CASE WHEN familiarity = 'known' THEN 1 ELSE 0 END) AS known, "
        " SUM(CASE WHEN next_review IS NOT NULL AND next_review <= ? THEN 1 ELSE 0 END) AS due "
        f"FROM knowledge_cards WHERE {where_sql} "
        "GROUP BY resume_point_id",
        params,
    ).fetchall()
    return {
        r["pid"]: {"cards": r["total"], "known": r["known"] or 0, "due": r["due"] or 0}
        for r in rows
    }


def topic_due_counts(user_id: str) -> dict[str, int]:
    """Per-topic count of cards due for review today — for the availability badges."""
    conn = get_db()
    rows = conn.execute(
        "SELECT topic, COUNT(*) AS n FROM knowledge_cards "
        "WHERE user_id = ? AND next_review IS NOT NULL AND next_review <= ? "
        "GROUP BY topic",
        (user_id, _sr.review_today_iso()),
    ).fetchall()
    return {r["topic"]: r["n"] for r in rows}


def topic_saved_counts(user_id: str) -> dict[str, int]:
    """Per-topic count of saved cards — for the availability badges."""
    conn = get_db()
    rows = conn.execute(
        "SELECT topic, COUNT(*) AS n FROM knowledge_cards WHERE user_id = ? GROUP BY topic",
        (user_id,),
    ).fetchall()
    return {r["topic"]: r["n"] for r in rows}


def delete_card(*, user_id: str, card_id: str) -> bool:
    with write_tx(get_db()) as conn:
        cur = conn.execute(
            "DELETE FROM knowledge_cards WHERE user_id = ? AND id = ?", (user_id, card_id)
        )
    return cur.rowcount > 0


def delete_topic_cards(*, user_id: str, topic: str) -> int:
    with write_tx(get_db()) as conn:
        cur = conn.execute(
            "DELETE FROM knowledge_cards WHERE user_id = ? AND topic = ?",
            (user_id, topic),
        )
    return max(cur.rowcount, 0)


def delete_all_cards(*, user_id: str, origin: str | None = None) -> int:
    """Explicitly delete a user's saved cards (all, or ``origin='resume'`` only)."""
    if origin is not None and origin not in CARD_ORIGINS:
        raise ValueError(f"unknown card origin: {origin}")
    with write_tx(get_db()) as conn:
        if origin == "resume":
            cur = conn.execute(
                "DELETE FROM knowledge_cards WHERE user_id = ? AND COALESCE(resume_point_id, '') <> ''",
                (user_id,),
            )
        else:
            cur = conn.execute(
                "DELETE FROM knowledge_cards WHERE user_id = ?",
                (user_id,),
            )
    return max(cur.rowcount, 0)
