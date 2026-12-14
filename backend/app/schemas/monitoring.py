from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import ORMModel

MonitorStatus = Literal["unknown", "up", "degraded", "down", "paused"]


def _validate_status_codes(value: list[int]) -> list[int]:
    if not value:
        raise ValueError("expected_status_codes must contain at least one status code")
    if len(value) > 10:
        raise ValueError("expected_status_codes accepts at most 10 status codes")
    cleaned: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError("expected_status_codes must contain integers")
        if not 100 <= item <= 599:
            raise ValueError("expected_status_codes entries must be valid HTTP status codes")
        if item not in cleaned:
            cleaned.append(item)
    return cleaned


class MonitorCreate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    interval_seconds: int = Field(default=300, ge=10, le=86_400)
    timeout_seconds: int = Field(default=10, ge=1, le=60)
    expected_status_codes: list[int] = Field(default_factory=lambda: [200])
    latency_threshold_ms: int = Field(default=1500, ge=50, le=60_000)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Name is too short")
        return value

    @field_validator("expected_status_codes")
    @classmethod
    def _codes(cls, value: list[int]) -> list[int]:
        return _validate_status_codes(value)


class MonitorUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    interval_seconds: int | None = Field(default=None, ge=10, le=86_400)
    timeout_seconds: int | None = Field(default=None, ge=1, le=60)
    expected_status_codes: list[int] | None = None
    latency_threshold_ms: int | None = Field(default=None, ge=50, le=60_000)
    enabled: bool | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Name is too short")
        return value

    @field_validator("expected_status_codes")
    @classmethod
    def _codes(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        return _validate_status_codes(value)


class MonitorOut(ORMModel):
    id: uuid.UUID
    org_id: uuid.UUID
    project_id: uuid.UUID
    target_id: uuid.UUID
    name: str
    interval_seconds: int
    timeout_seconds: int
    expected_status_codes: list[int]
    latency_threshold_ms: int
    enabled: bool
    status: str
    consecutive_failures: int
    last_checked_at: datetime | None
    next_check_at: datetime
    last_status_code: int | None
    last_latency_ms: int | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class MonitorCheckOut(ORMModel):
    id: uuid.UUID
    monitor_id: uuid.UUID
    status: str
    status_code: int | None
    latency_ms: int | None
    error: str | None
    detail: dict
    checked_at: datetime


class IncidentOut(ORMModel):
    id: uuid.UUID
    monitor_id: uuid.UUID
    status: str
    severity: str
    reason: str
    opened_at: datetime
    resolved_at: datetime | None
