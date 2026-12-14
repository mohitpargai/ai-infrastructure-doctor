from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin, urlsplit

import dns.asyncresolver
import dns.exception

from app.core.config import Settings
from app.services.fetcher import FetchError, FetchResult, safe_fetch
from app.services.ssrf import Resolver, SSRFError

DNS_AUX_TIMEOUT_SECONDS = 3.0
ROBOTS_MAX_BYTES = 200_000
SITEMAP_MAX_BYTES = 500_000
SENSITIVE_MAX_BYTES = 128_000
SENSITIVE_MAX_REDIRECTS = 2


async def resolve_dns(host: str, port: int) -> dict[str, list[str]]:
    """Resolve a host with the system resolver and enrich with CNAME/NS data.

    The system resolver is authoritative here because the SSRF guard and the HTTP
    client use it. dnspython is only used for best-effort CNAME/NS enrichment.
    """

    info: dict[str, list[str]] = {"a": [], "aaaa": [], "cname": [], "nameservers": []}
    try:
        ipaddress.ip_address(host)
        is_literal = True
    except ValueError:
        is_literal = False

    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
    for family, _, _, _, sockaddr in infos:
        if not sockaddr:
            continue
        address = str(sockaddr[0])
        bucket = "a" if family == socket.AF_INET else "aaaa"
        if address not in info[bucket]:
            info[bucket].append(address)

    if is_literal:
        return info

    try:
        async with asyncio.timeout(DNS_AUX_TIMEOUT_SECONDS):
            resolver = dns.asyncresolver.Resolver()
            cname, nameservers = await asyncio.gather(
                _lookup_cname(resolver, host),
                _lookup_nameservers(resolver, host),
            )
    except (TimeoutError, dns.exception.DNSException, OSError):
        return info

    info["cname"] = cname
    info["nameservers"] = nameservers
    return info


async def _lookup_cname(resolver: dns.asyncresolver.Resolver, host: str) -> list[str]:
    try:
        answer = await resolver.resolve(host, "CNAME", lifetime=2.0, raise_on_no_answer=False)
    except (dns.exception.DNSException, OSError):
        return []
    if answer.rrset is None:
        return []
    return _unique(str(record.target).rstrip(".") for record in answer.rrset)


async def _lookup_nameservers(resolver: dns.asyncresolver.Resolver, host: str) -> list[str]:
    labels = host.split(".")
    # Try the host itself and its parent zones, but never query the bare TLD.
    for index in range(max(1, len(labels) - 1)):
        zone = ".".join(labels[index:])
        try:
            answer = await resolver.resolve(zone, "NS", lifetime=1.5)
        except (dns.exception.DNSException, OSError):
            continue
        nameservers = _unique(str(record.target).rstrip(".") for record in answer)
        if nameservers:
            return nameservers
    return []


def _unique(values) -> list[str]:
    result: list[str] = []
    for value in values:
        value = str(value).strip()
        if value and value not in result:
            result.append(value)
    return result


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _sitemap_from_robots(body: bytes | None) -> str | None:
    if not body:
        return None
    text = body[:ROBOTS_MAX_BYTES].decode("utf-8", errors="replace")
    for line in text.splitlines():
        if line.lower().startswith("sitemap:"):
            value = line.split(":", 1)[1].strip()
            if value:
                return value
    return None


async def fetch_robots_and_sitemap(
    url: str,
    settings: Settings,
    resolver: Resolver | None,
    semaphore: asyncio.Semaphore,
) -> tuple[FetchResult | None, FetchResult | None]:
    origin = _origin(url)

    async def get(target: str, max_bytes: int) -> FetchResult:
        async with semaphore:
            return await safe_fetch(
                target,
                settings=settings,
                resolver=resolver,
                read_body=True,
                max_body_bytes=max_bytes,
            )

    try:
        robots = await get(urljoin(origin + "/", "robots.txt"), ROBOTS_MAX_BYTES)
    except (FetchError, SSRFError):
        return None, None

    sitemap_url = _sitemap_from_robots(robots.body) if robots.status_code == 200 else None
    if sitemap_url is None:
        sitemap_url = urljoin(origin + "/", "sitemap.xml")
    else:
        sitemap_url = urljoin(origin + "/", sitemap_url)

    try:
        sitemap = await get(sitemap_url, SITEMAP_MAX_BYTES)
    except (FetchError, SSRFError):
        sitemap = None
    return robots, sitemap


