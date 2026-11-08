"""Validated model artifacts at the persistence and side-effect boundaries.

Unknown descriptive fields are retained for prompt evolution; identifiers,
numbers and collection shapes are validated rather than silently defaulted.
"""
from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator


def finite_number(value):
    if isinstance(value, bool):
        raise ValueError("boolean is not a score")
    if not isinstance(value, (str, int, float)):
        raise ValueError("expected a number")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("number must be finite")
    return value


def integer(value):
    number = finite_number(value)
    if not number.is_integer():
        raise ValueError("expected an integer")
    return int(number)


ScoreValue = Annotated[float, BeforeValidator(finite_number), Field(ge=0, le=10)]
Difficulty = Annotated[int, BeforeValidator(integer), Field(ge=1, le=5)]
Index = Annotated[int, BeforeValidator(integer), Field(ge=0)]
Text = Annotated[str, Field(min_length=1, max_length=100_000)]


class Artifact(BaseModel):
    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)


class QuestionArtifact(Artifact):
    id: int | str
    question: Text
    difficulty: Difficulty = 3
    focus_area: str = ""
    category: str = ""
    intent: str = ""

    @model_validator(mode="before")
    @classmethod
    def valid_id(cls, data):
        if isinstance(data, dict) and (isinstance(data.get("id"), bool) or not str(data.get("id", "")).strip()):
            raise ValueError("question id is required")
        return data


class QuestionBatch(Artifact):
    questions: list[QuestionArtifact] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({str(question.id) for question in self.questions}) != len(self.questions):
            raise ValueError("duplicate question id")
        return self


def validate_questions(questions: object, *, minimum=1, maximum=100) -> list[dict]:
    batch = QuestionBatch.model_validate({"questions": questions})
    if not minimum <= len(batch.questions) <= maximum:
        raise ValueError("question count outside the requested range")
    return [question.model_dump(exclude_unset=True) for question in batch.questions]


class ScoreArtifact(Artifact):
    question_id: int | str
    score: ScoreValue | None
    difficulty: Difficulty = 3
    assessment: str = ""
    improvement: str = ""
    weak_point: str | None = ""


class OverallArtifact(Artifact):
    avg_score: ScoreValue | None = None
    summary: str = ""
    new_weak_points: list[dict | str] = Field(default_factory=list)
    new_strong_points: list[dict | str] = Field(default_factory=list)
    dimension_scores: dict[str, ScoreValue] = Field(default_factory=dict)


class EvaluationResult(Artifact):
    scores: list[ScoreArtifact]
    overall: OverallArtifact

    @model_validator(mode="after")
    def unique_questions(self):
        if len({str(score.question_id) for score in self.scores}) != len(self.scores):
            raise ValueError("duplicate evaluation question")
        return self


class FocusArea(Artifact):
    area: Text
    priority: Literal["high", "medium", "low"] = "medium"
    reason: str = ""


class QuestionGroup(Artifact):
    title: Text
    reason: str = ""
    sample_questions: list[str] = Field(default_factory=list)


class ResumeAlignment(Artifact):
    fit_assessment: str = ""
    matching_evidence: list[str] = Field(default_factory=list)
    risk_gaps: list[str] = Field(default_factory=list)
    recommended_stories: list[dict[str, str]] = Field(default_factory=list)


class JobPreview(Artifact):
    company: str = ""
    position: str = ""
    role_summary: Text
    focus_areas: list[FocusArea] = Field(min_length=1)
    likely_question_groups: list[QuestionGroup] = Field(default_factory=list)
    resume_alignment: ResumeAlignment = Field(default_factory=ResumeAlignment)
    prep_priorities: list[str] = Field(default_factory=list)
    question_blueprint: list[dict] = Field(default_factory=list)


class MemoryOperation(Artifact):
    action: Literal["ADD", "UPDATE", "NOOP"]
    point: str | None = None
    topic: str | None = None
    index: Index | None = None
    new_point: str | None = None

    @model_validator(mode="after")
    def required_fields(self):
        if self.action == "ADD" and not self.point:
            raise ValueError("ADD requires a nonempty point")
        if self.action == "UPDATE" and self.index is None:
            raise ValueError("UPDATE requires an index")
        return self


class Improvement(Artifact):
    weak_index: Index


class MemoryOperations(Artifact):
    weak_point_ops: list[MemoryOperation] = Field(default_factory=list)
    strong_point_ops: list[MemoryOperation] = Field(default_factory=list)
    improvements: list[Improvement] = Field(default_factory=list)
