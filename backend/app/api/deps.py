from __future__ import annotations

import ipaddress
import uuid
from dataclasses import dataclass

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.context import org_id_var, user_id_var
from app.core.errors import Forbidden, NotFound, Unauthorized
from app.core.security import decode_access_token
from app.db.models import Membership, Organization, User
from app.db.session import get_session

bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_session),
) -> User:
    if credentials is None or not credentials.credentials:
        raise Unauthorized("Authentication required")
    claims = decode_access_token(credentials.credentials)
    user = await session.get(User, claims.user_id)
    if user is None or not user.is_active:
        raise Unauthorized("Authentication required")
    user_id_var.set(str(user.id))
    return user


@dataclass
class OrgContext:
    org: Organization
    membership: Membership
    user: User

    @property
    def role(self) -> str:
        return self.membership.role

    @property
    def org_id(self) -> uuid.UUID:
        return self.org.id


async def get_org_context(
    org_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> OrgContext:
    result = await session.execute(
        select(Membership, Organization)
        .join(Organization, Membership.org_id == Organization.id)
        .where(Membership.org_id == org_id, Membership.user_id == user.id)
    )
    row = result.first()
    if row is None:
        # 404 avoids confirming that a foreign organization exists.
        raise NotFound("Organization not found")
    membership, org = row
    org_id_var.set(str(org.id))
    return OrgContext(org=org, membership=membership, user=user)


def require_roles(*roles: str):
    allowed = set(roles)

    async def dependency(ctx: OrgContext = Depends(get_org_context)) -> OrgContext:
        if ctx.role not in allowed:
            raise Forbidden("Your role does not permit this action")
        return ctx

    return dependency


writer_roles = ("owner", "admin", "member")
admin_roles = ("owner", "admin")


def _normalize_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    candidate = value.strip()
    if not candidate:
        return None
    if candidate.startswith("["):
        end = candidate.find("]")
        if end != -1:
            candidate = candidate[1:end]
    elif candidate.count(":") == 1 and "." in candidate:
        host, _, port = candidate.rpartition(":")
        if port.isdigit():
            candidate = host
    try:
        address = ipaddress.ip_address(candidate.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _is_trusted(
    value: str | ipaddress.IPv4Address | ipaddress.IPv6Address,
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    address = (
        value
        if isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address))
        else _normalize_ip(value)
    )
    return address is not None and any(address in network for network in networks)


def resolve_client_ip(
    peer: str,
    forwarded_for: str | None,
    trusted_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> str:
    """Resolve the client IP without trusting attacker-supplied headers.

    X-Forwarded-For is only read when the immediate peer is in an explicitly
    trusted proxy network. The rightmost untrusted address is the real client,
    so a spoofed left-hand value cannot override it.
    """

    peer_address = _normalize_ip(peer)
    if (
        not trusted_networks
        or peer_address is None
        or not _is_trusted(peer_address, trusted_networks)
    ):
        return peer
    if not forwarded_for:
        return peer

    current: ipaddress.IPv4Address | ipaddress.IPv6Address = peer_address
    for raw in reversed(forwarded_for.split(",")):
        candidate = _normalize_ip(raw)
        if candidate is None:
            break
        if _is_trusted(current, trusted_networks):
            current = candidate
        else:
            break
    return str(current)


def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    return resolve_client_ip(
        peer,
        request.headers.get("x-forwarded-for"),
        get_settings().trusted_proxy_networks,
    )
