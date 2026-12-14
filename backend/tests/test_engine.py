from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from app.services.diagnostics.engine import run_diagnostic
from app.services.diagnostics.probes import resolve_dns
from app.services.diagnostics.types import DiagnosticReport
from tests.conftest import make_settings

GOOD_HTML = b"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Fixture Site for Diagnostics</title>
  <meta name="description" content="A deliberately complete fixture page used to verify the diagnostic engine end to end.">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="icon" href="/favicon.ico">
</head>
<body>
  <h1>Fixture diagnostics</h1>
  <img src="/logo.png" alt="Logo">
  <a href="https://example.com/">External</a>
</body>
</html>
"""

ROBOTS = b"User-agent: *\nDisallow:\nSitemap: /sitemap.xml\n"
SITEMAP = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/</loc></url>
</urlset>
"""

SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; script-src 'self'; style-src 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "geolocation=(), camera=(), microphone=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send(
        self,
        code: int,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(code)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/":
            headers = {**SECURITY_HEADERS, "Content-Type": "text/html; charset=utf-8"}
            self.send_response(200)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header(
                "Set-Cookie", "session=fixture; Secure; HttpOnly; SameSite=Lax; Path=/"
            )
            self.send_header("Content-Length", str(len(GOOD_HTML)))
            self.end_headers()
            self.wfile.write(GOOD_HTML)
        elif path == "/robots.txt":
            self._send(200, ROBOTS, {"Content-Type": "text/plain"})
        elif path == "/sitemap.xml":
            self._send(200, SITEMAP, {"Content-Type": "application/xml"})
        elif path == "/.git/HEAD":
            self._send(200, b"ref: refs/heads/main\n", {"Content-Type": "text/plain"})
        elif path == "/.env":
            self._send(
                200,
                b"DATABASE_URL=postgres://fixture\nSECRET_KEY=fixture-secret\n",
                {"Content-Type": "text/plain"},
            )
        elif path == "/boom":
            self._send(
                503,
                b"<html><body><h1>Unavailable</h1></body></html>",
                {"Content-Type": "text/html"},
            )
        else:
            self._send(404, b"not found", {"Content-Type": "text/plain"})


@pytest.fixture(scope="module")
def fixture_site() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def local_settings(**overrides):
    return make_settings(
        ssrf_allow_private_networks=True,
        ssrf_allow_single_label_hosts=True,
        ssrf_allowed_ports="80,443",
        ssrf_connect_timeout_seconds=1.0,
        ssrf_read_timeout_seconds=3.0,
        ssrf_total_timeout_seconds=6.0,
        diagnostic_availability_samples=3,
        diagnostic_concurrency=6,
        **overrides,
    )


def check(report: DiagnosticReport, key: str):
    for outcome in report.checks:
        if outcome.key == key:
            return outcome
    raise AssertionError(f"missing check {key}")


async def test_full_diagnostic_on_rich_fixture(fixture_site: str) -> None:
    report = await run_diagnostic(fixture_site + "/", settings=local_settings())

    assert report.final_url == fixture_site + "/"
    assert report.grade in {"A", "B", "C", "D", "F"}
    assert report.duration_ms >= 0
    assert report.finished_at >= report.started_at

    assert check(report, "dns").status == "pass"
    assert check(report, "http").status == "pass"
    assert check(report, "tls").status == "skipped"
    assert check(report, "performance").status == "pass"
    assert check(report, "cookies").status == "pass"
    assert check(report, "cookies").score == 100
    assert check(report, "content").score == 100
    assert check(report, "redirects").status == "pass"
    assert check(report, "robots").status == "pass"
    assert check(report, "availability").status == "pass"
    assert check(report, "availability").details["samples"] == 3
    assert check(report, "security_headers").score == 40

    sensitive = check(report, "sensitive_paths")
    assert sensitive.status == "fail"
    assert sensitive.score == 0
    exposed = {item["path"] for item in sensitive.details["exposed"]}
    assert exposed == {"/.git/HEAD", "/.env"}

    cause_ids = [cause["id"] for cause in report.root_causes]
    assert "sensitive_file_exposure" in cause_ids
    assert "no_https" in cause_ids
    assert report.root_causes[0]["severity"] == "critical"
    for cause in report.root_causes:
        assert cause["evidence"], f"root cause {cause['id']} has no evidence"
        assert cause["related_checks"]
        assert cause["status"] in {"confirmed", "potential"}

    # Response bodies and secret values must never be persisted as evidence.
    serialized = json.dumps(report.root_causes)
    assert "fixture-secret" not in serialized
    assert "DATABASE_URL" not in serialized


async def test_sensitive_scan_can_be_disabled(fixture_site: str) -> None:
    report = await run_diagnostic(
        fixture_site + "/", settings=local_settings(), sensitive_paths=False
    )
    sensitive = check(report, "sensitive_paths")
    assert sensitive.status == "skipped"
    assert sensitive.weight == 0
    assert not any(cause["id"] == "sensitive_file_exposure" for cause in report.root_causes)


async def test_server_error_is_reported(fixture_site: str) -> None:
    report = await run_diagnostic(fixture_site + "/boom", settings=local_settings())

    http = check(report, "http")
    assert http.status == "fail"
    assert http.details["status_code"] == 503
    assert check(report, "availability").status == "fail"
    assert check(report, "sensitive_paths").status == "skipped"

    cause_ids = [cause["id"] for cause in report.root_causes]
    assert "origin_server_error" in cause_ids
    assert "intermittent_availability" in cause_ids
    assert report.score <= 50


async def test_unreachable_target_is_reported_not_raised() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    report = await run_diagnostic(f"http://127.0.0.1:{port}/", settings=local_settings())

    http = check(report, "http")
    assert http.status == "fail"
    assert http.details["error"] in {"connect_error", "timeout"}
    assert check(report, "availability").status == "skipped"
    assert check(report, "sensitive_paths").status == "skipped"
    assert [cause["id"] for cause in report.root_causes][0] == "target_unreachable"
    assert report.score < 30


async def test_invalid_scheme_produces_failed_report() -> None:
    report = await run_diagnostic("ftp://example.com/", settings=local_settings())

    assert report.final_url is None
    assert check(report, "http").status == "fail"
    assert check(report, "http").details["error"] == "invalid_scheme"
    assert check(report, "dns").status == "skipped"
    assert report.score == 0


async def test_metadata_address_is_blocked() -> None:
    report = await run_diagnostic(
        "http://169.254.169.254/latest/meta-data/",
        settings=make_settings(ssrf_allow_private_networks=False),
    )
    http = check(report, "http")
    assert http.status == "fail"
    assert http.details["error"] == "ssrf_blocked"
    assert check(report, "dns").status == "skipped"


async def test_dns_probe_for_literal_ip() -> None:
    info = await resolve_dns("127.0.0.1", 80)
    assert info["a"] == ["127.0.0.1"]
    assert info["cname"] == []
    assert info["nameservers"] == []
