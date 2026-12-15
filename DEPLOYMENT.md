# TechSpar 服务器 Docker 部署指南

本文档描述如何使用 Docker Compose 在服务器上部署 TechSpar（SparkOffer）项目。

---

## 目录结构说明

```
TechSpar-main/
├── docker-compose.yml        # 主编排文件
├── .env                      # 环境变量（不提交 Git）
├── .env.example              # 环境变量模板
├── backend/
│   └── Dockerfile            # 后端镜像构建
└── frontend/
    ├── Dockerfile            # 前端镜像构建
    └── nginx.conf            # Nginx 反向代理配置
```

---

## 端口映射

| 服务     | 宿主机端口 | 容器端口 | 说明                      |
|----------|-----------|---------|--------------------------|
| frontend | `127.0.0.1:9000` | 80 | 仅供宿主 TLS 入口反代，不对公网监听 |
| backend  | 不映射    | 8000    | 仅允许 frontend 容器访问  |
| qdrant   | 不映射    | 6333/6334 | 仅允许 backend 内部网络访问 |
| redis    | 不映射    | 6379    | 仅允许 backend 内部网络访问 |

- 用户访问地址：`https://你的域名`（必须由宿主 Nginx/Caddy/负载均衡器终止 TLS）
- `127.0.0.1:9000` 只是宿主反代目标，不得直接暴露到公网
- 前端容器内通过 Docker 网络（`backend:8000`）访问后端
- 后端 API、Qdrant 和 Redis 均不直接暴露到宿主机或公网
- 需要检查 API 文档时，可在服务器执行 `docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/docs').status)"`

---

## 部署前准备

### 1. 配置环境变量

```bash
# 如果是全新部署，先复制模板
cp .env.example .env

# 编辑 .env，填写真实密钥和配置
vim .env
```

`.env` 关键字段说明：

| 字段                  | 说明                                      |
|-----------------------|-------------------------------------------|
| `APP_ENV`             | 生产必须为 `production`；仅隔离的本机开发可设 `development` |
| `FRONTEND_BIND_ADDRESS` | 默认 `127.0.0.1`；生产不得改为公网地址，HTTPS 入口反代到本机 9000 |
| `API_BASE`            | LLM API 接口地址（兼容 OpenAI 格式）        |
| `API_KEY`             | LLM API 密钥                              |
| `MODEL`               | 使用的模型名称                             |
| `EMBEDDING_BACKEND`   | 向量嵌入后端：`api`（推荐）或 `local`       |
| `EMBEDDING_API_BASE`  | 嵌入服务 API 地址                          |
| `EMBEDDING_API_KEY`   | 嵌入服务密钥                              |
| `EMBEDDING_API_MODEL` | 嵌入模型名称                              |
| `EMBEDDING_CONCURRENCY` / `CHANNEL` / `USER` / `BACKGROUND` | 嵌入准入配额，默认 `3/3/3/2`（旧 `.env` 若钉为 `2/2/2/1` 会导致索引构建串行） |
| `EMBED_NUM_WORKERS`   | 索引批并发 worker 数，compose/代码默认 `2`；实际生效数取 `min(EMBED_NUM_WORKERS, EMBEDDING_BACKGROUND_CONCURRENCY, EMBEDDING_CHANNEL_CONCURRENCY, EMBEDDING_USER_CONCURRENCY, EMBEDDING_CONCURRENCY - 1)` |
| `EMBED_BATCH_SIZE`    | 单批 embedding 条数，代码与 compose 兜底 `10`；已实测阿里云生产（`api.moark.com`）`.env` 设 `32`（未验证新 provider 上限前保留 `10`） |
| `JWT_SECRET`          | JWT 签名密钥，必须使用随机强密钥             |
| `DEFAULT_EMAIL`       | 初始管理员账号                             |
| `DEFAULT_PASSWORD`    | 仅用于新建初始管理员，生产至少 12 字符；不会覆盖存量账号密码 |
| `ALLOW_REGISTRATION`  | 是否开放注册（建议服务器环境设为 `false`）   |
| `CORS_ALLOW_ORIGINS`  | 允许的浏览器来源，生产环境禁止 `*`           |
| `TRUSTED_PROXY_CIDRS` | 可提供客户端 IP 头的可信代理链；compose 默认信任宿主入口网关和固定 frontend 地址 |
| `VECTOR_BACKEND`      | 向量后端。**compose 部署默认 `qdrant`**（见 docker-compose.yml 的 `${VECTOR_BACKEND:-qdrant}`）；显式设 `numpy` 退回本地。裸 uvicorn 本地开发默认 `numpy` |
| `QDRANT_URL`          | Qdrant 地址。**compose 部署默认 `http://qdrant:6333`**；仅裸 uvicorn 时需手动设置 |
| `QDRANT_IMAGE`        | 默认固定 `qdrant/qdrant:v1.12.0`；升级前先做 snapshot 与恢复演练 |
| `QDRANT_API_KEY`      | Qdrant 鉴权密钥，compose 部署必填，backend 与 Qdrant 使用同一值 |

