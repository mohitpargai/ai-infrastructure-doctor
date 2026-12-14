from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import asyncpg
import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import text

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://postgres@127.0.0.1:55432/ai_infra_doctor_test",
)

# Must be set before app.core.config is imported anywhere.
os.environ["ENVIRONMENT"] = "test"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["JWT_SECRET"] = "test-jwt-secret-" + "x" * 40
os.environ["SECRET_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ["FRONTEND_ORIGIN"] = "http://testserver"
os.environ["SSRF_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ["SSRF_ALLOW_SINGLE_LABEL_HOSTS"] = "true"
os.environ["ALLOW_PRIVATE_LLM_ENDPOINTS"] = "true"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["WORKER_POLL_SECONDS"] = "0.2"
os.environ["SSRF_ALLOWED_PORTS"] = "80,443,8080,8443"

from app.core.config import Settings  # noqa: E402
from app.db import models  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import (  # noqa: E402
    dispose_engine,
    get_sessionmaker,
    init_engine,
)


def make_settings(**overrides) -> Settings:
    values = {
        "environment": "test",
        "database_url": TEST_DATABASE_URL,
        "jwt_secret": "unit-test-jwt-secret-" + "y" * 40,
        "secret_encryption_key": Fernet.generate_key().decode(),
        "ssrf_allow_private_networks": False,
        "ssrf_allow_single_label_hosts": False,
        "ssrf_allowed_ports": "80,443",
        "frontend_origin": "http://testserver",
        "cookie_secure": False,
        "allow_private_llm_endpoints": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest_asyncio.fixture(scope="session")
async def database():
    dsn = TEST_DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        await conn.execute("CREATE SCHEMA public")
    finally:
        await conn.close()

    env = os.environ.copy()
    env["DATABASE_URL"] = TEST_DATABASE_URL
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Alembic failed:\n{result.stdout}\n{result.stderr}")

    init_engine(TEST_DATABASE_URL)
    yield
    await dispose_engine()


@pytest_asyncio.fixture(autouse=True)
async def clean_database(database):
    async with get_sessionmaker()() as session:
        tables = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
        await session.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
        await session.commit()
    from app.api.v1.auth import reset_login_limiter

    reset_login_limiter()
    yield


@pytest_asyncio.fixture
async def session(database):
    async with get_sessionmaker()() as db_session:
        yield db_session


@pytest_asyncio.fixture
async def client(database):
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", follow_redirects=False
    ) as http_client:
        yield http_client


PASSWORD = "CorrectHorseBattery1!"


async def register(
    client: httpx.AsyncClient,
    *,
    email: str = "owner@example.com",
    password: str = PASSWORD,
    full_name: str = "Owner User",
    org_name: str = "Acme Cloud",
) -> dict:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "full_name": full_name,
            "org_name": org_name,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def auth_headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}

