from __future__ import annotations

import ipaddress

import pytest
from cryptography.fernet import Fernet

from tests.conftest import make_settings


def production_settings(**overrides):
    values = {
        "environment": "production",
        "jwt_secret": "p" * 48,
        "secret_encryption_key": Fernet.generate_key().decode(),
        "frontend_origin": "https://app.example.com",
        "cookie_secure": True,
        "allowed_hosts": "app.example.com",
        "docs_enabled": False,
    }
    values.update(overrides)
    return make_settings(**values)


def test_production_accepts_explicit_hosts_and_disabled_docs() -> None:
    settings = production_settings(trusted_proxy_ips="172.30.0.0/24, 10.0.0.0/8")

    assert settings.is_production
    assert settings.allowed_hosts_list == ["app.example.com"]
    assert settings.trusted_proxy_networks == (
        ipaddress.ip_network("172.30.0.0/24"),
        ipaddress.ip_network("10.0.0.0/8"),
    )


def test_production_rejects_wildcard_allowed_hosts() -> None:
    with pytest.raises(ValueError, match="ALLOWED_HOSTS"):
        production_settings(allowed_hosts="*")


def test_production_rejects_enabled_docs() -> None:
    with pytest.raises(ValueError, match="DOCS_ENABLED"):
        production_settings(docs_enabled=True)


def test_production_requires_secure_cookies() -> None:
    with pytest.raises(ValueError, match="COOKIE_SECURE"):
        production_settings(cookie_secure=False)


def test_production_requires_https_origin() -> None:
    with pytest.raises(ValueError, match="FRONTEND_ORIGIN"):
        production_settings(frontend_origin="http://app.example.com")


def test_production_rejects_invalid_trusted_proxy_cidr() -> None:
    with pytest.raises(ValueError, match="TRUSTED_PROXY_IPS"):
        production_settings(trusted_proxy_ips="not-a-network")


def test_trusted_proxy_networks_empty_by_default() -> None:
    settings = make_settings(trusted_proxy_ips="")

    assert settings.trusted_proxy_networks == ()


def test_development_allows_defaults() -> None:
    settings = make_settings()

    assert settings.allowed_hosts_list == ["*"]
    assert settings.docs_enabled is True
