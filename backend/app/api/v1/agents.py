from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    OrgContext,
    admin_roles,
    client_ip,
    get_org_context,
    require_roles,
    writer_roles,
)
from app.core.errors import NotFound, Unprocessable
from app.core.security import generate_agent_token, hash_token, utcnow
from app.db.models import Agent, Project, ServerSample
from app.db.session import get_session
from app.schemas.agent import AgentCreate, AgentOut, AgentProvisionOut, ServerSampleOut
from app.services.audit import record_audit

router = APIRouter(prefix="/orgs/{org_id}", tags=["agents"])

AGENT_STATUSES = {"active", "stale", "never_seen", "revoked"}


def agent_status(agent: Agent, *, now: datetime | None = None) -> tuple[str, int | None]:
    if agent.revoked_at is not None:
        return "revoked", None
    if agent.last_seen_at is None:
        return "never_seen", None
    current = now or utcnow()
    age = max(0, int((current - agent.last_seen_at).total_seconds()))
    threshold = max(agent.report_interval_seconds * 3, 90)
    return ("active" if age <= threshold else "stale"), age


def agent_out(agent: Agent) -> AgentOut:
    status, age = agent_status(agent)
    return AgentOut(
        id=agent.id,
        org_id=agent.org_id,
        project_id=agent.project_id,
        name=agent.name,
        token_prefix=agent.token_prefix,
        hostname=agent.hostname,
        platform=agent.platform,
        agent_version=agent.agent_version,
        report_interval_seconds=agent.report_interval_seconds,
        last_seen_at=agent.last_seen_at,
        revoked_at=agent.revoked_at,
        status=status,
        last_seen_age_seconds=age,
        created_at=agent.created_at,
        updated_at=agent.updated_at,
    )


async def _agent_or_404(
    session: AsyncSession, org_id: uuid.UUID, agent_id: uuid.UUID
) -> Agent:
    agent = await session.scalar(
        select(Agent).where(Agent.id == agent_id, Agent.org_id == org_id)
    )
    if agent is None:
        raise NotFound("Agent not found")
    return agent


@router.get("/agents", response_model=list[AgentOut])
async def list_agents(
    project_id: uuid.UUID | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[AgentOut]:
    if status is not None and status not in AGENT_STATUSES:
        raise Unprocessable("Unknown agent status filter.")
    statement = select(Agent).where(Agent.org_id == ctx.org.id)
    if project_id is not None:
        statement = statement.where(Agent.project_id == project_id)
    rows = list(
        await session.scalars(
            statement.order_by(Agent.created_at.desc()).offset(offset).limit(limit)
        )
    )
    output = [agent_out(row) for row in rows]
    if status is not None:
        output = [item for item in output if item.status == status]
    return output


@router.post(
    "/projects/{project_id}/agents", response_model=AgentProvisionOut, status_code=201
)
async def create_agent(
    project_id: uuid.UUID,
    payload: AgentCreate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> AgentProvisionOut:
    project = await session.scalar(
        select(Project).where(Project.id == project_id, Project.org_id == ctx.org.id)
    )
    if project is None:
        raise NotFound("Project not found")

    token = generate_agent_token()
    agent = Agent(
        org_id=ctx.org.id,
        project_id=project.id,
        name=payload.name,
        token_hash=hash_token(token),
        token_prefix=token[:20],
        report_interval_seconds=payload.report_interval_seconds,
        created_by=ctx.user.id,
    )
    session.add(agent)
    await session.flush()
    await record_audit(
        session,
        action="agent.created",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="agent",
        resource_id=agent.id,
        ip_address=client_ip(request),
        meta={"project_id": str(project.id), "name": agent.name},
    )
    await session.commit()
    base = agent_out(agent)
    return AgentProvisionOut(**base.model_dump(), token=token)


@router.get("/agents/{agent_id}", response_model=AgentOut)
async def get_agent(
    agent_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> AgentOut:
    agent = await _agent_or_404(session, ctx.org.id, agent_id)
    return agent_out(agent)


@router.post("/agents/{agent_id}/revoke", response_model=AgentOut)
async def revoke_agent(
    agent_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> AgentOut:
    agent = await _agent_or_404(session, ctx.org.id, agent_id)
    if agent.revoked_at is None:
        agent.revoked_at = utcnow()
        await record_audit(
            session,
            action="agent.revoked",
            org_id=ctx.org.id,
            user_id=ctx.user.id,
            resource_type="agent",
            resource_id=agent.id,
            ip_address=client_ip(request),
        )
        await session.commit()
    return agent_out(agent)


@router.get("/agents/{agent_id}/samples", response_model=list[ServerSampleOut])
async def list_agent_samples(
    agent_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[ServerSampleOut]:
    agent = await _agent_or_404(session, ctx.org.id, agent_id)
    rows = await session.scalars(
        select(ServerSample)
        .where(ServerSample.agent_id == agent.id)
        .order_by(ServerSample.collected_at.desc())
        .offset(offset)
        .limit(limit)
    )
    return [ServerSampleOut.model_validate(row) for row in rows]
