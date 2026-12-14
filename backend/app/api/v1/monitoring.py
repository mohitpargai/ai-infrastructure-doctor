from __future__ import annotations

import uuid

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
from app.core.config import get_settings
from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.security import utcnow
from app.db.models import Incident, Monitor, MonitorCheck, Target
from app.db.session import get_session
from app.schemas.common import Message
from app.schemas.monitoring import (
    IncidentOut,
    MonitorCheckOut,
    MonitorCreate,
    MonitorOut,
    MonitorUpdate,
)
from app.services.audit import record_audit

router = APIRouter(prefix="/orgs/{org_id}", tags=["monitoring"])

MONITOR_STATUSES = {"unknown", "up", "degraded", "down", "paused"}


async def _target_or_404(
    session: AsyncSession, org_id: uuid.UUID, target_id: uuid.UUID
) -> Target:
    target = await session.scalar(
        select(Target).where(Target.id == target_id, Target.org_id == org_id)
    )
    if target is None:
        raise NotFound("Target not found")
    return target


async def _monitor_or_404(
    session: AsyncSession, org_id: uuid.UUID, monitor_id: uuid.UUID
) -> Monitor:
    monitor = await session.scalar(
        select(Monitor).where(Monitor.id == monitor_id, Monitor.org_id == org_id)
    )
    if monitor is None:
        raise NotFound("Monitor not found")
    return monitor


def _validate_interval(interval_seconds: int) -> None:
    minimum = get_settings().monitor_min_interval_seconds
    if interval_seconds < minimum:
        raise Unprocessable(
            f"Monitor interval must be at least {minimum} seconds.",
            details={"minimum_interval_seconds": minimum},
        )


