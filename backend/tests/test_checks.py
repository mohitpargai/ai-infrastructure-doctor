from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from app.services.diagnostics.checks import (
    check_availability,
    check_content,
    check_cookies,
    check_redirects,
    check_robots,
    check_security_headers,
    check_sensitive_paths,
)
from app.services.diagnostics.scoring import finalize
from app.services.diagnostics.types import CheckOutcome, FindingDraft, ProbeData
from app.services.fetcher import FetchResult, safe_fetch
from tests.conftest import make_settings

BASE_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def make_fetch(
    *,
    final_url: str = "https://example.com/",
    headers: dict[str, str | list[str]] | None = None,
    redirects: list[dict] | None = None,
    status_code: int = 200,
    body: bytes = b"",
) -> FetchResult:
    normalized: dict[str, list[str]] = {}
    for key, value in (headers or {}).items():
        normalized[key.lower()] = value if isinstance(value, list) else [value]
    return FetchResult(
        requested_url=final_url,
        final_url=final_url,
        status_code=status_code,
        reason_phrase="OK" if status_code == 200 else "Error",
        headers=normalized,
        body=body,
        body_bytes=len(body),
        body_truncated=False,
        elapsed_ms=50,
        ttfb_ms=20,
        http_version="HTTP/1.1",
        encoding="utf-8",
        peer_ip="127.0.0.1",
        redirects=redirects or [],
    )


def probe_with(**kwargs) -> ProbeData:
    return ProbeData(
        target_url="https://example.com/",
        initial_scheme="https",
        **kwargs,
    )


def finding_titles(outcome: CheckOutcome) -> set[str]:
    return {item.title for item in outcome.findings}


def test_cookies_are_parsed_and_values_are_redacted() -> None:
    result = make_fetch(
        headers={
            "set-cookie": [
                "session=topsecretvalue; Secure; HttpOnly; SameSite=Lax; Path=/",
                "theme=dark; SameSite=Lax",
            ]
        }
    )

    outcome = check_cookies(probe_with(http=result))
    cookies = {item["name"]: item for item in outcome.details["cookies"]}

    assert set(cookies) == {"session", "theme"}
    assert cookies["session"]["secure"] is True
    assert cookies["session"]["http_only"] is True
    assert cookies["session"]["same_site"] == "lax"
    assert cookies["session"]["value_length"] == len("topsecretvalue")
    assert "<redacted>" in cookies["session"]["raw_redacted"]
    assert "topsecretvalue" not in str(outcome.details)
    assert outcome.details["set_cookie_headers"] == 2


def test_duplicate_cookie_names_and_redirect_hops_are_preserved() -> None:
    result = make_fetch(
        headers={"set-cookie": ["session=one; Secure; HttpOnly; SameSite=Lax"]},
        redirects=[
            {
                "from_url": "https://example.com/old",
                "status_code": 302,
                "to_url": "https://example.com/",
                "downgrade": False,
                "set_cookie": [
                    "session=two; SameSite=Lax",
                    "hop=1; Secure; HttpOnly; SameSite=Strict",
                ],
            }
        ],
    )

    outcome = check_cookies(probe_with(http=result))
    cookies = outcome.details["cookies"]

    assert [item["name"] for item in cookies] == ["session", "session", "hop"]
    assert {item["source"] for item in cookies} == {"final", "redirect:302"}
    assert "two" not in str(cookies)


def test_weak_cookie_attributes_are_reported() -> None:
    result = make_fetch(headers={"set-cookie": ["sessionid=abc; SameSite=Lax"]})

    outcome = check_cookies(probe_with(http=result))

    assert outcome.status == "warn"
    assert outcome.score == 80
    assert any("sessionid" in item.title for item in outcome.findings)
    assert any("missing Secure" in item.description for item in outcome.findings)


def test_security_headers_parse_csp_and_score_clean_policy() -> None:
    outcome = check_security_headers(probe_with(http=make_fetch(headers=BASE_HEADERS)))

    assert outcome.status == "pass"
    assert outcome.score == 100
    assert outcome.details["csp_directives"]["default-src"] == ["'self'"]
    assert outcome.details["csp_effective_object_src"] == ["'none'"]


def test_permissive_csp_script_policy_is_reported() -> None:
    headers = {**BASE_HEADERS, "Content-Security-Policy": "script-src *; object-src *"}
    outcome = check_security_headers(probe_with(http=make_fetch(headers=headers)))

    assert outcome.status == "warn"
    assert "CSP script policy is permissive" in finding_titles(outcome)
    assert outcome.details["csp_effective_script_src"] == ["*"]


def test_medium_finding_promotes_pass_to_warn() -> None:
    headers = {key: value for key, value in BASE_HEADERS.items() if key != "X-Content-Type-Options"}
    outcome = check_security_headers(probe_with(http=make_fetch(headers=headers)))

    assert outcome.score == 88
    assert outcome.status == "warn"
    assert "X-Content-Type-Options is missing or incorrect" in finding_titles(outcome)


