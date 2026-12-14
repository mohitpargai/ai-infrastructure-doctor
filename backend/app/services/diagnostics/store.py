from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    CheckResult,
    DiagnosticRun,
    Finding,
    WorkerHeartbeat,
)
from app.services.diagnostics.types import DiagnosticReport

ACTIVE_RUN_STATUSES = ("queued", "running")
STALE_RUN_MINUTES = 15


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def has_active_run(session: AsyncSession, target_id: uuid.UUID) -> bool:
    run_id = await session.scalar(
        select(DiagnosticRun.id)
        .where(
            DiagnosticRun.target_id == target_id,
            DiagnosticRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .limit(1)
    )
    return run_id is not None


async def claim_next_run(session: AsyncSession) -> DiagnosticRun | None:
    """Atomically claim the oldest queued run using SKIP LOCKED."""

    run = await session.scalar(
        select(DiagnosticRun)
        .where(DiagnosticRun.status == "queued")
        .order_by(DiagnosticRun.created_at.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if run is None:
        await session.rollback()
        return None

    run.status = "running"
    run.started_at = _now()
    run.error = None
    await session.commit()
    return run


async def persist_report(
    session: AsyncSession, run_id: uuid.UUID, report: DiagnosticReport
) -> bool:
    run = await session.get(DiagnosticRun, run_id, with_for_update=True)
    if run is None:
        return False

    # Idempotent if a worker ever retries the same run.
    await session.execute(delete(CheckResult).where(CheckResult.run_id == run_id))
    await session.execute(delete(Finding).where(Finding.run_id == run_id))

    for outcome in report.checks:
        session.add(
            CheckResult(
                run_id=run_id,
                check_key=outcome.key,
                category=outcome.category,
                status=outcome.status,
                score=outcome.score,
                weight=outcome.weight,
                title=outcome.title[:160],
                summary=outcome.summary,
                details=outcome.details,
                duration_ms=outcome.duration_ms,
            )
        )
        for draft in outcome.findings:
            session.add(
                Finding(
                    run_id=run_id,
                    check_key=draft.check_key or outcome.key,
                    severity=draft.severity,
                    category=draft.category,
                    title=draft.title[:180],
                    description=draft.description,
                    evidence=draft.evidence,
                    recommendation=draft.recommendation,
                )
            )

    run.status = "completed"
    run.score = report.score
    run.grade = report.grade
    run.summary = report.summary
    run.root_causes = report.root_causes
    run.started_at = report.started_at
    run.finished_at = report.finished_at
    run.duration_ms = report.duration_ms
    run.error = None
    await session.commit()
    return True


async def mark_failed(session: AsyncSession, run_id: uuid.UUID, message: str) -> bool:
    run = await session.get(DiagnosticRun, run_id, with_for_update=True)
    if run is None:
        return False
    run.status = "failed"
    run.finished_at = _now()
    run.error = message[:1000]
    if run.started_at is not None:
        run.duration_ms = max(0, int((run.finished_at - run.started_at).total_seconds() * 1000))
    await session.commit()
    return True


async def reclaim_stale_runs(session: AsyncSession, *, minutes: int = STALE_RUN_MINUTES) -> int:
    cutoff = _now() - timedelta(minutes=minutes)
    result = await session.execute(
        update(DiagnosticRun)
        .where(
            DiagnosticRun.status == "running",
            DiagnosticRun.started_at.is_not(None),
            DiagnosticRun.started_at < cutoff,
        )
        .values(
            status="failed",
            finished_at=_now(),
            error="Worker stopped before completing the run.",
        )
    )
    await session.commit()
    return int(result.rowcount or 0)


async def heartbeat(
    session: AsyncSession, name: str, status: str, details: dict | None = None
) -> None:
    now = _now()
    statement = pg_insert(WorkerHeartbeat).values(
        name=name[:80],
        status=status[:16],
        details=details or {},
        last_seen_at=now,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[WorkerHeartbeat.name],
        set_={
            "status": statement.excluded.status,
            "details": statement.excluded.details,
            "last_seen_at": statement.excluded.last_seen_at,
        },
    )
    await session.execute(statement)
    await session.commit()
