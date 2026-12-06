#!/usr/bin/env python3
"""
知识库索引预热脚本

用途：在服务器上预先构建所有知识库主题的向量索引缓存，
     避免用户首次出题时现场调用 embedding API 导致超时。

使用方式（在项目根目录或后端容器内执行）：
    python -m scripts.warmup_index
    docker exec -it tech-backend-1 python -m scripts.warmup_index --shared-seed

可选参数：
    --shared-seed  直接预构建/修复全局共享种子索引（无需指定用户）
    --user-id      指定用户 ID（默认自动从数据库读取第一个用户）
    --topic        只预热指定 topic（如 python），不传则预热全部
    --force        强制重建已存在的索引缓存（配合 --shared-seed 可修复损坏的 kb_seed_* 集合）

示例：
    # 预构建全局共享种子索引
    python -m scripts.warmup_index --shared-seed

    # 强制重建 python 共享种子索引
    python -m scripts.warmup_index --shared-seed --topic python --force

    # 预热指定用户所有 topic
    python -m scripts.warmup_index --user-id <user_id>
"""

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def get_first_user_id() -> str | None:
    """从数据库读取第一个用户的 ID。"""
    from backend.config import settings

    db_path = settings.db_path
    if not db_path.exists():
        return None
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("SELECT id FROM users ORDER BY created_at ASC LIMIT 1").fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _load_global_seed_topics() -> dict[str, dict]:
    from backend.config import settings

    topics_path = settings.base_dir / "data" / "topics.json"
    if topics_path.is_file():
        try:
            data = json.loads(topics_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, UnicodeError, json.JSONDecodeError):
            pass
    knowledge_root = settings.base_dir / "data" / "knowledge"
    if not knowledge_root.is_dir():
        return {}
    return {
        p.name: {"name": p.name, "dir": p.name, "enabled": True}
        for p in sorted(knowledge_root.iterdir())
        if p.is_dir() and not p.name.startswith(".")
    }


def warmup_shared_seed(target_topic: str | None = None, force: bool = False) -> tuple[int, int, list[tuple[str, str]]]:
    """Pre-build or repair global shared-seed indices without requiring a user."""
    from backend.config import settings
    from backend.indexer import (
        _use_qdrant_kb,
        build_shared_seed_topic_index,
        shared_seed_index_exists,
    )
    from backend.seed_knowledge import seed_topic_dir

    topics = _load_global_seed_topics()
    backend_name = "qdrant" if _use_qdrant_kb() else "local"

    if target_topic:
        if target_topic in topics:
            dir_name = str(topics[target_topic].get("dir", target_topic))
            items = [(target_topic, str(topics[target_topic].get("name", target_topic)), dir_name)]
        elif seed_topic_dir(target_topic) is not None:
            items = [(target_topic, target_topic, target_topic)]
        else:
            print(f"[错误] 共享种子 topic '{target_topic}' 不存在，可用的有: {list(topics.keys())}")
            sys.exit(1)
    else:
        seen_dirs: set[str] = set()
        items = []
        for key, info in topics.items():
            if not isinstance(info, dict):
                continue
            dir_name = str(info.get("dir", key))
            if dir_name in seen_dirs:
                continue
            if seed_topic_dir(dir_name) is not None:
                seen_dirs.add(dir_name)
                items.append((key, str(info.get("name", key)), dir_name))

    seed_root = settings.base_dir / "data" / "knowledge"
    print(f"\n{'=' * 60}")
    print("模式      : shared-seed")
    print(f"向量后端  : {backend_name}")
    print(f"种子目录  : {seed_root}")
    print(f"待预热主题: {[key for key, _, _ in items]}")
    print(f"强制重建  : {force}")
    print(f"{'=' * 60}\n")

    total = len(items)
    success = 0
    skipped = 0
    failed: list[tuple[str, str]] = []
    exts = {".md", ".txt", ".py"}

    for i, (key, topic_name, dir_name) in enumerate(items, 1):
        print(f"[{i}/{total}] {topic_name} ({key} -> {dir_name})")
        seed_dir = seed_topic_dir(dir_name)
        if seed_dir is None:
            print(f"  [SKIP] 共享种子目录不存在: {dir_name}")
            skipped += 1
            continue
        doc_files = [
            p for p in seed_dir.rglob("*")
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in exts
            and not any(part.startswith(".") for part in p.relative_to(seed_dir).parts)
        ]
        if not doc_files:
            print("  [SKIP] 共享种子目录为空（无 .md/.txt/.py）")
            skipped += 1
            continue

        print(f"  -> 共 {len(doc_files)} 个文档文件")
        already = shared_seed_index_exists(dir_name)
        if already and not force:
            print(f"  [OK] 共享种子索引已存在（{backend_name}），跳过（用 --force 强制重建）")
            success += 1
            continue

        start = time.time()
        try:
            print("  -> 开始构建共享种子索引，调用 embedding API 中...", flush=True)
            build_shared_seed_topic_index(dir_name, force=force)
            elapsed = time.time() - start
            print(f"  [OK] 完成，耗时 {elapsed:.1f}s")
            success += 1
        except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
            elapsed = time.time() - start
            print(f"  [FAIL] 失败（{elapsed:.1f}s）: {exc}")
            failed.append((key, str(exc)))
        print()

    _print_summary(success, skipped, failed)
    return success, skipped, failed


