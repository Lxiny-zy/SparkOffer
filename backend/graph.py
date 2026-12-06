"""题目关联图谱 — 从历史 drill 题目构建语义相似度图。"""
import hashlib
import json
import math
import sqlite3
from datetime import datetime, timezone

import numpy as np

from backend.vector_store.base import _serialize, _deserialize
from backend.storage.database import get_db

SIMILARITY_THRESHOLD = 0.65
MAX_GRAPH_QUESTIONS = 500


def _hash_question(text: str, user_id: str, topic: str, fingerprint: str) -> str:
    identity = "\0".join((user_id, topic, fingerprint, text))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _extract_questions(conn: sqlite3.Connection, topic: str, user_id: str) -> tuple[list[dict], dict]:
    """Extract all questions with scores from completed drill / jd_prep / recording sessions for a topic.

    Returns (questions, debug_meta) — meta is used by the frontend to surface
    diagnostic info when the graph is empty.
    """
    # Accept any mode that produces per-question scores. Drop the strict
    # `review IS NOT NULL` filter — if the streamed review write was interrupted
    # but scores landed, we should still render the node.
    rows = conn.execute(
        "SELECT session_id, mode, questions, scores, review, created_at FROM sessions "
        "WHERE topic = ? AND user_id = ? AND mode IN ('topic_drill', 'jd_prep', 'recording') "
        "ORDER BY created_at ASC",
        (topic, user_id),
    ).fetchall()

    # question_text → latest record (dedup by keeping last occurrence)
    seen: dict[str, dict] = {}
    question_order = 0
    sessions_total = len(rows)
    sessions_with_scores = 0
    sessions_without_review = 0
    last_session_at = ""
    for row in rows:
        if row["created_at"] and row["created_at"] > last_session_at:
            last_session_at = row["created_at"]
        scores_raw = row["scores"] or "[]"
        scores = json.loads(scores_raw)
        if not scores:
            continue
        sessions_with_scores += 1
        if not row["review"]:
            sessions_without_review += 1
        questions = json.loads(row["questions"] or "[]")
        score_map = {
            str(s["question_id"]): s
            for s in scores
            if isinstance(s, dict) and s.get("question_id") is not None
        }

        for q in questions:
            if not isinstance(q, dict):
                continue
            text = q.get("question", "").strip()
            if not text:
                continue
            qid = q.get("id")
            sc = score_map.get(str(qid), {}) if qid is not None else {}
            if sc.get("skipped"):
                continue
            score_val = sc.get("score")
            # Only include questions that were actually answered and scored
            if isinstance(score_val, bool) or not isinstance(score_val, (int, float)) or not math.isfinite(score_val):
                continue

            question_order += 1
            seen[text] = {
                "question": text,
                "score": score_val,
                "focus_area": q.get("focus_area", ""),
                "difficulty": q.get("difficulty", 3),
                "date": row["created_at"][:10] if row["created_at"] else "",
                "session_id": row["session_id"],
                "_order": question_order,
            }

    all_questions = sorted(seen.values(), key=lambda item: item["_order"])
    selected_questions = all_questions[-MAX_GRAPH_QUESTIONS:]
    for question in selected_questions:
        question.pop("_order", None)

    meta = {
        "sessions_total": sessions_total,
        "sessions_with_scores": sessions_with_scores,
        "sessions_without_review": sessions_without_review,
        "last_session_at": last_session_at,
        "unique_questions": len(seen),
        "returned_questions": len(selected_questions),
        "truncated": len(all_questions) > len(selected_questions),
    }
    return selected_questions, meta


def _get_or_compute_embeddings(
    conn: sqlite3.Connection,
    questions: list[dict],
    topic: str,
    user_id: str,
) -> np.ndarray:
    """Return (N, 1024) embedding matrix. Uses cache table, computes missing."""
    from backend.indexer import embedding_producer_identity
    from backend.llm_provider import get_embedding

    # Bind the producer first and key the cache by that instance's identity.
    # Reading the global config identity separately lets a concurrent settings
    # save store model B's vectors under model A's key, reused forever after.
    embed_model = get_embedding()
    fingerprint = embedding_producer_identity(embed_model)
    hashes = [
        _hash_question(q["question"], user_id, topic, fingerprint)
        for q in questions
    ]

    # Load cached
    cached: dict[str, np.ndarray] = {}
    if hashes:
        placeholders = ",".join("?" for _ in hashes)
        rows = conn.execute(
            f"SELECT question_hash, embedding FROM question_embeddings "
            f"WHERE user_id = ? AND topic = ? AND question_hash IN ({placeholders})",
            [user_id, topic, *hashes],
        ).fetchall()
        for r in rows:
            cached[r["question_hash"]] = _deserialize(r["embedding"])

    # Find missing
    to_embed = []
    to_embed_idx = []
    for i, (h, q) in enumerate(zip(hashes, questions)):
        if h not in cached:
            to_embed.append(q["question"])
            to_embed_idx.append(i)

    # Batch embed missing
    if to_embed:
        batch_size = 64
        vectors: list = []
        for start in range(0, len(to_embed), batch_size):
            vectors.extend(embed_model.get_text_embedding_batch(to_embed[start:start + batch_size]))
        now = datetime.now(timezone.utc).isoformat()
        if conn.in_transaction:
            conn.rollback()
        with conn:
            for text, vec, idx in zip(to_embed, vectors, to_embed_idx):
                vec_np = np.array(vec, dtype=np.float32)
                h = hashes[idx]
                cached[h] = vec_np
                conn.execute(
                    "INSERT OR REPLACE INTO question_embeddings "
                    "(question_hash, topic, question_text, embedding, user_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (h, topic, text, _serialize(vec_np), user_id, now),
                )

    # Build matrix in order
    matrix = np.stack([cached[h] for h in hashes])
    return matrix


def build_graph(topic: str, user_id: str) -> dict:
    """Build question relationship graph for a topic.

    Returns {"nodes": [...], "links": [...], "meta": {...}}
    """
    conn = get_db()
    questions, meta = _extract_questions(conn, topic, user_id)

    if len(questions) < 2:
        return {
            "nodes": [
                {"id": i, **q} for i, q in enumerate(questions)
            ],
            "links": [],
            "meta": meta,
        }

    embeddings = _get_or_compute_embeddings(conn, questions, topic, user_id)

    # Build nodes
    nodes = []
    for i, q in enumerate(questions):
        nodes.append({
            "id": i,
            "question": q["question"],
            "score": q["score"],
            "focus_area": q["focus_area"],
            "difficulty": q["difficulty"],
            "date": q["date"],
            "session_id": q["session_id"],
        })

    # Vectorized pairwise cosine similarity -> links
    mat = np.asarray(embeddings, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    safe_norms = np.where(norms > 1e-12, norms, 1.0)
    normed = np.where(norms > 1e-12, mat / safe_norms, 0.0)
    sim_matrix = normed @ normed.T
    tri_i, tri_j = np.triu_indices(len(questions), k=1)
    mask = sim_matrix[tri_i, tri_j] >= SIMILARITY_THRESHOLD
    links = [
        {
            "source": int(i),
            "target": int(j),
            "similarity": round(float(sim_matrix[i, j]), 3),
        }
        for i, j in zip(tri_i[mask], tri_j[mask])
    ]

    return {"nodes": nodes, "links": links, "meta": meta}
