from __future__ import annotations

import ipaddress
import socket

import pytest

from app.services.ssrf import (
    SSRFError,
    is_forbidden_ip,
    validate_llm_base_url,
    validate_url,
)
from tests.conftest import make_settings


@pytest.mark.parametrize(
    "value",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.100.100.200",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fd00:ec2::254",
        "fe80::1",
        "fc00::1",
        "2001:db8::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
    ],
)
def test_forbidden_ip_ranges(value: str) -> None:
    assert is_forbidden_ip(value) is True


@pytest.mark.parametrize(
    "value",
    ["8.8.8.8", "93.184.216.34", "1.1.1.1", "2606:4700:4700::1111", "2001:4860:4860::8888"],
)
def test_global_ip_allowed(value: str) -> None:
    assert is_forbidden_ip(value) is False


async def test_rejects_non_http_schemes(settings) -> None:
    for url in ("file:///etc/passwd", "ftp://example.com/x", "gopher://example.com:70/"):
        with pytest.raises(SSRFError) as exc:
            await validate_url(url, settings)
        assert exc.value.code == "invalid_scheme"


async def test_rejects_userinfo(settings) -> None:
    with pytest.raises(SSRFError) as exc:
        await validate_url("https://user:pass@example.com/", settings)
    assert exc.value.code == "invalid_url"


async def test_rejects_backslash_and_control_chars(settings) -> None:
    with pytest.raises(SSRFError):
        await validate_url("https://example.com\\@127.0.0.1/", settings)
    with pytest.raises(SSRFError):
        await validate_url("https://example.com/\x00", settings)


async def test_rejects_localhost_and_internal_names(settings) -> None:
    for url in (
        "http://localhost/",
        "http://app.localhost/",
        "http://printer.local/",
        "http://metadata.google.internal/",
        "http://db.internal/",
        "http://router.lan/",
        "http://intranet/",
    ):
        with pytest.raises(SSRFError):
            await validate_url(url, settings)


async def test_rejects_obfuscated_ip_forms(settings) -> None:
    for url in (
        "http://2130706433/",
        "http://0x7f000001/",
        "http://127.1/",
        "http://0177.0.0.1/",
        "http://0x7f.0x0.0x0.0x1/",
        "http://%31%32%37.0.0.1/",
    ):
        with pytest.raises(SSRFError):
            await validate_url(url, settings)


async def test_rejects_private_ip_literal(settings) -> None:
    with pytest.raises(SSRFError) as exc:
        await validate_url("http://127.0.0.1:8080/", settings)
    assert exc.value.code in {"port_not_allowed", "ssrf_blocked"}


async def test_rejects_disallowed_port(settings) -> None:
    with pytest.raises(SSRFError) as exc:
        await validate_url("https://example.com:8443/", settings)
    assert exc.value.code == "port_not_allowed"


async def test_accepts_public_ip_literal(settings) -> None:
    result = await validate_url("https://93.184.216.34/path?q=1#fragment", settings)
    assert result.ip == "93.184.216.34"
    assert result.host == "93.184.216.34"
    assert result.url == "https://93.184.216.34/path?q=1"
    assert result.port == 443


async def test_fragment_is_dropped(settings) -> None:
    result = await validate_url("https://93.184.216.34/?a=1#top", settings)
    assert "#" not in result.url
    assert result.url.endswith("/?a=1")


async def test_dns_returns_mixed_private_fails(settings) -> None:
    async def resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34", "10.0.0.5"]

    with pytest.raises(SSRFError) as exc:
        await validate_url("https://example.com/", settings, resolver=resolver)
    assert exc.value.code == "blocked_address"


async def test_dns_failure(settings) -> None:
    async def resolver(host: str, port: int) -> list[str]:
        raise socket.gaierror("nope")

    with pytest.raises(SSRFError) as exc:
        await validate_url("https://example.com/", settings, resolver=resolver)
    assert exc.value.code == "dns_resolution_failed"


async def test_dns_pins_first_global_address(settings) -> None:
    async def resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34", "1.1.1.1"]

    result = await validate_url("https://example.com/", settings, resolver=resolver)
    assert result.ip == "93.184.216.34"
    assert set(result.all_ips) == {"93.184.216.34", "1.1.1.1"}
    assert result.url == "https://example.com/"


async def test_private_mode_allows_local(settings) -> None:
    local = make_settings(ssrf_allow_private_networks=True, ssrf_allow_single_label_hosts=True)
    result = await validate_url("http://127.0.0.1:9123/health", local)
    assert result.ip == "127.0.0.1"
    assert result.port == 9123


async def test_llm_provider_requires_https_by_default(settings) -> None:
    with pytest.raises(SSRFError) as exc:
        await validate_llm_base_url("http://93.184.216.34/v1", settings)
    assert exc.value.code == "https_required"


async def test_llm_private_provider_allowed_with_flag(settings) -> None:
    local = make_settings(allow_private_llm_endpoints=True)
    result = await validate_llm_base_url("http://127.0.0.1:11434/v1", local)
    assert result.host == "127.0.0.1"
    assert result.port == 11434


def test_ipaddress_sanity() -> None:
    assert ipaddress.ip_address("8.8.8.8").is_global
