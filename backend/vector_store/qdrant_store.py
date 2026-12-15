"""QdrantVectorStore —— 工程化向量库后端（可选，VECTOR_BACKEND=qdrant 启用）。

与 NumpyVectorStore 行为对齐，但底层是 Qdrant：

- 多租户：单 collection + payload 过滤（user_id/chunk_type/topic），而非每用户
  一个 collection。这是 Qdrant 官方推荐的 multitenancy，避免 collection 数量爆炸。
- Point ID：确定性 UUID5（uuid5(NS, user_id|session_id|chunk_type|content)）。
  Qdrant 只接受 uint64 / UUID，且会把 MD5 hex 误判为 UUID —— 显式 uuid5 既合规又
  保证 upsert 幂等（迁移脚本可重跑不产生重复）。原始字段全部进 payload。
- 维度：collection 的向量维度必须固定。本项目 embedding 维度随模型变
  （bge-m3=1024 / OpenAI=1536），故 **不探测当前模型**，而是首次 add() 时直接用
  写入向量自身的维度建表 —— 这样维度永远与实际数据一致，且省去一次 embedding 调用。
  若运行期换了 embedding 模型导致维度变化：add() 会检测到 collection 维度与新向量
  不符并抛清晰错误（提示重跑迁移）；search() 则返回空（降级为「本回合无记忆」），
  二者都不会把脏维度数据写坏或抛出难懂的 Qdrant 400。
- 向量空间：维度相同的模型切换靠 payload `embedding_space` 识别（KEYWORD 索引，
  新 collection 建表时建、存量 collection 每进程补建一次）。传入 embedding_space
  的 search/iter_embeddings 只看同空间的点；stale 查询用 must_not，缺该键的
  legacy 点也算 stale。
- 时间衰减不在此做：search() 返回原始 cosine（query_points 的 score），由
  vector_memory.search_memory 统一做衰减，保证与 numpy 后端逐条等价。
- 内存画像：collection 由 vector_store.qdrant_tuning 统一建表（向量 on_disk +
  int8 量化常驻 RAM + HNSW on_disk）。Qdrant 默认把原始向量和图全放 RAM，在
  2C2G 单机上是最大的一笔可避免开销；两个后端（记忆库 / 知识库）共用同一画像，
  避免两边配置漂移。
- 同步 client：所有方法同步，由 vector_memory 的 async 层 asyncio.to_thread 包裹。
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import os
import threading
import uuid
from pathlib import Path

import numpy as np
from qdrant_client import QdrantClient
from qdrant_client.models import (
    FieldCondition,
    Filter,
    FilterSelector,
    MatchAny,
    MatchValue,
    PayloadSchemaType,
    PointIdsList,
    PointStruct,
)

from backend.vector_store.base import (
    EMBEDDING_SPACE_KEY,
    MAX_VECTORS_PER_USER,
    RESERVED_METADATA_KEYS,
    AbstractVectorStore,
    MemoryRecord,
    SearchHit,
)
from backend.vector_store.qdrant_tuning import vector_params as low_memory_vector_params

logger = logging.getLogger("uvicorn")

# 固定 namespace —— 与迁移脚本共用 make_point_id，保证运行时写入与存量迁移
# 对同一条记忆生成相同的 point id（幂等）。
_NAMESPACE = uuid.UUID("a3f1e2d4-5b6c-7890-abcd-ef0123456789")

# scroll 分页批大小。
_SCROLL_BATCH = 256


class _ReentrantRWLock:
    """Writer-preferring re-entrant reader-writer lock.

    Supports re-entrant ``shared()``, re-entrant ``exclusive()``, and
    ``shared()`` inside an already-held ``exclusive()`` on the same thread.
    Upgrading a held ``shared()`` to ``exclusive()`` on the same thread is
    rejected rather than deadlocking; callers requiring exclusive access must
    acquire ``exclusive()`` directly.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._readers: dict[int, int] = {}
        self._writer_tid: int | None = None
        self._writer_depth: int = 0
        self._waiting_writers: int = 0

    @contextmanager
    def shared(self):
        tid = threading.get_ident()
        with self._cond:
            if self._writer_tid == tid:
                self._writer_depth += 1
            elif self._readers.get(tid, 0) > 0:
                self._readers[tid] += 1
            else:
                while self._writer_tid is not None or self._waiting_writers > 0:
                    self._cond.wait()
                self._readers[tid] = 1
        try:
            yield
        finally:
            with self._cond:
                if self._writer_tid == tid:
                    self._writer_depth -= 1
                    if self._writer_depth <= 0:
                        self._writer_tid = None
                        self._writer_depth = 0
                        self._cond.notify_all()
                else:
                    rem = self._readers.get(tid, 1) - 1
                    if rem <= 0:
                        self._readers.pop(tid, None)
                        if not self._readers:
                            self._cond.notify_all()
                    else:
                        self._readers[tid] = rem

    @contextmanager
    def exclusive(self):
        tid = threading.get_ident()
        with self._cond:
            if self._writer_tid == tid:
                self._writer_depth += 1
            else:
                if self._readers.get(tid, 0) > 0:
                    raise RuntimeError("Cannot upgrade shared RWLock to exclusive on same thread")
                self._waiting_writers += 1
                try:
                    while self._writer_tid is not None or self._readers:
                        self._cond.wait()
                    self._writer_tid = tid
                    self._writer_depth = 1
                finally:
                    self._waiting_writers -= 1
                    self._cond.notify_all()
        try:
            yield
        finally:
            with self._cond:
                self._writer_depth -= 1
                if self._writer_depth <= 0:
                    self._writer_tid = None
                    self._writer_depth = 0
                    self._cond.notify_all()


