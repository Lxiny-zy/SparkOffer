"""Data models — LangGraph states (TypedDict) + API models (Pydantic)."""
from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal, TypedDict
from urllib.parse import urlsplit
from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator
from backend.model_limits import DEFAULT_CONTEXT_WINDOW, DEFAULT_MAX_OUTPUT_TOKENS
from langgraph.graph import add_messages


# ── Enums ──

class InterviewMode(str, Enum):
    RESUME = "resume"
    TOPIC_DRILL = "topic_drill"
    JD_PREP = "jd_prep"
    RECORDING = "recording"


class InterviewPhase(str, Enum):
    GREETING = "greeting"
    SELF_INTRO = "self_intro"
    TECHNICAL = "technical"
    PROJECT_DEEP_DIVE = "project_deep_dive"
    REVERSE_QA = "reverse_qa"
    END = "end"


# ── LangGraph States (TypedDict for max compatibility) ──

class ResumeInterviewState(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    phase: str           # InterviewPhase value
    system_prompt: str   # frozen STABLE system prefix (built once at init) → prompt-prefix cache hits
    resume_context: str      # legacy checkpoints without a frozen prefix
    knowledge_context: str   # legacy read compatibility; new init does not emit either field
    resume_topic_keys: list[str]  # enabled topic IDs matched from the frozen resume evidence
    phase_knowledge_contexts: dict[str, str]  # bounded per-phase RAG additions; never folded into system_prompt
    questions_asked: list[str]
    phase_question_count: int
    is_finished: bool
    last_eval: dict          # Latest inline eval from interviewer {score, should_advance, brief}
    eval_history: list       # All evals accumulated across the interview


class TopicDrillState(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    topic: str
    topic_name: str
    knowledge_context: str
    difficulty: int
    questions_asked: list[str]
    scores: list[dict]
    weak_points: list[str]
    total_questions: int
    is_finished: bool


# ── API Models (Pydantic) ──

class StartInterviewRequest(BaseModel):
    mode: InterviewMode
    topic: str | None = Field(default=None, max_length=200)
    request_key: str | None = Field(default=None, min_length=1, max_length=100)
    action_id: str | None = Field(default=None, min_length=1, max_length=64)
    question_count: Literal[5, 10, 15] = 10
    weak_point_id: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def practice_mode(self):
        if self.weak_point_id and self.mode != InterviewMode.TOPIC_DRILL:
            raise ValueError("定向复练仅支持专项训练")
        return self


class JobPrepPreviewRequest(BaseModel):
    jd_text: str = Field(max_length=200_000)
    company: str | None = Field(default=None, max_length=200)
    position: str | None = Field(default=None, max_length=200)
    use_resume: bool = True


class JobPrepStartRequest(JobPrepPreviewRequest):
    preview_data: dict | None = None
    job_target_id: str | None = Field(default=None, max_length=64)
    job_target_version: int | None = Field(default=None, ge=1)
    request_key: str | None = Field(default=None, min_length=1, max_length=100)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=100_000)

    @field_validator("message")
    @classmethod
    def strip_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class RetryInterviewReplyRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    force: bool = False

    @field_validator("message")
    @classmethod
    def strip_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class ReferenceAnswerRequest(BaseModel):
    # ``topic`` is optional: JD-prep sessions span several knowledge topics and
    # therefore carry none. A blank topic makes the route resolve the knowledge
    # scope from the session instead (see routers/interview.py). It used to be
    # ``min_length=1``, which rejected every JD-prep hint request with HTTP 422.
    topic: str = Field(default="", max_length=200)
    question: str = Field(min_length=1, max_length=100_000)
    session_id: str | None = Field(default=None, max_length=200)
    question_id: str | int | None = None
    force: bool = False
    mode: Literal["full", "hint"] = "full"

    @field_validator("question")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("topic")
    @classmethod
    def strip_optional_topic(cls, value: str) -> str:
        return value.strip()

    @field_validator("session_id")
    @classmethod
    def normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class DrillProgressRequest(BaseModel):
    current_index: int = Field(default=0, ge=0, le=100_000)
    partial_answers: dict[str, str] = Field(default_factory=dict)
    hints: dict[str, Any] = Field(default_factory=dict)


class EndDrillRequest(BaseModel):
    answers: list[dict] = Field(default_factory=list)  # [{question_id: int, answer: str}]

    @field_validator("answers", mode="before")
    @classmethod
    def normalize_answers(cls, value):
        """Accept both the UI list form and legacy question-id keyed maps."""
        if value is None:
            return []
        if isinstance(value, dict):
            normalized = []
            for question_id, answer in value.items():
                if isinstance(answer, dict):
                    answer = answer.get("answer", "")
                normalized.append({"question_id": question_id, "answer": "" if answer is None else str(answer)})
            return normalized
        if not isinstance(value, list):
            raise ValueError("answers must be a list or question-id map")
        normalized = []
        for item in value:
            if not isinstance(item, dict):
                raise ValueError("each answer must be an object")
            question_id = item.get("question_id", item.get("id"))
            if question_id is None:
                raise ValueError("each answer requires question_id")
            answer = item.get("answer", "")
            normalized.append({
                **item,
                "question_id": question_id,
                "answer": "" if answer is None else str(answer),
            })
        return normalized


# ── Auth Models ──

class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=72)
    name: str = Field(default="", max_length=50)
    invite_code: str = Field(default="", max_length=512)


