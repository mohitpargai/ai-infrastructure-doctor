from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import ORMModel


class AgentCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    report_interval_seconds: int = Field(default=30, ge=5, le=3600)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Name is too short")
        return value


class AgentOut(ORMModel):
    id: uuid.UUID
    org_id: uuid.UUID
    project_id: uuid.UUID
    name: str
    token_prefix: str
    hostname: str | None
    platform: str | None
    agent_version: str | None
    report_interval_seconds: int
    last_seen_at: datetime | None
    revoked_at: datetime | None
    status: str
    last_seen_age_seconds: int | None
    created_at: datetime
    updated_at: datetime


class AgentProvisionOut(AgentOut):
    token: str


class ServerSampleIngest(BaseModel):
    hostname: str | None = Field(default=None, max_length=120)
    cpu_percent: float = Field(ge=0, le=100)
    memory_percent: float = Field(ge=0, le=100)
    disk_percent: float = Field(ge=0, le=100)
    load_1: float | None = Field(default=None, ge=0, le=1_000_000)
    load_5: float | None = Field(default=None, ge=0, le=1_000_000)
    load_15: float | None = Field(default=None, ge=0, le=1_000_000)
    uptime_seconds: int | None = Field(default=None, ge=0)
    process_count: int | None = Field(default=None, ge=0, le=10_000_000)
    agent_version: str | None = Field(default=None, max_length=24)
    platform: str | None = Field(default=None, max_length=80)
    collected_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("hostname", "agent_version", "platform")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("metadata")
    @classmethod
    def _bounded_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value, default=str)) > 4000:
            raise ValueError("metadata is too large (max 4000 JSON characters)")
        return value

    @field_validator("collected_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class ServerSampleOut(ORMModel):
    id: uuid.UUID
    org_id: uuid.UUID
    agent_id: uuid.UUID
    hostname: str
    cpu_percent: float
    memory_percent: float
    disk_percent: float
    load_1: float | None
    load_5: float | None
    load_15: float | None
    uptime_seconds: int | None
    process_count: int | None
    meta: dict[str, Any]
    collected_at: datetime
    created_at: datetime


class ServerIngestResult(BaseModel):
    accepted: bool
    duplicate: bool = False
    sample_id: uuid.UUID | None = None
    server_time: datetime
    next_report_in_seconds: int
