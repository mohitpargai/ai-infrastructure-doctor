from __future__ import annotations

import asyncio
import ipaddress
import ssl
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpcore
import httpx
import certifi
from cryptography import x509
from cryptography.x509.oid import NameOID
from httpx._config import create_ssl_context

from app.core.config import Settings, get_settings
from app.services.ssrf import (
    Resolver,
    SSRFError,
    ValidatedURL,
    is_forbidden_ip,
    validate_url,
)

REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_HEADER_VALUE = 8192
MAX_HEADERS = 120


class FetchError(ValueError):
    def __init__(self, message: str, *, code: str = "fetch_failed", url: str | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.url = url


@dataclass
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    reason_phrase: str
    headers: dict[str, list[str]]
    body: bytes | None
    body_bytes: int
    body_truncated: bool
    elapsed_ms: int
    ttfb_ms: int
    http_version: str
    encoding: str
    peer_ip: str | None
    redirects: list[dict[str, Any]] = field(default_factory=list)
    dns_ms: int = 0
    connect_ms: int = 0

    def header(self, name: str) -> str | None:
        values = self.headers.get(name.lower())
        if not values:
            return None
        return ", ".join(values)

    def header_all(self, name: str) -> list[str]:
        return list(self.headers.get(name.lower(), []))

    @property
    def content_type(self) -> str:
        raw = self.header("content-type") or ""
        return raw.split(";", 1)[0].strip().lower()

    @property
    def is_html(self) -> bool:
        return self.content_type in {"text/html", "application/xhtml+xml"}


class PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """httpcore backend that only dials pre-validated IP addresses.

    This closes the DNS-rebinding window between validation and connection. The
    hostname remains the HTTP Host and TLS SNI name, so certificate verification
    is still performed against the requested hostname.
    """

    def __init__(
        self,
        pins: dict[str, str],
        *,
        allowed_ports: set[int],
        allow_private: bool,
    ):
        self._pins = {host.lower(): ip for host, ip in pins.items()}
        self._allowed_ports = allowed_ports
        self._allow_private = allow_private
        self._inner = httpcore.AnyIOBackend()
        self.last_peer: str | None = None

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        hostname = host.decode() if isinstance(host, bytes) else host
        pinned = self._pins.get(hostname.lower())
        if pinned is None:
            raise httpcore.ConnectError(
                f"Refusing to connect to unpinned host {hostname!r}"
            )
        if port not in self._allowed_ports and not self._allow_private:
            raise httpcore.ConnectError(f"Refusing to connect to disallowed port {port}")
        if not self._allow_private and is_forbidden_ip(pinned):
            raise httpcore.ConnectError("Refusing to connect to a non-public address")

        stream = await self._inner.connect_tcp(
            pinned, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )
        try:
            server_addr = stream.get_extra_info("server_addr")
            if isinstance(server_addr, tuple) and server_addr:
                self.last_peer = str(server_addr[0])
            elif server_addr:
                self.last_peer = str(server_addr)
        except Exception:  # noqa: BLE001 - peer metadata is best-effort
            self.last_peer = None
        return stream

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("Unix sockets are not permitted for outbound fetches")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class PinnedTransport(httpx.AsyncHTTPTransport):
    def __init__(self, validated: ValidatedURL, settings: Settings):
        super().__init__(
            verify=True,
            trust_env=False,
            http1=True,
            http2=True,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
            retries=0,
        )
        assert validated.ip is not None
        self.backend = PinnedNetworkBackend(
            {validated.host: validated.ip},
            allowed_ports=set(settings.allowed_ports),
            allow_private=settings.ssrf_allow_private_networks,
        )
        ssl_context = create_ssl_context(verify=True, cert=None, trust_env=False)
        # Rebuild the pool with our pinning backend. httpx does not expose this
        # constructor argument, so the version is pinned in pyproject.toml and
        # covered by integration tests.
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=1,
            max_keepalive_connections=0,
            keepalive_expiry=0.0,
            http1=True,
            http2=True,
            retries=0,
            network_backend=self.backend,
        )


def _collect_headers(response: httpx.Response) -> dict[str, list[str]]:
    headers: dict[str, list[str]] = {}
    for key, value in response.headers.multi_items():
        name = key.lower()
        if len(headers) >= MAX_HEADERS and name not in headers:
            continue
        headers.setdefault(name, []).append(value[:MAX_HEADER_VALUE])
    return headers


def _peer_ip(result_extensions: dict[str, Any], backend: PinnedNetworkBackend) -> str | None:
    stream = result_extensions.get("network_stream")
    if stream is not None:
        try:
            addr = stream.get_extra_info("server_addr")
            if isinstance(addr, tuple) and addr:
                return str(addr[0])
            if addr:
                return str(addr)
        except Exception:  # noqa: BLE001
            pass
    return backend.last_peer


def _normalize_ip(value: str) -> str | None:
    try:
        return ipaddress.ip_address(value.split("%", 1)[0]).compressed
    except ValueError:
        return None


