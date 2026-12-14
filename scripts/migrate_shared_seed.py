"""Migrate legacy per-user knowledge copies to the shared-seed overlay layout.

Usage (run from repo root while backend is stopped or idle):
    python -m scripts.migrate_shared_seed --all --dry-run
    python -m scripts.migrate_shared_seed --user <uid> --apply --no-backup
    python -m scripts.migrate_shared_seed --user <uid> --rollback
    python -m scripts.migrate_shared_seed --user <uid> --materialize
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import tarfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from backend import indexer, seed_knowledge
from backend.config import settings
from backend.storage import database, rebuild_queue
from backend.utils.files import atomic_write_text

logger = logging.getLogger("migrate_shared_seed")

_INDEXABLE_SUFFIXES = frozenset({".md", ".txt", ".py"})


def _normalized_sha256(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _file_sha256(path: Path) -> str:
    return _normalized_sha256(path.read_bytes())


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def collect_historical_seed_hashes(repo_root: Path | None = None) -> dict[str, set[str]]:
    """Collect normalized SHA-256 hashes of every historical blob under ``data/knowledge``.

    Returns a mapping ``"{topic_dir}/{rel_posix}" -> set[sha256]``. Falls back
    gracefully to an empty mapping if git is unavailable or ``repo_root`` is
    not a git repository.
    """
    root = (repo_root or settings.base_dir).resolve()
    try:
        rev_proc = subprocess.run(
            ["git", "-C", str(root), "rev-list", "HEAD", "--", "data/knowledge"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Git unavailable for historical seed lookup: %s", exc)
        return {}
    if rev_proc.returncode != 0:
        return {}

    commits = [line.strip() for line in rev_proc.stdout.splitlines() if line.strip()]
    if not commits:
        return {}

    blob_targets: dict[str, set[str]] = {}
    for commit in commits:
        try:
            tree_proc = subprocess.run(
                ["git", "-C", str(root), "ls-tree", "-r", "-z", commit, "--", "data/knowledge"],
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if tree_proc.returncode != 0:
            continue
        for entry in tree_proc.stdout.split(b"\0"):
            if not entry:
                continue
            header, _, raw_path = entry.partition(b"\t")
            parts = header.decode("utf-8", errors="replace").split()
            if len(parts) < 3 or parts[1] != "blob":
                continue
            blob_sha = parts[2]
            rel_repo = raw_path.decode("utf-8", errors="replace")
            if not rel_repo.startswith("data/knowledge/"):
                continue
            rel_seed = rel_repo[len("data/knowledge/"):]
            if not rel_seed or "/" not in rel_seed:
                continue
            blob_targets.setdefault(blob_sha, set()).add(rel_seed)

    if not blob_targets:
        return {}

    history: dict[str, set[str]] = {}
    batch_input = ("\n".join(blob_targets.keys()) + "\n").encode("ascii")
    try:
        cat_proc = subprocess.run(
            ["git", "-C", str(root), "cat-file", "--batch"],
            input=batch_input,
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Failed reading historical seed blobs: %s", exc)
        return history
    if cat_proc.returncode != 0:
        return history

    data = cat_proc.stdout
    pos = 0
    total = len(data)
    while pos < total:
        nl = data.find(b"\n", pos)
        if nl == -1:
            break
        line = data[pos:nl].decode("utf-8", errors="replace")
        pos = nl + 1
        fields = line.split()
        if len(fields) == 3 and fields[1] == "blob":
            blob_sha = fields[0]
            size = int(fields[2])
            content = data[pos : pos + size]
            pos += size + 1  # skip trailing LF emitted by --batch
            digest = _normalized_sha256(content)
            for rel_seed in blob_targets.get(blob_sha, ()):
                history.setdefault(rel_seed, set()).add(digest)
        elif len(fields) >= 2 and fields[1] == "missing":
            continue
        else:
            break
    return history


def _scan_dir_files(root: Path) -> dict[str, tuple[Path, str, int]]:
    """Return ``{rel_posix: (path, normalized_sha256, byte_size)}`` for visible files."""
    if not root.is_dir():
        return {}
    out: dict[str, tuple[Path, str, int]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        if seed_knowledge._safe_relative_path(rel) is None:
            continue
        if path.suffix.lower() not in _INDEXABLE_SUFFIXES:
            continue
        raw = path.read_bytes()
        out[rel] = (path, _normalized_sha256(raw), len(raw))
    return out


@dataclass
class TopicMigrationPlan:
    dir_name: str
    topic_keys: list[str]
    has_seed: bool
    identical: list[str] = field(default_factory=list)
    historical: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    custom_files: list[str] = field(default_factory=list)
    deleted_seed: list[str] = field(default_factory=list)
    bytes_reclaimed: int = 0
    bytes_overlay: int = 0
    overlay_sources: dict[str, Path] = field(default_factory=dict)
    tombstones: set[str] = field(default_factory=set)
    expected_hashes: dict[str, str] = field(default_factory=dict)
    estimated_points_reclaimed: int = 0

    def to_summary(self) -> dict:
        return {
            "dir_name": self.dir_name,
            "topic_keys": self.topic_keys,
            "has_seed": self.has_seed,
            "counts": {
                "identical": len(self.identical),
                "historical": len(self.historical),
                "modified": len(self.modified),
                "extra": len(self.extra),
                "custom_files": len(self.custom_files),
                "deleted_seed": len(self.deleted_seed),
            },
            "historical_upgraded": list(self.historical),
            "bytes_reclaimed": self.bytes_reclaimed,
            "bytes_overlay": self.bytes_overlay,
            "estimated_points_reclaimed": self.estimated_points_reclaimed,
        }


@dataclass
class UserMigrationPlan:
    user_id: str
    status: str  # "ready" | "already_shared" | "empty_legacy"
    topics: list[TopicMigrationPlan] = field(default_factory=list)
    bytes_reclaimed: int = 0
    bytes_overlay: int = 0
    estimated_points_reclaimed: int = 0

    def to_summary(self) -> dict:
        return {
            "user_id": self.user_id,
            "status": self.status,
            "bytes_reclaimed": self.bytes_reclaimed,
            "bytes_overlay": self.bytes_overlay,
            "estimated_points_reclaimed": self.estimated_points_reclaimed,
            "topics": [t.to_summary() for t in self.topics],
        }


def discover_user_ids() -> list[str]:
    """Discover all user IDs from ``data/users/`` and the SQLite ``users`` table."""
    ids: set[str] = set()
    users_root = settings.base_dir / "data" / "users"
    if users_root.is_dir():
        for entry in users_root.iterdir():
            if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith("."):
                ids.add(entry.name)
    try:
        conn = database.get_db()
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
        ).fetchone()
        if has_tbl:
            for row in conn.execute("SELECT id FROM users").fetchall():
                if row[0]:
                    ids.add(str(row[0]))
    except (sqlite3.Error, OSError) as exc:
        logger.debug("Skipping DB user discovery: %s", exc)
    return sorted(ids)


def _topic_keys_by_dir(user_id: str) -> dict[str, list[str]]:
    topics = indexer.load_topics(user_id)
    mapping: dict[str, list[str]] = {}
    for key, info in topics.items():
        if isinstance(info, dict) and "dir" in info:
            mapping.setdefault(str(info["dir"]), []).append(key)
    return mapping


def plan_user_migration(
    user_id: str,
    historical_hashes: dict[str, set[str]] | None = None,
) -> UserMigrationPlan:
    """Classify a single legacy user's files without writing anything."""
    if seed_knowledge.is_shared_seed_user(user_id):
        return UserMigrationPlan(user_id=user_id, status="already_shared")

    user_knowledge = settings.user_knowledge_path(user_id)
    if not user_knowledge.is_dir():
        return UserMigrationPlan(user_id=user_id, status="empty_legacy")

    history = historical_hashes if historical_hashes is not None else {}
    dir_to_keys = _topic_keys_by_dir(user_id)
    dirs_on_disk = {
        entry.name
        for entry in user_knowledge.iterdir()
        if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith(".")
    }
    all_dirs = sorted(dirs_on_disk | set(dir_to_keys.keys()))
    if not dirs_on_disk and not dir_to_keys:
        return UserMigrationPlan(user_id=user_id, status="empty_legacy")

    topic_plans: list[TopicMigrationPlan] = []
    total_reclaimed = 0
    total_overlay = 0
    total_points = 0

    for dir_name in all_dirs:
        seed_dir = seed_knowledge.seed_topic_dir(dir_name)
        user_dir = user_knowledge / dir_name
        user_files = _scan_dir_files(user_dir)
        seed_files = _scan_dir_files(seed_dir) if seed_dir is not None else {}

        t_plan = TopicMigrationPlan(
            dir_name=dir_name,
            topic_keys=dir_to_keys.get(dir_name, [dir_name]),
            has_seed=seed_dir is not None,
        )

        if seed_dir is None:
            for rel, (u_path, u_hash, u_size) in user_files.items():
                t_plan.custom_files.append(rel)
                t_plan.overlay_sources[rel] = u_path
                t_plan.bytes_overlay += u_size
                t_plan.expected_hashes[rel] = u_hash
        else:
            for rel, (u_path, u_hash, u_size) in user_files.items():
                if rel in seed_files:
                    _s_path, s_hash, _s_size = seed_files[rel]
                    if u_hash == s_hash:
                        t_plan.identical.append(rel)
                        t_plan.bytes_reclaimed += u_size
                        t_plan.expected_hashes[rel] = s_hash
                    elif u_hash in history.get(f"{dir_name}/{rel}", set()):
                        t_plan.historical.append(rel)
                        t_plan.bytes_reclaimed += u_size
                        t_plan.expected_hashes[rel] = s_hash
                    else:
                        t_plan.modified.append(rel)
                        t_plan.overlay_sources[rel] = u_path
                        t_plan.tombstones.add(rel)
                        t_plan.bytes_overlay += u_size
                        t_plan.expected_hashes[rel] = u_hash
                else:
                    t_plan.extra.append(rel)
                    t_plan.overlay_sources[rel] = u_path
                    t_plan.bytes_overlay += u_size
                    t_plan.expected_hashes[rel] = u_hash

            for rel in seed_files:
                if rel not in user_files:
                    t_plan.deleted_seed.append(rel)
                    t_plan.tombstones.add(rel)

            if t_plan.identical or t_plan.historical:
                for key in t_plan.topic_keys:
                    try:
                        t_plan.estimated_points_reclaimed += indexer.topic_chunk_count(key, user_id)
                    except (OSError, ValueError, RuntimeError) as exc:
                        logger.debug("Skipping point count for %s/%s: %s", user_id, key, exc)

        total_reclaimed += t_plan.bytes_reclaimed
        total_overlay += t_plan.bytes_overlay
        total_points += t_plan.estimated_points_reclaimed
        topic_plans.append(t_plan)

    return UserMigrationPlan(
        user_id=user_id,
        status="ready",
        topics=topic_plans,
        bytes_reclaimed=total_reclaimed,
        bytes_overlay=total_overlay,
        estimated_points_reclaimed=total_points,
    )


