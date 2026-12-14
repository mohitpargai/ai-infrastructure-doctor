from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from app.core.config import Settings, get_settings
from app.services.diagnostics.checks import ALL_CHECKS
from app.services.diagnostics.probes import (
    fetch_robots_and_sitemap,
    probe_sensitive_paths,
    resolve_dns,
    sample_availability,
)
from app.services.diagnostics.rca import build_root_causes
from app.services.diagnostics.scoring import (
    CHECK_CATEGORIES,
    CHECK_TITLES,
    finalize,
)
from app.services.diagnostics.types import (
    CheckOutcome,
    DiagnosticReport,
    ProbeData,
)
from app.services.fetcher import (
    FetchError,
    FetchResult,
    TlsInfo,
    safe_fetch,
    tls_for_url,
)
from app.services.ssrf import Resolver, SSRFError, ValidatedURL, validate_url

logger = logging.getLogger(__name__)

DNS_CODES = {"dns_resolution_failed", "blocked_address", "invalid_host", "blocked_host"}


def _skipped(key: str, summary: str) -> CheckOutcome:
    return CheckOutcome(
        key=key,
        title=CHECK_TITLES.get(key, key),
        category=CHECK_CATEGORIES.get(key, "other"),
        status="skipped",
        score=0,
        weight=0,
        summary=summary,
    )


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "DNS lookup timed out"
    if isinstance(exc, OSError) and exc.strerror:
        return f"{exc.strerror} ({exc.__class__.__name__})"
    text = str(exc).strip()
    return text[:300] if text else exc.__class__.__name__


def _evaluate_checks(probe: ProbeData) -> list[CheckOutcome]:
    outcomes: list[CheckOutcome] = []
    for check in ALL_CHECKS:
        started = time.perf_counter()
        try:
            outcome = check(probe)
        except Exception as exc:  # noqa: BLE001 - one broken check must not fail a run
            logger.warning("Diagnostic check %s crashed", check.__name__, exc_info=True)
            key = check.__name__.removeprefix("check_")
            outcome = CheckOutcome(
                key=key,
                title=CHECK_TITLES.get(key, key),
                category=CHECK_CATEGORIES.get(key, "other"),
                status="error",
                score=0,
                weight=0,
                summary=f"Check failed internally ({exc.__class__.__name__}).",
            )
        outcome.duration_ms = int((time.perf_counter() - started) * 1000)
        outcomes.append(outcome)
    return outcomes


def _same_endpoint(validated: ValidatedURL, final_url: str) -> bool:
    try:
        final = urlsplit(final_url)
    except ValueError:
        return False
    default_port = 443 if final.scheme == "https" else 80
    try:
        port = final.port or default_port
    except ValueError:
        return False
    return (
        final.scheme == "https"
        and (final.hostname or "").lower() == validated.host
        and port == validated.port
    )


async def _collect_dns(host: str, port: int) -> dict[str, list[str]]:
    return await resolve_dns(host, port)


async def _inspect_initial_tls(
    validated: ValidatedURL, settings: Settings
) -> tuple[TlsInfo | None, str | None]:
    if validated.scheme != "https":
        return None, None
    try:
        return await tls_for_url(validated, settings), None
    except FetchError as exc:
        return None, exc.message
    except Exception as exc:  # noqa: BLE001 - TLS enrichment is best-effort
        return None, f"TLS inspection failed ({exc.__class__.__name__})"


async def _fetch_primary(
    url: str,
    settings: Settings,
    resolver: Resolver | None,
    semaphore: asyncio.Semaphore,
) -> FetchResult:
    async with semaphore:
        return await safe_fetch(url, settings=settings, resolver=resolver)


