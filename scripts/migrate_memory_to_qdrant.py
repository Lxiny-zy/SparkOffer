"""把 SQLite memory_vectors 的存量记忆向量迁移到 Qdrant。

仅迁移「记忆库」(memory_vectors 表)；薄弱点去重 / 题目去重的缓存按设计保留在
SQLite，不迁移。

用法（仓库根目录，用 -m 让 backend.* 可解析）：
    python -m scripts.migrate_memory_to_qdrant                 # 迁移全部用户
    python -m scripts.migrate_memory_to_qdrant --user <uid>    # 仅某用户
    python -m scripts.migrate_memory_to_qdrant --recreate      # 先删 collection 重建

幂等：point id 由 QdrantVectorStore.make_point_id 确定性生成，重跑不产生重复。
前提：.env 配好 QDRANT_URL（脚本据此连 Qdrant）。

注意：collection 维度按「存量向量的实际维度」创建，故迁移假设 embedding 模型未变。
若中途换过 embedding 模型导致维度变化，应重新生成向量而非迁移旧向量。
"""
from __future__ import annotations

import sys as _sys
# Windows 控制台默认 GBK，强制 UTF-8 以正常打印中文路径/统计。
try:
    _sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

import argparse
import json
import sys
from collections import defaultdict
import numpy as np

from backend.config import settings
from backend.llm_provider import get_embedding
from backend.storage.database import get_db
from backend.vector_memory import _space_of
from backend.vector_store.base import (
    EMBEDDING_SPACE_KEY,
    RESERVED_METADATA_KEYS,
    MemoryRecord,
    _deserialize,
)
from backend.vector_store.qdrant_store import QdrantVectorStore, make_point_id
from backend.vector_store.qdrant_tuning import vector_params as low_memory_vector_params

_COLS = "chunk_type, content, topic, session_id, metadata, embedding, user_id, created_at"


def _load_rows(user: str | None):
    conn = get_db()
    if user:
        return conn.execute(
            f"SELECT {_COLS} FROM memory_vectors WHERE user_id = ?", (user,),
        ).fetchall()
    return conn.execute(f"SELECT {_COLS} FROM memory_vectors").fetchall()