**上传与入口配置：**普通请求体上限为 1 MiB；只有已认证的知识上传、简历上传、图片问答分别放宽到 64、32、40 MiB（含请求封装）。旧 `.env` 中更大的值不再生效，小值仍然有效。知识上传每批源文件总量默认至多 **45 MiB**，低于当前外层入口的 50 MiB 请求体限制并留有 multipart 封装空间；每个文件最多 32 MiB。知识上传默认每账户同时 1 个、进程同时 2 个；上传后的知识源文件总量默认不得超过 256 MiB / 4096 个文件，超额时整批拒绝，不删除旧数据。变量名见 `.env.example`。外层代理如有自己的请求体上限，应继续允许合法路由请求；`proxy_request_buffering off` 让后端有机会在外层完整缓存上传前拒绝请求。

可用以下命令分别生成独立密钥：

```bash
openssl rand -hex 32  # JWT_SECRET
openssl rand -hex 32  # QDRANT_API_KEY
```

Compose 的代理网络固定为 `172.30.10.0/24`，网关为 `172.30.10.1`，frontend 为 `172.30.10.10`。代理信任不变量：**`172.30.10.1/32` 仅在 `FRONTEND_BIND_ADDRESS=127.0.0.1` 且由宿主反向代理覆盖客户端传入的 `X-Real-IP` 与 `X-Forwarded-For` 再转发至本机 9000 端口时安全**；此时 frontend 再追加网关地址。若直接对外暴露 9000 端口（如修改 `FRONTEND_BIND_ADDRESS` 为非回环地址或放行 9000 端口），外部流量会经 Docker 网关 `172.30.10.1` 进入 frontend，必须移除 `172.30.10.1/32` 并将 `TRUSTED_PROXY_CIDRS` 显式设为 `172.30.10.10/32`。若网段或网关不同，必须同步修改 subnet、frontend `ipv4_address` 和 `TRUSTED_PROXY_CIDRS`，并实测审计日志中的客户端 IP。

> **升级既有部署时必须核验 owner 密码。** 启动校验检查的是 `.env` 中用于新建账号的 `DEFAULT_PASSWORD`，不会重置数据库里已经存在的 owner 密码。旧实例必须登录应用修改密码并验证旧公开口令已失效；若旧凭据可能泄露，还要轮换 `JWT_SECRET` 使既有 token 失效。

登录、注册、改密和带密码重验的邮箱变更共用 SQLite 持久化滑动窗口，跨进程/重启保留；存储不可用或达到全局事件上限时认证写操作闭锁返回 503。邮箱/IP 桶只存由 `JWT_SECRET` 派生的 HMAC 摘要，因此密钥轮换也会重置当前限流窗口；限流事件会在后续认证写操作时按窗口过期清理。

### 2. 配置 HTTPS 入口（生产必需）

Compose 默认只在宿主回环地址监听 9000。以下宿主 Nginx 示例负责 TLS，并通过覆盖 `X-Forwarded-For` 丢弃客户端伪造的代理链；证书路径和域名需替换为真实值：

