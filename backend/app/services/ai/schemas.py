from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

_LITERAL_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


class AiRootCause(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=200)
    confidence: float = Field(ge=0, le=1)
    explanation: str = Field(min_length=10, max_length=1200)
    evidence_ids: list[str] = Field(min_length=1, max_length=8)
    affected_checks: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("title", "explanation")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class AiRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=180)
    priority: Literal["low", "medium", "high"]
    effort: Literal["low", "medium", "high"]
    detail: str = Field(min_length=10, max_length=1500)
    related_check: str | None = Field(default=None, max_length=40)

    @field_validator("title", "detail")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class AiReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=20, max_length=1500)
    risk_level: Literal["low", "medium", "high", "critical"]
    root_causes: list[AiRootCause] = Field(default_factory=list, max_length=5)
    recommendations: list[AiRecommendation] = Field(default_factory=list, max_length=8)

    @field_validator("summary")
    @classmethod
    def _strip_summary(cls, value: str) -> str:
        return value.strip()


class AiOutputError(ValueError):
    def __init__(self, message: str, *, code: str = "invalid_output"):
        super().__init__(message)
        self.message = message
        self.code = code


def parse_ai_report(
    text: str,
    *,
    allowed_evidence_ids: set[str],
    allowed_check_keys: set[str],
) -> AiReport:
    candidate = text.strip()
    fenced = _LITERAL_RE.match(candidate)
    if fenced:
        candidate = fenced.group(1).strip()
    try:
        raw = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise AiOutputError("AI response was not valid JSON", code="invalid_json") from exc
    if not isinstance(raw, dict):
        raise AiOutputError("AI response must be a JSON object")

    try:
        report = AiReport.model_validate(raw)
    except ValidationError as exc:
        raise AiOutputError("AI response did not match the required schema") from exc

    for cause in report.root_causes:
        unknown = [item for item in cause.evidence_ids if item not in allowed_evidence_ids]
        if unknown:
            raise AiOutputError(
                "AI response referenced unknown evidence IDs", code="unknown_evidence"
            )
        bad_checks = [key for key in cause.affected_checks if key not in allowed_check_keys]
        if bad_checks:
            raise AiOutputError(
                "AI response referenced unknown checks", code="unknown_check"
            )
    for recommendation in report.recommendations:
        if (
            recommendation.related_check
            and recommendation.related_check not in allowed_check_keys
        ):
            raise AiOutputError("AI response referenced an unknown check")
    return report
