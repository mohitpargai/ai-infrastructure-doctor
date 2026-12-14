from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field

from app.schemas.common import ORMModel
from app.schemas.llm import AiAnalysisOut


class DiagnosticRunOut(ORMModel):
    id: uuid.UUID
    org_id: uuid.UUID
    target_id: uuid.UUID
    status: str
    trigger: str
    triggered_by: uuid.UUID | None = None
    score: int | None = None
    grade: str | None = None
    summary: str | None = None
    root_causes: list[dict[str, Any]] = Field(default_factory=list)
    ai_status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    error: str | None = None
    created_at: datetime


class DiagnosticCheckOut(ORMModel):
    check_key: str
    title: str
    category: str
    status: str
    score: int
    weight: int
    summary: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    duration_ms: int = 0


class DiagnosticFindingOut(ORMModel):
    id: uuid.UUID
    check_key: str | None = None
    severity: str
    category: str
    title: str
    description: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    recommendation: str | None = None


class DiagnosticRunDetail(DiagnosticRunOut):
    checks: list[DiagnosticCheckOut] = Field(default_factory=list)
    findings: list[DiagnosticFindingOut] = Field(default_factory=list)
    ai_analysis: AiAnalysisOut | None = None