```nginx
server {
    listen 80;
    server_name app.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name app.example.com;
    ssl_certificate /etc/letsencrypt/live/app.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/app.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:9000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        # The inner proxy and ASGI enforce the lower per-route limits.
        client_max_body_size 64m;
        proxy_http_version 1.1;
        proxy_set_header Connection '';
        proxy_connect_timeout 30s;
        proxy_read_timeout 720s;
        proxy_send_timeout 720s;
        proxy_request_buffering off;
        proxy_buffering off;
        proxy_cache off;
        gzip off;
    }
}
```

`.env` 中的 `CORS_ALLOW_ORIGINS` 必须使用完全一致的 HTTPS Origin，例如 `https://app.example.com`。生产校验会拒绝非回环地址的明文 HTTP Origin。

### 3. 确认防火墙已放行 HTTPS

```bash
# CentOS / 阿里云安全组（80 仅用于跳转/ACME）
firewall-cmd --add-service=http --permanent
firewall-cmd --add-service=https --permanent
firewall-cmd --reload

# Ubuntu ufw
ufw allow 80/tcp
ufw allow 443/tcp
```

不要在安全组或防火墙中放行 9000、6333、6334、6379。若在非标准场景下必须对外暴露 9000 端口（非 `127.0.0.1` 绑定），必须同时将 `TRUSTED_PROXY_CIDRS` 收紧为 `172.30.10.10/32`（移除 `172.30.10.1/32`），否则任何客户端都可通过网关地址伪造 `X-Real-IP` / `X-Forwarded-For`。

---

## 部署命令

### 生产发布：先核对镜像版本

仓库提供 [发布覆盖层样例](deploy/compose.release.override.example.yml)。若现场已有 `docker-compose.override.yml`，先比对并保留其端口、卷和资源设置，只合并样例中的镜像标签和 `APP_GIT_SHA` 设置；**不要直接覆盖现场文件**。以下检查假设已完成合并，仅解析配置，不构建或启动容器：

```bash
# 仅在独立的、干净的发布检出中运行。不要用旧 HEAD 标记尚未提交的代码。
(
  set -eu
  # 现场覆盖层单独审阅，不把这个未入库的运维文件当作应用源码。
  dirty=$(git status --porcelain --untracked-files=normal -- . ':(exclude)docker-compose.override.yml')
  test -z "$dirty" || { echo '发布目录有未提交改动'; exit 1; }
  SPARKOFFER_RELEASE_SHA=$(git rev-parse --verify HEAD)
  export SPARKOFFER_RELEASE_SHA
  docker compose -f docker-compose.yml -f docker-compose.override.yml config -q
  docker compose -f docker-compose.yml -f docker-compose.override.yml config --images
)
```

前、后端镜像应分别以 `sparkoffer-frontend:<本次完整 SHA>`、`sparkoffer-backend:<本次完整 SHA>` 出现。实际构建和启动时须在同一发布检出中重新导出同一 SHA、使用同一组 `-f`；不要把 `SPARKOFFER_RELEASE_SHA` 写进 `.env`。上线后经实际入口读取 `/version` 核对 `git_sha`。仅看到容器健康或本地配置解析成功，不能证明运行的就是新版本。

> **阿里云 2C2G 生产发布约束：** 仅推送私有 `origin`；**阿里云 2C2G 主机不保留服务器备份快照、不保留回滚 Docker 镜像**（切换并验收通过后清理旧版 SparkOffer 镜像）。切换前额外核对：① `git diff --stat <prod_sha>..<release_sha> -- data/knowledge`（若非空，表示共享种子语料变更，影响所有 shared-seed 账号，需用 `python -m scripts.warmup_index --shared-seed` 预构建/刷新）；② 核对线上 `.env` 的 `EMBEDDING_*` 与 `EMBED_*` 钉住值（阿里云 `.env` 为 `EMBED_BATCH_SIZE=32`、`EMBED_NUM_WORKERS=2`、`EMBEDDING_CONCURRENCY=3/3/3/2`）。存量 legacy 账号在登录与启动时**不会**自动转换为 shared-seed（显式迁移/回滚/实体化使用 `python -m scripts.migrate_shared_seed`）。

