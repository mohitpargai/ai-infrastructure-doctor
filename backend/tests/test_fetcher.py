from __future__ import annotations

import ipaddress
import os
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpcore
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.services import fetcher
from app.services.fetcher import (
    FetchError,
    PinnedNetworkBackend,
    _request_once,
    inspect_tls,
    safe_fetch,
)
from app.services.ssrf import SSRFError
from tests.conftest import make_settings

HTML = b"""<!doctype html><html lang="en"><head><title>Fixture</title></head>
<body><h1>Hello</h1></body></html>"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send(self, code: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_HEAD(self) -> None:  # noqa: N802
        self._send(200)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Set-Cookie", "a=1; Secure; HttpOnly; SameSite=Lax")
            self.send_header("Set-Cookie", "b=2; Path=/")
            self.send_header("Content-Length", str(len(HTML)))
            self.end_headers()
            self.wfile.write(HTML)
        elif self.path == "/redirect":
            self._send(302, headers={"Location": "/"})
        elif self.path == "/loop":
            self._send(302, headers={"Location": "/loop"})
        elif self.path == "/big":
            self._send(200, b"x" * 6000, {"Content-Type": "text/html"})
        elif self.path == "/slow":
            time.sleep(1.5)
            self._send(200, b"slow")
        elif self.path == "/notfound":
            self._send(404, b"missing")
        else:
            self._send(200, b"ok", {"Content-Type": "text/plain"})


@pytest.fixture(scope="module")
def site() -> tuple[str, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    yield f"http://127.0.0.1:{port}", port
    server.shutdown()
    server.server_close()


def _local_settings(**overrides):
    return make_settings(
        ssrf_allow_private_networks=True,
        ssrf_allow_single_label_hosts=True,
        **overrides,
    )


async def test_safe_fetch_local(site) -> None:
    base, port = site
    result = await safe_fetch(base, settings=_local_settings())
    assert result.status_code == 200
    assert b"Fixture" in (result.body or b"")
    assert result.peer_ip == "127.0.0.1"
    assert result.http_version.startswith("HTTP/")
    assert result.elapsed_ms >= 0
    assert result.headers["x-content-type-options"] == ["nosniff"]
    assert len(result.header_all("set-cookie")) == 2


async def test_redirect_followed_and_recorded(site) -> None:
    base, _ = site
    result = await safe_fetch(base + "/redirect", settings=_local_settings())
    assert result.status_code == 200
    assert len(result.redirects) == 1
    assert result.redirects[0]["status_code"] == 302
    assert result.final_url.endswith("/")


async def test_redirect_loop(site) -> None:
    base, _ = site
    with pytest.raises(FetchError) as exc:
        await safe_fetch(base + "/loop", settings=_local_settings())
    assert exc.value.code == "redirect_loop"


async def test_body_cap(site) -> None:
    base, _ = site
    settings = _local_settings(ssrf_max_body_bytes=100)
    result = await safe_fetch(base + "/big", settings=settings)
    assert result.body_truncated is True
    assert result.body_bytes == 100
    assert len(result.body or b"") == 100


async def test_http_error_status_is_returned(site) -> None:
    base, _ = site
    result = await safe_fetch(base + "/notfound", settings=_local_settings())
    assert result.status_code == 404


async def test_head_has_no_body(site) -> None:
    base, _ = site
    result = await safe_fetch(base + "/", settings=_local_settings(), method="HEAD")
    assert result.status_code == 200
    assert result.body is None


async def test_timeout(site) -> None:
    base, _ = site
    settings = _local_settings(ssrf_total_timeout_seconds=0.4)
    with pytest.raises(FetchError) as exc:
        await safe_fetch(base + "/slow", settings=settings)
    assert exc.value.code == "timeout"


async def test_redirect_to_metadata_is_blocked(monkeypatch, settings) -> None:
    async def fake_request(
        validated, settings, *, method, read_body, extra_headers, max_body_bytes=None
    ):
        return fetcher.FetchResult(
            requested_url=validated.url,
            final_url=validated.url,
            status_code=302,
            reason_phrase="Found",
            headers={"location": ["http://169.254.169.254/latest/meta-data/"]},
            body=b"",
            body_bytes=0,
            body_truncated=False,
            elapsed_ms=1,
            ttfb_ms=1,
            http_version="HTTP/1.1",
            encoding="utf-8",
            peer_ip=validated.ip,
        )

    async def resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(fetcher, "_request_once", fake_request)
    with pytest.raises(SSRFError) as exc:
        await safe_fetch("https://example.com/", settings=settings, resolver=resolver)
    assert exc.value.code in {"ssrf_blocked", "blocked_address"}


async def test_pinned_backend_refuses_unpinned_host(site) -> None:
    _, port = site
    backend = PinnedNetworkBackend(
        {"127.0.0.1": "127.0.0.1"}, allowed_ports={port}, allow_private=True
    )
    stream = await backend.connect_tcp("127.0.0.1", port)
    await stream.aclose()

    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("example.com", port)

    strict_backend = PinnedNetworkBackend(
        {"127.0.0.1": "127.0.0.1"}, allowed_ports={port}, allow_private=False
    )
    with pytest.raises(httpcore.ConnectError):
        await strict_backend.connect_tcp("127.0.0.1", port)


def _make_cert(tmp_path) -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(days=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return str(cert_path), str(key_path)


@pytest.fixture(scope="module")
def tls_site(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("tls")
    cert_path, key_path = _make_cert(tmp)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    yield port
    server.shutdown()
    server.server_close()


async def test_inspect_tls_unverified(tls_site) -> None:
    info = await inspect_tls("localhost", "127.0.0.1", tls_site, verify=False, timeout=5)
    assert info.version is not None
    assert info.days_remaining is not None and info.days_remaining > 0
    assert "localhost" in (info.subject or "")
    assert info.verified is False


async def test_inspect_tls_self_signed_reports_failure(tls_site) -> None:
    info = await inspect_tls("localhost", "127.0.0.1", tls_site, verify=True, timeout=5)
    assert info.verified is False
    assert info.verification_error
    assert info.not_after


@pytest.mark.skipif(
    os.environ.get("RUN_NETWORK_TESTS") != "1", reason="set RUN_NETWORK_TESTS=1 for internet tests"
)
async def test_real_https_fetch_and_pinning(settings) -> None:
    result = await safe_fetch("https://example.com/", settings=settings)
    assert result.status_code == 200
    assert b"Example Domain" in (result.body or b"")
    assert result.peer_ip is not None

    info = await inspect_tls("example.com", result.peer_ip, 443, verify=True)
    assert info.verified is True
    assert info.days_remaining is not None and info.days_remaining > 0