def test_missing_coop_is_kept_as_a_low_finding() -> None:
    headers = {
        key: value for key, value in BASE_HEADERS.items() if key != "Cross-Origin-Opener-Policy"
    }
    outcome = check_security_headers(probe_with(http=make_fetch(headers=headers)))

    assert outcome.score == 97
    assert "Cross-Origin-Opener-Policy is missing" in finding_titles(outcome)


def test_critical_finding_forces_fail_and_caps_grade() -> None:
    sensitive = check_sensitive_paths(
        ProbeData(
            target_url="https://example.com/",
            initial_scheme="https",
            sensitive=[{"path": "/.env", "status": 200, "confirmed": True}],
            sensitive_skipped=False,
        )
    )
    healthy = CheckOutcome(
        key="http",
        title="HTTP availability",
        category="availability",
        status="pass",
        score=100,
        weight=95,
        summary="ok",
    )

    score, grade, summary = finalize([sensitive, healthy], [])

    assert sensitive.status == "fail"
    assert sensitive.findings[0].severity == "critical"
    assert score == 59
    assert grade == "F"
    assert "capped at F" in summary


def test_content_flags_short_title_and_missing_language() -> None:
    body = b"<html><head><title>Hi</title></head><body><h1>Hello</h1></body></html>"
    outcome = check_content(probe_with(http=make_fetch(headers={"content-type": "text/html"}, body=body)))

    titles = finding_titles(outcome)
    assert "Page title length is outside the recommended range" in titles
    assert "Page language is not declared" in titles


def test_long_redirect_chain_produces_finding() -> None:
    chain = [
        {
            "from_url": f"https://example.com/{index}",
            "status_code": 302,
            "to_url": f"https://example.com/{index + 1}",
            "downgrade": False,
        }
        for index in range(4)
    ]
    outcome = check_redirects(probe_with(http=make_fetch(redirects=chain)))

    assert outcome.status == "warn"
    assert "Long redirect chain" in finding_titles(outcome)


def test_robots_missing_and_invalid_sitemap_are_reported() -> None:
    missing = check_robots(
        ProbeData(
            target_url="https://example.com/",
            initial_scheme="https",
            robots=make_fetch(final_url="https://example.com/robots.txt", status_code=404),
            sitemap=None,
        )
    )
    assert "robots.txt is missing" in finding_titles(missing)

    invalid = check_robots(
        ProbeData(
            target_url="https://example.com/",
            initial_scheme="https",
            robots=make_fetch(
                final_url="https://example.com/robots.txt",
                headers={"content-type": "text/plain"},
                body=b"User-agent: *\nDisallow:\n",
            ),
            sitemap=make_fetch(
                final_url="https://example.com/sitemap.xml",
                headers={"content-type": "application/xml"},
                body=b"<html>not a sitemap</html>",
            ),
        )
    )
    assert "Sitemap content is not valid XML" in finding_titles(invalid)


def test_availability_reports_max_and_notes_small_sample_p95() -> None:
    outcome = check_availability(
        ProbeData(
            target_url="https://example.com/",
            initial_scheme="https",
            availability=[
                {"ok": True, "latency_ms": 100},
                {"ok": True, "latency_ms": 300},
            ],
        )
    )

    assert outcome.details["max_ms"] == 300
    assert outcome.details["p95_ms"] == 300
    assert "equals the observed maximum" in outcome.details["p95_note"]
    assert "max 300 ms" in outcome.summary


class RedirectCookieHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/start":
            self.send_response(302)
            self.send_header("Location", "/final")
            self.send_header("Set-Cookie", "hop=redirect-secret; HttpOnly; SameSite=Lax")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"ok"
        self.send_response(200)
        self.send_header("Set-Cookie", "final=final-secret; Secure; HttpOnly; SameSite=Strict")
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


async def test_cookie_evidence_comes_from_real_redirect_headers() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectCookieHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    settings = make_settings(
        ssrf_allow_private_networks=True,
        ssrf_allowed_ports="80,443",
    )
    try:
        result = await safe_fetch(
            f"http://127.0.0.1:{port}/start", settings=settings, max_redirects=3
        )
    finally:
        server.shutdown()
        server.server_close()

    assert len(result.redirects) == 1
    assert result.redirects[0]["set_cookie"] == [
        "hop=redirect-secret; HttpOnly; SameSite=Lax"
    ]

    outcome = check_cookies(ProbeData(target_url=result.requested_url, initial_scheme="http", http=result))
    cookies = {item["name"]: item for item in outcome.details["cookies"]}

    assert set(cookies) == {"hop", "final"}
    assert cookies["hop"]["source"] == "redirect:302"
    assert cookies["final"]["source"] == "final"
    assert "redirect-secret" not in str(outcome.details)
    assert "final-secret" not in str(outcome.details)
