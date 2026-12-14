from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import client_ip, get_current_user
from app.core.config import Settings, get_settings
from app.core.errors import Conflict, Forbidden, TooManyRequests, Unauthorized, Unprocessable
from app.core.rate_limit import SlidingWindowLimiter
from app.core.security import (
    create_access_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    utcnow,
    validate_password_strength,
    verify_password,
)
from app.db.models import Membership, Organization, RefreshToken, User
from app.db.session import get_session
from app.schemas.auth import (
    AuthResponse,
    LoginRequest,
    MeResponse,
    MembershipOut,
    RegisterRequest,
    UserOut,
)
from app.services.audit import record_audit
from app.services.slugs import unique_org_slug

router = APIRouter(prefix="/auth", tags=["auth"])

_login_limiter: SlidingWindowLimiter | None = None
_DUMMY_HASH = hash_password("timing-equalizer-not-a-real-password")


def get_login_limiter() -> SlidingWindowLimiter:
    global _login_limiter
    settings = get_settings()
    if _login_limiter is None:
        _login_limiter = SlidingWindowLimiter(
            settings.login_rate_limit_attempts, settings.login_rate_limit_window_seconds
        )
    return _login_limiter


def reset_login_limiter() -> None:
    global _login_limiter
    _login_limiter = None


def _check_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in settings.cors_origins:
        raise Forbidden("Request origin is not allowed")


def _set_refresh_cookie(response: Response, token: str, expires_at: datetime, settings: Settings) -> None:
    max_age = max(1, int((expires_at - utcnow()).total_seconds()))
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=token,
        max_age=max_age,
        expires=expires_at,
        path=settings.refresh_cookie_path,
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        path=settings.refresh_cookie_path,
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


async def _memberships(session: AsyncSession, user_id: uuid.UUID) -> list[MembershipOut]:
    rows = await session.execute(
        select(Membership, Organization)
        .join(Organization, Membership.org_id == Organization.id)
        .where(Membership.user_id == user_id)
        .order_by(Organization.name)
    )
    return [
        MembershipOut(
            org_id=org.id, org_name=org.name, org_slug=org.slug, role=membership.role
        )
        for membership, org in rows.all()
    ]


async def _issue_refresh(
    session: AsyncSession,
    user: User,
    request: Request,
    settings: Settings,
    *,
    family_id: uuid.UUID | None = None,
) -> tuple[str, RefreshToken, datetime]:
    raw = generate_opaque_token()
    expires_at = utcnow() + timedelta(days=settings.refresh_token_ttl_days)
    row = RefreshToken(
        user_id=user.id,
        token_hash=hash_token(raw),
        family_id=family_id or uuid.uuid4(),
        expires_at=expires_at,
        user_agent=(request.headers.get("user-agent") or "")[:255] or None,
        ip_address=client_ip(request)[:45],
    )
    session.add(row)
    await session.flush()
    return raw, row, expires_at


def _auth_response(
    user: User,
    access_token: str,
    settings: Settings,
    memberships: list[MembershipOut],
) -> AuthResponse:
    return AuthResponse(
        access_token=access_token,
        expires_in=settings.access_token_ttl_minutes * 60,
        user=UserOut.model_validate(user),
        memberships=memberships,
    )


@router.post("/register", response_model=AuthResponse, status_code=201)
async def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> AuthResponse:
    settings = get_settings()
    try:
        validate_password_strength(payload.password, email=payload.email)
    except ValueError as exc:
        raise Unprocessable(str(exc)) from exc

    existing = await session.scalar(select(User.id).where(User.email == payload.email))
    if existing:
        raise Conflict("An account with this email already exists")

    org_name = payload.org_name or f"{payload.full_name}'s workspace"
    user = User(
        email=payload.email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name,
        # Registration also creates an authenticated session, so record it as the first login.
        last_login_at=utcnow(),
    )
    org = Organization(name=org_name, slug=await unique_org_slug(session, org_name))
    session.add_all([user, org])
    await session.flush()

    membership = Membership(user_id=user.id, org_id=org.id, role="owner")
    session.add(membership)
    await session.flush()

    await record_audit(
        session,
        action="org.created",
        org_id=org.id,
        user_id=user.id,
        resource_type="organization",
        resource_id=org.id,
        ip_address=client_ip(request),
    )
    await record_audit(
        session,
        action="auth.register",
        org_id=org.id,
        user_id=user.id,
        resource_type="user",
        resource_id=user.id,
        ip_address=client_ip(request),
    )

    access_token, _ = create_access_token(user.id)
    refresh_raw, _, refresh_expires = await _issue_refresh(session, user, request, settings)
    memberships = await _memberships(session, user.id)
    await session.commit()

    _set_refresh_cookie(response, refresh_raw, refresh_expires, settings)
    return _auth_response(user, access_token, settings, memberships)


