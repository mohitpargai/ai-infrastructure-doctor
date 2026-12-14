from __future__ import annotations

import argparse
import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.security import utcnow
from app.db.models import Incident, Monitor, MonitorCheck, Target
from app.db.session import dispose_engine, get_sessionmaker, init_engine
from app.services.diagnostics.store import heartbeat, reclaim_stale_runs
from app.services.fetcher import FetchError, safe_fetch
from app.services.retention import run_retention
from app.services.ssrf import SSRFError

logger = logging.getLogger(__name__)
RETENTION_INTERVAL_SECONDS = 3600


async def claim_due_monitor(session: AsyncSession) -> Monitor | None:
    now = utcnow()
    monitor = await session.scalar(
        select(Monitor)
        .where(Monitor.enabled.is_(True), Monitor.next_check_at <= now)
        .order_by(Monitor.next_check_at.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if monitor is None:
        await session.rollback()
        return None
    monitor.next_check_at = now + timedelta(
        seconds=max(get_settings().monitor_min_interval_seconds, monitor.interval_seconds)
    )
    await session.commit()
    return monitor


async def _resolve_incidents(session: AsyncSession, monitor_id: uuid.UUID) -> None:
    await session.execute(
        update(Incident)
        .where(Incident.monitor_id == monitor_id, Incident.resolved_at.is_(None))
        .values(status="resolved", resolved_at=utcnow())
    )


async def _open_incident(
    session: AsyncSession, monitor: Monitor, *, severity: str, reason: str
) -> None:
    existing = await session.scalar(
        select(Incident.id).where(
            Incident.monitor_id == monitor.id, Incident.resolved_at.is_(None)
        )
    )
    if existing is not None:
        return
    session.add(
        Incident(
            org_id=monitor.org_id,
            monitor_id=monitor.id,
            status="open",
            severity=severity,
            reason=reason[:255],
            opened_at=utcnow(),
        )
    )


async def execute_monitor(monitor_id: uuid.UUID) -> bool:
    settings = get_settings()
    async with get_sessionmaker()() as session:
        monitor = await session.get(Monitor, monitor_id)
        if monitor is None:
            return False
        target = await session.get(Target, monitor.target_id)
        if target is None:
            await session.delete(monitor)
            await session.commit()
            return False
        if not target.authorized or not target.enabled or not monitor.enabled:
            monitor.enabled = False
            monitor.status = "paused"
            monitor.last_error = "Target authorization was revoked or the target is disabled."
            await session.commit()
            return False
        url = target.url
        expected = set(monitor.expected_status_codes or [200])
        threshold = monitor.latency_threshold_ms
        timeout = min(max(1, monitor.timeout_seconds), 60)

    fetch_settings = settings.model_copy(
        update={
            "ssrf_connect_timeout_seconds": min(settings.ssrf_connect_timeout_seconds, timeout),
            "ssrf_read_timeout_seconds": min(settings.ssrf_read_timeout_seconds, timeout),
            "ssrf_total_timeout_seconds": float(timeout + 2),
        }
    )

    started = time.perf_counter()
    status_code: int | None = None
    latency_ms: int | None = None
    error: str | None = None
    final_url: str | None = None
    try:
        result = await safe_fetch(
            url,
            settings=fetch_settings,
            method="GET",
            read_body=False,
            max_redirects=min(3, settings.ssrf_max_redirects),
        )
        status_code = result.status_code
        latency_ms = result.elapsed_ms
        final_url = result.final_url
    except FetchError as exc:
        error = exc.code
        latency_ms = int((time.perf_counter() - started) * 1000)
    except SSRFError as exc:
        error = exc.code
        latency_ms = int((time.perf_counter() - started) * 1000)

    if error is not None:
        check_status = "down"
    elif status_code not in expected:
        check_status = "down"
    elif latency_ms is not None and latency_ms > threshold:
        check_status = "degraded"
    else:
        check_status = "up"

    now = utcnow()
    async with get_sessionmaker()() as session:
        monitor = await session.get(Monitor, monitor_id, with_for_update=True)
        if monitor is None:
            return False
        old_status = monitor.status
        monitor.last_checked_at = now
        monitor.last_status_code = status_code
        monitor.last_latency_ms = latency_ms
        monitor.last_error = error
        if not monitor.enabled:
            monitor.status = "paused"
        elif check_status == "up":
            monitor.status = "up"
            monitor.consecutive_failures = 0
            await _resolve_incidents(session, monitor.id)
        elif check_status == "degraded":
            monitor.status = "degraded"
            await _open_incident(
                session,
                monitor,
                severity="medium",
                reason=f"Latency {latency_ms} ms exceeded {threshold} ms",
            )
        else:
            monitor.consecutive_failures += 1
            if monitor.consecutive_failures >= settings.monitor_failure_threshold:
                monitor.status = "down"
                reason = (
                    f"Health check failed with error {error}"
                    if error
                    else f"Unexpected HTTP status {status_code}"
                )
                await _open_incident(
                    session, monitor, severity="high", reason=reason
                )
            elif old_status not in {"down", "degraded"}:
                monitor.status = old_status

        session.add(
            MonitorCheck(
                org_id=monitor.org_id,
                monitor_id=monitor.id,
                status=check_status,
                status_code=status_code,
                latency_ms=latency_ms,
                error=error,
                detail={
                    "final_url": final_url,
                    "expected_status_codes": sorted(expected),
                    "latency_threshold_ms": threshold,
                },
                checked_at=now,
            )
        )
        await session.commit()
    return True


async def process_next_due() -> bool:
    async with get_sessionmaker()() as session:
        monitor = await claim_due_monitor(session)
    if monitor is None:
        return False
    await execute_monitor(monitor.id)
    return True


async def worker_loop(*, once: bool = False) -> int:
    settings = get_settings()
    init_engine()
    processed = 0
    last_heartbeat = 0.0
    last_retention = 0.0
    sessionmaker = get_sessionmaker()

    async with sessionmaker() as session:
        reclaimed = await reclaim_stale_runs(session)
    if reclaimed:
        logger.warning("Recovered %s stale diagnostic run(s)", reclaimed)

    while True:
        now = time.monotonic()
        if now - last_heartbeat >= settings.worker_heartbeat_seconds:
            async with sessionmaker() as session:
                await heartbeat(
                    session,
                    settings.worker_name + "-monitor",
                    "idle",
                    {"processed": processed},
                )
            last_heartbeat = now

        if now - last_retention >= RETENTION_INTERVAL_SECONDS:
            try:
                async with sessionmaker() as session:
                    result = await run_retention(session, settings)
                logger.info(
                    "Retention removed monitor_checks=%s server_samples=%s diagnostic_runs=%s",
                    result["monitor_checks"],
                    result["server_samples"],
                    result["diagnostic_runs"],
                )
            except Exception:  # noqa: BLE001 - maintenance must not kill the worker
                logger.exception("Retention loop failed")
            last_retention = now

        try:
            did_work = await process_next_due()
        except Exception:  # noqa: BLE001 - keep the worker alive
            logger.exception("Monitoring worker loop error")
            did_work = False

        if did_work:
            processed += 1
            continue
        if once:
            break
        await asyncio.sleep(settings.worker_poll_seconds)

    async with sessionmaker() as session:
        await heartbeat(
            session,
            settings.worker_name + "-monitor",
            "stopped",
            {"processed": processed},
        )
    await dispose_engine()
    return processed


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Infrastructure Doctor monitoring worker")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run all currently due monitors and exit.",
    )
    args = parser.parse_args()

    configure_logging(get_settings().log_level)
    try:
        processed = asyncio.run(worker_loop(once=args.once))
    except KeyboardInterrupt:
        logger.info("Monitoring worker interrupted")
        return
    logger.info("Monitoring worker stopped after %s check(s)", processed)


if __name__ == "__main__":
    main()
