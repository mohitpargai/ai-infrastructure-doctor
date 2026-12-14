from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.crypto import decrypt_secret
from app.db.models import (
    AiAnalysis,
    DiagnosticRun,
    LlmProvider,
    LlmRequest,
    Recommendation,
)
from app.db.session import get_sessionmaker
from app.services.ai.client import LlmCallResult, chat_completion
from app.services.ai.prompt import AiInputTooLarge, build_ai_prompt
from app.services.ai.schemas import AiOutputError, parse_ai_report
from app.services.diagnostics.types import DiagnosticReport

logger = logging.getLogger(__name__)

SEVERITY_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}
PRIORITY = {"critical": "high", "high": "high", "medium": "medium", "low": "low", "info": "low"}


@dataclass
class ResolvedProvider:
    name: str
    provider_id: uuid.UUID | None
    base_url: str
    api_key: str
    model: str


async def resolve_provider(
    session: AsyncSession, org_id: uuid.UUID, settings: Settings
) -> ResolvedProvider | None:
    provider = await session.scalar(
        select(LlmProvider)
        .where(
            LlmProvider.org_id == org_id,
            LlmProvider.enabled.is_(True),
            LlmProvider.is_default.is_(True),
        )
        .order_by(LlmProvider.created_at.asc())
        .limit(1)
    )
    if provider is not None:
        return ResolvedProvider(
            name=provider.name,
            provider_id=provider.id,
            base_url=provider.base_url,
            api_key=decrypt_secret(provider.api_key_encrypted)
            if provider.api_key_encrypted
            else "",
            model=provider.default_model,
        )

    if settings.llm_base_url and settings.llm_model:
        return ResolvedProvider(
            name="environment",
            provider_id=None,
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
        )
    return None


def risk_from_report(report: DiagnosticReport) -> str:
    findings = [finding for check in report.checks for finding in check.findings]
    severities = [finding.severity for finding in findings]
    severities.extend(str(cause.get("severity")) for cause in report.root_causes)
    if "critical" in severities or report.score < 40:
        return "critical"
    if "high" in severities or report.score < 60:
        return "high"
    if "medium" in severities or report.score < 80:
        return "medium"
    return "low"


def deterministic_analysis(report: DiagnosticReport) -> dict[str, Any]:
    root_causes = [
        {
            "title": cause.get("title"),
            "confidence": cause.get("confidence", 0.5),
            "status": cause.get("status", "potential"),
            "explanation": cause.get("summary", ""),
            "severity": cause.get("severity"),
            "affected_checks": cause.get("related_checks", []),
            "source": "rules",
        }
        for cause in report.root_causes
    ]

    findings = [finding for check in report.checks for finding in check.findings]
    findings.sort(key=lambda item: SEVERITY_RANK.get(item.severity, 0), reverse=True)
    recommendations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for finding in findings:
        if not finding.recommendation or finding.title in seen:
            continue
        seen.add(finding.title)
        recommendations.append(
            {
                "title": finding.title,
                "priority": PRIORITY.get(finding.severity, "medium"),
                "effort": "medium",
                "detail": finding.recommendation,
                "related_check": finding.check_key,
                "source": "rules",
            }
        )
        if len(recommendations) >= 8:
            break

    return {
        "risk_level": risk_from_report(report),
        "summary": report.summary,
        "root_causes": root_causes,
        "recommendations": recommendations,
    }


def _cost(settings: Settings, model: str, prompt_tokens: int, completion_tokens: int) -> Decimal | None:
    prices = settings.llm_pricing.get(model)
    if prices is None:
        return None
    cost = (
        prompt_tokens / 1_000_000 * prices["input_per_million"]
        + completion_tokens / 1_000_000 * prices["output_per_million"]
    )
    return Decimal(str(round(cost, 6)))


