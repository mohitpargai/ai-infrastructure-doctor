from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    OrgContext,
    admin_roles,
    client_ip,
    get_org_context,
    require_roles,
)
from app.core.config import get_settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.errors import Conflict, NotFound, Unprocessable
from app.db.models import LlmProvider, LlmRequest
from app.db.session import get_session
from app.schemas.llm import (
    LlmAnalyticsBucket,
    LlmAnalyticsGroup,
    LlmAnalyticsOut,
    LlmRequestOut,
    ProviderCreate,
    ProviderHealthOut,
    ProviderOut,
    ProviderUpdate,
)
from app.services.ai.client import normalize_base_url, provider_health
from app.services.audit import record_audit
from app.services.ssrf import SSRFError, validate_llm_base_url

router = APIRouter(prefix="/orgs/{org_id}/llm", tags=["llm observability"])


async def _validated_base_url(raw_url: str) -> str:
    parsed = urlsplit(raw_url)
    if parsed.query or parsed.fragment:
        raise Unprocessable("Provider base URL must not contain a query or fragment")
    settings = get_settings()
    candidate = normalize_base_url(raw_url)
    try:
        validated = await validate_llm_base_url(candidate, settings)
    except SSRFError as exc:
        raise Unprocessable(exc.message, details={"code": exc.code}) from exc
    return normalize_base_url(validated.url)


async def _provider_or_404(
    session: AsyncSession, org_id: uuid.UUID, provider_id: uuid.UUID
) -> LlmProvider:
    provider = await session.scalar(
        select(LlmProvider).where(
            LlmProvider.id == provider_id, LlmProvider.org_id == org_id
        )
    )
    if provider is None:
        raise NotFound("LLM provider not found")
    return provider


async def _clear_defaults(
    session: AsyncSession, org_id: uuid.UUID, *, except_id: uuid.UUID | None = None
) -> None:
    statement = update(LlmProvider).where(
        LlmProvider.org_id == org_id, LlmProvider.is_default.is_(True)
    )
    if except_id is not None:
        statement = statement.where(LlmProvider.id != except_id)
    await session.execute(statement.values(is_default=False))


