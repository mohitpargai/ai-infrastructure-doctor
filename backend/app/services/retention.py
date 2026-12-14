from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import DiagnosticRun, MonitorCheck, ServerSample

TERMINAL_RUN_STATUSES = ("completed", "failed")


def _cutoff(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=max(1, days))


async def run_retention(session: AsyncSession, settings: Settings) -> dict[str, int]:
    """Prune high-volume history while keeping the latest run for every target.

    Monitoring checks and agent samples are pruned by age. Diagnostic runs keep the
    newest completed/failed run per target so a target never loses its last report
    even when every historical run is older than the retention window.
    """

    sample_cutoff = _cutoff(settings.retention_days)
    run_cutoff = _cutoff(settings.diagnostic_retain_runs_days)

    checks = await session.execute(
        delete(MonitorCheck).where(MonitorCheck.checked_at < sample_cutoff)
    )
    samples = await session.execute(
        delete(ServerSample).where(ServerSample.collected_at < sample_cutoff)
    )

    ranked = (
        select(
            DiagnosticRun.id.label("run_id"),
            func.row_number()
            .over(
                partition_by=DiagnosticRun.target_id,
                order_by=(DiagnosticRun.created_at.desc(), DiagnosticRun.id.desc()),
            )
            .label("rank"),
        )
        .where(DiagnosticRun.status.in_(TERMINAL_RUN_STATUSES))
        .subquery()
    )
    keep_latest = select(ranked.c.run_id).where(ranked.c.rank == 1)

    runs = await session.execute(
        delete(DiagnosticRun).where(
            DiagnosticRun.status.in_(TERMINAL_RUN_STATUSES),
            DiagnosticRun.created_at < run_cutoff,
            DiagnosticRun.id.not_in(keep_latest),
        )
    )

    await session.commit()
    return {
        "monitor_checks": int(checks.rowcount or 0),
        "server_samples": int(samples.rowcount or 0),
        "diagnostic_runs": int(runs.rowcount or 0),
    }