async def _run_engine(
    target_url: str,
    settings: Settings,
    resolver: Resolver | None,
    sensitive_enabled: bool,
) -> DiagnosticReport:
    started_at = datetime.now(timezone.utc)
    started = time.perf_counter()
    probe = ProbeData(target_url=target_url, initial_scheme=(urlsplit(target_url).scheme or "").lower())
    semaphore = asyncio.Semaphore(max(1, settings.diagnostic_concurrency))

    try:
        validated = await validate_url(
            target_url,
            settings,
            resolver=resolver,
            allow_private=settings.ssrf_allow_private_networks,
            allow_single_label=settings.ssrf_allow_single_label_hosts,
        )
    except SSRFError as exc:
        probe.http_error = {"code": exc.code, "message": exc.message}
        if exc.code in DNS_CODES:
            probe.dns_error = exc.message
        checks = _evaluate_checks(probe)
        if exc.code not in DNS_CODES:
            checks = [
                _skipped("dns", "DNS inspection did not run because URL validation failed.")
                if check.key == "dns"
                else check
                for check in checks
            ]
        root_causes = build_root_causes(checks)
        score, grade, summary = finalize(checks, root_causes)
        return DiagnosticReport(
            url=target_url,
            final_url=None,
            score=score,
            grade=grade,
            summary=summary,
            checks=checks,
            root_causes=root_causes,
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    dns_task = asyncio.create_task(
        asyncio.wait_for(
            _collect_dns(validated.host, validated.port),
            timeout=settings.ssrf_connect_timeout_seconds + 2,
        )
    )
    fetch_task = asyncio.create_task(
        _fetch_primary(target_url, settings, resolver, semaphore)
    )
    tls_task = asyncio.create_task(_inspect_initial_tls(validated, settings))

    dns_result, fetch_result, tls_result = await asyncio.gather(
        dns_task, fetch_task, tls_task, return_exceptions=True
    )

    if isinstance(dns_result, BaseException):
        probe.dns_error = _error_text(dns_result)
    else:
        probe.dns = dns_result

    if isinstance(fetch_result, BaseException):
        if isinstance(fetch_result, FetchError):
            probe.http_error = {"code": fetch_result.code, "message": fetch_result.message}
        elif isinstance(fetch_result, SSRFError):
            probe.http_error = {"code": fetch_result.code, "message": fetch_result.message}
        else:
            logger.warning("Primary fetch failed unexpectedly", exc_info=fetch_result)
            probe.http_error = {
                "code": "internal_error",
                "message": f"Unexpected fetch failure ({fetch_result.__class__.__name__})",
            }
    else:
        probe.http = fetch_result

    if not isinstance(tls_result, BaseException):
        probe.tls, probe.tls_error = tls_result
    else:
        probe.tls_error = "TLS inspection failed"

    if probe.http is not None:
        final_url = probe.http.final_url
        if urlsplit(final_url).scheme == "https" and not _same_endpoint(validated, final_url):
            try:
                final_validated = await validate_url(
                    final_url,
                    settings,
                    resolver=resolver,
                    allow_private=settings.ssrf_allow_private_networks,
                    allow_single_label=settings.ssrf_allow_single_label_hosts,
                )
                probe.tls = await tls_for_url(final_validated, settings)
                probe.tls_error = None
            except (FetchError, SSRFError) as exc:
                probe.tls = None
                probe.tls_error = exc.message
            except Exception as exc:  # noqa: BLE001
                probe.tls = None
                probe.tls_error = f"TLS inspection failed ({exc.__class__.__name__})"

    post_tasks: list[tuple[str, Any]] = []
    if probe.http is not None:
        post_tasks.append(
            (
                "robots",
                fetch_robots_and_sitemap(probe.http.final_url, settings, resolver, semaphore),
            )
        )
        if settings.diagnostic_availability_samples > 0:
            post_tasks.append(
                (
                    "availability",
                    sample_availability(
                        probe.http.final_url,
                        settings.diagnostic_availability_samples,
                        settings,
                        resolver,
                        semaphore,
                    ),
                )
            )
        if (
            sensitive_enabled
            and probe.http.status_code < 500
            and probe.http.status_code != 429
        ):
            probe.sensitive_skipped = False
            post_tasks.append(
                (
                    "sensitive",
                    probe_sensitive_paths(probe.http.final_url, settings, resolver, semaphore),
                )
            )

    if post_tasks:
        results = await asyncio.gather(*(task for _, task in post_tasks), return_exceptions=True)
        for (name, _), result in zip(post_tasks, results):
            if isinstance(result, BaseException):
                logger.warning("%s probe failed", name, exc_info=result)
                if name == "sensitive":
                    probe.sensitive = []
                    probe.sensitive_skipped = True
                continue
            if name == "robots":
                probe.robots, probe.sitemap = result
            elif name == "availability":
                probe.availability = result
            elif name == "sensitive":
                probe.sensitive = result

    checks = _evaluate_checks(probe)
    root_causes = build_root_causes(checks)
    score, grade, summary = finalize(checks, root_causes)

    return DiagnosticReport(
        url=target_url,
        final_url=probe.final_url,
        score=score,
        grade=grade,
        summary=summary,
        checks=checks,
        root_causes=root_causes,
        started_at=started_at,
        finished_at=datetime.now(timezone.utc),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


async def run_diagnostic(
    target_url: str,
    *,
    settings: Settings | None = None,
    resolver: Resolver | None = None,
    sensitive_paths: bool = True,
) -> DiagnosticReport:
    """Run a full website diagnostic with SSRF-safe outbound requests.

    The function never raises for target-side failures: unreachable hosts, DNS
    errors, and TLS failures are reported as failed checks. It can only raise for
    programmer errors, which the worker treats as a failed run.
    """

    settings = settings or get_settings()
    return await _run_engine(target_url, settings, resolver, sensitive_paths)