def _invalidate_and_enqueue(user_id: str, topic_keys: list[str], *, reason: str) -> None:
    rebuild_queue.ensure_tables()
    for topic in topic_keys:
        indexer.invalidate_topic_index(topic, user_id, strict=False)
        rebuild_queue.mark_pending(
            user_id,
            topic,
            reason=reason,
            force_invalidate=True,
        )


def _all_topic_keys_for_user(user_id: str) -> list[str]:
    topics = indexer.load_topics(user_id)
    if topics:
        return list(topics.keys())
    knowledge_root = settings.user_knowledge_path(user_id)
    if knowledge_root.is_dir():
        return sorted(
            d.name for d in knowledge_root.iterdir()
            if d.is_dir() and not d.name.startswith(".")
        )
    return []


def apply_user_migration(
    user_id: str,
    *,
    backup: bool = True,
    historical_hashes: dict[str, set[str]] | None = None,
    _fail_before_marker: bool = False,
) -> dict:
    """Apply shared-seed migration for one legacy user with marker-last commit."""
    plan = plan_user_migration(user_id, historical_hashes=historical_hashes)
    if plan.status != "ready":
        return {"user_id": user_id, "status": plan.status, "applied": False}

    user_root = settings.user_data_dir(user_id)
    user_knowledge = settings.user_knowledge_path(user_id)
    overlay_root = user_root / "knowledge_overlay"
    state_root = user_root / seed_knowledge._STATE_DIR
    stamp = _utc_stamp()

    backup_tar: Path | None = None
    if backup and user_knowledge.is_dir():
        backup_tar = user_root / f".migration_backup_{stamp}.tar"
        with tarfile.open(backup_tar, "w") as tf:
            tf.add(user_knowledge, arcname="knowledge")

    created_dirs: list[Path] = []
    overlay_existed = overlay_root.exists()
    state_existed = state_root.exists()
    legacy_dir = user_root / f"knowledge.legacy_{stamp}"

    try:
        # 1. Stage overlay files and tombstones BEFORE writing the marker.
        for t_plan in plan.topics:
            if t_plan.overlay_sources:
                target_dir = seed_knowledge.user_overlay_topic_dir(user_id, t_plan.dir_name)
                target_dir.mkdir(parents=True, exist_ok=True)
                if not overlay_existed:
                    created_dirs.append(overlay_root)
                    overlay_existed = True
                for rel, src_path in t_plan.overlay_sources.items():
                    dst = target_dir.joinpath(*rel.split("/"))
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_path, dst)

            if t_plan.tombstones:
                if not state_existed:
                    state_root.mkdir(parents=True, exist_ok=True)
                    created_dirs.append(state_root)
                    state_existed = True
                seed_knowledge._write_tombstones(user_id, t_plan.dir_name, t_plan.tombstones)

        if _fail_before_marker:
            raise RuntimeError("Simulated crash before writing shared-seed marker")

        # 2. Write the marker LAST — this is the atomic commit point.
        atomic_write_text(
            seed_knowledge._marker_path(user_id),
            json.dumps(
                {"mode": "shared-seed", "version": seed_knowledge._SHARED_VERSION},
                separators=(",", ":"),
            ) + "\n",
        )

        # 3. Preserve legacy tree under knowledge.legacy_<ts> and create empty placeholder.
        os.replace(user_knowledge, legacy_dir)
        user_knowledge.mkdir(parents=True, exist_ok=True)

        # 4. Parity verification against effective shared view.
        for t_plan in plan.topics:
            actual = {
                rel: _file_sha256(path)
                for rel, path in seed_knowledge.topic_read_files(user_id, t_plan.dir_name)
            }
            if actual != t_plan.expected_hashes:
                raise RuntimeError(
                    f"Migration parity mismatch for {user_id}/{t_plan.dir_name}"
                )
    except Exception:
        # Automatic rollback if marker or parity failed.
        seed_knowledge._marker_path(user_id).unlink(missing_ok=True)
        if legacy_dir.is_dir():
            if user_knowledge.is_dir() and not any(user_knowledge.iterdir()):
                user_knowledge.rmdir()
            if not user_knowledge.exists():
                os.replace(legacy_dir, user_knowledge)
        shutil.rmtree(overlay_root, ignore_errors=True)
        shutil.rmtree(state_root, ignore_errors=True)
        raise

    topic_keys = sorted({k for t in plan.topics for k in t.topic_keys})
    _invalidate_and_enqueue(user_id, topic_keys, reason="shared_seed_migration")
    return {
        "user_id": user_id,
        "status": "migrated",
        "applied": True,
        "backup_tar": str(backup_tar) if backup_tar else None,
        "legacy_dir": str(legacy_dir),
        "plan": plan.to_summary(),
    }