def warmup(user_id: str, target_topic: str | None = None, force: bool = False):
    from backend.config import settings
    from backend.indexer import (
        _use_qdrant_kb,
        build_topic_index,
        load_topics,
        topic_index_exists,
    )
    from backend.seed_knowledge import is_shared_seed_user, topic_read_files

    topics = load_topics(user_id)
    if not topics:
        print(f"[错误] 用户 {user_id} 没有 topics.json，请先补充。")
        sys.exit(1)

    if target_topic:
        if target_topic not in topics:
            print(f"[错误] topic '{target_topic}' 不存在，可用的有: {list(topics.keys())}")
            sys.exit(1)
        topic_keys = [target_topic]
    else:
        topic_keys = list(topics.keys())

    shared_mode = is_shared_seed_user(user_id)
    knowledge_base = settings.user_knowledge_path(user_id)
    backend_name = "qdrant" if _use_qdrant_kb() else "local"

    print(f"\n{'=' * 60}")
    print(f"用户 ID   : {user_id}")
    print(f"存储模式  : {'shared-seed' if shared_mode else 'legacy'}")
    print(f"向量后端  : {backend_name}")
    print(f"知识库目录: {knowledge_base}")
    print(f"待预热主题: {topic_keys}")
    print(f"强制重建  : {force}")
    print(f"{'=' * 60}\n")

    total = len(topic_keys)
    success = 0
    skipped = 0
    failed: list[tuple[str, str]] = []

    for i, key in enumerate(topic_keys, 1):
        topic_info = topics[key]
        topic_name = topic_info.get("name", key)
        dir_name = topic_info.get("dir", key)

        print(f"[{i}/{total}] {topic_name} ({key})")

        effective_files = topic_read_files(user_id, dir_name)
        if not effective_files:
            print("  [SKIP] 知识库有效文件为空（无 .md/.txt/.py）")
            skipped += 1
            continue

        print(f"  -> 共 {len(effective_files)} 个文档文件")

        already = topic_index_exists(key, user_id)
        if already and not force:
            print(f"  [OK] 索引已存在（{backend_name}），跳过（用 --force 强制重建）")
            success += 1
            continue

        start = time.time()
        try:
            print("  -> 开始构建索引，调用 embedding API 中...", flush=True)
            build_topic_index(key, user_id, force_rebuild=force)
            elapsed = time.time() - start
            print(f"  [OK] 完成，耗时 {elapsed:.1f}s")
            success += 1
        except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
            elapsed = time.time() - start
            print(f"  [FAIL] 失败（{elapsed:.1f}s）: {exc}")
            failed.append((key, str(exc)))

        print()

    _print_summary(success, skipped, failed)


def _print_summary(success: int, skipped: int, failed: list[tuple[str, str]]) -> None:
    print(f"\n{'=' * 60}")
    print("预热完成")
    print(f"  成功: {success}")
    print(f"  跳过: {skipped}")
    print(f"  失败: {len(failed)}")
    if failed:
        print("\n失败的主题:")
        for key, err in failed:
            print(f"  - {key}: {err}")
    print(f"{'=' * 60}\n")

    if failed:
        print("部分主题失败，请检查 embedding 服务是否正常。")
        print("失败的主题不影响系统使用，只是该主题首次出题时仍需现场建索引。")


def main():
    parser = argparse.ArgumentParser(description="知识库索引预热脚本")
    parser.add_argument(
        "--shared-seed",
        action="store_true",
        help="预构建/修复全局共享种子索引（无需用户 ID）",
    )
    parser.add_argument("--user-id", default=None, help="指定用户 ID（默认自动读取第一个用户）")
    parser.add_argument("--topic", default=None, help="只预热指定 topic key（不传则全部预热）")
    parser.add_argument("--force", action="store_true", help="强制重建已有缓存")
    args = parser.parse_args()

    from backend.ai_config import init_config
    init_config()

    if args.shared_seed:
        warmup_shared_seed(target_topic=args.topic, force=args.force)
        return

    user_id = args.user_id
    if not user_id:
        user_id = get_first_user_id()
        if not user_id:
            print("[错误] 数据库中没有用户，请先启动服务并登录一次（或使用 --shared-seed）。")
            sys.exit(1)
        print(f"[自动选择] 使用第一个用户: {user_id}")

    warmup(user_id=user_id, target_topic=args.topic, force=args.force)


if __name__ == "__main__":
    main()
