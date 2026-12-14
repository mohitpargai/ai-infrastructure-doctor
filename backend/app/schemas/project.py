from __future__ import annotations

import uuid
from datetime import datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import ORMModel


class ProjectCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=1000)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Name is too short")
        return value


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=1000)


class ProjectOut(ORMModel):
    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    slug: str
    description: str | None
    created_at: datetime
    target_count: int = 0


class TargetCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    url: str = Field(min_length=4, max_length=2048)
    authorized: bool = False

    @field_validator("url")
    @classmethod
    def check_basic_url(cls, value: str) -> str:
        value = value.strip()
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Enter a full http:// or https:// URL")
        return value


class TargetUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    authorized: bool | None = None
    enabled: bool | None = None
    check_config: dict | None = None


class TargetOut(ORMModel):
    id: uuid.UUID
    org_id: uuid.UUID
    project_id: uuid.UUID
    name: str
    url: str
    host: str
    authorized: bool
    authorized_at: datetime | None
    enabled: bool
    created_at: datetime
    last_score: int | None = None
    last_run_at: datetime | None = None
    last_run_status: str | None = None
    monitor_status: str | None = None