def rollback_user_migration(user_id: str) -> dict:
    """Restore a migrated user back to its preserved ``knowledge.legacy_*`` tree."""
    user_root = settings.user_data_dir(user_id)
    user_knowledge = settings.user_knowledge_path(user_id)
    legacy_dirs = sorted(
        (p for p in user_root.glob("knowledge.legacy_*") if p.is_dir() and not p.is_symlink()),
        reverse=True,
    )
    backup_tars = sorted(user_root.glob(".migration_backup_*.tar"), reverse=True)
    if not legacy_dirs and not backup_tars:
        raise FileNotFoundError(f"No legacy backup found for user {user_id}")

    seed_knowledge._marker_path(user_id).unlink(missing_ok=True)
    if legacy_dirs:
        latest_legacy = legacy_dirs[0]
        if user_knowledge.is_dir():
            if any(user_knowledge.iterdir()):
                shutil.rmtree(user_knowledge)
            else:
                user_knowledge.rmdir()
        os.replace(latest_legacy, user_knowledge)
    else:
        latest_tar = backup_tars[0]
        if user_knowledge.is_dir():
            shutil.rmtree(user_knowledge)
        with tarfile.open(latest_tar, "r") as tf:
            tf.extractall(user_root, filter="data")

    shutil.rmtree(user_root / "knowledge_overlay", ignore_errors=True)
    shutil.rmtree(user_root / seed_knowledge._STATE_DIR, ignore_errors=True)

    topic_keys = _all_topic_keys_for_user(user_id)
    _invalidate_and_enqueue(user_id, topic_keys, reason="shared_seed_rollback")
    return {
        "user_id": user_id,
        "status": "rolled_back",
        "restored_topics": topic_keys,
    }


