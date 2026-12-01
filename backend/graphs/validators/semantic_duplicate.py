"""Flag questions that look like recent ones or duplicate each other.

Uses Redis-cached embeddings (Phase 0). The cosine threshold is intentionally
high (0.9) — the dedup validator should only fire on near-identical paraphrases,
not on questions that happen to share a topic.
"""
from __future__ import annotations

import logging

import numpy as np

from backend.utils.question_text import question_text_key
from backend.vector_store.base import _cosine_similarity

from .base import ValidationContext, ValidationResult

logger = logging.getLogger("uvicorn")


DUP_THRESHOLD = 0.90
MAX_BAD_QUESTIONS = 4


class SemanticDuplicateValidator:
    name = "semantic_duplicate"

    def validate(self, questions: list[dict], ctx: ValidationContext) -> ValidationResult:
        history = {key: text for text in ctx.recent_questions[-20:] if (key := question_text_key(text))}
        reasons = {}
        ids = []
        candidates = []
        seen = set()
        for q in questions:
            qid, text = q.get("id"), q.get("question")
            key = question_text_key(text)
            if qid is None or not key:
                continue  # schema validation owns incomplete question objects
            ids.append(qid)
            if key in history:
                reasons[qid] = "本题与最近历史题的完整题干相同。请保留练习目标，改用不同问题。"
            elif key in seen:
                reasons[qid] = "本题与同批早一题题干相同。请改用不同问题。"
            else:
                candidates.append((qid, text))
            seen.add(key)

        complete = True
        if candidates and (history or len(candidates) > 1):
            try:
                from backend.llm_provider import get_embedding
                from backend.redis_cache import get_cache

                model, cache = get_embedding(), get_cache()

                def embed(text):
                    try:
                        v = np.asarray(cache.embed_text(text, model=model), dtype=np.float32)
                        if v.ndim != 1 or not v.size or not np.all(np.isfinite(v)) or not (1e-10 < np.linalg.norm(v) < np.inf):
                            return None
                        return v
                    except Exception:  # noqa: BLE001 -- optional provider row; missing coverage is recorded below
                        return None

                def matches(vector, refs):
                    nonlocal complete
                    compatible = [v for v in refs if v is not None and v.shape == vector.shape]
                    if len(compatible) != len(refs):
                        complete = False
                    return bool(compatible and float(_cosine_similarity(vector, np.stack(compatible)).max()) >= DUP_THRESHOLD)

                recent = [embed(text) for text in history.values()]
                kept = []
                for qid, text in candidates:
                    vector = embed(text)
                    if vector is None:
                        complete = False
                    elif matches(vector, recent):
                        reasons[qid] = "本题与最近历史题语义重复（cosine ≥ 0.9）。请保留练习目标，改用不同问题。"
                        continue
                    elif matches(vector, kept):
                        reasons[qid] = "本题与同批早一题语义重复。请改成考察不同角度。"
                        continue
                    kept.append(vector)  # a rejected duplicate is never a comparison reference
            except Exception as exc:  # noqa: BLE001 -- keep exact matches if the optional provider is unavailable
                complete = False
                logger.warning("Question duplicate check could not complete semantic comparisons (%s)", type(exc).__name__)

        # Repair is bounded and follows the artifact's order, not the order in
        # which lexical/semantic checks find duplicates.
        bad_ids = [qid for qid in ids if qid in reasons][:MAX_BAD_QUESTIONS]
        summary = f"{len(reasons)} duplicate(s)" if reasons else "no semantic duplicates"
        if not complete:
            summary = f"semantic_incomplete; {len(reasons)} duplicate(s)"
        return ValidationResult(ok=not bad_ids, bad_ids=bad_ids, reasons={i: reasons[i] for i in bad_ids},
                                summary=summary, complete=complete)
