from __future__ import annotations

import hashlib
import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    OrgContext,
    admin_roles,
    client_ip,
    get_org_context,
    require_roles,
    writer_roles,
)
from app.core.config import get_settings
from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.security import utcnow
from app.db.models import DiagnosticRun, Monitor, Project, Target
from app.db.session import get_session
from app.schemas.common import Message
from app.schemas.project import (
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    TargetCreate,
    TargetOut,
    TargetUpdate,
)
from app.services.audit import record_audit
from app.services.slugs import unique_project_slug
from app.services.ssrf import SSRFError, validate_url

router = APIRouter(prefix="/orgs/{org_id}", tags=["projects & targets"])


async def _project_or_404(
    session: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID
) -> Project:
    project = await session.scalar(
        select(Project).where(Project.id == project_id, Project.org_id == org_id)
    )
    if project is None:
        raise NotFound("Project not found")
    return project


async def _target_or_404(
    session: AsyncSession, org_id: uuid.UUID, target_id: uuid.UUID
) -> Target:
    target = await session.scalar(
        select(Target).where(Target.id == target_id, Target.org_id == org_id)
    )
    if target is None:
        raise NotFound("Target not found")
    return target


async def _enrich_targets(session: AsyncSession, targets: list[Target]) -> list[TargetOut]:
    if not targets:
        return []
    ids = [target.id for target in targets]
    latest_times = (
        select(
            DiagnosticRun.target_id,
            func.max(DiagnosticRun.created_at).label("latest_created"),
        )
        .where(DiagnosticRun.target_id.in_(ids))
        .group_by(DiagnosticRun.target_id)
        .subquery()
    )
    runs = await session.scalars(
        select(DiagnosticRun).join(
            latest_times,
            (DiagnosticRun.target_id == latest_times.c.target_id)
            & (DiagnosticRun.created_at == latest_times.c.latest_created),
        )
    )
    latest = {run.target_id: run for run in runs}
    monitors = await session.execute(
        select(Monitor.target_id, Monitor.status).where(Monitor.target_id.in_(ids))
    )
    monitor_status = {target_id: status for target_id, status in monitors.all()}

    output: list[TargetOut] = []
    for target in targets:
        run = latest.get(target.id)
        output.append(
            TargetOut(
                id=target.id,
                org_id=target.org_id,
                project_id=target.project_id,
                name=target.name,
                url=target.url,
                host=target.host,
                authorized=target.authorized,
                authorized_at=target.authorized_at,
                enabled=target.enabled,
                created_at=target.created_at,
                last_score=run.score if run else None,
                last_run_at=run.created_at if run else None,
                last_run_status=run.status if run else None,
                monitor_status=monitor_status.get(target.id),
            )
        )
    return output