def materialize_shared_user(user_id: str) -> dict:
    """Convert a shared-seed account into a self-contained legacy ``knowledge/`` tree."""
    if not seed_knowledge.is_shared_seed_user(user_id):
        return {"user_id": user_id, "status": "already_legacy", "materialized": False}

    user_root = settings.user_data_dir(user_id)
    user_knowledge = settings.user_knowledge_path(user_id)
    stamp = _utc_stamp()
    staging = user_root / f"knowledge.materializing_{stamp}"
    staging.mkdir(parents=True, exist_ok=True)

    topics = indexer.load_topics(user_id)
    overlay_root = user_root / "knowledge_overlay"
    dir_names: set[str] = {
        str(info["dir"])
        for info in topics.values()
        if isinstance(info, dict) and "dir" in info
    }
    if overlay_root.is_dir():
        dir_names.update(
            d.name for d in overlay_root.iterdir()
            if d.is_dir() and not d.is_symlink() and not d.name.startswith(".")
        )

    backup_dir = user_root / f"knowledge.pre_materialize_{stamp}"
    moved_aside = False
    swapped = False
    copied_files = 0
    try:
        for dir_name in sorted(dir_names):
            entries = seed_knowledge.topic_read_files(user_id, dir_name)
            if not entries:
                continue
            target_dir = staging / dir_name
            target_dir.mkdir(parents=True, exist_ok=True)
            for rel, src_path in entries:
                dst = target_dir.joinpath(*rel.split("/"))
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, dst)
                copied_files += 1

        # Move existing knowledge/ aside, swap staging into place first, and only
        # unlink the shared-seed marker after the swap succeeds.
        if user_knowledge.exists():
            os.replace(user_knowledge, backup_dir)
            moved_aside = True
        os.replace(staging, user_knowledge)
        swapped = True
        seed_knowledge._marker_path(user_id).unlink(missing_ok=True)
    except Exception:
        if swapped:
            if moved_aside and backup_dir.exists():
                shutil.rmtree(user_knowledge, ignore_errors=True)
                os.replace(backup_dir, user_knowledge)
        elif moved_aside and backup_dir.exists() and not user_knowledge.exists():
            os.replace(backup_dir, user_knowledge)
        shutil.rmtree(staging, ignore_errors=True)
        raise

    if moved_aside:
        shutil.rmtree(backup_dir, ignore_errors=True)
    shutil.rmtree(overlay_root, ignore_errors=True)
    shutil.rmtree(user_root / seed_knowledge._STATE_DIR, ignore_errors=True)

    topic_keys = _all_topic_keys_for_user(user_id)
    _invalidate_and_enqueue(user_id, topic_keys, reason="materialize_legacy")
    return {
        "user_id": user_id,
        "status": "materialized",
        "materialized": True,
        "files_copied": copied_files,
        "topics": topic_keys,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Migrate legacy user knowledge trees to shared-seed overlays.",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--user", action="append", help="Target user_id (repeatable)")
    target.add_argument("--all", action="store_true", help="Process all discovered users")

    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Report planned changes without writing")
    mode.add_argument("--apply", action="store_true", help="Migrate legacy user(s) to shared seed")
    mode.add_argument("--rollback", action="store_true", help="Roll back migrated user(s) to legacy")
    mode.add_argument(
        "--materialize",
        action="store_true",
        help="Materialize shared-seed user(s) into self-contained legacy copies",
    )

    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip creating .migration_backup_*.tar during --apply",
    )
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    parser.add_argument("--repo-root", type=Path, default=None, help="Git root for seed history")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    user_ids = discover_user_ids() if args.all else list(dict.fromkeys(args.user or []))

    historical = (
        collect_historical_seed_hashes(args.repo_root)
        if (args.dry_run or args.apply)
        else {}
    )

    results: list[dict] = []
    for uid in user_ids:
        if args.dry_run:
            results.append(plan_user_migration(uid, historical_hashes=historical).to_summary())
        elif args.apply:
            results.append(
                apply_user_migration(
                    uid,
                    backup=not args.no_backup,
                    historical_hashes=historical,
                )
            )
        elif args.rollback:
            results.append(rollback_user_migration(uid))
        elif args.materialize:
            results.append(materialize_shared_user(uid))

    if args.json:
        print(json.dumps({"results": results}, ensure_ascii=False, indent=2))
    else:
        for item in results:
            uid = item.get("user_id", "")
            status = item.get("status", "")
            print(f"[{uid}] status={status}")
            if "plan" in item:
                plan_data = item["plan"]
                print(
                    f"  reclaimed={plan_data['bytes_reclaimed']}B "
                    f"overlay={plan_data['bytes_overlay']}B"
                )
            elif "topics" in item and isinstance(item["topics"], list):
                for topic in item["topics"]:
                    if isinstance(topic, dict):
                        print(
                            f"  topic={topic['dir_name']} counts={topic['counts']} "
                            f"reclaimed={topic['bytes_reclaimed']}B overlay={topic['bytes_overlay']}B"
                        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
