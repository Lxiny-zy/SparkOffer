-- SparkOffer PostgreSQL target schema.
-- This schema is intentionally separate from the legacy SQLite schema.
-- Migration code must quarantine rows that cannot satisfy the ownership FKs.

CREATE TABLE IF NOT EXISTS users (
    id              text PRIMARY KEY,
    email           text NOT NULL UNIQUE,
    password        text NOT NULL,
    name            text NOT NULL DEFAULT '',
    created_at      timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    token_version   integer NOT NULL DEFAULT 0,
    is_synthetic    boolean NOT NULL DEFAULT false,
    synthetic_batch text
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id       text PRIMARY KEY,
    mode             text NOT NULL,
    topic            text,
    meta             jsonb NOT NULL DEFAULT '{}'::jsonb,
    questions        jsonb NOT NULL DEFAULT '[]'::jsonb,
    transcript       jsonb NOT NULL DEFAULT '[]'::jsonb,
    scores           jsonb NOT NULL DEFAULT '[]'::jsonb,
    weak_points      jsonb NOT NULL DEFAULT '[]'::jsonb,
    overall          jsonb NOT NULL DEFAULT '{}'::jsonb,
    review           text,
    user_id          text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    created_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reference_answers jsonb NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (session_id, user_id)
);

CREATE TABLE IF NOT EXISTS favorites (
    id               text PRIMARY KEY,
    user_id          text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    session_id       text,
    question         text NOT NULL,
    user_answer      text NOT NULL DEFAULT '',
    reference_answer text NOT NULL DEFAULT '',
    score            double precision,
    assessment       text NOT NULL DEFAULT '',
    topic            text NOT NULL DEFAULT '',
    difficulty       text NOT NULL DEFAULT '',
    tags             jsonb NOT NULL DEFAULT '[]'::jsonb,
    note             text NOT NULL DEFAULT '',
    created_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS algorithm_cards (
    id                   text PRIMARY KEY,
    user_id              text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    title                text NOT NULL,
    problem_text         text NOT NULL,
    difficulty           text NOT NULL DEFAULT '',
    tags                 jsonb NOT NULL DEFAULT '[]'::jsonb,
    solution             text NOT NULL DEFAULT '',
    conversation_history jsonb NOT NULL DEFAULT '[]'::jsonb,
    source_url           text NOT NULL DEFAULT '',
    language             text NOT NULL DEFAULT 'python',
    note                 text NOT NULL DEFAULT '',
    created_at           timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at           timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Algorithm solver live sessions exist only in live_sessions (and
-- algorithm_cards when saved), never in sessions, so live_sessions cannot
-- hold an unconditional foreign key to sessions.
CREATE TABLE IF NOT EXISTS live_sessions (
    session_id   text PRIMARY KEY,
    session_type text NOT NULL,
    user_id      text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    data         jsonb NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at   timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS assistant_actions (
    action_id    text PRIMARY KEY,
    user_id      text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    mode         text NOT NULL,
    topic        text,
    status       text NOT NULL DEFAULT 'pending',
    session_id   text,
    created_at   timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at timestamptz
);

CREATE TABLE IF NOT EXISTS assistant_turns (
    turn_id       text PRIMARY KEY,
    user_id       text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    status        text NOT NULL DEFAULT 'running',
    created_at    timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at   timestamptz,
    context_loads jsonb NOT NULL DEFAULT '{}'::jsonb
);

ALTER TABLE assistant_turns ADD COLUMN IF NOT EXISTS context_loads jsonb NOT NULL DEFAULT '{}'::jsonb;

CREATE TABLE IF NOT EXISTS assistant_steps (
    turn_id     text NOT NULL REFERENCES assistant_turns(turn_id) ON DELETE RESTRICT,
    step_id     text NOT NULL,
    tool        text NOT NULL,
    effect      text NOT NULL,
    arguments   jsonb NOT NULL,
    status      text NOT NULL DEFAULT 'running',
    result      jsonb,
    started     double precision NOT NULL,
    duration_ms double precision,
    retry_of    text,
    PRIMARY KEY (turn_id, step_id)
);

CREATE TABLE IF NOT EXISTS ai_runs (
    run_id        text PRIMARY KEY,
    user_id       text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    request_key   text NOT NULL,
    kind          text NOT NULL,
    payload       jsonb NOT NULL,
    payload_hash  text NOT NULL,
    status        text NOT NULL DEFAULT 'queued',
    claim_token   text,
    claim_until   double precision,
    session_id    text,
    result        jsonb,
    error         text,
    created_at    timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    event_seq     integer NOT NULL DEFAULT 0,
    attempt       integer NOT NULL DEFAULT 1,
    attempt_start integer NOT NULL DEFAULT 0,
    snapshot      jsonb NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (user_id, request_key)
);

CREATE TABLE IF NOT EXISTS ai_run_events (
    run_id     text NOT NULL REFERENCES ai_runs(run_id) ON DELETE RESTRICT,
    seq        integer NOT NULL,
    data       jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE IF NOT EXISTS job_targets (
    id         text PRIMARY KEY,
    user_id    text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    data       jsonb NOT NULL,
    version    integer NOT NULL DEFAULT 1,
    status     text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    is_current integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS training_plans (
    id         text PRIMARY KEY,
    user_id    text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    day        text NOT NULL,
    scope      text NOT NULL,
    minutes    integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, day, scope),
    UNIQUE (id, user_id)
);

CREATE TABLE IF NOT EXISTS training_tasks (
    id          text PRIMARY KEY,
    plan_id     text NOT NULL,
    user_id     text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    position    integer NOT NULL,
    data        jsonb NOT NULL,
    skipped     integer NOT NULL DEFAULT 0,
    session_id  text REFERENCES sessions(session_id) ON DELETE SET NULL,
    claim_token text,
    claim_until double precision,
    UNIQUE (plan_id, position),
    FOREIGN KEY (plan_id, user_id)
        REFERENCES training_plans(id, user_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS learning_activity (
    session_id text NOT NULL REFERENCES sessions(session_id) ON DELETE RESTRICT,
    phase      text NOT NULL,
    bucket     integer NOT NULL,
    active_ms  integer NOT NULL,
    PRIMARY KEY (session_id, phase, bucket)
);

CREATE TABLE IF NOT EXISTS learning_reflections (
    session_id   text PRIMARY KEY REFERENCES sessions(session_id) ON DELETE RESTRICT,
    note         text NOT NULL DEFAULT '',
    acknowledged integer NOT NULL DEFAULT 0,
    updated_at   timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS assistant_chats (
    id         bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id    text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    role       text NOT NULL,
    content    text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS memory_vectors (
    id         bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    chunk_type text NOT NULL,
    content    text NOT NULL,
    topic      text,
    session_id text,
    metadata   jsonb NOT NULL DEFAULT '{}'::jsonb,
    embedding  bytea NOT NULL,
    user_id    text REFERENCES users(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS question_embeddings (
    question_hash text PRIMARY KEY,
    topic         text,
    question_text text,
    embedding     bytea NOT NULL,
    user_id       text REFERENCES users(id) ON DELETE SET NULL,
    created_at    timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS qa_sessions (
    id                text PRIMARY KEY,
    user_id           text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    title             text NOT NULL DEFAULT 'New conversation',
    created_at        timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    context_summary   text,
    summary_msg_count integer NOT NULL DEFAULT 0,
    message_version   integer NOT NULL DEFAULT 0,
    UNIQUE (id, user_id)
);

CREATE TABLE IF NOT EXISTS qa_messages (
    id         bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    session_id text NOT NULL,
    user_id    text NOT NULL,
    role       text NOT NULL,
    content    text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    images     jsonb,
    FOREIGN KEY (session_id, user_id)
        REFERENCES qa_sessions(id, user_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS qa_ingest_requests (
    user_id            text NOT NULL,
    session_id         text NOT NULL,
    idempotency_key    text NOT NULL,
    content_hash       text NOT NULL,
    idempotency_marker text NOT NULL,
    claim_token        text NOT NULL,
    status             text NOT NULL CHECK (status IN ('pending', 'complete')),
    topic_key          text,
    normalized_content text,
    response_json      jsonb,
    created_at         timestamptz NOT NULL,
    updated_at         timestamptz NOT NULL,
    PRIMARY KEY (user_id, session_id, idempotency_key),
    FOREIGN KEY (session_id, user_id)
        REFERENCES qa_sessions(id, user_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS rag_metrics (
    id                bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    session_id        text NOT NULL,
    user_id           text NOT NULL,
    topic             text NOT NULL,
    stage             text NOT NULL,
    context_relevance double precision,
    context_precision double precision,
    context_recall   double precision,
    faithfulness     double precision,
    answer_relevance double precision,
    answer_correctness double precision,
    chunk_count      integer,
    detail_json      jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    discrimination   double precision,
    diversity        double precision,
    coverage         double precision,
    FOREIGN KEY (session_id, user_id)
        REFERENCES sessions(session_id, user_id) ON DELETE RESTRICT,
    UNIQUE (user_id, session_id, stage)
);

CREATE TABLE IF NOT EXISTS rag_eval_runs (
    id                 bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    job_id             text NOT NULL,
    user_id            text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    topic              text NOT NULL,
    scope              text NOT NULL DEFAULT 'topic',
    n_questions        integer NOT NULL,
    k                  integer NOT NULL,
    judge_mode         text NOT NULL DEFAULT 'standard',
    hit_at_k           double precision,
    mrr                double precision,
    context_precision  double precision,
    context_recall     double precision,
    faithfulness       double precision,
    answer_relevancy   double precision,
    answer_correctness double precision,
    status             text NOT NULL,
    error              text NOT NULL DEFAULT '',
    detail_json        jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at         timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    hit_at_k_strict    double precision,
    eval_kind          text NOT NULL DEFAULT 'synthetic_e2e',
    retrieval_mode     text NOT NULL DEFAULT 'atomic_dense',
    dataset_id         text NOT NULL DEFAULT '',
    dataset_version    text NOT NULL DEFAULT '',
    dataset_hash       text NOT NULL DEFAULT '',
    corpus_hash        text NOT NULL DEFAULT '',
    seed               integer,
    claim_token        text,
    ndcg_at_k          double precision,
    success_rate       double precision,
    latency_p50_ms     double precision,
    latency_p95_ms     double precision,
    manifest_json      jsonb NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (user_id, job_id)
);

CREATE TABLE IF NOT EXISTS rag_eval_start_requests (
    user_id         text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    idempotency_key text NOT NULL,
    request_hash    text NOT NULL,
    job_id          text NOT NULL,
    response_json   jsonb NOT NULL DEFAULT '{}'::jsonb,
    claim_token     text NOT NULL,
    lease_expires_at timestamptz NOT NULL,
    created_at      timestamptz NOT NULL,
    updated_at      timestamptz NOT NULL,
    PRIMARY KEY (user_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS knowledge_cards (
    id               text NOT NULL,
    user_id          text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    topic            text NOT NULL,
    title            text NOT NULL,
    knowledge        text NOT NULL,
    example          text NOT NULL DEFAULT '',
    question         text NOT NULL DEFAULT '',
    answer           text NOT NULL DEFAULT '',
    mnemonic         text NOT NULL DEFAULT '',
    tags             jsonb NOT NULL DEFAULT '[]'::jsonb,
    source_refs      jsonb NOT NULL DEFAULT '[]'::jsonb,
    source_file      text NOT NULL DEFAULT '',
    source_header    text NOT NULL DEFAULT '',
    depth            text NOT NULL DEFAULT 'understand',
    familiarity      text NOT NULL DEFAULT '',
    sr_state         jsonb NOT NULL DEFAULT '{}'::jsonb,
    next_review      date,
    review_count     integer NOT NULL DEFAULT 0,
    last_reviewed_at timestamptz,
    created_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- Resume-aggregated cards: point id for coverage counts, display JSON
    -- (text, because SQLite stores '' for scattered cards).
    resume_point_id  text NOT NULL DEFAULT '',
    resume_link      text NOT NULL DEFAULT '',
    follow_ups       jsonb NOT NULL DEFAULT '[]'::jsonb,
    PRIMARY KEY (user_id, id)
);

CREATE TABLE IF NOT EXISTS resume_card_indexes (
    user_id          text PRIMARY KEY REFERENCES users(id) ON DELETE RESTRICT,
    build_status     text NOT NULL DEFAULT 'idle'
                     CHECK (build_status IN ('idle', 'building', 'succeeded', 'failed')),
    build_error      text NOT NULL DEFAULT '',
    build_started_at timestamptz,
    payload          text NOT NULL DEFAULT '',
    resume_sha256    text NOT NULL DEFAULT '',
    resume_filename  text NOT NULL DEFAULT '',
    kb_signature     text NOT NULL DEFAULT '',
    built_at         timestamptz,
    updated_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id              bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    event           text NOT NULL,
    user_id         text REFERENCES users(id) ON DELETE SET NULL,
    email           text,
    ip              inet,
    detail          jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at      timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_synthetic    boolean NOT NULL DEFAULT false,
    synthetic_batch text
);

CREATE TABLE IF NOT EXISTS user_id_qdrant_cleanup (
    old_user_id       text PRIMARY KEY,
    new_user_id       text NOT NULL,
    memory_collection text NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pending_index_rebuilds (
    user_id    text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    topic      text NOT NULL,
    reason     text NOT NULL DEFAULT '',
    status     text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'failed')),
    attempts   integer NOT NULL DEFAULT 0,
    generation text NOT NULL DEFAULT 'legacy',
    force_invalidate integer NOT NULL DEFAULT 0,
    last_error text NOT NULL DEFAULT '',
    created_at double precision NOT NULL,
    updated_at double precision NOT NULL,
    PRIMARY KEY (user_id, topic)
);

ALTER TABLE pending_index_rebuilds ADD COLUMN IF NOT EXISTS generation text NOT NULL DEFAULT 'legacy';
ALTER TABLE pending_index_rebuilds ADD COLUMN IF NOT EXISTS force_invalidate integer NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS pending_memory_sync (
    user_id      text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    session_id   text NOT NULL,
    operation_id text NOT NULL DEFAULT '',
    topic        text NOT NULL DEFAULT '',
    payload_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    payload_hash text NOT NULL DEFAULT '',
    status       text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'failed')),
    attempts     integer NOT NULL DEFAULT 0,
    last_error   text NOT NULL DEFAULT '',
    created_at   double precision NOT NULL,
    updated_at   double precision NOT NULL,
    PRIMARY KEY (user_id, session_id)
);

CREATE INDEX IF NOT EXISTS idx_pending_memory_sync_status
    ON pending_memory_sync(status, updated_at);

CREATE TABLE IF NOT EXISTS checkpoint_orphan_watch (
    thread_id     text PRIMARY KEY,
    first_seen_at double precision NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoint_compaction_cursor (
    id       integer PRIMARY KEY CHECK (id = 1),
    after_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_usage (
    id                bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    request_id        text DEFAULT '',
    user_id           text DEFAULT '',
    route             text DEFAULT '',
    stage             text DEFAULT '',
    channel           text DEFAULT '',
    model             text DEFAULT '',
    call_kind         text DEFAULT '',
    input_tokens      integer,
    cache_read_tokens integer,
    output_tokens     integer,
    reasoning_tokens  integer,
    latency_ms        double precision,
    created_at        timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS llm_attempts (
    attempt_id             text PRIMARY KEY,
    call_id                text NOT NULL,
    run_id                 text NOT NULL,
    request_id             text,
    user_id                text,
    session_id             text,
    route                  text,
    stage                  text,
    channel                text,
    model                  text,
    call_kind              text,
    attempt_number         integer,
    status                 text NOT NULL DEFAULT 'running',
    error_type             text,
    queue_ms               double precision,
    first_output_ms        double precision,
    latency_ms             double precision,
    input_tokens           integer,
    output_tokens          integer,
    cache_read_tokens      integer,
    reasoning_tokens       integer,
    created_at             timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at            timestamptz,
    prompt_version         text,
    schema_version         text,
    retrieval_version      text,
    channel_policy_version text
);

CREATE TABLE IF NOT EXISTS profile_history_archive_batches (
    user_id    text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    batch_id   text NOT NULL,
    status     text NOT NULL CHECK (status IN ('staged', 'published')),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, batch_id)
);

CREATE TABLE IF NOT EXISTS profile_history_archive (
    id            bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id       text NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    weak_point_id text NOT NULL,
    field         text NOT NULL CHECK (field IN (
        'evidence', 'user_reviews', 'lifecycle_history',
        'disputed_point_observations'
    )),
    logical_key   text NOT NULL,
    version_key   text NOT NULL,
    payload       jsonb NOT NULL,
    batch_id      text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, weak_point_id, field, logical_key, version_key, batch_id),
    FOREIGN KEY (user_id, batch_id)
        REFERENCES profile_history_archive_batches(user_id, batch_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS auth_rate_limit_events (
    bucket_hash text NOT NULL,
    event_id    text NOT NULL,
    created_at  double precision NOT NULL,
    expires_at  double precision NOT NULL,
    PRIMARY KEY (bucket_hash, event_id)
);

CREATE TABLE IF NOT EXISTS auth_rate_limit_state (
    singleton_id  integer PRIMARY KEY CHECK (singleton_id = 1),
    active_events integer NOT NULL CHECK (active_events >= 0)
);

CREATE TABLE IF NOT EXISTS index_build_logs (
    id               bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    scope            text NOT NULL,
    topic            text NOT NULL,
    status           text NOT NULL DEFAULT 'completed',
    chunks           integer NOT NULL DEFAULT 0,
    batches          integer NOT NULL DEFAULT 0,
    batch_size       integer NOT NULL DEFAULT 0,
    workers          integer NOT NULL DEFAULT 1,
    elapsed_ms       double precision NOT NULL DEFAULT 0.0,
    retries          integer NOT NULL DEFAULT 0,
    rate_limited_429 integer NOT NULL DEFAULT 0,
    channel          text NOT NULL DEFAULT '',
    error            text NOT NULL DEFAULT '',
    created_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS migration_quarantine (
    id           bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    source_table text NOT NULL,
    source_key   text NOT NULL,
    reason       text NOT NULL,
    payload      jsonb NOT NULL,
    captured_at  timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source_table, source_key, reason)
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_created
    ON sessions(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_user_topic
    ON sessions(user_id, topic);
CREATE INDEX IF NOT EXISTS idx_recent_drill_questions
    ON sessions(user_id, topic, created_at DESC, session_id DESC) WHERE mode = 'topic_drill';
CREATE INDEX IF NOT EXISTS idx_favorites_user ON favorites(user_id);
CREATE INDEX IF NOT EXISTS idx_favorites_topic ON favorites(user_id, topic);
CREATE INDEX IF NOT EXISTS idx_algo_user ON algorithm_cards(user_id);
CREATE INDEX IF NOT EXISTS idx_algo_diff ON algorithm_cards(user_id, difficulty);
CREATE INDEX IF NOT EXISTS idx_ac_user ON assistant_chats(user_id);
CREATE INDEX IF NOT EXISTS idx_mv_user ON memory_vectors(user_id);
CREATE INDEX IF NOT EXISTS idx_qe_user_topic ON question_embeddings(user_id, topic);
CREATE INDEX IF NOT EXISTS idx_qa_sessions_user ON qa_sessions(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_qa_messages_session ON qa_messages(session_id, id ASC);
CREATE INDEX IF NOT EXISTS idx_qa_ingest_updated ON qa_ingest_requests(updated_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_qa_ingest_marker
    ON qa_ingest_requests(user_id, idempotency_marker);
CREATE INDEX IF NOT EXISTS idx_rag_metrics_user ON rag_metrics(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_rag_metrics_topic
    ON rag_metrics(user_id, topic, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_rag_eval_runs_user
    ON rag_eval_runs(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_rag_eval_runs_topic
    ON rag_eval_runs(user_id, topic, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_rag_eval_comparable
    ON rag_eval_runs(user_id, topic, eval_kind, retrieval_mode, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_rag_eval_start_job
    ON rag_eval_start_requests(user_id, job_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_cards_topic
    ON knowledge_cards(user_id, topic, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_knowledge_cards_due
    ON knowledge_cards(user_id, topic, next_review);
CREATE INDEX IF NOT EXISTS idx_knowledge_cards_resume_point
    ON knowledge_cards(user_id, resume_point_id);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_event ON audit_logs(event, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_pending_rebuilds_status
    ON pending_index_rebuilds(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_assistant_actions_user
    ON assistant_actions(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_assistant_turns_owner
    ON assistant_turns(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_runs_user
    ON ai_runs(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_runs_active
    ON ai_runs(status, user_id, claim_until)
    WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS idx_ai_runs_user_session
    ON ai_runs(user_id, session_id)
    WHERE session_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_job_targets_user
    ON job_targets(user_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_job_targets_current
    ON job_targets(user_id) WHERE is_current = 1;
CREATE INDEX IF NOT EXISTS idx_training_tasks_user
    ON training_tasks(user_id, plan_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_training_tasks_session
    ON training_tasks(session_id) WHERE session_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_llm_usage_created ON llm_usage(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_llm_usage_request ON llm_usage(request_id);
CREATE INDEX IF NOT EXISTS idx_llm_usage_stage ON llm_usage(stage, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_llm_attempts_run ON llm_attempts(run_id, created_at);
CREATE INDEX IF NOT EXISTS idx_llm_attempts_created ON llm_attempts(created_at);
CREATE INDEX IF NOT EXISTS idx_profile_history_archive_user_point
    ON profile_history_archive(user_id, weak_point_id, field, id);
CREATE INDEX IF NOT EXISTS idx_auth_rate_limit_events_expiry
    ON auth_rate_limit_events(expires_at);
CREATE INDEX IF NOT EXISTS idx_auth_rate_limit_events_bucket_expiry
    ON auth_rate_limit_events(bucket_hash, expires_at);
CREATE INDEX IF NOT EXISTS idx_index_build_logs_created
    ON index_build_logs(id DESC);
