#!/usr/bin/env bash
# 一键清除本地调试的用户数据（保留内置种子知识库与 users 账号表）
set -euo pipefail

if [ "${APP_ENV:-}" = "production" ]; then
    echo "错误：禁止在 APP_ENV=production 环境下执行 clear_data.sh" >&2
    exit 1
fi

DIR="$(cd "$(dirname "$0")" && pwd)"
DATA_DIR="$DIR/data"
USERS_DIR="$DATA_DIR/users"
DB_PATH="$DATA_DIR/interviews.db"

# 运行中的后端进程会持有 SQLite WAL 与内存状态，先拒绝执行避免数据损坏
if command -v pgrep >/dev/null; then
    if pgrep -f "uvicorn.*backend\.main:app" >/dev/null; then
        echo "错误：检测到本地 uvicorn backend.main:app 正在运行，请先停止后端再执行 clear_data.sh" >&2
        exit 1
    fi
fi
if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
    running_backend="$(docker ps --format '{{.Names}}' | grep -E '(^|[-_])backend([-_][0-9]+)?$' || true)"
    if [ -n "$running_backend" ]; then
        echo "错误：检测到运行中的后端容器 ($running_backend)，请先停止服务再执行 clear_data.sh" >&2
        exit 1
    fi
fi

read -r -p "⚠ 将清除所有用户的面试记录、问答记录、知识卡片、向量记忆、Checkpoint 和个人画像，是否继续？[y/N] " confirm
[[ "$confirm" =~ ^[yY]$ ]] || { echo "已取消"; exit 0; }

# 在单个 SQLite 事务中按子表先于父表的拓扑顺序清空全部用户数据表（保留 users 账号表）
if [ -f "$DB_PATH" ]; then
    if ! command -v sqlite3 >/dev/null 2>&1; then
        echo "错误：未找到 sqlite3 命令，无法清理 $DB_PATH" >&2
        exit 1
    fi
    existing_tables="$(sqlite3 "$DB_PATH" "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%';")"
    tables_to_clear=(
        assistant_steps
        assistant_turns
        assistant_actions
        assistant_chats
        ai_run_events
        ai_runs
        learning_activity
        learning_reflections
        training_tasks
        training_plans
        job_targets
        live_sessions
        rag_metrics
        rag_eval_runs
        rag_eval_start_requests
        qa_messages
        qa_ingest_requests
        qa_sessions
        favorites
        algorithm_cards
        knowledge_cards
        resume_card_indexes
        memory_vectors
        question_embeddings
        profile_history_archive
        profile_history_archive_batches
        pending_index_rebuilds
        pending_memory_sync
        checkpoint_orphan_watch
        checkpoint_compaction_cursor
        llm_usage
        llm_attempts
        index_build_logs
        integrity_quarantine
        sessions
    )
    sql_script="PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
BEGIN IMMEDIATE;
"
    for tbl in "${tables_to_clear[@]}"; do
        if printf '%s\n' "$existing_tables" | grep -Fxq "$tbl"; then
            sql_script+="DELETE FROM \"$tbl\";
"
        fi
    done
    sql_script+="COMMIT;
"
    printf '%s' "$sql_script" | sqlite3 "$DB_PATH"
fi

# 清除 LangGraph checkpoint 数据库及其 WAL/SHM 文件
rm -f "$DATA_DIR/checkpoints.db" "$DATA_DIR/checkpoints.db-wal" "$DATA_DIR/checkpoints.db-shm"

# 清空所有用户的画像数据
if [ -d "$USERS_DIR" ]; then
    for user_dir in "$USERS_DIR"/*/; do
        [ -d "$user_dir" ] || continue
        profile="$user_dir/profile/profile.json"
        if [ -f "$profile" ]; then
            printf '{}\n' > "$profile"
        fi
        if [ -d "$user_dir/profile/insights" ]; then
            find "$user_dir/profile/insights" -maxdepth 1 -type f -name '*.md' -delete
        fi
    done
fi

# 兼容旧的单用户路径
if [ -f "$DATA_DIR/user_profile/profile.json" ]; then
    printf '{}\n' > "$DATA_DIR/user_profile/profile.json"
fi
if [ -d "$DATA_DIR/user_profile/insights" ]; then
    find "$DATA_DIR/user_profile/insights" -maxdepth 1 -type f -name '*.md' -delete
fi

# 提示 Qdrant 向量数据需单独清理，避免产生 SQLite 与 Qdrant 漂移
if [ -d "$DATA_DIR/qdrant" ] || [ "${VECTOR_BACKEND:-}" = "qdrant" ] || [ -n "${QDRANT_URL:-}" ]; then
    echo "注意：clear_data.sh 不会自动删除 Qdrant 向量集合。如本地启用了 Qdrant，请先停止 Qdrant 容器并手动清理 $DATA_DIR/qdrant 或删除对应租户 collection。" >&2
fi

echo "已清除全部本地用户数据"