def _to_record(row) -> MemoryRecord:
    try:
        meta = json.loads(row["metadata"]) if row["metadata"] else {}
    except (json.JSONDecodeError, TypeError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return MemoryRecord(
        content=row["content"],
        chunk_type=row["chunk_type"],
        topic=row["topic"],
        session_id=row["session_id"],
        embedding=_deserialize(row["embedding"]),
        created_at=row["created_at"],
        metadata=meta,
        # numpy 把向量空间存在 metadata 里；qdrant 存为独立 payload 字段，store.add
        # 不会从 metadata 里读它，所以这里显式搬过去，否则迁移后全变成 legacy 点。
        embedding_space=meta.pop(EMBEDDING_SPACE_KEY, None),
    )


def _scroll_qdrant_records(store: QdrantVectorStore, user: str | None) -> dict[str, list[MemoryRecord]]:
    """Scroll existing Qdrant payloads so --recreate works on Qdrant-native deployments."""
    from qdrant_client.models import FieldCondition, Filter, MatchValue

    if not store.client.collection_exists(store.collection_name):
        return {}
    flt = (
        Filter(must=[FieldCondition(key="user_id", match=MatchValue(value=user))])
        if user
        else Filter(must=[])
    )
    points = store._scroll_all(flt, True)
    by_user: dict[str, list[MemoryRecord]] = defaultdict(list)
    for p in points:
        pl = dict(p.payload or {})
        uid = pl.get("user_id")
        content = pl.get("content", "")
        if not uid or not content:
            continue
        by_user[uid].append(MemoryRecord(
            content=content,
            chunk_type=pl.get("chunk_type", ""),
            topic=pl.get("topic"),
            session_id=pl.get("session_id"),
            embedding=np.zeros(0, dtype=np.float32),
            created_at=pl.get("created_at", ""),
            metadata={k: v for k, v in pl.items() if k not in RESERVED_METADATA_KEYS},
            embedding_space=pl.get(EMBEDDING_SPACE_KEY),
        ))
    return by_user


def _reembed_records(by_user: dict[str, list[MemoryRecord]]) -> None:
    """Re-encode all records with the currently configured embedding model."""
    embed_model = get_embedding()
    space = _space_of(embed_model)
    batch_size = 32
    for records in by_user.values():
        for start in range(0, len(records), batch_size):
            chunk = records[start:start + batch_size]
            vectors = embed_model.get_text_embedding_batch([r.content for r in chunk])
            for rec, vec in zip(chunk, vectors):
                rec.embedding = np.asarray(vec, dtype=np.float32)
                rec.embedding_space = space


def main():
    parser = argparse.ArgumentParser(description="Migrate or re-embed memory vectors in Qdrant.")
    parser.add_argument("--user", help="只迁移/重嵌入指定 user_id（默认全部）")
    parser.add_argument("--recreate", action="store_true", help="删除并按当前模型或存量维度重建 collection")
    parser.add_argument("--reembed", action="store_true", help="用当前配置的 embedding 模型重新生成向量")
    parser.add_argument("--collection", help="覆盖 collection 名（默认 settings.qdrant_memory_collection）")
    args = parser.parse_args()

    if not settings.qdrant_url:
        print("ERROR: QDRANT_URL 未配置（检查 .env）。", file=sys.stderr)
        sys.exit(1)

    collection = args.collection or settings.qdrant_memory_collection
    try:
        store = QdrantVectorStore(
            url=settings.qdrant_url,
            api_key=settings.qdrant_api_key or None,
            collection_name=collection,
        )
    except Exception as e:
        print(f"ERROR: 无法连接 Qdrant（{settings.qdrant_url}）：{e}", file=sys.stderr)
        sys.exit(1)

    rows = _load_rows(args.user)
    by_user: dict[str, list[MemoryRecord]] = defaultdict(list)
    seen_ids: set[str] = set()
    skipped = 0
    for row in rows:
        if not row["user_id"]:
            skipped += 1
            continue
        rec = _to_record(row)
        pid = make_point_id(
            row["user_id"], rec.session_id, rec.chunk_type, rec.content,
            topic=rec.topic, metadata=rec.metadata,
        )
        seen_ids.add(pid)
        by_user[row["user_id"]].append(rec)

    # Qdrant-native scroll: preserve existing Qdrant payloads when recreating or
    # when SQLite memory_vectors is empty.
    scrolled = _scroll_qdrant_records(store, args.user if not args.recreate else None)
    need_reembed = bool(args.reembed)
    for uid, q_records in scrolled.items():
        for rec in q_records:
            pid = make_point_id(
                uid, rec.session_id, rec.chunk_type, rec.content,
                topic=rec.topic, metadata=rec.metadata,
            )
            if pid not in seen_ids:
                seen_ids.add(pid)
                by_user[uid].append(rec)
                need_reembed = True

    if not by_user:
        print("没有可迁移或重嵌入的向量。")
        return

    if args.recreate and scrolled:
        need_reembed = True

    if need_reembed:
        _reembed_records(by_user)

    if args.recreate and store.client.collection_exists(collection):
        store.client.delete_collection(collection)
        store._exists_cached = False
        store._dim = None
        store._space_index_ensured = False
        print(f"已删除原 collection '{collection}'。")

    first_record = next(rec for records in by_user.values() for rec in records)
    dim = len(first_record.embedding)
    if not store.client.collection_exists(collection):
        from qdrant_client.models import PayloadSchemaType
        store.client.create_collection(
            collection, vectors_config=low_memory_vector_params(dim),
        )
        for field in ("user_id", "chunk_type", "topic", EMBEDDING_SPACE_KEY):
            try:
                store.client.create_payload_index(collection, field, PayloadSchemaType.KEYWORD)
            except Exception:
                pass
        store._exists_cached = True
        store._dim = dim
        store._space_index_ensured = True
        print(f"已创建 collection '{collection}'（dim={dim}, cosine, on_disk+int8）。")

    total = 0
    for uid, records in by_user.items():
        store.add(uid, records)
        total += len(records)
        print(f"  user={uid}: {len(records)} 条")

    print(f"\n迁移完成：{total} 条向量 -> Qdrant collection '{collection}'（{len(by_user)} 个用户）。")
    if skipped:
        print(f"（跳过 {skipped} 条 user_id 为空的旧数据。）")


if __name__ == "__main__":
    main()