async def _request_once(
    validated: ValidatedURL,
    settings: Settings,
    *,
    method: str,
    read_body: bool,
    extra_headers: dict[str, str] | None,
    max_body_bytes: int | None = None,
) -> FetchResult:
    transport = PinnedTransport(validated, settings)
    timeout = httpx.Timeout(
        connect=settings.ssrf_connect_timeout_seconds,
        read=settings.ssrf_read_timeout_seconds,
        write=settings.ssrf_read_timeout_seconds,
        pool=settings.ssrf_connect_timeout_seconds,
    )
    request_headers = {
        "User-Agent": settings.user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.8",
        "Connection": "close",
    }
    if extra_headers:
        request_headers.update(extra_headers)

    started = time.perf_counter()
    ttfb_ms = 0
    status_code = 0
    reason = ""
    headers: dict[str, list[str]] = {}
    body = bytearray()
    truncated = False
    http_version = ""
    peer: str | None = None
    encoding = "utf-8"

    try:
        async with asyncio.timeout(settings.ssrf_total_timeout_seconds):
            async with httpx.AsyncClient(
                transport=transport,
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
                http2=True,
            ) as client:
                async with client.stream(
                    method, validated.url, headers=request_headers
                ) as response:
                    ttfb_ms = int((time.perf_counter() - started) * 1000)
                    status_code = response.status_code
                    reason = response.reason_phrase
                    headers = _collect_headers(response)
                    http_version = response.http_version
                    encoding = response.encoding or "utf-8"
                    peer = _peer_ip(response.extensions, transport.backend)

                    if peer and _normalize_ip(peer) not in {
                        _normalize_ip(item) for item in validated.all_ips
                    }:
                        raise FetchError(
                            "Connected peer did not match the validated address",
                            code="peer_mismatch",
                            url=validated.url,
                        )

                    if method != "HEAD" and read_body:
                        limit = max_body_bytes or settings.ssrf_max_body_bytes
                        async for chunk in response.aiter_bytes():
                            if len(body) + len(chunk) > limit:
                                body.extend(chunk[: limit - len(body)])
                                truncated = True
                                break
                            body.extend(chunk)
    except TimeoutError as exc:
        raise FetchError("Request timed out", code="timeout", url=validated.url) from exc
    except (httpx.TimeoutException,) as exc:
        raise FetchError("Request timed out", code="timeout", url=validated.url) from exc
    except httpx.ConnectError as exc:
        raise FetchError(
            f"Connection failed: {exc.__class__.__name__}", code="connect_error", url=validated.url
        ) from exc
    except httpx.HTTPError as exc:
        raise FetchError(
            f"HTTP transport error: {exc.__class__.__name__}", code="http_error", url=validated.url
        ) from exc

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return FetchResult(
        requested_url=validated.url,
        final_url=validated.url,
        status_code=status_code,
        reason_phrase=reason,
        headers=headers,
        body=bytes(body) if read_body and method != "HEAD" else None,
        body_bytes=len(body),
        body_truncated=truncated,
        elapsed_ms=elapsed_ms,
        ttfb_ms=ttfb_ms,
        http_version=http_version,
        encoding=encoding,
        peer_ip=peer,
    )


async def safe_fetch(
    url: str,
    *,
    settings: Settings | None = None,
    method: str = "GET",
    max_redirects: int | None = None,
    read_body: bool = True,
    resolver: Resolver | None = None,
    extra_headers: dict[str, str] | None = None,
    max_body_bytes: int | None = None,
) -> FetchResult:
    """Fetch a URL with per-hop SSRF validation and IP pinning.

    Redirects are followed manually so every hop is re-resolved and re-pinned.
    """

    settings = settings or get_settings()
    method = method.upper()
    if method not in {"GET", "HEAD"}:
        raise FetchError("Only GET and HEAD are supported", code="invalid_method")
    max_redirects = settings.ssrf_max_redirects if max_redirects is None else max_redirects
    if max_redirects < 0:
        raise FetchError("max_redirects must be >= 0", code="invalid_argument")

    original_url = url
    current_url = url
    visited: set[str] = set()
    redirects: list[dict[str, Any]] = []
    dns_total_ms = 0

    for hop in range(max_redirects + 1):
        validation_started = time.perf_counter()
        validated = await validate_url(
            current_url,
            settings,
            resolver=resolver,
            allow_private=settings.ssrf_allow_private_networks,
        )
        dns_total_ms += int((time.perf_counter() - validation_started) * 1000)

        if validated.url in visited:
            raise FetchError("Redirect loop detected", code="redirect_loop", url=current_url)
        visited.add(validated.url)

        result = await _request_once(
            validated,
            settings,
            method=method,
            read_body=read_body,
            extra_headers=extra_headers,
            max_body_bytes=max_body_bytes,
        )
        result.dns_ms = dns_total_ms
        result.requested_url = original_url

        location = result.header("location")
        if result.status_code in REDIRECT_STATUSES and location and hop < max_redirects:
            next_url = urllib.parse.urljoin(validated.url, location)
            redirects.append(
                {
                    "from_url": validated.url,
                    "status_code": result.status_code,
                    "to_url": next_url,
                    "downgrade": validated.scheme == "https"
                    and urllib.parse.urlsplit(next_url).scheme == "http",
                    # Retained in memory so the cookie check can inspect attributes
                    # set on redirect responses. Checks redact values before storing.
                    "set_cookie": result.header_all("set-cookie"),
                }
            )
            current_url = next_url
            continue

        result.redirects = redirects
        return result

    raise FetchError("Too many redirects", code="too_many_redirects", url=original_url)


