from __future__ import annotations

import re
import secrets
import unicodedata
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Organization, Project

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(value: str, *, max_length: int = 60) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    slug = _SLUG_RE.sub("-", normalized.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[:max_length].strip("-")
    return slug or "workspace"


async def unique_org_slug(session: AsyncSession, name: str) -> str:
    base = slugify(name)
    candidate = base
    for _ in range(20):
        exists = await session.scalar(select(Organization.id).where(Organization.slug == candidate))
        if not exists:
            return candidate
        candidate = f"{base[:50]}-{secrets.token_hex(2)}"
    return f"{base[:40]}-{uuid.uuid4().hex[:8]}"


async def unique_project_slug(session: AsyncSession, org_id: uuid.UUID, name: str) -> str:
    base = slugify(name)
    candidate = base
    for _ in range(20):
        exists = await session.scalar(
            select(Project.id).where(Project.org_id == org_id, Project.slug == candidate)
        )
        if not exists:
            return candidate
        candidate = f"{base[:50]}-{secrets.token_hex(2)}"
    return f"{base[:40]}-{uuid.uuid4().hex[:8]}"