### 嵌入渠道升级：何时可以复用索引

- 默认只在同一 API 端点、同一模型的渠道和密钥之间故障切换。若不同端点确实部署了相同的模型版本、归一化和生成配置，可在两个渠道都填写相同的「向量空间标识」及「预期向量维度」。这是管理员对兼容性的声明；只知道名称或维度相同，不要填写。预期维度用来校验返回值，不要求供应商改变输出形状。
- 只改备用渠道或轮换密钥，不会让新格式的已有知识索引重新计算。常规单 API 渠道（优先级 1、明确且无尾斜杠的端点、未声明镜像或维度）沿用旧指纹。旧多渠道指纹无法证明实际生产者；首次遇到不匹配的索引按原有流程从知识源文件重建，不直接认领旧向量。更换模型、首次声明镜像空间或调整声明维度也可能触发重建。Redis 旧文本向量缓存自然过期，无需清库。
- 上线前先看现有索引与重建队列规模，按需预构建共享种子索引；不在本次发布中顺便切换生产模型、填写镜像标识或强制全量重建。

### 共享种子预热与存量账号迁移工具

```bash
# 预构建或修复全局共享种子索引（无需指定用户，Qdrant 下生成 kb_seed_<ns>_<hash32>）
docker compose exec -T backend python -m scripts.warmup_index --shared-seed
# 指定 topic 强制重建
docker compose exec -T backend python -m scripts.warmup_index --shared-seed --topic python --force

# 存量 legacy 账号迁移工具（默认不自动转换）
docker compose exec -T backend python -m scripts.migrate_shared_seed --all --dry-run
docker compose exec -T backend python -m scripts.migrate_shared_seed --user <uid> --apply [--no-backup]
docker compose exec -T backend python -m scripts.migrate_shared_seed --user <uid> --rollback
docker compose exec -T backend python -m scripts.migrate_shared_seed --user <uid> --materialize
```

### 首次部署（全量构建）

```bash
docker compose build --no-cache
docker compose up -d
```

### 查看服务状态

```bash
docker compose ps
docker compose logs -f
```

### 仅查看某个服务日志

```bash
docker compose logs -f backend
docker compose logs -f frontend
```

### 停止服务

```bash
docker compose down
```

### 更新代码后重新部署

```bash
# 拉取最新代码（或上传新代码到服务器）
git pull   # 或 scp / rsync

# 重新构建并启动（只重建有变化的镜像）
docker compose build
docker compose up -d
```

---

## 数据持久化

后端运行数据通过 Volume 挂载保存在宿主机：

```yaml
volumes:
  - ./data:/app/data
```

`data/` 目录包含：

| 子目录/文件           | 内容                           |
|-----------------------|-------------------------------|
| `data/interviews.db`  | SQLite 数据库（面试记录、薄弱点历史归档、登录/注册限流、`index_build_logs` 等） |
| `data/knowledge/`     | 全局共享种子知识库；对启用 shared-seed 的账号只读生效，仅通过计划发布变更（修改/pull 会触发对应 topic 为所有 shared-seed 账号重建共享索引） |
| `data/users/<user_id>/` | 每个用户的简历、知识库、画像、索引缓存（`resume/`、`profile/`、`.index_cache/`、`.seed_knowledge.json`、`knowledge_overlay/`、`.seed_knowledge_state/`、legacy `knowledge/`） |
| `data/users/<user_id>/.seed_knowledge.json` | shared-seed 账号显式标记（`{"mode":"shared-seed","version":1}`）；存量 legacy 账号无此标记且不自动转换 |
| `data/users/<user_id>/knowledge_overlay/` | shared-seed 账号的自建/改写文件叠加层（按相对路径覆盖同路径内置文件） |
| `data/users/<user_id>/.seed_knowledge_state/` | shared-seed 账号的内置文件 POSIX 相对路径 tombstone（删除即隐藏，支持 `/hidden-builtins` 查看与 `/restore` 恢复） |
| `data/.index_cache/`  | 向量索引缓存（含 `_shared_seed/` 全局共享种子索引元数据、`_embed_stage/` 分段 JSONL 断点恢复文件，均不含用户数据、可重建，及 legacy 根级缓存） |
| `data/resume/`        | 上传的简历文件（legacy 根级路径，兼容保留） |
| `data/user_profile/`  | 用户画像数据（legacy 根级路径，兼容保留） |
| `data/qa_notes/<user_id>/` | Q&A 总结文件                  |
| `data/qdrant/`        | Qdrant 向量数据（含全局 `kb_seed_<ns>_<hash32>` 与租户 `kb_<uid>_<topic>`，仅启用 qdrant 时） |

