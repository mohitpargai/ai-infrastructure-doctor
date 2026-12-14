from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import urllib.parse
from dataclasses import dataclass
from typing import Awaitable, Callable

from app.core.config import Settings, get_settings

Resolver = Callable[[str, int], Awaitable[list[str]]]

_BLOCKED_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home.arpa",
    ".test",
    ".invalid",
    ".example",
)

# Ranges that are never legitimate diagnostic targets. `is_global` already covers
# most of these; the explicit list documents intent and protects against stdlib
# classification changes.
_DENIED_V4 = tuple(
    ipaddress.ip_network(value)
    for value in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.88.99.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
    )
)
_DENIED_V6 = tuple(
    ipaddress.ip_network(value)
    for value in (
        "::/128",
        "::1/128",
        "64:ff9b::/96",  # NAT64
        "100::/64",
        "2001::/32",  # Teredo
        "2001:db8::/32",
        "2002::/16",  # 6to4
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
)
_DENIED_EXACT = {
    ipaddress.ip_address("169.254.169.254"),  # AWS/GCP/Azure metadata
    ipaddress.ip_address("100.100.100.200"),  # Alibaba metadata
    ipaddress.ip_address("fd00:ec2::254"),  # AWS IMDSv6
}
_NUMERIC_HOST_RE = re.compile(r"^(0x[0-9a-f]+|\d+)$", re.IGNORECASE)
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class SSRFError(ValueError):
    """Raised when a URL violates the outbound request policy."""

    def __init__(self, message: str, *, code: str = "ssrf_blocked"):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(frozen=True)
class ValidatedURL:
    url: str
    scheme: str
    host: str
    port: int
    ip: str | None
    all_ips: tuple[str, ...]

    @property
    def host_for_url(self) -> str:
        return f"[{self.host}]" if ":" in self.host else self.host


def is_forbidden_ip(value: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return True

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_forbidden_ip(ip.ipv4_mapped)

    if ip in _DENIED_EXACT:
        return True
    networks = _DENIED_V4 if ip.version == 4 else _DENIED_V6
    if any(ip in network for network in networks):
        return True
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast:
        return True
    if ip.is_reserved or ip.is_unspecified:
        return True
    return not ip.is_global


def _parse_port(parsed: urllib.parse.SplitResult, scheme: str) -> int:
    try:
        port = parsed.port
    except ValueError as exc:
        raise SSRFError("Invalid port in URL", code="invalid_port") from exc
    if port is None:
        return 443 if scheme == "https" else 80
    return port


def _normalize_host(hostname: str, *, allow_single_label: bool) -> tuple[str, ipaddress._BaseAddress | None]:
    host = hostname.strip().rstrip(".")
    if not host:
        raise SSRFError("URL must include a hostname", code="invalid_host")
    if "%" in host:
        raise SSRFError("Percent-encoded or zone-scoped hosts are not allowed", code="invalid_host")
    if any(ord(ch) < 33 or ord(ch) == 127 for ch in host):
        raise SSRFError("Hostname contains control characters", code="invalid_host")

    try:
        ip = ipaddress.ip_address(host)
        return ip.compressed, ip
    except ValueError:
        pass

    if ":" in host:
        raise SSRFError("Malformed hostname", code="invalid_host")

    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise SSRFError("Hostname is not valid IDNA", code="invalid_host") from exc

    if len(ascii_host) > 253:
        raise SSRFError("Hostname is too long", code="invalid_host")

    labels = ascii_host.split(".")
    if any(not _DOMAIN_LABEL_RE.match(label) for label in labels):
        raise SSRFError("Hostname contains an invalid label", code="invalid_host")
    if all(_NUMERIC_HOST_RE.match(label) for label in labels):
        raise SSRFError("Obfuscated IP addresses are not allowed", code="invalid_host")
    if ascii_host == "localhost" or any(
        ascii_host == suffix[1:] or ascii_host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES
    ):
        raise SSRFError("Internal hostnames are not allowed", code="blocked_host")
    if "." not in ascii_host and not allow_single_label:
        raise SSRFError("Single-label hostnames are not allowed", code="blocked_host")
    return ascii_host, None


def _rebuild_url(scheme: str, host: str, port: int, path: str, query: str) -> str:
    netloc = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    if port != default_port:
        netloc = f"{netloc}:{port}"
    return urllib.parse.urlunsplit((scheme, netloc, path or "/", query, ""))


async def _system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and sockaddr[0] not in addresses:
            addresses.append(str(sockaddr[0]))
    return addresses


async def validate_url(
    raw_url: str,
    settings: Settings | None = None,
    *,
    resolver: Resolver | None = None,
    allow_private: bool | None = None,
    allow_single_label: bool | None = None,
    resolve: bool = True,
    require_https: bool = False,
) -> ValidatedURL:
    """Validate a user-supplied URL and resolve it to a pinned, globally routable IP.

    Every DNS answer must be globally routable: a split-horizon answer containing a
    private address fails the request instead of silently picking a public one.
    """

    settings = settings or get_settings()
    allow_private = settings.ssrf_allow_private_networks if allow_private is None else allow_private
    allow_single_label = (
        settings.ssrf_allow_single_label_hosts
        if allow_single_label is None
        else allow_single_label
    )

    if not isinstance(raw_url, str):
        raise SSRFError("URL must be a string", code="invalid_url")
    url = raw_url.strip()
    if not url:
        raise SSRFError("URL is required", code="invalid_url")
    if len(url) > 2048:
        raise SSRFError("URL is too long (max 2048 characters)", code="invalid_url")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise SSRFError("URL contains control characters", code="invalid_url")
    if "\\" in url:
        raise SSRFError("Backslashes are not allowed in URLs", code="invalid_url")

    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise SSRFError("Malformed URL", code="invalid_url") from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise SSRFError("Only http and https URLs are supported", code="invalid_scheme")
    if require_https and scheme != "https":
        raise SSRFError("HTTPS is required for this endpoint", code="https_required")
    if not parsed.netloc or not parsed.hostname:
        raise SSRFError("URL must include a hostname", code="invalid_url")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SSRFError("Credentials in URLs are not allowed", code="invalid_url")

    port = _parse_port(parsed, scheme)
    allowed_ports = set(settings.allowed_ports)
    if port not in allowed_ports and not allow_private:
        raise SSRFError(
            f"Port {port} is not allowed by the outbound policy",
            code="port_not_allowed",
        )

    host, literal_ip = _normalize_host(parsed.hostname, allow_single_label=allow_single_label)
    path = parsed.path or "/"
    normalized = _rebuild_url(scheme, host, port, path, parsed.query)

    if literal_ip is not None:
        if not allow_private and is_forbidden_ip(literal_ip):
            raise SSRFError("Private, reserved or metadata addresses are not allowed")
        return ValidatedURL(
            url=normalized,
            scheme=scheme,
            host=host,
            port=port,
            ip=literal_ip.compressed,
            all_ips=(literal_ip.compressed,),
        )

    if not resolve:
        return ValidatedURL(
            url=normalized, scheme=scheme, host=host, port=port, ip=None, all_ips=()
        )

    resolve_fn = resolver or _system_resolver
    try:
        addresses = await resolve_fn(host, port)
    except (socket.gaierror, OSError) as exc:
        raise SSRFError("Hostname could not be resolved", code="dns_resolution_failed") from exc
    if not addresses:
        raise SSRFError("Hostname resolved to no addresses", code="dns_resolution_failed")

    unique: list[str] = []
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise SSRFError("Resolver returned an invalid address", code="dns_resolution_failed") from exc
        if not allow_private and is_forbidden_ip(ip):
            raise SSRFError(
                "Hostname resolves to a private, reserved or metadata address",
                code="blocked_address",
            )
        if ip.compressed not in unique:
            unique.append(ip.compressed)

    if not unique:
        raise SSRFError("Hostname resolved to no usable addresses", code="dns_resolution_failed")

    return ValidatedURL(
        url=normalized,
        scheme=scheme,
        host=host,
        port=port,
        ip=unique[0],
        all_ips=tuple(unique),
    )


async def validate_llm_base_url(raw_url: str, settings: Settings) -> ValidatedURL:
    """Validate an operator-supplied LLM base URL.

    Self-hosted providers on private networks are only allowed when the operator
    explicitly enables ALLOW_PRIVATE_LLM_ENDPOINTS.
    """
    allow_private = settings.allow_private_llm_endpoints
    return await validate_url(
        raw_url,
        settings,
        allow_private=allow_private,
        allow_single_label=allow_private,
        resolve=not allow_private,
        require_https=not allow_private,
    )