async def _save_result(
    *,
    run_id: uuid.UUID,
    provider: ResolvedProvider | None,
    analysis_status: str,
    run_ai_status: str,
    summary: str,
    risk_level: str,
    root_causes: list[dict[str, Any]],
    recommendations: list[dict[str, Any]],
    call: LlmCallResult | None = None,
    error: str | None = None,
    ledger_status: str | None = None,
    ledger_error_code: str | None = None,
) -> None:
    settings = get_settings()
    async with get_sessionmaker()() as session:
        run = await session.get(DiagnosticRun, run_id, with_for_update=True)
        if run is None:
            return
        existing = await session.scalar(
            select(AiAnalysis).where(AiAnalysis.run_id == run_id)
        )
        if existing is not None:
            await session.delete(existing)
            await session.flush()

        session.add(
            AiAnalysis(
                run_id=run_id,
                provider_name=provider.name if provider else None,
                model=provider.model if provider else None,
                status=analysis_status,
                risk_level=risk_level,
                summary=summary,
                root_causes=root_causes,
                recommendations=recommendations,
                input_tokens=call.prompt_tokens if call else None,
                output_tokens=call.completion_tokens if call else None,
                latency_ms=call.latency_ms if call else None,
                error=error,
            )
        )
        run.ai_status = run_ai_status

        if call is not None and provider is not None:
            session.add(
                LlmRequest(
                    org_id=run.org_id,
                    provider_id=provider.provider_id,
                    provider_name=provider.name[:80],
                    model=provider.model[:120],
                    request_id=uuid.uuid4().hex,
                    status=ledger_status or call.status,
                    latency_ms=call.latency_ms,
                    prompt_tokens=call.prompt_tokens,
                    completion_tokens=call.completion_tokens,
                    total_tokens=call.total_tokens,
                    cost_usd=_cost(
                        settings, provider.model, call.prompt_tokens, call.completion_tokens
                    ),
                    error_code=ledger_error_code or call.error_code,
                    error_message=(call.error_message or error or "")[:1000] or None,
                    endpoint="/chat/completions",
                    source="diagnostic_ai",
                    meta={"run_id": str(run_id), "purpose": "diagnostic_ai"},
                )
            )

        has_recommendations = await session.scalar(
            select(func.count(Recommendation.id)).where(Recommendation.run_id == run_id)
        )
        if not has_recommendations:
            for item in recommendations[:8]:
                title = str(item.get("title") or "Recommendation")[:180]
                detail = str(item.get("detail") or item.get("explanation") or "")[:20_000]
                if not detail:
                    continue
                session.add(
                    Recommendation(
                        org_id=run.org_id,
                        run_id=run_id,
                        title=title,
                        detail=detail,
                        priority=str(item.get("priority") or "medium")[:16],
                        category=str(item.get("related_check") or "general")[:40],
                        source=(
                            "rules"
                            if item.get("source") == "rules" or analysis_status != "completed"
                            else "ai"
                        ),
                        status="open",
                    )
                )
        await session.commit()


async def enrich_run(run_id: uuid.UUID, org_id: uuid.UUID, report: DiagnosticReport) -> None:
    """Optionally enrich a completed run with an LLM analysis.

    The deterministic analysis is always stored. Provider failures, timeouts,
    invalid JSON, and schema violations never fail the diagnostic run.
    """

    settings = get_settings()
    deterministic = deterministic_analysis(report)

    try:
        async with get_sessionmaker()() as session:
            provider = await resolve_provider(session, org_id, settings)
    except Exception:  # noqa: BLE001 - broken provider config must not break runs
        logger.exception("Could not resolve LLM provider for run %s", run_id)
        await _save_result(
            run_id=run_id,
            provider=None,
            analysis_status="failed",
            run_ai_status="failed",
            summary=deterministic["summary"],
            risk_level=deterministic["risk_level"],
            root_causes=deterministic["root_causes"],
            recommendations=deterministic["recommendations"],
            error="Stored provider credentials could not be decrypted.",
        )
        return

    if provider is None:
        await _save_result(
            run_id=run_id,
            provider=None,
            analysis_status="disabled",
            run_ai_status="disabled",
            summary=deterministic["summary"],
            risk_level=deterministic["risk_level"],
            root_causes=deterministic["root_causes"],
            recommendations=deterministic["recommendations"],
            error="AI analysis is disabled: no enabled default provider is configured.",
        )
        return

    try:
        messages, allowed_evidence = build_ai_prompt(report, settings.llm_max_input_chars)
    except AiInputTooLarge as exc:
        await _save_result(
            run_id=run_id,
            provider=provider,
            analysis_status="failed",
            run_ai_status="failed",
            summary=deterministic["summary"],
            risk_level=deterministic["risk_level"],
            root_causes=deterministic["root_causes"],
            recommendations=deterministic["recommendations"],
            error=str(exc),
        )
        return

    call = await chat_completion(
        base_url=provider.base_url,
        api_key=provider.api_key,
        model=provider.model,
        messages=messages,
        settings=settings,
    )

    if call.status != "success" or not call.content:
        await _save_result(
            run_id=run_id,
            provider=provider,
            analysis_status="failed",
            run_ai_status="failed",
            summary=deterministic["summary"],
            risk_level=deterministic["risk_level"],
            root_causes=deterministic["root_causes"],
            recommendations=deterministic["recommendations"],
            call=call,
            error=call.error_message or "The LLM provider did not return a usable response.",
        )
        return

    try:
        parsed = parse_ai_report(
            call.content,
            allowed_evidence_ids=allowed_evidence,
            allowed_check_keys={check.key for check in report.checks},
        )
    except AiOutputError as exc:
        await _save_result(
            run_id=run_id,
            provider=provider,
            analysis_status="invalid_output",
            run_ai_status="invalid_output",
            summary=deterministic["summary"],
            risk_level=deterministic["risk_level"],
            root_causes=deterministic["root_causes"],
            recommendations=deterministic["recommendations"],
            call=call,
            error=exc.message,
            ledger_status="error",
            ledger_error_code=exc.code,
        )
        return

    await _save_result(
        run_id=run_id,
        provider=provider,
        analysis_status="completed",
        run_ai_status="completed",
        summary=parsed.summary,
        risk_level=parsed.risk_level,
        root_causes=(
            [
                {**item.model_dump(), "status": "potential", "source": "ai"}
                for item in parsed.root_causes
            ]
            or deterministic["root_causes"]
        ),
        recommendations=(
            [item.model_dump() for item in parsed.recommendations]
            or deterministic["recommendations"]
        ),
        call=call,
        ledger_status="success",
    )
