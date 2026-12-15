"""NumpyVectorStore —— SQLite BLOB + numpy 暴力余弦的默认后端。

检索/衰减逻辑取自 vector_memory.py 的自建向量库实现。写入与淘汰语义与
QdrantVectorStore 对齐：add() 按 (user_id|session_id|chunk_type|content) 幂等
（重复写入覆盖而非堆叠重复行），cleanup_oldest() 按 created_at 淘汰最旧。
适配 ≤500 向量/用户 的项目规模（sub-ms 检索）。

所有方法为同步 —— SQLite 的线程本地连接 (get_db) 配合调用方的
asyncio.to_thread 使用，不阻塞事件循环。
"""
from __future__ import annotations

import json
import logging

import numpy as np

from backend.storage.database import get_db, write_tx
from backend.vector_store.base import (
    EMBEDDING_SPACE_KEY,
    MAX_VECTORS_PER_USER,
    RESERVED_METADATA_KEYS,
    AbstractVectorStore,
    MemoryRecord,
    SearchHit,
    _cosine_similarity,
    _deserialize,
    _serialize,
)


logger = logging.getLogger("uvicorn")

# 存储的向量空间标识（metadata JSON 的 embedding_space 键；无需 schema 迁移）。
# metadata 为 NULL / 非法 JSON / 非对象时视为未记录空间（NULL）—— CASE 惰性求值，
# 非法 JSON 不会进入 json_extract（否则 SQLite 会抛 malformed JSON）。
_SPACE_SQL = (
    "(CASE WHEN json_valid(metadata) "
    f"THEN json_extract(metadata, '$.{EMBEDDING_SPACE_KEY}') END)"
)


def _metadata_json(r: MemoryRecord) -> str:
    """空间只取自 record.embedding_space；metadata 里同名键不作数。"""
    meta = {k: v for k, v in (r.metadata or {}).items() if k != EMBEDDING_SPACE_KEY}
    if r.embedding_space is not None:
        meta[EMBEDDING_SPACE_KEY] = r.embedding_space
    return json.dumps(meta, ensure_ascii=False)


def _user_metadata(raw: str | None, *, corrupt_fallback: dict | None = None) -> dict:
    if not raw:
        return {}
    try:
        meta = json.loads(raw)
    except (json.JSONDecodeError, ValueError, TypeError):
        return dict(corrupt_fallback) if corrupt_fallback is not None else {}
    if not isinstance(meta, dict):
        return dict(corrupt_fallback) if corrupt_fallback is not None else {}
    return {k: v for k, v in meta.items() if k not in RESERVED_METADATA_KEYS}