> ⚠️ **数据一致性与迁移说明：** shared-seed 账号的有效知识库 = `data/knowledge/` + `knowledge_overlay/` − `.seed_knowledge_state/` tombstones，因此任何跨机迁移或异地备份流程都必须将 `data/knowledge/` 与 `data/users/`、SQLite、Qdrant 及 `.env` 一并纳入。注：阿里云 2C2G 生产主机不保留服务器本地备份快照或回滚 Docker 镜像，下方离线/异地备份步骤适用于独立容灾节点或迁移演练。

薄弱点的作答证据、用户审核、生命周期和争议观测在下次保存画像时会归档到
`interviews.db`。`profile.json` 保留每类最近 20 条，不再单独包含完整历史。备份或恢复画像时，
应取同一暂停写入窗口内的 SQLite 快照和 `data/users/` 目录，不能只恢复其中一份。
完整归档不受自动留存清理影响。

### 备份注意：不能直接 `cp` SQLite

`interviews.db` / `checkpoints.db` 都是 WAL 模式。运行中直接 `cp` 复制到的可能是不
一致快照（数据在 `-wal` 里还没合并进主文件）。正确做法：

```bash
# SQLite —— 在线一致快照
docker compose exec backend python -c   "import sqlite3;src=sqlite3.connect('/app/data/interviews.db');dst=sqlite3.connect('/app/data/backup-interviews.db');src.backup(dst);dst.close();src.close()"

# Qdrant 在 Compose 内网，使用 backend 容器访问（该服务已有 QDRANT_URL / API_KEY）
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
docker compose exec -T backend python -m scripts.backup_qdrant "/tmp/qdrant-backup-${STAMP}"
docker compose exec -T backend python -m scripts.verify_qdrant_backup "/tmp/qdrant-backup-${STAMP}"
mkdir -p ./backups
docker compose cp "backend:/tmp/qdrant-backup-${STAMP}" "./backups/qdrant-${STAMP}"
python -m scripts.verify_qdrant_backup "./backups/qdrant-${STAMP}"
```

`backup_qdrant.py` 会为 Qdrant 当前列出的**每个 collection**创建一个临时 snapshot，
下载到一个新的本地目录，核对远端报告的大小并写入 SHA-256 manifest；默认只清理本次
调用创建的临时服务端 snapshot，不删除 collection 或已有 snapshot。`verify_qdrant_backup.py`
在离线状态检查 manifest、每个文件的大小/哈希和是否漏列文件。输出使用支持硬链接的本地文件系统；
命令拒绝非空目录或正在使用的输出目录，避免覆盖已有备份。失败后会报告未能清理的临时产物。
备份中可能含所有用户向量数据，应按与
`data/` 同等级别保护。`docker compose cp` 只把 staging copy 放到 Compose 主机的
`./backups/`；这不算异地备份，应再加密复制到不同主机或受控对象存储，并定期实际恢复演练。

**恢复演练必须在隔离的空 Qdrant 实例执行，不要对生产 collection 做覆盖测试。**先离线
验证备份，再对 manifest 的每个 collection 将 snapshot 上传到隔离实例（Qdrant 的
`POST /collections/{collection}/snapshots/upload?wait=true`，请求需带 `api-key` header，
multipart 字段名为 `snapshot`），
逐个确认 collection 状态、点数和项目检索 smoke。恢复 API 会在目标 collection 已存在时
覆盖其数据；隔离目标应为空。演练后记录恢复的 collection 数、点数抽样、耗时和应用侧
`/health/ready`/检索结果，不能仅以 HTTP 2xx 作为恢复成功。

