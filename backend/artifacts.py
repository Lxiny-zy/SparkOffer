"""Validated model artifacts at the persistence and side-effect boundaries.

Unknown descriptive fields are retained for prompt evolution; identifiers,
numbers and collection shapes are validated rather than silently defaulted.
"""
from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator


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
    expression_gaps: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    capability_gaps: list[str] = Field(default_factory=list)
    hard_requirements: list[dict[str, str]] = Field(default_factory=list)
    recommended_stories: list[dict[str, str]] = Field(default_factory=list)

    @field_validator("fit_assessment", mode="before")
    @classmethod
    def _coerce_fit_assessment(cls, value):
        if value is None:
            return ""
        return value

    @field_validator(
        "matching_evidence",
        "risk_gaps",
        "expression_gaps",
        "evidence_gaps",
        "capability_gaps",
        mode="before",
    )
    @classmethod
    def _coerce_optional_gap_list(cls, value):
        if value is None:
            return []
        if isinstance(value, str):
            cleaned = value.strip()
            return [cleaned] if cleaned else []
        if not isinstance(value, (list, tuple)):
            return []
        items: list[str] = []
        for item in value:
            if item is None or isinstance(item, bool):
                continue
            if isinstance(item, str):
                cleaned = item.strip()
            elif isinstance(item, dict):
                raw = next(
                    (
                        item.get(key)
                        for key in ("gap", "text", "description", "point", "detail", "item")
                        if item.get(key) is not None and not isinstance(item.get(key), bool)
                    ),
                    None,
                )
                cleaned = str(raw).strip() if raw is not None else ""
            else:
                cleaned = str(item).strip()
            if cleaned:
                items.append(cleaned)
        return items

    @field_validator("hard_requirements", mode="before")
    @classmethod
    def _coerce_hard_requirements(cls, value):
        if value is None:
            return []
        if isinstance(value, str):
            cleaned = value.strip()
            return [{"requirement": cleaned, "status": "unconfirmed", "evidence": ""}] if cleaned else []
        if isinstance(value, dict):
            raw_items = [value]
        elif isinstance(value, (list, tuple)):
            raw_items = list(value)
        else:
            return []
        items: list[dict[str, str]] = []
        for item in raw_items:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned:
                    items.append({"requirement": cleaned, "status": "unconfirmed", "evidence": ""})
                continue
            if not isinstance(item, dict):
                continue
            entry: dict[str, str] = {}
            for key, raw_val in item.items():
                if not isinstance(key, str) or not key.strip():
                    continue
                norm_key = key.strip()
                if raw_val is None:
                    entry[norm_key] = ""
                elif isinstance(raw_val, str):
                    entry[norm_key] = raw_val.strip()
                elif isinstance(raw_val, (list, tuple)):
                    entry[norm_key] = ", ".join(
                        str(elem).strip() for elem in raw_val if elem is not None and str(elem).strip()
                    )
                else:
                    entry[norm_key] = str(raw_val).strip()
            requirement = (
                entry.get("requirement")
                or entry.get("name")
                or entry.get("item")
                or entry.get("text")
                or ""
            ).strip()
            if not requirement:
                continue
            entry["requirement"] = requirement
            entry["status"] = entry.get("status", "").strip() or "unconfirmed"
            entry["evidence"] = entry.get("evidence", "").strip()
            items.append(entry)
        return items

    @field_validator("recommended_stories", mode="before")
    @classmethod
    def _coerce_recommended_stories(cls, value):
        if value is None or not isinstance(value, (list, tuple)):
            return []
        items: list[dict[str, str]] = []
        for item in value:
            if not isinstance(item, dict):
                continue
            story: dict[str, str] = {}
            for key, raw_val in item.items():
                if not isinstance(key, str) or not key.strip():
                    continue
                norm_key = key.strip()
                if raw_val is None:
                    story[norm_key] = ""
                elif isinstance(raw_val, str):
                    story[norm_key] = raw_val.strip()
                else:
                    story[norm_key] = str(raw_val).strip()
            if story:
                items.append(story)
        return items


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