def _user_metadata(payload: dict | None) -> dict:
    """Return user metadata from a Qdrant payload with reserved keys stripped."""
    if not isinstance(payload, dict):
        return {}
    return {k: v for k, v in payload.items() if k not in RESERVED_METADATA_KEYS}


def make_point_id(user_id: str, session_id: str | None, chunk_type: str, content: str, *, topic=None, metadata=None) -> str:
    """确定性 point id。迁移脚本与运行时写入必须用同一函数以保持幂等。"""
    if chunk_type == "weak_point" and (topic or metadata and (metadata.get("weak_point_id") or metadata.get("weak_point_binding"))):
        meta = metadata or {}
        key = [user_id, session_id or "", chunk_type, topic or "", meta.get("weak_point_id"), meta.get("weak_point_binding"), None if meta.get("weak_point_id") else content]
        return str(uuid.uuid5(_NAMESPACE, json.dumps(key, ensure_ascii=True)))
    return str(uuid.uuid5(_NAMESPACE, f"{user_id}|{session_id or ''}|{chunk_type}|{content}"))


class QdrantVectorStore(AbstractVectorStore):
    """记忆库的 Qdrant 后端。单 collection + payload 多租户。"""

    backend = "qdrant"

    def __init__(self, url: str, api_key: str | None, collection_name: str):
        self.collection_name = collection_name
        self.client = QdrantClient(url=url, api_key=api_key, timeout=10.0)
        # 连通性探针：连不上 / 鉴权失败会抛异常，工厂据此降级回 numpy。
        self.client.get_collections()
        self._exists_cached = False      # collection 是否已确认存在（True 后不再查）
        self._dim: int | None = None     # collection 的向量维度（确认存在后缓存）
        self._space_index_ensured = False  # embedding_space 索引本进程是否已确认
        self._reembed_needed = False     # 维度自愈后是否存在待后台重嵌入的存量记录
        self._lock = threading.RLock()
        self._rwlock = _ReentrantRWLock()
        self._has_pending_backup = self._self_heal_backup_path().is_file()

    def consume_reembed_needed(self) -> bool:
        with self._lock:
            needed = self._reembed_needed
            self._reembed_needed = False
            return needed

    # ── collection 存在性 / 维度（懒探测 + 缓存） ──

    def _exists(self) -> bool:
        """collection 是否存在。一旦确认存在即缓存，避免每次操作都查。"""
        if self._exists_cached:
            return True
        if self.client.collection_exists(self.collection_name):
            with self._lock:
                self._exists_cached = True
                self._ensure_space_index()
            return True
        return False

    def _ensure_space_index(self) -> None:
        """存量 collection 补建 embedding_space 索引（每进程一次，幂等，失败不致命）。"""
        if self._space_index_ensured:
            return
        self._space_index_ensured = True
        try:
            self.client.create_payload_index(
                self.collection_name, EMBEDDING_SPACE_KEY, PayloadSchemaType.KEYWORD,
            )
        except Exception as e:  # 索引已存在 / 只读权限等：过滤仍可用，只是不走索引
            logger.debug("create_payload_index(%s) skipped: %s", EMBEDDING_SPACE_KEY, e)

    def _collection_dim(self) -> int | None:
        """collection 的向量维度；不存在返回 None。确认后缓存。"""
        if self._dim is not None:
            return self._dim
        if not self._exists():
            return None
        vectors = self.client.get_collection(self.collection_name).config.params.vectors
        # 单 unnamed vector → VectorParams.size；防御性兼容 named-vector dict。
        size = vectors.size if hasattr(vectors, "size") else next(iter(vectors.values())).size
        with self._lock:
            self._dim = int(size)
            return self._dim

    def _create_collection_unlocked(self, dim: int) -> None:
        self.client.create_collection(
            self.collection_name,
            vectors_config=low_memory_vector_params(dim),
        )
        # 在过滤字段上建 payload index，加速 multitenant 检索。
        for field in ("user_id", "chunk_type", "topic", EMBEDDING_SPACE_KEY):
            try:
                self.client.create_payload_index(
                    self.collection_name, field, PayloadSchemaType.KEYWORD,
                )
            except Exception as e:  # index 已存在等非致命错误
                logger.debug("create_payload_index(%s) skipped: %s", field, e)
        with self._lock:
            self._dim = dim
            self._exists_cached = True
            self._space_index_ensured = True
        logger.info(
            "Qdrant collection '%s' created (dim=%d, cosine)",
            self.collection_name, dim,
        )

    def _ensure_collection(self, dim: int) -> None:
        """确保 collection 存在并按 `dim` 建表。仅由 add() 调用（此时有真实向量维度）。"""
        if self._exists_cached:
            return
        with self._rwlock.exclusive():
            if self._exists():  # double-checked：避免多线程并发重复建表
                return
            self._create_collection_unlocked(dim)

    def _self_heal_backup_path(self) -> Path:
        from backend.config import settings

        safe_name = "".join(
            ch if (ch.isalnum() or ch in ("_", "-")) else "_"
            for ch in self.collection_name
        ) or "memory"
        return settings.base_dir / "data" / ".qdrant_self_heal_backup" / f"{safe_name}.json"

    def _load_self_heal_backup(self) -> tuple[list[tuple[str, dict]], dict | None]:
        """Load and validate points from any persisted self-heal backup file."""
        path = self._self_heal_backup_path()
        if not path.is_file():
            return [], None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read self-heal backup %s: %s", path, exc)
            return [], None
        if not isinstance(data, dict):
            return [], None
        points_raw = data.get("points")
        if not isinstance(points_raw, list):
            return [], data
        loaded: list[tuple[str, dict]] = []
        for item in points_raw:
            if not isinstance(item, dict):
                continue
            pid = item.get("id")
            pl = item.get("payload")
            if not isinstance(pid, str) or not pid or not isinstance(pl, dict):
                continue
            if not pl.get("user_id") or not pl.get("content"):
                continue
            cleaned = dict(pl)
            cleaned.pop(EMBEDDING_SPACE_KEY, None)
            loaded.append((pid, cleaned))
        return loaded, data

    def _write_self_heal_backup(
        self, preserved: list[tuple[str, dict]], *, old_dim: int, new_dim: int,
    ) -> Path:
        path = self._self_heal_backup_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "collection": self.collection_name,
            "old_dim": old_dim,
            "new_dim": new_dim,
            "points": [{"id": pid, "payload": pl} for pid, pl in preserved],
        }
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        self._has_pending_backup = True
        return path

    def _recover_self_heal_backup_unlocked(self, target_dim: int | None = None) -> int:
        """Replay any stranded self-heal backup payloads into Qdrant.

        Caller must hold ``self._rwlock.exclusive()``.
        """
        backup_path = self._self_heal_backup_path()
        if not backup_path.is_file():
            self._has_pending_backup = False
            return 0
        candidates, data = self._load_self_heal_backup()
        if data is None:
            return 0

        col_dim = self._collection_dim()
        if target_dim is not None:
            if col_dim is None:
                self._create_collection_unlocked(target_dim)
                col_dim = target_dim
            elif col_dim != target_dim:
                # Dimension mismatch will merge the backup and recreate at target_dim.
                return 0
        elif col_dim is None:
            fallback_dim = data.get("new_dim") or data.get("old_dim")
            if isinstance(fallback_dim, int) and fallback_dim > 0:
                self._create_collection_unlocked(fallback_dim)
                col_dim = fallback_dim
            else:
                return 0

        existing_ids: set[str] = set()
        for start in range(0, len(candidates), _SCROLL_BATCH):
            batch_ids = [pid for pid, _ in candidates[start:start + _SCROLL_BATCH]]
            found = self.client.retrieve(
                self.collection_name,
                ids=batch_ids,
                with_payload=False,
                with_vectors=False,
            )
            existing_ids.update(str(p.id) for p in found)

        missing = [(pid, pl) for pid, pl in candidates if pid not in existing_ids]
        if missing:
            with self._lock:
                self._reembed_needed = True
            placeholder = [1.0] + [0.0] * (col_dim - 1)
            for start in range(0, len(missing), _SCROLL_BATCH):
                chunk = missing[start:start + _SCROLL_BATCH]
                self.client.upsert(
                    self.collection_name,
                    points=[
                        PointStruct(id=pid, vector=placeholder, payload=pl)
                        for pid, pl in chunk
                    ],
                    wait=True,
                )

        try:
            backup_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Failed to remove recovered self-heal backup %s: %s", backup_path, exc)
        self._has_pending_backup = False
        if missing:
            logger.warning(
                "Recovered %d stranded self-heal payload(s) for Qdrant collection '%s'.",
                len(missing), self.collection_name,
            )
        return len(missing)

    def _maybe_recover_pending_backup(self) -> None:
        if self._has_pending_backup or self._self_heal_backup_path().is_file():
            with self._rwlock.exclusive():
                if self._has_pending_backup or self._self_heal_backup_path().is_file():
                    self._recover_self_heal_backup_unlocked()

    def _self_heal_dimension_mismatch(
        self, old_dim: int, new_dim: int, incoming_ids: set[str] | None = None,
    ) -> int:
        """Scroll existing payloads, recreate collection at `new_dim`, and park
        historical points as stale (`embedding_space` omitted) so zero tenant
        memories are lost and `memory_reembed` re-encodes them."""
        del incoming_ids  # All existing payloads are preserved; caller upsert overwrites new IDs.
        with self._rwlock.exclusive():
            current_dim = self._collection_dim()
            if current_dim is None:
                self._create_collection_unlocked(new_dim)
                if self._has_pending_backup or self._self_heal_backup_path().is_file():
                    return self._recover_self_heal_backup_unlocked(target_dim=new_dim)
                return 0
            if current_dim == new_dim:
                if self._has_pending_backup or self._self_heal_backup_path().is_file():
                    return self._recover_self_heal_backup_unlocked(target_dim=new_dim)
                return 0
            expected_count = self.client.count(self.collection_name, exact=True).count
            existing_points = self._scroll_all(Filter(must=[]), True)
            if len(existing_points) < expected_count:
                raise RuntimeError(
                    f"Qdrant self-heal aborted before delete: scrolled {len(existing_points)} "
                    f"of {expected_count} point(s) from '{self.collection_name}'"
                )
            preserved_map: dict[str, dict] = {}
            for p in existing_points:
                pid = str(p.id)
                pl = dict(p.payload or {})
                if not pl.get("user_id") or not pl.get("content"):
                    continue
                # Strip embedding_space so filtered search/iter_embeddings ignore
                # the placeholder vector until memory_reembed re-encodes content.
                pl.pop(EMBEDDING_SPACE_KEY, None)
                preserved_map[pid] = pl

            prior_points, _ = self._load_self_heal_backup()
            for pid, pl in prior_points:
                preserved_map.setdefault(pid, pl)

            preserved = list(preserved_map.items())
            backup_path: Path | None = None
            if preserved:
                backup_path = self._write_self_heal_backup(
                    preserved, old_dim=old_dim, new_dim=new_dim,
                )

            try:
                self.client.delete_collection(self.collection_name)
                with self._lock:
                    self._exists_cached = False
                    self._dim = None
                    self._space_index_ensured = False
                self._create_collection_unlocked(new_dim)

                if preserved:
                    with self._lock:
                        self._reembed_needed = True
                    placeholder = [1.0] + [0.0] * (new_dim - 1)
                    for start in range(0, len(preserved), _SCROLL_BATCH):
                        chunk = preserved[start:start + _SCROLL_BATCH]
                        self.client.upsert(
                            self.collection_name,
                            points=[
                                PointStruct(id=pid, vector=placeholder, payload=pl)
                                for pid, pl in chunk
                            ],
                            wait=True,
                        )
            except Exception:
                if backup_path is not None:
                    logger.error(
                        "Qdrant self-heal failed after backup; %d historical payload(s) "
                        "preserved on disk at %s",
                        len(preserved), backup_path,
                    )
                raise

            if backup_path is not None:
                try:
                    backup_path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.debug("Failed to remove self-heal backup %s: %s", backup_path, exc)
                self._has_pending_backup = False

            logger.warning(
                "Qdrant collection '%s' self-healed dimension mismatch (%d -> %d); "
                "preserved %d historical payload(s) for background re-embedding.",
                self.collection_name, old_dim, new_dim, len(preserved),
            )
            return len(preserved)

    @staticmethod
    def _user_filter(user_id: str, chunk_type: str | None = None,
                     chunk_types: list[str] | None = None, topic: str | None = None,
                     embedding_space: str | None = None) -> Filter:
        must = [FieldCondition(key="user_id", match=MatchValue(value=user_id))]
        if chunk_type is not None:
            must.append(FieldCondition(key="chunk_type", match=MatchValue(value=chunk_type)))
        if chunk_types:
            must.append(FieldCondition(key="chunk_type", match=MatchAny(any=list(chunk_types))))
        if topic:
            must.append(FieldCondition(key="topic", match=MatchValue(value=topic)))
        if embedding_space is not None:
            must.append(FieldCondition(
                key=EMBEDDING_SPACE_KEY, match=MatchValue(value=embedding_space),
            ))
        return Filter(must=must)

    @staticmethod
    def _stale_filter(embedding_space: str, user_id: str | None = None) -> Filter:
        """存储空间 != embedding_space。must_not 对缺该键（或值为 null）的点成立，
        故 legacy 点也算 stale。"""
        must = [] if user_id is None else [
            FieldCondition(key="user_id", match=MatchValue(value=user_id)),
        ]
        return Filter(
            must=must,
            must_not=[FieldCondition(
                key=EMBEDDING_SPACE_KEY, match=MatchValue(value=embedding_space),
            )],
        )

    def _scroll_all(self, flt: Filter, with_payload) -> list:
        points = []
        offset = None
        while True:
            batch, offset = self.client.scroll(
                self.collection_name,
                scroll_filter=flt,
                limit=_SCROLL_BATCH,
                offset=offset,
                with_payload=with_payload,
                with_vectors=False,
            )
            points.extend(batch)
            if offset is None:
                return points

    # ── Write ──

    def add(self, user_id: str, records: list[MemoryRecord]) -> None:
        if not records:
            return
        dim = len(records[0].embedding)
        if any(len(r.embedding) != dim for r in records):
            raise ValueError("QdrantVectorStore.add received records with mixed embedding dimensions")
        points = [
            PointStruct(
                id=make_point_id(user_id, r.session_id, r.chunk_type, r.content, topic=r.topic, metadata=r.metadata),
                vector=r.embedding.astype(np.float32).tolist(),
                payload=self._payload(user_id, r),
            )
            for r in records
        ]
        if (
            self._exists_cached
            and self._dim == dim
            and not self._has_pending_backup
            and not self._self_heal_backup_path().is_file()
        ):
            with self._rwlock.shared():
                if (
                    self._exists_cached
                    and self._dim == dim
                    and not self._has_pending_backup
                    and not self._self_heal_backup_path().is_file()
                ):
                    self.client.upsert(self.collection_name, points=points, wait=True)
                    return

        with self._rwlock.exclusive():
            self._ensure_collection(dim)
            existing = self._collection_dim()
            if existing is not None and existing != dim:
                self._self_heal_dimension_mismatch(existing, dim)
            elif self._has_pending_backup or self._self_heal_backup_path().is_file():
                self._recover_self_heal_backup_unlocked(target_dim=dim)
            self.client.upsert(self.collection_name, points=points, wait=True)

    @staticmethod
    def _payload(user_id: str, r: MemoryRecord) -> dict:
        payload = {
            "user_id": user_id,
            "chunk_type": r.chunk_type,
            "topic": r.topic,
            "session_id": r.session_id,
            "content": r.content,
            "created_at": r.created_at,
            # 额外 meta（如 times_seen）合并进 payload；不覆盖核心字段与空间字段。
            **{k: v for k, v in (r.metadata or {}).items() if k not in RESERVED_METADATA_KEYS},
        }
        # upsert 整体替换 payload：同身份重写时旧空间随之被覆盖；None 则不写（legacy）。
        if r.embedding_space is not None:
            payload[EMBEDDING_SPACE_KEY] = r.embedding_space
        return payload

    # ── Read ──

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
        # query embedding 失败会退化成零向量；Qdrant 对零范数向量会报错，而 numpy
        # 后端此时返回的全 0 分在上层 score>阈值 处也会被滤掉 —— 故直接返回空，
        # 这是 embedding 已降级时的合理行为。
        if not np.any(query_vec):
            return []
        self._maybe_recover_pending_backup()
        with self._rwlock.shared():
            dim = self._collection_dim()
            if dim is None:
                return []  # collection 还不存在 → 该用户尚无记忆
            if dim != len(query_vec):
                # 维度不符（换过 embedding 模型）：降级为「本回合无记忆」而非崩溃。
                logger.warning(
                    "Qdrant '%s' 维度=%d 与查询向量维度=%d 不一致（embedding 模型变更?），返回空。",
                    self.collection_name, dim, len(query_vec),
                )
                return []
            resp = self.client.query_points(
                self.collection_name,
                query=query_vec.astype(np.float32).tolist(),
                query_filter=self._user_filter(
                    user_id, chunk_types=chunk_types, topic=topic, embedding_space=embedding_space,
                ),
                limit=limit,
                with_payload=True,
            )
        hits: list[SearchHit] = []
        for p in resp.points:
            pl = p.payload or {}
            hits.append(SearchHit(
                content=pl.get("content", ""),
                chunk_type=pl.get("chunk_type", ""),
                topic=pl.get("topic"),
                session_id=pl.get("session_id"),
                score=float(p.score),
                created_at=pl.get("created_at", ""),
                metadata=_user_metadata(pl),
            ))
        return hits

    def iter_embeddings(
        self, user_id: str, chunk_type: str, *, embedding_space: str | None = None,
    ) -> dict[str, np.ndarray]:
        self._maybe_recover_pending_backup()
        with self._rwlock.shared():
            if not self._exists():
                return {}
            out: dict[str, np.ndarray] = {}
            offset = None
            flt = self._user_filter(user_id, chunk_type=chunk_type, embedding_space=embedding_space)
            while True:
                batch, offset = self.client.scroll(
                    self.collection_name,
                    scroll_filter=flt,
                    limit=_SCROLL_BATCH,
                    offset=offset,
                    with_payload=["content"],
                    with_vectors=True,
                )
                for p in batch:
                    content = (p.payload or {}).get("content")
                    if content is not None and p.vector is not None:
                        out[content] = np.array(p.vector, dtype=np.float32)
                if offset is None:
                    break
            return out

    def stale_records(
        self, user_id: str, embedding_space: str, limit: int = MAX_VECTORS_PER_USER,
    ) -> list[MemoryRecord]:
        self._maybe_recover_pending_backup()
        with self._rwlock.shared():
            if not self._exists():
                return []
            points = self._scroll_all(self._stale_filter(embedding_space, user_id), True)
        # created_at 升序；point id 作确定性 tie-break（同 cleanup_oldest）。
        points.sort(key=lambda p: ((p.payload or {}).get("created_at", ""), str(p.id)))
        records = []
        for p in points[:limit]:
            pl = p.payload or {}
            records.append(MemoryRecord(
                content=pl.get("content", ""),
                chunk_type=pl.get("chunk_type", ""),
                topic=pl.get("topic"),
                session_id=pl.get("session_id"),
                embedding=np.zeros(0, dtype=np.float32),
                created_at=pl.get("created_at", ""),
                metadata=_user_metadata(pl),
                embedding_space=pl.get(EMBEDDING_SPACE_KEY),
            ))
        return records

    def users_with_stale_records(self, embedding_space: str) -> list[str]:
        self._maybe_recover_pending_backup()
        with self._rwlock.shared():
            if not self._exists():
                return []
            points = self._scroll_all(self._stale_filter(embedding_space), ["user_id"])
        return sorted({
            uid for p in points
            if isinstance(uid := (p.payload or {}).get("user_id"), str) and uid
        })

    def count(self, user_id: str) -> int:
        self._maybe_recover_pending_backup()
        with self._rwlock.shared():
            if not self._exists():
                return 0
            return self.client.count(
                self.collection_name,
                count_filter=self._user_filter(user_id),
                exact=True,
            ).count

    # ── Maintenance ──

    def delete_by_type(self, user_id: str, chunk_type: str) -> None:
        with self._rwlock.shared():
            if not self._exists():
                return
            self.client.delete(
                self.collection_name,
                points_selector=FilterSelector(filter=self._user_filter(user_id, chunk_type=chunk_type)),
                wait=True,
            )

    def cleanup_oldest(self, user_id: str, max_count: int) -> None:
        # Qdrant 无「按字段排序删除」的原生 API：scroll 出该用户全部点的 created_at，
        # 在客户端排序后删掉最旧的多余项（与 numpy 后端按 id 删最旧语义一致）。
        with self._rwlock.shared():
            if not self._exists():
                return
            points = []
            offset = None
            flt = self._user_filter(user_id)
            while True:
                batch, offset = self.client.scroll(
                    self.collection_name,
                    scroll_filter=flt,
                    limit=_SCROLL_BATCH,
                    offset=offset,
                    with_payload=["created_at"],
                    with_vectors=False,
                )
                points.extend(batch)
                if offset is None:
                    break
            if len(points) <= max_count:
                return
            # 按 created_at 升序删最旧（与 NumpyVectorStore 一致）；point id 作确定性
            # tie-break，避免 created_at 相同（同批写入）时 scroll 顺序导致的不确定淘汰。
            points.sort(key=lambda p: ((p.payload or {}).get("created_at", ""), str(p.id)))
            to_delete = [p.id for p in points[: len(points) - max_count]]
            if to_delete:
                self.client.delete(
                    self.collection_name,
                    points_selector=PointIdsList(points=to_delete),
                    wait=True,
                )