class LoginRequest(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    # Preserve the generic invalid-credentials response for legacy passwords
    # beyond bcrypt's limit while still bounding hostile request bodies.
    password: str = Field(min_length=1, max_length=1024)


class UpdateProfileRequest(BaseModel):
    name: str | None = Field(default=None, max_length=50)
    email: str | None = Field(default=None, max_length=320)
    # Only required when the email actually changes. Kept optional so existing
    # name-only profile updates remain backward compatible.
    current_password: str | None = Field(default=None, min_length=1, max_length=1024)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=1, max_length=72)


# ── Algorithm Solver Models ──

class AlgorithmSolveRequest(BaseModel):
    problem_text: str = Field(min_length=1, max_length=200_000)
    language: str = Field(default="python", min_length=1, max_length=64)
    source_url: str = Field(default="", max_length=2048)

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("source_url must use http or https with a valid host")
        return value


class AlgorithmChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=100_000)


class AlgorithmSaveRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=500)
    difficulty: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)
    note: str = Field(default="", max_length=1_000_000)


# ── AI Config Models ──

# ── Multi-Channel Config Models ──

class LLMChannelConfig(BaseModel):
    capabilities: list[Literal["text", "tools", "vision", "json_schema"]] | None = None
    id: str = ""
    name: str = "Default"
    # Empty values are allowed for disabled channels so the settings UI can
    # keep an incomplete draft without making it runtime-active.
    api_base: str = ""
    keys: list[str] = Field(default_factory=list)
    model: str = ""
    temperature: float | None = Field(default=None, ge=0, le=2)
    reasoning_effort: str = ""
    max_output_tokens: int = Field(default=DEFAULT_MAX_OUTPUT_TOKENS, gt=0, validation_alias=AliasChoices("max_output_tokens", "max_tokens"))
    provider_max_tokens: int | None = Field(default=None, gt=0)
    context_window: int = Field(default=DEFAULT_CONTEXT_WINDOW, gt=0)
    priority: int = 1
    enabled: bool = True
    proxy: str = ""

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_capacity(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            if "provider_max_tokens" not in value and "max_tokens" in value:
                from backend.model_limits import legacy_provider_limit
                value["provider_max_tokens"] = legacy_provider_limit(value)
            if not value.get("context_window"):
                value.pop("context_window", None)
            if not value.get("max_output_tokens") and not value.get("max_tokens"):
                value.pop("max_output_tokens", None)
                value.pop("max_tokens", None)
        return value

    @model_validator(mode="after")
    def validate_capacity(self):
        from backend.model_limits import ModelLimits
        limits = ModelLimits(self.context_window, self.max_output_tokens)
        limits.input_budget()
        if self.provider_max_tokens is not None:
            limits.input_budget(self.provider_max_tokens)
        return self

class EmbeddingChannelConfig(BaseModel):
    id: str = ""
    name: str = "Default"
    backend: str = "api"
    api_base: str = ""
    keys: list[str] = Field(default_factory=list)
    api_model: str = ""
    vector_space: str = Field(default="", max_length=128)
    expected_dimensions: int | None = Field(default=None, gt=0)
    local_model: str = ""
    local_path: str = ""
    priority: int = 1
    enabled: bool = True
    proxy: str = ""

    @model_validator(mode="after")
    def validate_mirror(self):
        self.vector_space = self.vector_space.strip()
        if self.enabled and self.vector_space and (self.backend.strip().lower() != "api" or self.expected_dimensions is None):
            raise ValueError("镜像向量空间仅用于 API 渠道，且必须声明预期维度")
        return self

class RerankerChannelConfig(BaseModel):
    id: str = ""
    name: str = "Default"
    api_base: str = ""
    keys: list[str] = Field(default_factory=list)
    api_model: str = ""
    priority: int = 1
    enabled: bool = True
    proxy: str = ""

class TestChannelRequest(BaseModel):
    section: str
    channel: dict


# ── Runtime tuning (context budget + retrieval) ──
# All fields optional: a None / omitted field means "revert to default" on save.
# The backend resolver (ai_config.get_retrieval_setting) owns the
# defaults + clamping; this model only validates shape for the PUT endpoint.
class RetrievalTuning(BaseModel):
    preset: str = "balanced"  # fast | balanced | thorough | custom (UI hint only)
    per_query_top_k: int | None = None
    sparse_top_k: int | None = None
    final_top_n: int | None = None
    embed_concurrency: int | None = None
    dedup_threshold: float | None = None
    end_to_end_timeout: int | None = None
    per_query_timeout: int | None = None
    reranker_read_timeout: int | None = None

class TuningConfig(BaseModel):
    retrieval: RetrievalTuning = Field(default_factory=RetrievalTuning)
