from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    OrgContext,
    client_ip,
    get_org_context,
    require_roles,
    writer_roles,
)
from app.core.errors import NotFound
from app.db.models import Recommendation
from app.db.session import get_session
from app.schemas.llm import RecommendationOut, RecommendationUpdate
from app.services.audit import record_audit

router = APIRouter(prefix="/orgs/{org_id}/recommendations", tags=["recommendations"])


@router.get("", response_model=list[RecommendationOut])
async def list_recommendations(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[RecommendationOut]:
    statement = select(Recommendation).where(Recommendation.org_id == ctx.org.id)
    if status:
        statement = statement.where(Recommendation.status == status)
    rows = await session.scalars(
        statement.order_by(Recommendation.created_at.desc()).offset(offset).limit(limit)
    )
    return [RecommendationOut.model_validate(row) for row in rows]


@router.patch("/{recommendation_id}", response_model=RecommendationOut)
async def update_recommendation(
    recommendation_id: uuid.UUID,
    payload: RecommendationUpdate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> RecommendationOut:
    recommendation = await session.scalar(
        select(Recommendation).where(
            Recommendation.id == recommendation_id,
            Recommendation.org_id == ctx.org.id,
        )
    )
    if recommendation is None:
        raise NotFound("Recommendation not found")
    recommendation.status = payload.status
    await record_audit(
        session,
        action="recommendation.status_changed",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="recommendation",
        resource_id=recommendation.id,
        ip_address=client_ip(request),
        meta={"status": payload.status},
    )
    await session.commit()
    return RecommendationOut.model_validate(recommendation)
