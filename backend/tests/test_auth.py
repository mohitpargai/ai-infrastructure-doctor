from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import pytest
from fastapi import Response

from app.api.v1.auth import _set_refresh_cookie
from app.core.security import utcnow
from app.db.models import User
from tests.conftest import PASSWORD, auth_headers, make_settings, register


async def test_register_login_me(client) -> None:
    data = await register(client)
    assert data["token_type"] == "bearer"
    assert data["user"]["email"] == "owner@example.com"
    assert data["memberships"][0]["role"] == "owner"
    assert client.cookies.get("aid_refresh")

    me = await client.get("/api/v1/auth/me", headers=auth_headers(data["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["user"]["full_name"] == "Owner User"

    login = await client.post(
        "/api/v1/auth/login", json={"email": "OWNER@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    assert login.json()["access_token"]


async def test_registration_sets_last_login_at(client, session) -> None:
    data = await register(client, email="firstlogin@example.com")
    user = await session.get(User, uuid.UUID(data["user"]["id"]))

    assert user is not None
    assert user.last_login_at is not None
    assert user.last_login_at.tzinfo is not None
    assert user.last_login_at.utcoffset().total_seconds() == 0
    assert abs((user.created_at - user.last_login_at).total_seconds()) < 5


async def test_login_updates_last_login_at(client, session) -> None:
    data = await register(client, email="loginupdate@example.com")
    user = await session.get(User, uuid.UUID(data["user"]["id"]))
    assert user is not None
    before = user.last_login_at
    assert before is not None

    await asyncio.sleep(0.02)
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": "loginupdate@example.com", "password": PASSWORD},
    )
    assert login.status_code == 200, login.text

    await session.refresh(user)
    assert user.last_login_at is not None
    assert user.last_login_at > before
    assert user.last_login_at.utcoffset().total_seconds() == 0


async def test_login_rejects_unknown_email(client) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": "missing@example.com", "password": PASSWORD},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert response.json()["error"]["message"] == "Invalid email or password"


async def test_registration_sets_http_only_refresh_cookie(client) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "cookieflags@example.com",
            "password": PASSWORD,
            "full_name": "Cookie Flags",
        },
    )
    assert response.status_code == 201, response.text
    header = response.headers["set-cookie"]
    parts = [part.strip().lower() for part in header.split(";")]

    assert any(part.startswith("aid_refresh=") for part in parts)
    assert "httponly" in parts
    assert "secure" not in parts
    assert any(part == "samesite=lax" for part in parts)
    assert any(part == "path=/api/v1/auth" for part in parts)
    assert any(part.startswith("max-age=") for part in parts)
    assert any(part.startswith("expires=") for part in parts)


def test_secure_refresh_cookie_when_enabled() -> None:
    response = Response()
    _set_refresh_cookie(
        response,
        "not-a-real-token",
        utcnow() + timedelta(days=1),
        make_settings(cookie_secure=True),
    )
    parts = [part.strip().lower() for part in response.headers["set-cookie"].split(";")]

    assert "secure" in parts
    assert "httponly" in parts
    assert any(part == "samesite=lax" for part in parts)
    assert any(part == "path=/api/v1/auth" for part in parts)


async def test_register_validation(client) -> None:
    weak = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "weak@example.com",
            "password": "short",
            "full_name": "Weak User",
        },
    )
    assert weak.status_code == 422
    assert weak.json()["error"]["code"] == "unprocessable"

    await register(client, email="dupe@example.com")
    dupe = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "dupe@example.com",
            "password": PASSWORD,
            "full_name": "Duplicate User",
        },
    )
    assert dupe.status_code == 409
    assert dupe.json()["error"]["code"] == "conflict"


async def test_login_failures_and_rate_limit(client) -> None:
    await register(client, email="target@example.com")
    for _ in range(5):
        response = await client.post(
            "/api/v1/auth/login",
            json={"email": "target@example.com", "password": "DefinitelyWrong123!"},
        )
        assert response.status_code == 401

    blocked = await client.post(
        "/api/v1/auth/login",
        json={"email": "target@example.com", "password": "DefinitelyWrong123!"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"


async def test_refresh_rotation_and_reuse_detection(client) -> None:
    await register(client, email="rotate@example.com")
    old = client.cookies.get("aid_refresh")
    assert old

    rotated = await client.post("/api/v1/auth/refresh")
    assert rotated.status_code == 200, rotated.text
    new = client.cookies.get("aid_refresh")
    assert new and new != old

    client.cookies.clear()
    client.cookies.set("aid_refresh", old)
    reused = await client.post("/api/v1/auth/refresh")
    assert reused.status_code == 401

    client.cookies.clear()
    client.cookies.set("aid_refresh", new)
    after_reuse = await client.post("/api/v1/auth/refresh")
    assert after_reuse.status_code == 401


async def test_logout_revokes_refresh(client) -> None:
    await register(client, email="logout@example.com")
    token = client.cookies.get("aid_refresh")
    assert token
    response = await client.post("/api/v1/auth/logout")
    assert response.status_code == 200

    client.cookies.set("aid_refresh", token)
    refreshed = await client.post("/api/v1/auth/refresh")
    assert refreshed.status_code == 401


async def test_protected_requires_token(client) -> None:
    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401
    bad = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer not-a-jwt"})
    assert bad.status_code == 401


async def test_refresh_rejects_foreign_origin(client) -> None:
    await register(client, email="origin@example.com")
    response = await client.post(
        "/api/v1/auth/refresh", headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403


async def test_cross_org_isolation(client, session) -> None:
    first = await register(client, email="a@example.com", org_name="Org A")
    second = await register(client, email="b@example.com", org_name="Org B")
    org_a = first["memberships"][0]["org_id"]
    org_b = second["memberships"][0]["org_id"]

    foreign = await client.get(
        f"/api/v1/orgs/{org_b}/projects", headers=auth_headers(first["access_token"])
    )
    assert foreign.status_code == 404

    own = await client.get(
        f"/api/v1/orgs/{org_a}/projects", headers=auth_headers(first["access_token"])
    )
    assert own.status_code == 200

    # Second user cannot read the first user's org either.
    reverse = await client.get(
        f"/api/v1/orgs/{org_a}/projects", headers=auth_headers(second["access_token"])
    )
    assert reverse.status_code == 404


async def test_viewer_cannot_write(client, session) -> None:
    from app.db.models import Membership

    owner = await register(client, email="owner2@example.com", org_name="Role Org")
    viewer = await register(client, email="viewer2@example.com", org_name="Viewer Org")
    org_id = owner["memberships"][0]["org_id"]
    user_id = viewer["user"]["id"]

    import uuid

    session.add(Membership(user_id=uuid.UUID(user_id), org_id=uuid.UUID(org_id), role="viewer"))
    await session.commit()

    read = await client.get(
        f"/api/v1/orgs/{org_id}/projects", headers=auth_headers(viewer["access_token"])
    )
    assert read.status_code == 200

    write = await client.post(
        f"/api/v1/orgs/{org_id}/projects",
        headers=auth_headers(viewer["access_token"]),
        json={"name": "Not allowed"},
    )
    assert write.status_code == 403
