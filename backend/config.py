import ipaddress
from pathlib import Path
from urllib.parse import urlsplit
from pydantic import Field
from pydantic_settings import BaseSettings

from backend.model_limits import DEFAULT_MAX_OUTPUT_TOKENS


DEFAULT_EMBEDDING_MODEL = "BAAI/bge-m3"
REQUEST_BODY_CEILINGS = {
    "max_request_body_bytes": 1 * 1024 * 1024,
    "max_knowledge_upload_request_bytes": 64 * 1024 * 1024,
    "max_resume_upload_request_bytes": 32 * 1024 * 1024,
    "max_qa_chat_request_bytes": 40 * 1024 * 1024,
}
_DEVELOPMENT_ENVS = {"dev", "development", "local", "test"}
_DEFAULT_JWT_SECRET = "change-me-in-production"
_DEFAULT_PASSWORD = "legend"


def _is_loopback_hostname(hostname: str | None) -> bool:
    if not hostname:
        return False
    folded = hostname.rstrip(".").casefold()
    if folded == "localhost":
        return True
    try:
        return ipaddress.ip_address(folded).is_loopback
    except ValueError:
        return False


class Settings(BaseSettings):
    # Runtime environment. Insecure bootstrap defaults are allowed only when
    # development is explicitly selected.
    app_env: str = "production"

    # LLM (OpenAI-compatible proxy)
    api_base: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.7
    llm_provider_max_tokens: int | None = Field(default=None, gt=0, le=DEFAULT_MAX_OUTPUT_TOKENS)
    # Shared across concurrent requests in the single-worker deployment.
    ai_task_timeout_seconds: float = Field(default=600, ge=1, le=1800)
    llm_max_attempts: int = Field(default=4, ge=1, le=12)
    llm_concurrency: int = Field(default=8, ge=1, le=32)
    llm_channel_concurrency: int = Field(default=4, ge=1, le=16)
    llm_user_concurrency: int = Field(default=4, ge=1, le=16)
    llm_max_waiters: int = Field(default=32, ge=0, le=256)
    image_input_token_estimate: int = Field(default=6000, ge=85, le=100000)
    image_low_detail_token_estimate: int = Field(default=6000, ge=85, le=100000)
    # Index batches are concurrent, with two bounded background requests and
    # one process/channel/user slot left available for an interactive query.
    embedding_concurrency: int = Field(default=3, ge=1, le=16)
    embedding_channel_concurrency: int = Field(default=3, ge=1, le=16)
    embedding_user_concurrency: int = Field(default=3, ge=1, le=16)
    embedding_background_concurrency: int = Field(default=2, ge=1, le=8)
    embedding_max_waiters: int = Field(default=32, ge=0, le=256)
    embedding_call_timeout_seconds: float = Field(default=45, ge=1, le=300)
    embedding_index_call_timeout_seconds: float = Field(default=180, ge=1, le=600)

    # Embedding — explicit backend + separate config for API/local modes
    embedding_backend: str = ""  # api | local; empty keeps legacy inference
    embedding_api_base: str = ""
    embedding_api_key: str = ""
    embedding_api_model: str = ""
    local_embedding_model: str = ""
    local_embedding_path: str = ""
    embedding_model: str = ""  # deprecated fallback for EMBEDDING_MODEL

    # Reranker (Cross-Encoder re-ranking API)
    reranker_api_base: str = ""
    reranker_api_key: str = ""
    reranker_api_model: str = ""

    # Paths
    base_dir: Path = Path(__file__).resolve().parent.parent
    resume_path: Path = Path(__file__).resolve().parent.parent / "data" / "resume"
    knowledge_path: Path = Path(__file__).resolve().parent.parent / "data" / "knowledge"
    high_freq_path: Path = Path(__file__).resolve().parent.parent / "data" / "high_freq"
    db_path: Path = Path(__file__).resolve().parent.parent / "data" / "interviews.db"
    # LangGraph checkpoint store — separate file so its connection doesn't
    # contend with interviews.db's WAL. Holds resume-interview graph state so an
    # in-flight interview survives restarts / multiple workers.
    checkpoint_db_path: Path = Path(__file__).resolve().parent.parent / "data" / "checkpoints.db"

    # Auth
    jwt_secret: str = _DEFAULT_JWT_SECRET
    default_email: str = "legend@sparkoffer.local"
    default_password: str = _DEFAULT_PASSWORD
    default_name: str = "Legend"
    allow_registration: bool = False
    # Non-empty → registration additionally requires this invite code.
    invite_code: str = ""
    # Comma-separated allowed CORS origins. Default "*" keeps current behavior;
    # set to your frontend origin(s) in production (e.g. "https://app.example.com").
    cors_allow_origins: str = "*"
    # Comma-separated IP addresses or CIDRs whose forwarding headers may be
    # trusted. Empty means the direct TCP peer is always used.
    trusted_proxy_cidrs: str = ""
    max_request_body_bytes: int = REQUEST_BODY_CEILINGS["max_request_body_bytes"]
    # Multipart uploads are streamed and have their own route-level limits.
    # These defaults include multipart framing overhead around the documented
    # per-file/batch payload caps.
    max_knowledge_upload_request_bytes: int = REQUEST_BODY_CEILINGS["max_knowledge_upload_request_bytes"]
    max_resume_upload_request_bytes: int = REQUEST_BODY_CEILINGS["max_resume_upload_request_bytes"]
    max_qa_chat_request_bytes: int = REQUEST_BODY_CEILINGS["max_qa_chat_request_bytes"]
    knowledge_upload_quota_bytes: int = Field(default=256 * 1024 * 1024, gt=0)
    knowledge_upload_max_files_per_user: int = Field(default=4096, ge=1)
    knowledge_upload_concurrency: int = Field(default=2, ge=1, le=16)

    # Interview settings
    max_questions_per_phase: int = 5
    max_drill_questions: int = 15

    # Redis (optional — empty string disables; falls back to in-memory LRU)
    redis_url: str = ""

    # Vector store backend (记忆库) — numpy（默认，SQLite+numpy）| qdrant
    vector_backend: str = ""                            # 空 → 按 qdrant_url 推断
    qdrant_url: str = ""                                # e.g. http://localhost:6333；空则禁用
    qdrant_api_key: str = ""
    qdrant_memory_collection: str = "sparkoffer_memory"
    # Qdrant 默认把原始向量 + HNSW 图全放 RAM。单机小内存部署下这是最大的一笔可避免
    # 开销，故新建 collection 一律用低内存画像（向量/图 on_disk + int8 量化常驻 RAM）。
    # 详见 vector_store/qdrant_tuning.py。设为 false 恢复 Qdrant 原生默认。
    qdrant_low_memory: bool = True

    # Observability
    # "" → json in production, text in development. json makes `docker logs`
    # greppable by field (request_id / route / stage) instead of by substring.
    log_format: str = ""
    log_level: str = "INFO"
    # Recent-errors ring buffer size, surfaced by /api/diagnostics/errors. Bounded
    # in memory (~3 KB per entry worst case) — see utils/error_store.py.
    error_ring_size: int = Field(default=300, gt=0)

    # Scheduled maintenance (storage/maintenance.py)
    maintenance_interval_hours: int = Field(default=6, gt=0)
    # Derived LangGraph state ONLY. Zero disables this class of compaction.
    checkpoint_completed_after_days: int = Field(default=1, ge=0, le=36500)
    checkpoint_idle_after_days: int = Field(default=30, ge=0, le=36500)
    # Retention in days; 0 = keep forever. Only telemetry / transient ledgers are
    # expired automatically — interview sessions, QA messages, assistant chats and
    # knowledge cards are the user's training history and are never auto-deleted.
    retention_days_rag_metrics: int = Field(default=90, ge=0)
    # Per-call LLM token ledger. One row per provider call, so this is the
    # fastest-growing telemetry table — 30 days keeps month-over-month cost
    # comparisons while bounding the DB.
    retention_days_llm_usage: int = Field(default=30, ge=0)
    retention_days_audit_logs: int = Field(default=180, ge=0)
    retention_days_idempotency: int = Field(default=7, ge=0)

    # ── Resource envelope ──
    # These were hard-coded constants sized for "a box we own". They are settings
    # because the binding constraint is the deployment, not the code: a shared
    # 2C2G host where this project may use ~1 core / ~1 GB needs materially
    # smaller numbers than a dedicated machine, and the right values are found by
    # reading real RSS off /api/diagnostics/summary rather than by guessing.
    #
    # In-process LlamaIndex index cache. Each cached index holds its docstore in
    # the backend's own heap, so this multiplies straight into backend RSS. 50 was
    # sized for many users; a ≤10-user deployment never needs that many resident.
    index_cache_max_size: int = Field(default=50, gt=0)
    index_cache_ttl_seconds: float = Field(default=3600.0, gt=0)
    # Background embedding workers. Each one can drive a concurrent embedding
    # batch, so on a ~1-core budget more than one just adds contention with the
    # event loop serving SSE heartbeats.
    embedding_queue_workers: int = Field(default=2, gt=0)
    embedding_queue_max_size: int = Field(default=100, gt=0)

    def user_data_dir(self, user_id: str) -> Path:
        return self.base_dir / "data" / "users" / user_id

    def user_profile_dir(self, user_id: str) -> Path:
        return self.user_data_dir(user_id) / "profile"

    def user_resume_path(self, user_id: str) -> Path:
        return self.user_data_dir(user_id) / "resume"

    def user_knowledge_path(self, user_id: str) -> Path:
        return self.user_data_dir(user_id) / "knowledge"

    def user_high_freq_path(self, user_id: str) -> Path:
        return self.user_data_dir(user_id) / "high_freq"

    def user_topics_path(self, user_id: str) -> Path:
        return self.user_data_dir(user_id) / "topics.json"

    def user_index_cache_path(self, user_id: str) -> Path:
        return self.user_data_dir(user_id) / ".index_cache"

    def is_development(self) -> bool:
        return self.app_env.strip().lower() in _DEVELOPMENT_ENVS

    def trusted_proxy_networks(self) -> tuple:
        networks = []
        for raw in self.trusted_proxy_cidrs.split(","):
            value = raw.strip()
            if not value:
                continue
            try:
                networks.append(ipaddress.ip_network(value, strict=False))
            except ValueError as exc:
                raise ValueError(f"Invalid TRUSTED_PROXY_CIDRS entry: {value!r}") from exc
        return tuple(networks)

    def validate_security_settings(self) -> list[str]:
        """Validate deployment-critical settings and return dev-only warnings."""
        issues = []
        jwt_secret = self.jwt_secret.strip()
        if not jwt_secret or jwt_secret == _DEFAULT_JWT_SECRET:
            issues.append("JWT_SECRET is empty or still uses the public default")
        elif len(jwt_secret.encode("utf-8")) < 32:
            issues.append("JWT_SECRET must contain at least 32 UTF-8 bytes")
        if not self.default_password.strip() or self.default_password.strip() == _DEFAULT_PASSWORD:
            issues.append("DEFAULT_PASSWORD is empty or still uses the public default")
        elif len(self.default_password) < 12:
            issues.append("DEFAULT_PASSWORD must contain at least 12 characters in production")
        elif len(self.default_password.encode("utf-8")) > 72:
            issues.append("DEFAULT_PASSWORD exceeds bcrypt's 72-byte UTF-8 limit")
        origins = {origin.strip() for origin in self.cors_allow_origins.split(",") if origin.strip()}
        if not origins or "*" in origins:
            issues.append("CORS_ALLOW_ORIGINS must not be '*' outside development")
        else:
            invalid_origins = []
            insecure_origins = []
            for origin in origins:
                parsed = urlsplit(origin)
                if (
                    parsed.scheme not in {"http", "https"}
                    or not parsed.netloc
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.path not in {"", "/"}
                    or parsed.query
                    or parsed.fragment
                ):
                    invalid_origins.append(origin)
                elif (
                    parsed.scheme == "http"
                    and not _is_loopback_hostname(parsed.hostname)
                ):
                    insecure_origins.append(origin)
            if invalid_origins:
                issues.append(
                    "CORS_ALLOW_ORIGINS contains invalid browser origins: "
                    + ", ".join(sorted(invalid_origins))
                )
            if insecure_origins:
                issues.append(
                    "CORS_ALLOW_ORIGINS must use HTTPS for non-loopback origins: "
                    + ", ".join(sorted(insecure_origins))
                )
        try:
            proxy_networks = self.trusted_proxy_networks()
            vector_backend = self.vector_backend_mode()
        except ValueError as exc:
            raise RuntimeError(f"Invalid security configuration: {exc}") from exc
        if any(network.prefixlen == 0 for network in proxy_networks):
            issues.append("TRUSTED_PROXY_CIDRS must not trust the entire IPv4 or IPv6 internet")
        if vector_backend == "qdrant" and not self.qdrant_api_key.strip():
            issues.append("QDRANT_API_KEY is required when VECTOR_BACKEND=qdrant")
        elif (
            vector_backend == "qdrant"
            and len(self.qdrant_api_key.encode("utf-8")) < 32
        ):
            issues.append("QDRANT_API_KEY must contain at least 32 UTF-8 bytes")

        if issues and not self.is_development():
            details = "; ".join(issues)
            raise RuntimeError(
                f"Refusing to start with insecure {self.app_env!r} configuration: {details}. "
                "Set APP_ENV=development only for an isolated local environment."
            )
        return issues

    def embedding_backend_mode(self) -> str:
        if self.embedding_backend:
            backend = self.embedding_backend.strip().lower()
            if backend in {"api", "local"}:
                return backend
            raise ValueError("EMBEDDING_BACKEND must be 'api' or 'local'")
        if self.embedding_api_base or self.embedding_api_key:
            return "api"
        return "local"

    def vector_backend_mode(self) -> str:
        """记忆库向量后端：'numpy'（默认）或 'qdrant'。

        与 embedding_backend_mode 同构：显式 VECTOR_BACKEND 优先；否则当
        QDRANT_URL 已设时推断为 'qdrant'，再否则 'numpy'。
        """
        if self.vector_backend:
            backend = self.vector_backend.strip().lower()
            if backend in {"numpy", "qdrant"}:
                return backend
            raise ValueError("VECTOR_BACKEND must be 'numpy' or 'qdrant'")
        return "qdrant" if self.qdrant_url else "numpy"

    def embedding_api_model_name(self) -> str:
        return self.embedding_api_model or self.embedding_model or DEFAULT_EMBEDDING_MODEL

    def local_embedding_model_name(self) -> str:
        return self.local_embedding_model or self.embedding_model or DEFAULT_EMBEDDING_MODEL

    def local_embedding_model_path(self) -> Path | None:
        if self.local_embedding_path:
            return Path(self.local_embedding_path).expanduser()

        bundled_path = self.base_dir / "data" / "models" / "bge-m3"
        if self.local_embedding_model_name() == DEFAULT_EMBEDDING_MODEL and bundled_path.exists():
            return bundled_path
        return None

    def active_embedding_target(self) -> str:
        if self.embedding_backend_mode() == "api":
            return self.embedding_api_model_name()

        model_path = self.local_embedding_model_path()
        if model_path is not None:
            return str(model_path)
        return self.local_embedding_model_name()

    # extra="ignore": .env is deliberately shared between Docker Compose and the
    # app, so it also carries compose-only variables (FRONTEND_BIND_ADDRESS,
    # QDRANT_IMAGE, the per-service CPU/memory caps). Pydantic ignores unknown
    # variables coming from the real environment but treats unknown keys read from
    # an env_file as forbidden extra inputs — which made a verbatim copy of
    # .env.example crash bare `uvicorn` startup while Docker (where the same values
    # arrive via os.environ) worked fine.
    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


settings = Settings()