@router.get("/monitors", response_model=list[MonitorOut])
async def list_monitors(
    target_id: uuid.UUID | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[MonitorOut]:
    statement = select(Monitor).where(Monitor.org_id == ctx.org.id)
    if target_id is not None:
        statement = statement.where(Monitor.target_id == target_id)
    if status is not None:
        if status not in MONITOR_STATUSES:
            raise Unprocessable("Unknown monitor status filter.")
        statement = statement.where(Monitor.status == status)
    rows = await session.scalars(
        statement.order_by(Monitor.created_at.desc()).offset(offset).limit(limit)
    )
    return [MonitorOut.model_validate(row) for row in rows]


@router.post(
    "/targets/{target_id}/monitor", response_model=MonitorOut, status_code=201
)
async def create_monitor(
    target_id: uuid.UUID,
    payload: MonitorCreate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> MonitorOut:
    target = await _target_or_404(session, ctx.org.id, target_id)
    if not target.authorized:
        raise Conflict(
            "Target authorization attestation is required before enabling monitoring."
        )
    if not target.enabled:
        raise Conflict("Target is disabled.")
    existing = await session.scalar(
        select(Monitor.id).where(Monitor.target_id == target.id)
    )
    if existing is not None:
        raise Conflict("This target already has a monitor.")
    _validate_interval(payload.interval_seconds)

    monitor = Monitor(
        org_id=ctx.org.id,
        project_id=target.project_id,
        target_id=target.id,
        name=payload.name or target.name,
        interval_seconds=payload.interval_seconds,
        timeout_seconds=payload.timeout_seconds,
        expected_status_codes=payload.expected_status_codes,
        latency_threshold_ms=payload.latency_threshold_ms,
        enabled=payload.enabled,
        status="unknown" if payload.enabled else "paused",
        consecutive_failures=0,
        next_check_at=utcnow(),
        created_by=ctx.user.id,
    )
    session.add(monitor)
    await session.flush()
    await record_audit(
        session,
        action="monitor.created",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="monitor",
        resource_id=monitor.id,
        ip_address=client_ip(request),
        meta={"target_id": str(target.id), "interval_seconds": monitor.interval_seconds},
    )
    await session.commit()
    return MonitorOut.model_validate(monitor)


@router.get("/targets/{target_id}/monitor", response_model=MonitorOut)
async def get_target_monitor(
    target_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> MonitorOut:
    target = await _target_or_404(session, ctx.org.id, target_id)
    monitor = await session.scalar(select(Monitor).where(Monitor.target_id == target.id))
    if monitor is None:
        raise NotFound("Monitor not found")
    return MonitorOut.model_validate(monitor)


@router.get("/monitors/{monitor_id}", response_model=MonitorOut)
async def get_monitor(
    monitor_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> MonitorOut:
    monitor = await _monitor_or_404(session, ctx.org.id, monitor_id)
    return MonitorOut.model_validate(monitor)


@router.patch("/monitors/{monitor_id}", response_model=MonitorOut)
async def update_monitor(
    monitor_id: uuid.UUID,
    payload: MonitorUpdate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> MonitorOut:
    monitor = await _monitor_or_404(session, ctx.org.id, monitor_id)
    target = await session.get(Target, monitor.target_id)
    if target is None:
        raise NotFound("Target not found")

    if payload.name is not None:
        monitor.name = payload.name
    if payload.interval_seconds is not None:
        _validate_interval(payload.interval_seconds)
        monitor.interval_seconds = payload.interval_seconds
    if payload.timeout_seconds is not None:
        monitor.timeout_seconds = payload.timeout_seconds
    if payload.expected_status_codes is not None:
        monitor.expected_status_codes = payload.expected_status_codes
    if payload.latency_threshold_ms is not None:
        monitor.latency_threshold_ms = payload.latency_threshold_ms
    if payload.enabled is not None and payload.enabled != monitor.enabled:
        if payload.enabled and not target.authorized:
            raise Conflict(
                "Target authorization attestation is required before enabling monitoring."
            )
        if payload.enabled and not target.enabled:
            raise Conflict("Target is disabled.")
        monitor.enabled = payload.enabled
        if payload.enabled:
            monitor.status = "unknown"
            monitor.consecutive_failures = 0
            monitor.next_check_at = utcnow()
        else:
            monitor.status = "paused"

    await record_audit(
        session,
        action="monitor.updated",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="monitor",
        resource_id=monitor.id,
        ip_address=client_ip(request),
        meta={"enabled": monitor.enabled, "interval_seconds": monitor.interval_seconds},
    )
    await session.commit()
    return MonitorOut.model_validate(monitor)


@router.delete("/monitors/{monitor_id}", response_model=Message)
async def delete_monitor(
    monitor_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> Message:
    monitor = await _monitor_or_404(session, ctx.org.id, monitor_id)
    await session.delete(monitor)
    await record_audit(
        session,
        action="monitor.deleted",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="monitor",
        resource_id=monitor.id,
        ip_address=client_ip(request),
    )
    await session.commit()
    return Message(message="Monitor deleted")


@router.post(
    "/monitors/{monitor_id}/check", response_model=MonitorOut, status_code=202
)
async def request_monitor_check(
    monitor_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> MonitorOut:
    monitor = await _monitor_or_404(session, ctx.org.id, monitor_id)
    if not monitor.enabled:
        raise Conflict("Monitor is paused.")
    monitor.next_check_at = utcnow()
    await record_audit(
        session,
        action="monitor.check_requested",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="monitor",
        resource_id=monitor.id,
        ip_address=client_ip(request),
    )
    await session.commit()
    return MonitorOut.model_validate(monitor)


@router.get("/monitors/{monitor_id}/checks", response_model=list[MonitorCheckOut])
async def list_monitor_checks(
    monitor_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[MonitorCheckOut]:
    monitor = await _monitor_or_404(session, ctx.org.id, monitor_id)
    rows = await session.scalars(
        select(MonitorCheck)
        .where(MonitorCheck.monitor_id == monitor.id)
        .order_by(MonitorCheck.checked_at.desc())
        .offset(offset)
        .limit(limit)
    )
    return [MonitorCheckOut.model_validate(row) for row in rows]


@router.get("/monitors/{monitor_id}/incidents", response_model=list[IncidentOut])
async def list_monitor_incidents(
    monitor_id: uuid.UUID,
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[IncidentOut]:
    monitor = await _monitor_or_404(session, ctx.org.id, monitor_id)
    statement = select(Incident).where(Incident.monitor_id == monitor.id)
    if status is not None:
        if status not in {"open", "resolved"}:
            raise Unprocessable("Incident status must be open or resolved.")
        statement = statement.where(Incident.status == status)
    rows = await session.scalars(
        statement.order_by(Incident.opened_at.desc()).offset(offset).limit(limit)
    )
    return [IncidentOut.model_validate(row) for row in rows]


@router.get("/incidents", response_model=list[IncidentOut])
async def list_incidents(
    status: str | None = Query(default=None),
    monitor_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[IncidentOut]:
    statement = select(Incident).where(Incident.org_id == ctx.org.id)
    if status is not None:
        if status not in {"open", "resolved"}:
            raise Unprocessable("Incident status must be open or resolved.")
        statement = statement.where(Incident.status == status)
    if monitor_id is not None:
        statement = statement.where(Incident.monitor_id == monitor_id)
    rows = await session.scalars(
        statement.order_by(Incident.opened_at.desc()).offset(offset).limit(limit)
    )
    return [IncidentOut.model_validate(row) for row in rows]


@router.post("/incidents/{incident_id}/resolve", response_model=IncidentOut)
async def resolve_incident(
    incident_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> IncidentOut:
    incident = await session.scalar(
        select(Incident).where(
            Incident.id == incident_id,
            Incident.org_id == ctx.org.id,
        )
    )
    if incident is None:
        raise NotFound("Incident not found")
    if incident.resolved_at is None:
        incident.status = "resolved"
        incident.resolved_at = utcnow()
        await record_audit(
            session,
            action="incident.resolved",
            org_id=ctx.org.id,
            user_id=ctx.user.id,
            resource_type="incident",
            resource_id=incident.id,
            ip_address=client_ip(request),
            meta={"monitor_id": str(incident.monitor_id)},
        )
        await session.commit()
    return IncidentOut.model_validate(incident)