async def sample_availability(
    url: str,
    samples: int,
    settings: Settings,
    resolver: Resolver | None,
    semaphore: asyncio.Semaphore,
) -> list[dict[str, Any]]:
    if samples <= 0:
        return []

    async def one() -> dict[str, Any]:
        async with semaphore:
            try:
                result = await safe_fetch(
                    url,
                    settings=settings,
                    resolver=resolver,
                    method="GET",
                    read_body=False,
                    max_redirects=min(2, settings.ssrf_max_redirects),
                )
            except (FetchError, SSRFError) as exc:
                return {"ok": False, "error": getattr(exc, "code", "fetch_failed")}
        ok = result.status_code < 500 and result.status_code not in {408, 429}
        return {
            "ok": ok,
            "status": result.status_code,
            "latency_ms": result.elapsed_ms,
            "error": None if ok else f"http_{result.status_code}",
        }

    return list(await asyncio.gather(*(one() for _ in range(samples))))


def _looks_like_html(body: bytes) -> bool:
    head = body[:1024].lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html") or b"<head" in head


def _git_head(body: bytes) -> bool:
    value = body.strip()
    return value.startswith(b"ref: refs/") or bool(re.fullmatch(rb"[0-9a-fA-F]{40}", value))


def _git_config(body: bytes) -> bool:
    lowered = body.lower()
    return b"[core]" in lowered and b"repositoryformatversion" in lowered


def _dotenv(body: bytes) -> bool:
    if _looks_like_html(body):
        return False
    matches = re.findall(rb"(?m)^[A-Z][A-Z0-9_]{2,}\s*=", body)
    return len(matches) >= 2


def _wp_config_backup(body: bytes) -> bool:
    return b"<?php" in body and b"db_password" in body.lower()


def _apache_status(body: bytes) -> bool:
    return b"apache server status" in body.lower()


def _phpinfo(body: bytes) -> bool:
    return b"<title>phpinfo()" in body.lower()


def _sql_dump(body: bytes) -> bool:
    lowered = body.lower()
    if _looks_like_html(body):
        return False
    return b"create table" in lowered and (b"insert into" in lowered or b"drop table" in lowered)


def _ds_store(body: bytes) -> bool:
    return body.startswith(b"\x00\x00\x00\x01Bud1")


def _aws_credentials(body: bytes) -> bool:
    lowered = body.lower()
    return b"[default]" in lowered and b"aws_access_key_id" in lowered


def _htpasswd(body: bytes) -> bool:
    if _looks_like_html(body):
        return False
    return bool(re.search(rb"(?m)^[^:\r\n]{1,64}:(\$apr1\$|\$2[aby]\$|\{SHA\}|[A-Za-z0-9./]{13}$)", body))


def _spring_actuator_env(body: bytes) -> bool:
    return b'"propertysources"' in body.lower()


SENSITIVE_PROBES: tuple[tuple[str, str, Callable[[bytes], bool]], ...] = (
    ("/.git/HEAD", "git_head", _git_head),
    ("/.git/config", "git_config", _git_config),
    ("/.env", "dotenv", _dotenv),
    ("/.env.production", "dotenv", _dotenv),
    ("/wp-config.php.bak", "wp_config_backup", _wp_config_backup),
    ("/server-status", "apache_status", _apache_status),
    ("/phpinfo.php", "phpinfo", _phpinfo),
    ("/backup.sql", "sql_dump", _sql_dump),
    ("/.DS_Store", "ds_store", _ds_store),
    ("/.aws/credentials", "aws_credentials", _aws_credentials),
    ("/.htpasswd", "htpasswd", _htpasswd),
    ("/actuator/env", "spring_actuator_env", _spring_actuator_env),
)


async def probe_sensitive_paths(
    url: str,
    settings: Settings,
    resolver: Resolver | None,
    semaphore: asyncio.Semaphore,
) -> list[dict[str, Any]]:
    origin = _origin(url)

    async def one(path: str, label: str, matcher: Callable[[bytes], bool]) -> dict[str, Any]:
        target = urljoin(origin + "/", path.lstrip("/"))
        async with semaphore:
            try:
                result = await safe_fetch(
                    target,
                    settings=settings,
                    resolver=resolver,
                    read_body=True,
                    max_body_bytes=SENSITIVE_MAX_BYTES,
                    max_redirects=SENSITIVE_MAX_REDIRECTS,
                )
            except (FetchError, SSRFError) as exc:
                return {"path": path, "error": getattr(exc, "code", "fetch_failed"), "confirmed": False}
        body = result.body or b""
        confirmed = result.status_code == 200 and bool(body) and matcher(body)
        return {
            "path": path,
            "label": label,
            "status": result.status_code,
            "content_type": result.content_type,
            "bytes": len(body),
            "confirmed": confirmed,
        }

    results = await asyncio.gather(*(one(*probe) for probe in SENSITIVE_PROBES))
    return list(results)