@router.post("/login", response_model=AuthResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> AuthResponse:
    settings = get_settings()
    limiter = get_login_limiter()
    key = f"{client_ip(request)}:{payload.email}"
    retry_after = await limiter.blocked_for(key)
    if retry_after:
        raise TooManyRequests(
            "Too many failed login attempts. Try again later.",
            details={"retry_after_seconds": retry_after},
        )

    user = await session.scalar(select(User).where(User.email == payload.email))
    valid = verify_password(payload.password, user.password_hash if user else _DUMMY_HASH)
    if user is None or not valid:
        await limiter.hit(key)
        await record_audit(
            session,
            action="auth.login_failed",
            ip_address=client_ip(request),
            meta={},
        )
        await session.commit()
        raise Unauthorized("Invalid email or password")
    if not user.is_active:
        raise Forbidden("Account is disabled")

    user.last_login_at = utcnow()
    access_token, _ = create_access_token(user.id)
    refresh_raw, _, refresh_expires = await _issue_refresh(session, user, request, settings)
    await record_audit(
        session,
        action="auth.login",
        user_id=user.id,
        resource_type="user",
        resource_id=user.id,
        ip_address=client_ip(request),
    )
    memberships = await _memberships(session, user.id)
    await session.commit()

    _set_refresh_cookie(response, refresh_raw, refresh_expires, settings)
    return _auth_response(user, access_token, settings, memberships)


@router.post("/refresh", response_model=AuthResponse)
async def refresh(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> AuthResponse:
    settings = get_settings()
    _check_origin(request, settings)
    raw = request.cookies.get(settings.refresh_cookie_name)
    if not raw:
        raise Unauthorized("Refresh token is missing")

    result = await session.execute(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_token(raw))
        .with_for_update()
    )
    token = result.scalar_one_or_none()
    if token is None:
        _clear_refresh_cookie(response, settings)
        raise Unauthorized("Invalid refresh token")

    now = utcnow()
    if token.revoked_at is not None:
        # Reuse of a rotated/revoked token: revoke the entire family.
        await session.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == token.family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await record_audit(
            session,
            action="auth.refresh_reuse_detected",
            user_id=token.user_id,
            resource_type="refresh_token",
            resource_id=token.id,
            ip_address=client_ip(request),
        )
        await session.commit()
        _clear_refresh_cookie(response, settings)
        raise Unauthorized("Refresh token has already been used")

    if token.expires_at <= now:
        token.revoked_at = now
        await session.commit()
        _clear_refresh_cookie(response, settings)
        raise Unauthorized("Refresh token has expired")

    user = await session.get(User, token.user_id)
    if user is None or not user.is_active:
        token.revoked_at = now
        await session.commit()
        _clear_refresh_cookie(response, settings)
        raise Unauthorized("Account is not available")

    token.revoked_at = now
    new_raw, new_token, new_expires = await _issue_refresh(
        session, user, request, settings, family_id=token.family_id
    )
    token.replaced_by_id = new_token.id
    access_token, _ = create_access_token(user.id)
    memberships = await _memberships(session, user.id)
    await session.commit()

    _set_refresh_cookie(response, new_raw, new_expires, settings)
    return _auth_response(user, access_token, settings, memberships)


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    settings = get_settings()
    _check_origin(request, settings)
    raw = request.cookies.get(settings.refresh_cookie_name)
    if raw:
        token = await session.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw))
        )
        if token is not None and token.revoked_at is None:
            token.revoked_at = utcnow()
            await record_audit(
                session,
                action="auth.logout",
                user_id=token.user_id,
                resource_type="refresh_token",
                resource_id=token.id,
                ip_address=client_ip(request),
            )
            await session.commit()
    _clear_refresh_cookie(response, settings)
    return {"message": "Logged out"}


@router.get("/me", response_model=MeResponse)
async def me(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> MeResponse:
    return MeResponse(
        user=UserOut.model_validate(user),
        memberships=await _memberships(session, user.id),
    )