@router.get("/projects", response_model=list[ProjectOut])
async def list_projects(
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[ProjectOut]:
    projects = list(
        await session.scalars(
            select(Project).where(Project.org_id == ctx.org.id).order_by(Project.created_at.desc())
        )
    )
    counts: dict[uuid.UUID, int] = {}
    if projects:
        rows = await session.execute(
            select(Target.project_id, func.count(Target.id))
            .where(Target.project_id.in_([project.id for project in projects]))
            .group_by(Target.project_id)
        )
        counts = {project_id: count for project_id, count in rows.all()}
    return [
        ProjectOut(
            id=project.id,
            org_id=project.org_id,
            name=project.name,
            slug=project.slug,
            description=project.description,
            created_at=project.created_at,
            target_count=counts.get(project.id, 0),
        )
        for project in projects
    ]


@router.post("/projects", response_model=ProjectOut, status_code=201)
async def create_project(
    payload: ProjectCreate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> ProjectOut:
    project = Project(
        org_id=ctx.org.id,
        name=payload.name,
        slug=await unique_project_slug(session, ctx.org.id, payload.name),
        description=payload.description,
        created_by=ctx.user.id,
    )
    session.add(project)
    await session.flush()
    await record_audit(
        session,
        action="project.created",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="project",
        resource_id=project.id,
        ip_address=client_ip(request),
        meta={"name": project.name},
    )
    await session.commit()
    return ProjectOut(
        id=project.id,
        org_id=project.org_id,
        name=project.name,
        slug=project.slug,
        description=project.description,
        created_at=project.created_at,
        target_count=0,
    )


@router.get("/projects/{project_id}", response_model=ProjectOut)
async def get_project(
    project_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> ProjectOut:
    project = await _project_or_404(session, ctx.org.id, project_id)
    count = await session.scalar(
        select(func.count(Target.id)).where(Target.project_id == project.id)
    )
    return ProjectOut(
        id=project.id,
        org_id=project.org_id,
        name=project.name,
        slug=project.slug,
        description=project.description,
        created_at=project.created_at,
        target_count=count or 0,
    )


@router.patch("/projects/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> ProjectOut:
    project = await _project_or_404(session, ctx.org.id, project_id)
    if payload.name is not None:
        project.name = payload.name.strip()
    if payload.description is not None:
        project.description = payload.description
    await record_audit(
        session,
        action="project.updated",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="project",
        resource_id=project.id,
        ip_address=client_ip(request),
    )
    await session.commit()
    count = await session.scalar(
        select(func.count(Target.id)).where(Target.project_id == project.id)
    )
    return ProjectOut(
        id=project.id,
        org_id=project.org_id,
        name=project.name,
        slug=project.slug,
        description=project.description,
        created_at=project.created_at,
        target_count=count or 0,
    )


@router.delete("/projects/{project_id}", response_model=Message)
async def delete_project(
    project_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> Message:
    project = await _project_or_404(session, ctx.org.id, project_id)
    await session.delete(project)
    await record_audit(
        session,
        action="project.deleted",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="project",
        resource_id=project.id,
        ip_address=client_ip(request),
    )
    await session.commit()
    return Message(message="Project deleted")


@router.get("/projects/{project_id}/targets", response_model=list[TargetOut])
async def list_targets(
    project_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[TargetOut]:
    await _project_or_404(session, ctx.org.id, project_id)
    targets = list(
        await session.scalars(
            select(Target)
            .where(Target.project_id == project_id, Target.org_id == ctx.org.id)
            .order_by(Target.created_at.desc())
        )
    )
    return await _enrich_targets(session, targets)


@router.post("/projects/{project_id}/targets", response_model=TargetOut, status_code=201)
async def create_target(
    project_id: uuid.UUID,
    payload: TargetCreate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> TargetOut:
    project = await _project_or_404(session, ctx.org.id, project_id)
    settings = get_settings()
    try:
        validated = await validate_url(payload.url, settings)
    except SSRFError as exc:
        raise Unprocessable(str(exc), details={"code": exc.code}) from exc

    url_hash = hashlib.sha256(validated.url.encode()).hexdigest()
    duplicate = await session.scalar(
        select(Target.id).where(Target.project_id == project.id, Target.url_hash == url_hash)
    )
    if duplicate:
        raise Conflict("This URL is already a target in the project")

    now = utcnow()
    target = Target(
        org_id=ctx.org.id,
        project_id=project.id,
        name=payload.name.strip(),
        url=validated.url,
        url_hash=url_hash,
        host=validated.host,
        authorized=payload.authorized,
        authorized_by=ctx.user.id if payload.authorized else None,
        authorized_at=now if payload.authorized else None,
        check_config={
            "sensitive_paths": True,
            "availability_samples": settings.diagnostic_availability_samples,
        },
        created_by=ctx.user.id,
    )
    session.add(target)
    await session.flush()
    await record_audit(
        session,
        action="target.created",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="target",
        resource_id=target.id,
        ip_address=client_ip(request),
        meta={"url": target.url, "authorized": target.authorized},
    )
    await session.commit()
    enriched = await _enrich_targets(session, [target])
    return enriched[0]


@router.get("/targets", response_model=list[TargetOut])
async def list_org_targets(
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[TargetOut]:
    targets = list(
        await session.scalars(
            select(Target)
            .where(Target.org_id == ctx.org.id)
            .order_by(Target.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    )
    return await _enrich_targets(session, targets)


@router.get("/targets/{target_id}", response_model=TargetOut)
async def get_target(
    target_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> TargetOut:
    target = await _target_or_404(session, ctx.org.id, target_id)
    return (await _enrich_targets(session, [target]))[0]


@router.patch("/targets/{target_id}", response_model=TargetOut)
async def update_target(
    target_id: uuid.UUID,
    payload: TargetUpdate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> TargetOut:
    target = await _target_or_404(session, ctx.org.id, target_id)
    settings = get_settings()

    if payload.name is not None:
        target.name = payload.name.strip()

    if payload.check_config is not None:
        allowed = {"sensitive_paths", "availability_samples"}
        unknown = set(payload.check_config) - allowed
        if unknown:
            raise Unprocessable(f"Unknown check configuration keys: {sorted(unknown)}")
        config = dict(target.check_config or {})
        if "sensitive_paths" in payload.check_config:
            if not isinstance(payload.check_config["sensitive_paths"], bool):
                raise Unprocessable("sensitive_paths must be a boolean")
            config["sensitive_paths"] = payload.check_config["sensitive_paths"]
        if "availability_samples" in payload.check_config:
            value = payload.check_config["availability_samples"]
            if not isinstance(value, int) or not 1 <= value <= 5:
                raise Unprocessable("availability_samples must be an integer from 1 to 5")
            config["availability_samples"] = value
        target.check_config = config

    if payload.authorized is not None and payload.authorized != target.authorized:
        target.authorized = payload.authorized
        if payload.authorized:
            target.authorized_by = ctx.user.id
            target.authorized_at = utcnow()
            await record_audit(
                session,
                action="target.authorized",
                org_id=ctx.org.id,
                user_id=ctx.user.id,
                resource_type="target",
                resource_id=target.id,
                ip_address=client_ip(request),
            )
        else:
            target.authorized_by = None
            target.authorized_at = None
            await session.execute(
                update(Monitor)
                .where(Monitor.target_id == target.id)
                .values(enabled=False, status="paused")
            )
            await record_audit(
                session,
                action="target.authorization_revoked",
                org_id=ctx.org.id,
                user_id=ctx.user.id,
                resource_type="target",
                resource_id=target.id,
                ip_address=client_ip(request),
            )

    if payload.enabled is not None:
        target.enabled = payload.enabled
        if not payload.enabled:
            await session.execute(
                update(Monitor)
                .where(Monitor.target_id == target.id)
                .values(enabled=False, status="paused")
            )

    await record_audit(
        session,
        action="target.updated",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="target",
        resource_id=target.id,
        ip_address=client_ip(request),
        meta={"enabled": target.enabled},
    )
    await session.commit()
    return (await _enrich_targets(session, [target]))[0]


@router.delete("/targets/{target_id}", response_model=Message)
async def delete_target(
    target_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> Message:
    target = await _target_or_404(session, ctx.org.id, target_id)
    await session.delete(target)
    await record_audit(
        session,
        action="target.deleted",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="target",
        resource_id=target.id,
        ip_address=client_ip(request),
        meta={"url": target.url},
    )
    await session.commit()
    return Message(message="Target deleted")