### SQLite 完整性修复

迁移或启用严格外键前，先执行只读检查：

```bash
python scripts/check_sqlite_integrity.py --db data/interviews.db
```

发现孤儿记录时，先预览，再显式执行隔离。隔离会在同一事务中把完整
payload（含二进制字段）写入 `integrity_quarantine`，然后移除业务表记录；
失败会自动回滚，不会静默丢数据：

```bash
python scripts/quarantine_sqlite_orphans.py --db data/interviews.db --json
python scripts/quarantine_sqlite_orphans.py --db data/interviews.db --apply
python scripts/check_sqlite_integrity.py --db data/interviews.db
```

隔离表是恢复依据。完成复核前不要删除其中记录；修复后的 SQLite 再执行
`scripts/migrate_sqlite_to_postgres.py --dry-run`，该预检还会验证目标 PostgreSQL
的 `NOT NULL`、唯一键和状态 `CHECK` 约束。

还要一并备份 `.env` 与 `data/ai_config.json`（渠道密钥所在，权限已收紧为 0600）。
**备份写完请真正演练一次恢复** —— 没验证过的备份等于没有备份。

### 数据留存

后台维护任务（默认每 6 小时，见 `MAINTENANCE_INTERVAL_HOURS`）按以下周期清理遥测与瞬时账本：

| 表 | 默认留存 | 环境变量 |
|---|---|---|
| `rag_metrics` | 90 天 | `RETENTION_DAYS_RAG_METRICS` |
| `audit_logs` | 180 天 | `RETENTION_DAYS_AUDIT_LOGS` |
| `qa_ingest_requests` / `rag_eval_start_requests` | 7 天 | `RETENTION_DAYS_IDEMPOTENCY` |

设为 `0` 表示永久保留。

**训练历史永不自动删除**：`sessions`、`qa_messages`、`assistant_chats`、
`knowledge_cards`、`rag_eval_runs` 是长期画像、趋势图和 SM-2 调度的输入，静默过期会
直接摧毁产品核心价值。它们的行数在 `/diagnostics` 页面上报，增长由你判断。

同一个任务也会截断 WAL、清理过期的 live-session 缓存，并剪除**没有对应会话行**的孤儿 checkpoint（有 24 小时宽限期，`sessions` 表为空时不执行）。长期未打开的面试仍有会话行，**不是孤儿**。

对仍有会话的简历面试，维护只折叠已经证明多余的图快照：默认已完成且同步的满 1 天、未完成的静置满 30 天才进入候选。`CHECKPOINT_COMPLETED_AFTER_DAYS`、`CHECKPOINT_IDLE_AFTER_DAYS` 可分别调整，设 `0` 关闭相应类别。近期训练活动、正在初始化/回复/评估/同步、状态不明或无法核对已发布对话时跳过。整轮最多扫描 64 个会话键、规划 4 个线程、删除 64 条旧快照；后续从维护游标继续。诊断的 `maintenance.last_run` 单独报告受影响线程、快照和关联 writes 的行数，不与整线程孤儿删除混算。删除后页可被 SQLite 再利用，不保证 `.db` 文件立刻缩小，也不自动 `VACUUM`。

`VACUUM` **不在**自动路径里 —— 它需要排它锁和与库等大的空闲磁盘。要执行时在
`/diagnostics` 页面点「维护 + VACUUM」。

---

## 容器间通信架构

```
浏览器
  │  HTTPS :443
  ▼
宿主 TLS 入口（Nginx/Caddy/负载均衡器）
  │  http://127.0.0.1:9000
  ▼
Nginx (frontend 容器, 宿主回环 9000 -> 容器 80)
  │  /api/* 请求通过 Docker 内网代理
  ▼
FastAPI (backend 容器, 仅 proxy Docker 网络 -> 容器 8000)
  │
  ├── ./data:/app/data（Qdrant/Redis 子目录在 backend 内被只读 tmpfs 遮蔽）
  │
  ├── Qdrant / Redis（仅 data 内部网络）
  └── 外部 LLM / Embedding API
```