@dataclass
class TlsInfo:
    version: str | None
    cipher: str | None
    alpn: str | None
    subject: str | None
    issuer: str | None
    not_before: str | None
    not_after: str | None
    days_remaining: int | None
    sans: list[str]
    serial: str | None
    verified: bool
    verification_error: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "cipher": self.cipher,
            "alpn": self.alpn,
            "subject": self.subject,
            "issuer": self.issuer,
            "not_before": self.not_before,
            "not_after": self.not_after,
            "days_remaining": self.days_remaining,
            "sans": self.sans,
            "serial": self.serial,
            "verified": self.verified,
            "verification_error": self.verification_error,
        }


def _cert_name_attr(name: x509.Name, oid: x509.ObjectIdentifier) -> str | None:
    attrs = name.get_attributes_for_oid(oid)
    return attrs[0].value if attrs else None


def _extract_tls(
    ssl_object: ssl.SSLSocket, *, verified: bool, verification_error: str | None
) -> TlsInfo:
    der = ssl_object.getpeercert(binary_form=True)
    cert = x509.load_der_x509_certificate(der) if der else None
    now = datetime.now(timezone.utc)

    subject = issuer = serial = not_before = not_after = None
    sans: list[str] = []
    days_remaining: int | None = None
    if cert is not None:
        subject = cert.subject.rfc4514_string()
        issuer = cert.issuer.rfc4514_string()
        serial = format(cert.serial_number, "x")
        nb = cert.not_valid_before_utc
        na = cert.not_valid_after_utc
        not_before = nb.isoformat()
        not_after = na.isoformat()
        days_remaining = int((na - now).total_seconds() // 86400)
        try:
            san_ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
            sans = [str(name.value) for name in san_ext.value]
        except x509.ExtensionNotFound:
            sans = []

    cipher = ssl_object.cipher()
    return TlsInfo(
        version=ssl_object.version(),
        cipher=cipher[0] if cipher else None,
        alpn=ssl_object.selected_alpn_protocol(),
        subject=subject,
        issuer=issuer,
        not_before=not_before,
        not_after=not_after,
        days_remaining=days_remaining,
        sans=sans,
        serial=serial,
        verified=verified,
        verification_error=verification_error,
    )


async def inspect_tls(
    host: str,
    ip: str,
    port: int = 443,
    *,
    timeout: float = 10.0,
    verify: bool = True,
) -> TlsInfo:
    """Inspect a TLS endpoint, connecting to a pre-validated IP with SNI for `host`.

    When verification fails we re-connect without verification to report certificate
    details, but `verified` stays false and the error is preserved.
    """

    async def _handshake(do_verify: bool) -> TlsInfo:
        if do_verify:
            # Match httpx's trust store so the diagnostic agrees with the fetcher.
            context = ssl.create_default_context(cafile=certifi.where())
        else:
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        context.set_alpn_protocols(["h2", "http/1.1"])
        try:
            async with asyncio.timeout(timeout):
                reader, writer = await asyncio.open_connection(
                    host=ip,
                    port=port,
                    ssl=context,
                    server_hostname=host,
                    ssl_handshake_timeout=timeout,
                )
        except (ssl.SSLError, OSError, TimeoutError) as exc:
            raise FetchError(
                f"TLS handshake failed: {exc.__class__.__name__}",
                code="tls_error",
                url=f"https://{host}:{port}/",
            ) from exc
        try:
            ssl_object = writer.get_extra_info("ssl_object")
            if ssl_object is None:
                raise FetchError("TLS was not negotiated", code="tls_error")
            return _extract_tls(
                ssl_object, verified=do_verify, verification_error=None if do_verify else None
            )
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    try:
        return await _handshake(verify)
    except FetchError as first_error:
        if not verify:
            raise
        try:
            info = await _handshake(False)
            info.verified = False
            info.verification_error = str(first_error.message)
            return info
        except FetchError:
            raise first_error from None


async def tls_for_url(
    validated: ValidatedURL, settings: Settings, *, verify: bool = True
) -> TlsInfo:
    if validated.scheme != "https":
        raise FetchError("TLS inspection requires an https URL", code="not_https")
    assert validated.ip is not None
    return await inspect_tls(
        validated.host,
        validated.ip,
        validated.port,
        timeout=settings.ssrf_connect_timeout_seconds + 2,
        verify=verify,
    )
