from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    OrgContext,
    admin_roles,
    client_ip,
    get_current_user,
    get_org_context,
    require_roles,
)
from app.core.errors import BadRequest, Conflict, NotFound
from app.core.security import generate_ingest_key, hash_token, utcnow
from app.db.models import AuditLog, IngestKey, Membership, Organization, Project, User
from app.db.session import get_session
from app.schemas.common import Message
from app.schemas.org import (
    AuditOut,
    IngestKeyCreate,
    IngestKeyCreated,
    IngestKeyOut,
    MemberOut,
    MemberUpdate,
    OrgCreate,
    OrgOut,
    OrgUpdate,
    OrgWithRole,
)
from app.services.audit import record_audit
from app.services.slugs import unique_org_slug

router = APIRouter(prefix="/orgs", tags=["organizations"])


async def _counts(session: AsyncSession, org_ids: list[uuid.UUID]) -> tuple[dict, dict]:
    members: dict[uuid.UUID, int] = {}
    projects: dict[uuid.UUID, int] = {}
    if not org_ids:
        return members, projects
    rows = await session.execute(
        select(Membership.org_id, func.count(Membership.id))
        .where(Membership.org_id.in_(org_ids))
        .group_by(Membership.org_id)
    )
    members = {org_id: count for org_id, count in rows.all()}
    rows = await session.execute(
        select(Project.org_id, func.count(Project.id))
        .where(Project.org_id.in_(org_ids))
        .group_by(Project.org_id)
    )
    projects = {org_id: count for org_id, count in rows.all()}
    return members, projects


