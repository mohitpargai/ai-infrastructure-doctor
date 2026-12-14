from __future__ import annotations

import json
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import ORMModel


class ProviderCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    base_url: str = Field(min_length=8, max_length=500)
    api_key: str = Field(default="", max_length=500)
    default_model: str = Field(min_length=1, max_length=120)
    is_default: bool = False
    enabled: bool = True

    @field_validator("name", "base_url", "api_key", "default_model")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class ProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    base_url: str | None = Field(default=None, min_length=8, max_length=500)
    api_key: str | None = Field(default=None, max_length=500)
    default_model: str | None = Field(default=None, min_length=1, max_length=120)
    is_default: bool | None = None
    enabled: bool | None = None


class ProviderOut(ORMModel):
    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    kind: str
    base_url: str
    api_key_last4: str
    default_model: str
    is_default: bool
    enabled: bool
    last_checked_at: datetime | None
    last_check_status: str
    last_check_latency_ms: int | None
    last_check_error: str | None
    created_at: datetime


class ProviderHealthOut(BaseModel):
    status: str
    latency_ms: int
    error: str | None = None
    checked_at: datetime


class LlmRequestOut(ORMModel):
    id: uuid.UUID
    org_id: uuid.UUID
    provider_id: uuid.UUID | None
    provider_name: str
    model: str
    request_id: str
    status: str
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: Decimal | None
    error_code: str | None
    error_message: str | None
    endpoint: str
    source: str
    meta: dict[str, Any]
    created_at: datetime


class LlmIngestItem(BaseModel):
    request_id: str = Field(min_length=1, max_length=120)
    provider_name: str = Field(default="unknown", min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=120)
    status: Literal["success", "error", "timeout", "cancelled"]
    latency_ms: int = Field(default=0, ge=0, le=3_600_000)
    prompt_tokens: int = Field(default=0, ge=0, le=10_000_000)
    completion_tokens: int = Field(default=0, ge=0, le=10_000_000)
    total_tokens: int = Field(default=0, ge=0, le=20_000_000)
    cost_usd: Decimal | None = Field(default=None, ge=0, le=1_000_000)
    error_code: str | None = Field(default=None, max_length=80)
    error_message: str | None = Field(default=None, max_length=1000)
    endpoint: str = Field(default="/chat/completions", max_length=120)
    meta: dict[str, Any] = Field(default_factory=dict)

    @field_validator("meta")
    @classmethod
    def _bounded_meta(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value, default=str)) > 4000:
            raise ValueError("meta is too large (max 4000 JSON characters)")
        return value


class LlmIngestBatch(BaseModel):
    requests: list[LlmIngestItem] = Field(min_length=1, max_length=100)


class LlmIngestResult(BaseModel):
    accepted: int
    duplicates: int


class LlmAnalyticsGroup(BaseModel):
    provider_name: str
    model: str
    requests: int
    errors: int
    error_rate: float
    p50_latency_ms: int
    p95_latency_ms: int
    total_tokens: int
    cost_usd: float


class LlmAnalyticsBucket(BaseModel):
    bucket: datetime
    requests: int
    errors: int
    total_tokens: int
    cost_usd: float


class LlmAnalyticsOut(BaseModel):
    since: datetime
    window_hours: int
    requests: int
    errors: int
    error_rate: float
    p50_latency_ms: int
    p95_latency_ms: int
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    groups: list[LlmAnalyticsGroup]
    buckets: list[LlmAnalyticsBucket]


class RecommendationOut(ORMModel):
    id: uuid.UUID
    org_id: uuid.UUID
    run_id: uuid.UUID | None
    title: str
    detail: str
    priority: str
    category: str
    source: str
    status: str
    created_at: datetime
    updated_at: datetime


class RecommendationUpdate(BaseModel):
    status: Literal["open", "acknowledged", "done", "dismissed"]


class AiAnalysisOut(ORMModel):
    id: uuid.UUID
    run_id: uuid.UUID
    provider_name: str | None
    model: str | None
    status: str
    risk_level: str | None
    summary: str | None
    root_causes: list[dict[str, Any]]
    recommendations: list[dict[str, Any]]
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int | None
    error: str | None
    created_at: datetime
