from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.schemas.common import ORMModel


class OrgOut(ORMModel):
    id: uuid.UUID
    name: str
    slug: str
    plan: str
    created_at: datetime


class OrgWithRole(BaseModel):
    org: OrgOut
    role: str
    member_count: int = 0
    project_count: int = 0


class OrgCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)


class OrgUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=120)


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str
    role: str
    joined_at: datetime


class MemberUpdate(BaseModel):
    role: str


class AuditOut(ORMModel):
    id: uuid.UUID
    action: str
    resource_type: str | None
    resource_id: str | None
    ip_address: str | None
    meta: dict
    user_id: uuid.UUID | None
    created_at: datetime


class IngestKeyOut(ORMModel):
    id: uuid.UUID
    name: str
    key_prefix: str
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class IngestKeyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)


class IngestKeyCreated(BaseModel):
    key: IngestKeyOut
    secret: str