@router.get("", response_model=list[OrgWithRole])
async def list_orgs(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[OrgWithRole]:
    rows = await session.execute(
        select(Membership, Organization)
        .join(Organization, Membership.org_id == Organization.id)
        .where(Membership.user_id == user.id)
        .order_by(Organization.name)
    )
    pairs = rows.all()
    member_counts, project_counts = await _counts(session, [org.id for _, org in pairs])
    return [
        OrgWithRole(
            org=OrgOut.model_validate(org),
            role=membership.role,
            member_count=member_counts.get(org.id, 0),
            project_count=project_counts.get(org.id, 0),
        )
        for membership, org in pairs
    ]


@router.post("", response_model=OrgWithRole, status_code=201)
async def create_org(
    payload: OrgCreate,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> OrgWithRole:
    name = payload.name.strip()
    org = Organization(name=name, slug=await unique_org_slug(session, name))
    session.add(org)
    await session.flush()
    session.add(Membership(user_id=user.id, org_id=org.id, role="owner"))
    await record_audit(
        session,
        action="org.created",
        org_id=org.id,
        user_id=user.id,
        resource_type="organization",
        resource_id=org.id,
        ip_address=client_ip(request),
    )
    await session.commit()
    return OrgWithRole(
        org=OrgOut.model_validate(org), role="owner", member_count=1, project_count=0
    )


@router.get("/{org_id}", response_model=OrgWithRole)
async def get_org(
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> OrgWithRole:
    member_counts, project_counts = await _counts(session, [ctx.org.id])
    return OrgWithRole(
        org=OrgOut.model_validate(ctx.org),
        role=ctx.role,
        member_count=member_counts.get(ctx.org.id, 0),
        project_count=project_counts.get(ctx.org.id, 0),
    )


@router.patch("/{org_id}", response_model=OrgWithRole)
async def update_org(
    payload: OrgUpdate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> OrgWithRole:
    ctx.org.name = payload.name.strip()
    await record_audit(
        session,
        action="org.updated",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="organization",
        resource_id=ctx.org.id,
        ip_address=client_ip(request),
    )
    await session.commit()
    member_counts, project_counts = await _counts(session, [ctx.org.id])
    return OrgWithRole(
        org=OrgOut.model_validate(ctx.org),
        role=ctx.role,
        member_count=member_counts.get(ctx.org.id, 0),
        project_count=project_counts.get(ctx.org.id, 0),
    )


@router.get("/{org_id}/members", response_model=list[MemberOut])
async def list_members(
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[MemberOut]:
    rows = await session.execute(
        select(Membership, User)
        .join(User, Membership.user_id == User.id)
        .where(Membership.org_id == ctx.org.id)
        .order_by(User.full_name)
    )
    return [
        MemberOut(
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            role=membership.role,
            joined_at=membership.created_at,
        )
        for membership, user in rows.all()
    ]


@router.patch("/{org_id}/members/{user_id}", response_model=MemberOut)
async def update_member(
    user_id: uuid.UUID,
    payload: MemberUpdate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> MemberOut:
    if payload.role not in {"owner", "admin", "member", "viewer"}:
        raise BadRequest("Invalid role")
    if payload.role == "owner" and ctx.role != "owner":
        raise BadRequest("Only an owner can transfer ownership")

    membership = await session.scalar(
        select(Membership).where(
            Membership.org_id == ctx.org.id, Membership.user_id == user_id
        )
    )
    if membership is None:
        raise NotFound("Member not found")
    if membership.role == "owner" and payload.role != "owner":
        owners = await session.scalar(
            select(func.count(Membership.id)).where(
                Membership.org_id == ctx.org.id, Membership.role == "owner"
            )
        )
        if owners and owners <= 1:
            raise Conflict("The organization must keep at least one owner")
    if membership.role == "owner" and ctx.role != "owner":
        raise BadRequest("Only an owner can change another owner")

    membership.role = payload.role
    await record_audit(
        session,
        action="org.member_role_changed",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="membership",
        resource_id=membership.id,
        ip_address=client_ip(request),
        meta={"target_user_id": str(user_id), "role": payload.role},
    )
    user = await session.get(User, user_id)
    assert user is not None
    await session.commit()
    return MemberOut(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=membership.role,
        joined_at=membership.created_at,
    )


@router.delete("/{org_id}/members/{user_id}", response_model=Message)
async def remove_member(
    user_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> Message:
    membership = await session.scalar(
        select(Membership).where(
            Membership.org_id == ctx.org.id, Membership.user_id == user_id
        )
    )
    if membership is None:
        raise NotFound("Member not found")
    if membership.role == "owner":
        owners = await session.scalar(
            select(func.count(Membership.id)).where(
                Membership.org_id == ctx.org.id, Membership.role == "owner"
            )
        )
        if owners and owners <= 1:
            raise Conflict("The organization must keep at least one owner")
        if ctx.role != "owner":
            raise BadRequest("Only an owner can remove another owner")
    if user_id == ctx.user.id:
        raise BadRequest("You cannot remove yourself")
    await session.delete(membership)
    await record_audit(
        session,
        action="org.member_removed",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="membership",
        resource_id=membership.id,
        ip_address=client_ip(request),
        meta={"target_user_id": str(user_id)},
    )
    await session.commit()
    return Message(message="Member removed")


@router.get("/{org_id}/audit", response_model=list[AuditOut])
async def list_audit(
    limit: int = Query(default=50, ge=1, le=200),
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> list[AuditOut]:
    rows = await session.scalars(
        select(AuditLog)
        .where(AuditLog.org_id == ctx.org.id)
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
    )
    return [AuditOut.model_validate(row) for row in rows]


@router.get("/{org_id}/ingest-keys", response_model=list[IngestKeyOut])
async def list_ingest_keys(
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> list[IngestKeyOut]:
    rows = await session.scalars(
        select(IngestKey)
        .where(IngestKey.org_id == ctx.org.id)
        .order_by(IngestKey.created_at.desc())
    )
    return [IngestKeyOut.model_validate(row) for row in rows]


@router.post("/{org_id}/ingest-keys", response_model=IngestKeyCreated, status_code=201)
async def create_ingest_key(
    payload: IngestKeyCreate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> IngestKeyCreated:
    secret = generate_ingest_key()
    key = IngestKey(
        org_id=ctx.org.id,
        name=payload.name.strip(),
        key_hash=hash_token(secret),
        key_prefix=secret[:18],
        created_by=ctx.user.id,
    )
    session.add(key)
    await record_audit(
        session,
        action="ingest_key.created",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="ingest_key",
        resource_id=key.id,
        ip_address=client_ip(request),
        meta={"name": key.name},
    )
    await session.commit()
    return IngestKeyCreated(key=IngestKeyOut.model_validate(key), secret=secret)


@router.delete("/{org_id}/ingest-keys/{key_id}", response_model=Message)
async def revoke_ingest_key(
    key_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> Message:
    key = await session.scalar(
        select(IngestKey).where(IngestKey.id == key_id, IngestKey.org_id == ctx.org.id)
    )
    if key is None:
        raise NotFound("Ingest key not found")
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        await record_audit(
            session,
            action="ingest_key.revoked",
            org_id=ctx.org.id,
            user_id=ctx.user.id,
            resource_type="ingest_key",
            resource_id=key.id,
            ip_address=client_ip(request),
        )
        await session.commit()
    return Message(message="Ingest key revoked")
