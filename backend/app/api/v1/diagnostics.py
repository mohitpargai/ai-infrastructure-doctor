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
from app.core.errors import Conflict, NotFound
from app.db.models import AiAnalysis, CheckResult, DiagnosticRun, Finding, Target
from app.db.session import get_session
from app.schemas.diagnostic import (
    DiagnosticCheckOut,
    DiagnosticFindingOut,
    DiagnosticRunDetail,
    DiagnosticRunOut,
)
from app.schemas.llm import AiAnalysisOut
from app.services.audit import record_audit
from app.services.diagnostics.store import has_active_run

router = APIRouter(prefix="/orgs/{org_id}", tags=["diagnostics"])


async def _target_or_404(
    session: AsyncSession, org_id: uuid.UUID, target_id: uuid.UUID
) -> Target:
    target = await session.scalar(
        select(Target).where(Target.id == target_id, Target.org_id == org_id)
    )
    if target is None:
        raise NotFound("Target not found")
    return target


@router.post(
    "/targets/{target_id}/diagnostics",
    response_model=DiagnosticRunOut,
    status_code=202,
)
async def trigger_diagnostic(
    target_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*writer_roles)),
    session: AsyncSession = Depends(get_session),
) -> DiagnosticRunOut:
    target = await _target_or_404(session, ctx.org.id, target_id)
    if not target.authorized:
        raise Conflict(
            "Target authorization attestation is required before running diagnostics."
        )
    if not target.enabled:
        raise Conflict("Target is disabled.")
    if await has_active_run(session, target.id):
        raise Conflict("A diagnostic run is already queued or running for this target.")

    run = DiagnosticRun(
        org_id=ctx.org.id,
        target_id=target.id,
        status="queued",
        trigger="manual",
        triggered_by=ctx.user.id,
        ai_status="pending",
        root_causes=[],
    )
    session.add(run)
    await session.flush()
    await record_audit(
        session,
        action="diagnostic.queued",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="diagnostic_run",
        resource_id=run.id,
        ip_address=client_ip(request),
        meta={"target_id": str(target.id)},
    )
    await session.commit()
    return DiagnosticRunOut.model_validate(run)


@router.get("/targets/{target_id}/diagnostics", response_model=list[DiagnosticRunOut])
async def list_diagnostics(
    target_id: uuid.UUID,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[DiagnosticRunOut]:
    await _target_or_404(session, ctx.org.id, target_id)
    runs = list(
        await session.scalars(
            select(DiagnosticRun)
            .where(
                DiagnosticRun.org_id == ctx.org.id,
                DiagnosticRun.target_id == target_id,
            )
            .order_by(DiagnosticRun.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    )
    return [DiagnosticRunOut.model_validate(run) for run in runs]


@router.get("/diagnostics/{run_id}", response_model=DiagnosticRunDetail)
async def get_diagnostic(
    run_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> DiagnosticRunDetail:
    run = await session.scalar(
        select(DiagnosticRun).where(
            DiagnosticRun.id == run_id,
            DiagnosticRun.org_id == ctx.org.id,
        )
    )
    if run is None:
        raise NotFound("Diagnostic run not found")

    checks = list(
        await session.scalars(
            select(CheckResult)
            .where(CheckResult.run_id == run.id)
            .order_by(CheckResult.created_at.asc(), CheckResult.check_key.asc())
        )
    )
    findings = list(
        await session.scalars(
            select(Finding)
            .where(Finding.run_id == run.id)
            .order_by(Finding.created_at.asc(), Finding.title.asc())
        )
    )
    ai_analysis = await session.scalar(
        select(AiAnalysis).where(AiAnalysis.run_id == run.id)
    )
    base = DiagnosticRunOut.model_validate(run)
    return DiagnosticRunDetail(
        **base.model_dump(),
        checks=[DiagnosticCheckOut.model_validate(check) for check in checks],
        findings=[DiagnosticFindingOut.model_validate(finding) for finding in findings],
        ai_analysis=AiAnalysisOut.model_validate(ai_analysis) if ai_analysis else None,
    )