class NumpyVectorStore(AbstractVectorStore):
    """SQLite `memory_vectors` 表 + numpy 余弦。无外部依赖、零运维。"""

    backend = "numpy"

    def add(self, user_id: str, records: list[MemoryRecord]) -> None:
        if not records:
            return
        conn = get_db()
        if conn.in_transaction:
            conn.rollback()
        with conn:
            for r in records:
                # Idempotent on the same identity tuple QdrantVectorStore keys its
                # point id on (user_id|session_id|chunk_type|content): delete any
                # existing row first so a re-indexed session doesn't accumulate
                # duplicate vectors here while the qdrant backend stays deduped.
                where = "user_id=? AND chunk_type=? AND COALESCE(session_id,'')=COALESCE(?,'')"
                params = [user_id, r.chunk_type, r.session_id]
                meta = r.metadata or {}
                if r.chunk_type == "weak_point":
                    # Corrupt legacy metadata should neither break an unrelated
                    # write nor be claimed as a current bound record.
                    where += " AND COALESCE(topic,'')=COALESCE(?,'') AND CASE WHEN json_valid(metadata) THEN json_extract(metadata,'$.weak_point_id') END IS ? AND CASE WHEN json_valid(metadata) THEN json_extract(metadata,'$.weak_point_binding') END IS ?"
                    params.extend((r.topic, meta.get("weak_point_id"), meta.get("weak_point_binding")))
                if r.chunk_type != "weak_point" or not meta.get("weak_point_id"):
                    where += " AND content=?"
                    params.append(r.content)
                conn.execute(f"DELETE FROM memory_vectors WHERE {where}", params)
                conn.execute(
                    "INSERT INTO memory_vectors "
                    "(chunk_type, content, topic, session_id, metadata, embedding, user_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        r.chunk_type, r.content, r.topic, r.session_id,
                        _metadata_json(r),
                        _serialize(r.embedding), user_id, r.created_at,
                    ),
                )

    def search(
        self,
        user_id: str,
        query_vec: np.ndarray,
        *,
        chunk_types: list[str] | None = None,
        topic: str | None = None,
        limit: int = MAX_VECTORS_PER_USER,
        embedding_space: str | None = None,
    ) -> list[SearchHit]:
        # 纯字符串拼装的过滤条件 —— 与重构前 search_memory 的 WHERE 子句一致。
        where = ["user_id = ?"]
        params: list = [user_id]
        if chunk_types:
            placeholders = ",".join("?" for _ in chunk_types)
            where.append(f"chunk_type IN ({placeholders})")
            params.extend(chunk_types)
        if topic:
            where.append("topic = ?")
            params.append(topic)
        if embedding_space is not None:
            where.append(f"{_SPACE_SQL} = ?")
            params.append(embedding_space)
        where_clause = " WHERE " + " AND ".join(where)

        rows = get_db().execute(
            f"SELECT chunk_type, content, topic, session_id, embedding, created_at, metadata "
            f"FROM memory_vectors{where_clause}",
            params,
        ).fetchall()
        if not rows:
            return []

        # 维度守卫：换过 embedding 模型后表里会同时存在新旧维度的向量，直接
        # np.stack 异维度数组会抛 ValueError。这里只保留与查询向量同维度的行
        # （旧维度向量在新模型下本就无法比较），避免崩溃 —— 与 qdrant 后端的
        # 「维度不符则跳过」行为一致。
        qdim = query_vec.shape[0]
        kept = [(_deserialize(r["embedding"]), r) for r in rows]
        kept = [(v, r) for v, r in kept if v.shape[0] == qdim]
        if len(kept) < len(rows):
            logger.warning(
                "NumpyVectorStore: 跳过 %d/%d 条维度不匹配的向量（embedding 模型变更?）。",
                len(rows) - len(kept), len(rows),
            )
        if not kept:
            return []

        embeddings = np.stack([v for v, _ in kept])
        sims = _cosine_similarity(query_vec, embeddings)
        hits = [
            SearchHit(
                content=r["content"], chunk_type=r["chunk_type"], topic=r["topic"],
                session_id=r["session_id"], score=float(sims[i]), created_at=r["created_at"],
                metadata=_read_metadata(r["metadata"]),
            )
            for i, (_, r) in enumerate(kept)
        ]
        # 按裸 cosine 降序，截 limit。limit 默认是全量，最终的时间衰减 + top_k
        # 由调用方做（见 base.search 的契约）。
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]

    def delete_by_type(self, user_id: str, chunk_type: str) -> None:
        with write_tx(get_db()) as conn:
            conn.execute(
                "DELETE FROM memory_vectors WHERE chunk_type = ? AND user_id = ?",
                (chunk_type, user_id),
            )

    def cleanup_oldest(self, user_id: str, max_count: int) -> None:
        with write_tx(get_db()) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM memory_vectors WHERE user_id = ?", (user_id,)
            ).fetchone()[0]
            if count <= max_count:
                return
            # 保留 created_at 最新的 max_count 条（id 仅做确定性 tie-break），删其余。
            # 以 created_at 为主序与 QdrantVectorStore.cleanup_oldest 对齐，使两个后端
            # 越过上限时淘汰同一批记录（qdrant 无插入自增 id，只能按 created_at）。
            conn.execute(
                "DELETE FROM memory_vectors WHERE user_id = ? AND id NOT IN ("
                "  SELECT id FROM memory_vectors WHERE user_id = ? "
                "  ORDER BY created_at DESC, id DESC LIMIT ?"
                ")",
                (user_id, user_id, max_count),
            )

    def count(self, user_id: str) -> int:
        return get_db().execute(
            "SELECT COUNT(*) FROM memory_vectors WHERE user_id = ?", (user_id,)
        ).fetchone()[0]

    def iter_embeddings(
        self, user_id: str, chunk_type: str, *, embedding_space: str | None = None,
    ) -> dict[str, np.ndarray]:
        sql = "SELECT content, embedding FROM memory_vectors WHERE chunk_type = ? AND user_id = ?"
        params: list = [chunk_type, user_id]
        if embedding_space is not None:
            sql += f" AND {_SPACE_SQL} = ?"
            params.append(embedding_space)
        rows = get_db().execute(sql, params).fetchall()
        return {r["content"]: _deserialize(r["embedding"]) for r in rows}

    def stale_records(
        self, user_id: str, embedding_space: str, limit: int = MAX_VECTORS_PER_USER,
    ) -> list[MemoryRecord]:
        # `IS NOT` 是 SQLite 的 NULL 安全不等：未记录空间（NULL）的 legacy 行也算 stale。
        rows = get_db().execute(
            f"SELECT chunk_type, content, topic, session_id, metadata, created_at, "
            f"{_SPACE_SQL} AS space FROM memory_vectors "
            f"WHERE user_id = ? AND {_SPACE_SQL} IS NOT ? "
            f"ORDER BY created_at ASC, id ASC LIMIT ?",
            (user_id, embedding_space, limit),
        ).fetchall()
        return [
            MemoryRecord(
                content=r["content"], chunk_type=r["chunk_type"], topic=r["topic"],
                session_id=r["session_id"], embedding=np.zeros(0, dtype=np.float32),
                created_at=r["created_at"], metadata=_user_metadata(r["metadata"]),
                embedding_space=r["space"],
            )
            for r in rows
        ]

    def users_with_stale_records(self, embedding_space: str) -> list[str]:
        rows = get_db().execute(
            f"SELECT DISTINCT user_id FROM memory_vectors "
            f"WHERE user_id IS NOT NULL AND user_id != '' AND {_SPACE_SQL} IS NOT ? "
            f"ORDER BY user_id",
            (embedding_space,),
        ).fetchall()
        return [r["user_id"] for r in rows]


def _read_metadata(raw):
    return _user_metadata(raw, corrupt_fallback={"weak_point_binding": "unresolved"})
