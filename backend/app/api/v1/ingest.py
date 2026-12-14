from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Header
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import TooManyRequests, Unauthorized, Unprocessable
from app.core.rate_limit import SlidingWindowLimiter
from app.core.security import hash_token, utcnow
from app.db.models import Agent, IngestKey, LlmRequest, ServerSample
from app.db.session import get_session
from app.schemas.agent import ServerIngestResult, ServerSampleIngest
from app.schemas.llm import LlmIngestBatch, LlmIngestResult

router = APIRouter(prefix="/ingest", tags=["ingest"])

llm_ingest_limiter = SlidingWindowLimiter(120, 60)
server_ingest_limiter = SlidingWindowLimiter(120, 60)
MAX_SAMPLE_AGE = timedelta(days=7)
MAX_CLOCK_SKEW = timedelta(minutes=5)


def _bearer_token(authorization: str) -> str:
    scheme, _, credentials = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not credentials:
        raise Unauthorized("An agent bearer token is required")
    return credentials.strip()


async def _limiter_check(limiter: SlidingWindowLimiter, key: str) -> None:
    allowed, retry_after = await limiter.hit(key)
    if not allowed:
        raise TooManyRequests(
            "Ingest rate limit exceeded",
            details={"retry_after_seconds": retry_after},
        )


@router.post("/llm", response_model=LlmIngestResult)
async def ingest_llm_requests(
    payload: LlmIngestBatch,
    x_ingest_key: str = Header(default="", alias="X-Ingest-Key", max_length=200),
    session: AsyncSession = Depends(get_session),
) -> LlmIngestResult:
    if not x_ingest_key:
        raise Unauthorized("An ingest key is required")
    key_hash = hash_token(x_ingest_key)
    await _limiter_check(llm_ingest_limiter, key_hash)

    key = await session.scalar(
        select(IngestKey).where(
            IngestKey.key_hash == key_hash, IngestKey.revoked_at.is_(None)
        )
    )
    if key is None:
        raise Unauthorized("Invalid or revoked ingest key")

    rows = [
        {
            "org_id": key.org_id,
            "provider_id": None,
            "provider_name": item.provider_name,
            "model": item.model,
            "request_id": item.request_id,
            "status": item.status,
            "latency_ms": item.latency_ms,
            "prompt_tokens": item.prompt_tokens,
            "completion_tokens": item.completion_tokens,
            "total_tokens": item.total_tokens
            or (item.prompt_tokens + item.completion_tokens),
            "cost_usd": item.cost_usd,
            "error_code": item.error_code,
            "error_message": item.error_message,
            "endpoint": item.endpoint,
            "source": "ingest",
            "meta": item.meta,
        }
        for item in payload.requests
    ]
    statement = (
        pg_insert(LlmRequest)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["org_id", "request_id"])
        .returning(LlmRequest.id)
    )
    inserted = list(await session.scalars(statement))
    key.last_used_at = utcnow()
    await session.commit()
    return LlmIngestResult(
        accepted=len(inserted), duplicates=len(payload.requests) - len(inserted)
    )


@router.post("/server", response_model=ServerIngestResult)
async def ingest_server_sample(
    payload: ServerSampleIngest,
    authorization: str = Header(default="", alias="Authorization", max_length=300),
    session: AsyncSession = Depends(get_session),
) -> ServerIngestResult:
    token = _bearer_token(authorization)
    token_hash = hash_token(token)
    await _limiter_check(server_ingest_limiter, token_hash)

    agent = await session.scalar(
        select(Agent).where(Agent.token_hash == token_hash, Agent.revoked_at.is_(None))
    )
    if agent is None:
        raise Unauthorized("Invalid or revoked agent token")

    now = utcnow()
    collected_at = payload.collected_at or now
    if collected_at > now + MAX_CLOCK_SKEW:
        raise Unprocessable("collected_at cannot be in the future.")
    if collected_at < now - MAX_SAMPLE_AGE:
        raise Unprocessable("collected_at is too far in the past.")

    if payload.collected_at is not None:
        duplicate = await session.scalar(
            select(ServerSample.id).where(
                ServerSample.agent_id == agent.id,
                ServerSample.collected_at == collected_at,
            )
        )
        if duplicate is not None:
            return ServerIngestResult(
                accepted=False,
                duplicate=True,
                sample_id=duplicate,
                server_time=now,
                next_report_in_seconds=agent.report_interval_seconds,
            )

    if agent.last_seen_at is not None:
        elapsed = (now - agent.last_seen_at).total_seconds()
        if elapsed < agent.report_interval_seconds:
            retry_after = max(1, int(agent.report_interval_seconds - elapsed))
            raise TooManyRequests(
                "Agent is reporting faster than its configured interval",
                details={
                    "retry_after_seconds": retry_after,
                    "interval_seconds": agent.report_interval_seconds,
                },
            )

    hostname = payload.hostname or agent.hostname or "unknown"
    sample = ServerSample(
        org_id=agent.org_id,
        agent_id=agent.id,
        hostname=hostname[:120],
        cpu_percent=payload.cpu_percent,
        memory_percent=payload.memory_percent,
        disk_percent=payload.disk_percent,
        load_1=payload.load_1,
        load_5=payload.load_5,
        load_15=payload.load_15,
        uptime_seconds=payload.uptime_seconds,
        process_count=payload.process_count,
        meta=payload.metadata,
        collected_at=collected_at,
    )
    session.add(sample)
    agent.hostname = hostname[:120]
    agent.platform = payload.platform or agent.platform
    agent.agent_version = payload.agent_version or agent.agent_version
    agent.last_seen_at = now
    await session.flush()
    sample_id = sample.id
    await session.commit()
    return ServerIngestResult(
        accepted=True,
        duplicate=False,
        sample_id=sample_id,
        server_time=now,
        next_report_in_seconds=agent.report_interval_seconds,
    )