---

## 常见问题

### 前端页面空白或 API 请求失败

检查 backend 容器是否健康：

```bash
docker compose ps
# backend 状态应为 healthy
```

查看 backend 启动日志：

```bash
docker compose logs backend
```

### 内存不足导致容器重启

`docker-compose.yml` 中 backend 容器限制最大内存 2GB：

```yaml
deploy:
  resources:
    limits:
      memory: 2G
```

**⚠️ 旧的 2G 默认值在 2C2G 主机上等于没设限。** 限制值等于整机内存,永远不会先于内核
OOM killer 触发;而 OOM killer 按 `oom_score` 自己挑受害者,很可能杀掉 qdrant 或
redis 而不是 backend —— Qdrant 在写入中被 SIGKILL,最坏情况 collection 损坏。

现在 compose 为**四个服务全部**设了 CPU + 内存上限,总量按「本项目最多占用共享主机一半」
配平:

| 服务 | CPU 配额 | 内存上限 | 覆盖环境变量 |
|---|---|---|---|
| backend | 0.50 | 576M | `BACKEND_CPUS` / `BACKEND_MEMORY` |
| qdrant | 0.20 | 192M | `QDRANT_CPUS` / `QDRANT_MEMORY` |
| redis | 0.10 | 80M | `REDIS_CPUS` / `REDIS_MEMORY` |
| frontend | 0.05 | 32M | `FRONTEND_CPUS` / `FRONTEND_MEMORY` |
| **合计** | **0.85 核(42%)** | **880M(43%)** | |

**CPU 配额是保护同机其他项目的那一半。** 之前完全没有 CPU 限制,一次知识库全量重建会
吃满两个核,同机邻居会明显变慢。配额是限流不是预留:空闲时其他项目照常用满,本项目突发
时被节流而不是被拒绝。

配套的应用层收敛(compose 里已注入,`config.py` 的默认值仍面向独占主机):

| 变量 | 本部署值 | 代码默认 | 为什么 |
|---|---|---|---|
| `INDEX_CACHE_MAX_SIZE` | 8 | 50 | 每个常驻索引把 docstore 放在 backend 堆里,50 个会吃光上面的内存上限 |
| `EMBEDDING_QUEUE_WORKERS` | 1 | 2 | 亚 1.0 核配额下,第二个 worker 只是和事件循环抢 CPU |
| `EMBED_NUM_WORKERS` | 2 | 2 | 索引批并发 worker 数，受 `min(EMBED_NUM_WORKERS, EMBEDDING_BACKGROUND_CONCURRENCY, ...)` 约束 |
| `EMBED_BATCH_SIZE` | 10（阿里云 `.env` 为 `32`） | 10 | 阿里云 `api.moark.com` 实测 `batch=32` 单批 3852ms、`agent` 种子构建 44.78s（28 批 0 重试），峰值 RSS 395.9-438.8 MiB < 576M |
| `REDIS_MAXMEMORY` | 48mb | 256mb | ≤10 用户的缓存工作集只有几十 MB;`allkeys-lru` 保证溢出是淘汰而非报错 |

**这些数字是起点,不是结论。** 部署后用 owner 账号打开 `/diagnostics`,「进程内存」卡片
直接上报 RSS 与生效的 cgroup 限额和百分比:

- 比例长期低于 50% → 可以把 `BACKEND_MEMORY` 再压低,把余量还给其他项目
- 比例接近 100%,或 backend 反复重启(`docker compose ps` 看 restart 次数)→ 提高
  `BACKEND_MEMORY`。**这是 OOM 的正确修法,不要靠调低 worker 数硬扛。**
- 重点观察知识库全量重建期间的峰值,那是内存和 CPU 的双高点

再加一个 1-2GB swapfile(`vm.swappiness=10`)作为保险:极端情况下变慢,而不是被杀。