@router.get("/providers", response_model=list[ProviderOut])
async def list_providers(
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[ProviderOut]:
    providers = await session.scalars(
        select(LlmProvider)
        .where(LlmProvider.org_id == ctx.org.id)
        .order_by(LlmProvider.is_default.desc(), LlmProvider.created_at.asc())
    )
    return [ProviderOut.model_validate(provider) for provider in providers]


@router.post("/providers", response_model=ProviderOut, status_code=201)
async def create_provider(
    payload: ProviderCreate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> ProviderOut:
    duplicate = await session.scalar(
        select(LlmProvider.id).where(
            LlmProvider.org_id == ctx.org.id, LlmProvider.name == payload.name
        )
    )
    if duplicate:
        raise Conflict("A provider with that name already exists")
    if payload.is_default and not payload.enabled:
        raise Unprocessable("A disabled provider cannot be the default")

    base_url = await _validated_base_url(payload.base_url)
    key = payload.api_key or ""
    if payload.is_default:
        await _clear_defaults(session, ctx.org.id)

    provider = LlmProvider(
        org_id=ctx.org.id,
        name=payload.name,
        base_url=base_url,
        api_key_encrypted=encrypt_secret(key),
        api_key_last4=key[-4:] if key else "",
        default_model=payload.default_model,
        is_default=payload.is_default,
        enabled=payload.enabled,
        created_by=ctx.user.id,
    )
    session.add(provider)
    await session.flush()
    await record_audit(
        session,
        action="llm_provider.created",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="llm_provider",
        resource_id=provider.id,
        ip_address=client_ip(request),
        meta={"name": provider.name, "base_url": provider.base_url},
    )
    await session.commit()
    return ProviderOut.model_validate(provider)


@router.patch("/providers/{provider_id}", response_model=ProviderOut)
async def update_provider(
    provider_id: uuid.UUID,
    payload: ProviderUpdate,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> ProviderOut:
    provider = await _provider_or_404(session, ctx.org.id, provider_id)
    new_enabled = payload.enabled if payload.enabled is not None else provider.enabled

    if payload.name is not None and payload.name != provider.name:
        duplicate = await session.scalar(
            select(LlmProvider.id).where(
                LlmProvider.org_id == ctx.org.id,
                LlmProvider.name == payload.name,
                LlmProvider.id != provider.id,
            )
        )
        if duplicate:
            raise Conflict("A provider with that name already exists")
        provider.name = payload.name

    if payload.base_url is not None:
        provider.base_url = await _validated_base_url(payload.base_url)
    if payload.default_model is not None:
        provider.default_model = payload.default_model

    if payload.api_key is not None:
        key = payload.api_key
        provider.api_key_encrypted = encrypt_secret(key)
        provider.api_key_last4 = key[-4:] if key else ""

    if payload.is_default is True:
        if not new_enabled:
            raise Unprocessable("A disabled provider cannot be the default")
        await _clear_defaults(session, ctx.org.id, except_id=provider.id)
        provider.is_default = True
    elif payload.is_default is False:
        provider.is_default = False

    if payload.enabled is not None:
        provider.enabled = payload.enabled
        if not payload.enabled:
            provider.is_default = False

    await record_audit(
        session,
        action="llm_provider.updated",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="llm_provider",
        resource_id=provider.id,
        ip_address=client_ip(request),
        meta={"name": provider.name, "enabled": provider.enabled},
    )
    await session.commit()
    return ProviderOut.model_validate(provider)


@router.delete("/providers/{provider_id}", response_model=dict)
async def delete_provider(
    provider_id: uuid.UUID,
    request: Request,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    provider = await _provider_or_404(session, ctx.org.id, provider_id)
    await session.delete(provider)
    await record_audit(
        session,
        action="llm_provider.deleted",
        org_id=ctx.org.id,
        user_id=ctx.user.id,
        resource_type="llm_provider",
        resource_id=provider_id,
        ip_address=client_ip(request),
    )
    await session.commit()
    return {"message": "LLM provider deleted"}


@router.post("/providers/{provider_id}/health", response_model=ProviderHealthOut)
async def check_provider_health(
    provider_id: uuid.UUID,
    ctx: OrgContext = Depends(require_roles(*admin_roles)),
    session: AsyncSession = Depends(get_session),
) -> ProviderHealthOut:
    provider = await _provider_or_404(session, ctx.org.id, provider_id)
    api_key = decrypt_secret(provider.api_key_encrypted) if provider.api_key_encrypted else ""
    result = await provider_health(
        base_url=provider.base_url, api_key=api_key, settings=get_settings()
    )
    checked_at = datetime.now(timezone.utc)
    provider.last_checked_at = checked_at
    provider.last_check_status = result.status
    provider.last_check_latency_ms = result.latency_ms
    provider.last_check_error = (result.error or "")[:1000] or None
    await session.commit()
    return ProviderHealthOut(
        status=result.status,
        latency_ms=result.latency_ms,
        error=result.error,
        checked_at=checked_at,
    )


@router.get("/requests", response_model=list[LlmRequestOut])
async def list_llm_requests(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    status: str | None = Query(default=None),
    provider_name: str | None = Query(default=None, max_length=80),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> list[LlmRequestOut]:
    statement = select(LlmRequest).where(LlmRequest.org_id == ctx.org.id)
    if status:
        statement = statement.where(LlmRequest.status == status)
    if provider_name:
        statement = statement.where(LlmRequest.provider_name == provider_name)
    rows = await session.scalars(
        statement.order_by(LlmRequest.created_at.desc()).offset(offset).limit(limit)
    )
    return [LlmRequestOut.model_validate(row) for row in rows]


@router.get("/analytics", response_model=LlmAnalyticsOut)
async def llm_analytics(
    window_hours: int = Query(default=24, ge=1, le=720),
    provider_name: str | None = Query(default=None, max_length=80),
    model: str | None = Query(default=None, max_length=120),
    ctx: OrgContext = Depends(get_org_context),
    session: AsyncSession = Depends(get_session),
) -> LlmAnalyticsOut:
    since = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    filters = [LlmRequest.org_id == ctx.org.id, LlmRequest.created_at >= since]
    if provider_name:
        filters.append(LlmRequest.provider_name == provider_name)
    if model:
        filters.append(LlmRequest.model == model)

    error_condition = LlmRequest.status.in_(["error", "timeout"])
    p50 = func.percentile_cont(0.5).within_group(LlmRequest.latency_ms)
    p95 = func.percentile_cont(0.95).within_group(LlmRequest.latency_ms)
    totals = (
        await session.execute(
            select(
                func.count(LlmRequest.id).label("requests"),
                func.count(LlmRequest.id).filter(error_condition).label("errors"),
                p50.label("p50"),
                p95.label("p95"),
                func.coalesce(func.sum(LlmRequest.total_tokens), 0).label("total_tokens"),
                func.coalesce(func.sum(LlmRequest.prompt_tokens), 0).label("prompt_tokens"),
                func.coalesce(func.sum(LlmRequest.completion_tokens), 0).label(
                    "completion_tokens"
                ),
                func.coalesce(func.sum(LlmRequest.cost_usd), 0).label("cost"),
            ).where(*filters)
        )
    ).one()

    group_rows = await session.execute(
        select(
            LlmRequest.provider_name,
            LlmRequest.model,
            func.count(LlmRequest.id).label("requests"),
            func.count(LlmRequest.id).filter(error_condition).label("errors"),
            p50.label("p50"),
            p95.label("p95"),
            func.coalesce(func.sum(LlmRequest.total_tokens), 0).label("tokens"),
            func.coalesce(func.sum(LlmRequest.cost_usd), 0).label("cost"),
        )
        .where(*filters)
        .group_by(LlmRequest.provider_name, LlmRequest.model)
        .order_by(func.count(LlmRequest.id).desc())
        .limit(25)
    )

    bucket_expr = func.date_trunc("hour", LlmRequest.created_at)
    bucket_rows = await session.execute(
        select(
            bucket_expr.label("bucket"),
            func.count(LlmRequest.id).label("requests"),
            func.count(LlmRequest.id).filter(error_condition).label("errors"),
            func.coalesce(func.sum(LlmRequest.total_tokens), 0).label("tokens"),
            func.coalesce(func.sum(LlmRequest.cost_usd), 0).label("cost"),
        )
        .where(*filters)
        .group_by(bucket_expr)
        .order_by(bucket_expr.asc())
    )

    requests_count = int(totals.requests or 0)
    errors = int(totals.errors or 0)
    return LlmAnalyticsOut(
        since=since,
        window_hours=window_hours,
        requests=requests_count,
        errors=errors,
        error_rate=round(errors / requests_count, 4) if requests_count else 0.0,
        p50_latency_ms=int(totals.p50 or 0),
        p95_latency_ms=int(totals.p95 or 0),
        total_tokens=int(totals.total_tokens or 0),
        prompt_tokens=int(totals.prompt_tokens or 0),
        completion_tokens=int(totals.completion_tokens or 0),
        cost_usd=round(float(totals.cost or 0), 6),
        groups=[
            LlmAnalyticsGroup(
                provider_name=row.provider_name,
                model=row.model,
                requests=int(row.requests or 0),
                errors=int(row.errors or 0),
                error_rate=round(int(row.errors or 0) / int(row.requests), 4)
                if row.requests
                else 0.0,
                p50_latency_ms=int(row.p50 or 0),
                p95_latency_ms=int(row.p95 or 0),
                total_tokens=int(row.tokens or 0),
                cost_usd=round(float(row.cost or 0), 6),
            )
            for row in group_rows
        ],
        buckets=[
            LlmAnalyticsBucket(
                bucket=row.bucket,
                requests=int(row.requests or 0),
                errors=int(row.errors or 0),
                total_tokens=int(row.tokens or 0),
                cost_usd=round(float(row.cost or 0), 6),
            )
            for row in bucket_rows
        ],
    )
