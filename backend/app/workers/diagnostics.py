from __future__ import annotations

import argparse
import asyncio
import logging
import time
import uuid

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.models import DiagnosticRun, Target
from app.db.session import dispose_engine, get_sessionmaker, init_engine
from app.services.diagnostics.engine import run_diagnostic
from app.services.diagnostics.store import (
    claim_next_run,
    heartbeat,
    mark_failed,
    persist_report,
    reclaim_stale_runs,
)

logger = logging.getLogger(__name__)


def _settings_for_target(settings: Settings, target: Target) -> tuple[Settings, bool]:
    config = target.check_config or {}
    sensitive = config.get("sensitive_paths", True)
    samples = config.get("availability_samples")
    updates: dict = {"diagnostic_availability_samples": settings.diagnostic_availability_samples}
    if isinstance(samples, int) and 1 <= samples <= 5:
        updates["diagnostic_availability_samples"] = samples
    return settings.model_copy(update=updates), bool(sensitive)


async def process_claimed_run(run_id: uuid.UUID) -> bool:
    """Execute a claimed run and persist its report.

    Returns False when the run could not proceed (for example because the target
    was deleted or authorization was revoked).
    """

    settings = get_settings()
    async with get_sessionmaker()() as session:
        run = await session.get(DiagnosticRun, run_id)
        if run is None:
            return False
        target = await session.get(Target, run.target_id)
        if target is None:
            await mark_failed(session, run_id, "Target no longer exists.")
            return False
        if not target.authorized:
            await mark_failed(
                session,
                run_id,
                "Target authorization was revoked before the run started.",
            )
            return False
        if not target.enabled:
            await mark_failed(session, run_id, "Target was disabled before the run started.")
            return False
        target_url = target.url
        target_settings, sensitive = _settings_for_target(settings, target)
        org_id = run.org_id

    try:
        report = await run_diagnostic(
            target_url,
            settings=target_settings,
            sensitive_paths=sensitive,
        )
    except Exception as exc:  # noqa: BLE001 - isolate one run from the worker loop
        logger.exception("Diagnostic worker failed on run %s", run_id)
        async with get_sessionmaker()() as session:
            await mark_failed(
                session, run_id, f"Diagnostic failed internally ({exc.__class__.__name__})."
            )
        return False

    async with get_sessionmaker()() as session:
        saved = await persist_report(session, run_id, report)
    if not saved:
        logger.warning("Run %s disappeared before its report could be saved", run_id)
        return False

    try:
        from app.services.ai.service import enrich_run

        await enrich_run(run_id, org_id, report)
    except Exception:  # noqa: BLE001 - AI is optional; deterministic results are saved
        logger.exception("AI enrichment failed for run %s", run_id)
    return True


async def process_next_run() -> bool:
    async with get_sessionmaker()() as session:
        run = await claim_next_run(session)
    if run is None:
        return False
    await process_claimed_run(run.id)
    return True


async def worker_loop(*, once: bool = False) -> int:
    settings = get_settings()
    init_engine()
    processed = 0
    last_heartbeat = 0.0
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
                    settings.worker_name,
                    "idle",
                    {"processed": processed},
                )
            last_heartbeat = now

        try:
            did_work = await process_next_run()
        except Exception:  # noqa: BLE001 - keep the worker alive
            logger.exception("Diagnostic worker loop error")
            did_work = False

        if did_work:
            processed += 1
            if once:
                continue
            continue

        if once:
            break
        await asyncio.sleep(settings.worker_poll_seconds)

    async with sessionmaker() as session:
        await heartbeat(session, settings.worker_name, "stopped", {"processed": processed})
    await dispose_engine()
    return processed


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Infrastructure Doctor diagnostic worker")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Drain the current queue and exit instead of polling forever.",
    )
    args = parser.parse_args()

    configure_logging(get_settings().log_level)
    try:
        processed = asyncio.run(worker_loop(once=args.once))
    except KeyboardInterrupt:
        logger.info("Worker interrupted")
        return
    logger.info("Worker stopped after %s run(s)", processed)


if __name__ == "__main__":
    main()