### 想再省 250MB:去掉 Qdrant 和 Redis

qdrant + redis 两个容器占了预算里的 272M(31%)。在 ≤10 用户的规模上,它们**不是必需的**:

```bash
# .env
VECTOR_BACKEND=numpy
REDIS_URL=          # 留空 → 自动退回进程内 LRU(容量 5000 条)
```

然后从 compose 里移除这两个服务及 backend 的 `depends_on`。

代价是真实的,不是零成本:
- 知识库索引改为本地 persist,**加载进 backend 进程自己的堆** —— 省下的 192M 有一部分
  变成 backend 的 RSS(按你 3.8MB 知识库估算,每个 topic 索引约 10MB 量级,
  `INDEX_CACHE_MAX_SIZE` 决定同时常驻几个)
- 首次检索的冷启动代价回到请求路径上(Docker 默认选 Qdrant 正是为了把大索引的进程内冷
  加载挪出去)
- 两条后端路径的增量重建语义并不完全相同,见 `CLAUDE.md` 的部署视角差异一节

净收益大概是 150-200M,换来冷启动变慢。**建议先按当前配置跑,看 `/diagnostics` 的真实
数字再决定** —— 现在有测量手段了,不必靠猜。

### Qdrant 内存画像

Qdrant 默认把原始向量和 HNSW 图**全部放在 RAM**。本项目新建的 collection 一律使用低
内存画像（向量 `on_disk` + HNSW `on_disk` + int8 量化常驻 RAM），RAM 占用约降到原始
向量体积的四分之一，代价是重打分时读一次磁盘 —— 在 LLM 一轮对话的时间尺度上不可感知。
设 `QDRANT_LOW_MEMORY=false` 可恢复 Qdrant 原生默认。

**存量 collection 不会自动改**（Qdrant 会在后台重整分片，占 CPU，不适合在启动时无预警
执行）。`/diagnostics` 页面会列出仍是 RAM 常驻的 collection，点「优化」按钮下发。

### 日志占满磁盘

Docker 的 json-file 驱动**默认不轮转**。compose 已为所有服务配置 10MB × 3 上限；
如果你是从旧版本升级，现有容器需要重建才会生效：

```bash
docker compose up -d --force-recreate
```

### 端口被占用

```bash
# 查看占用 9000 端口的进程
netstat -tulnp | grep -E '9000'
# 或
ss -tulnp | grep -E '9000'
```

---

## 健康检查说明

`docker-compose.yml` 已内置健康检查：

- **backend**：每 30s 检查一次 `http://127.0.0.1:8000/health/ready` 是否可访问，最多重试 3 次，启动宽限期 30s
- **frontend**：backend 健康后才启动，每 30s 检查一次 `http://localhost:80/`
- **qdrant**：基于 distroless 镜像无 shell，未配 exec 健康检查；服务只在内部网络监听并启用 API key。backend 为 qdrant-only（不降级 numpy）：Qdrant 不可用时知识库检索降级为空上下文并委派后台重建，服务本身不崩

这保证基础服务启动顺序，但不是 Qdrant 业务 readiness：真实上线仍要对知识检索、写入和恢复执行 smoke test。

---

## 安全建议

1. 生产环境必须填写随机的 `JWT_SECRET`、至少 12 字符的 `DEFAULT_PASSWORD` 和至少 32 字节的 `QDRANT_API_KEY`；后端会拒绝弱 bootstrap 配置
2. `DEFAULT_PASSWORD` 不会覆盖存量 owner；首次部署后和每次旧版本升级时都要在应用内改密并确认旧口令失效，必要时轮换 `JWT_SECRET`
3. `.env` 文件不得提交到 Git（已在 `.gitignore` 和 `.dockerignore` 中排除）
4. `TRUSTED_PROXY_CIDRS` 只填写实际反向代理容器/网段，不要填写 `0.0.0.0/0`
5. 生产必须通过宿主反向代理、Cloudflare 或负载均衡器提供 HTTPS；9000 保持 loopback，禁止公网直连
