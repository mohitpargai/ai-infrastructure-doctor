from __future__ import annotations

import math
from urllib.parse import urlsplit

from app.services.diagnostics.html_analyzer import analyze_html
from app.services.diagnostics.scoring import (
    CHECK_CATEGORIES,
    CHECK_TITLES,
    CHECK_WEIGHTS,
    finding,
)
from app.services.diagnostics.types import CheckOutcome, FindingDraft, ProbeData


def _outcome(
    key: str,
    status: str,
    score: int,
    summary: str,
    details: dict | None = None,
    findings: list[FindingDraft] | None = None,
) -> CheckOutcome:
    findings = findings or []
    if any(item.severity == "critical" for item in findings):
        status = "fail"
    elif status == "pass" and any(
        item.severity in {"high", "medium"} for item in findings
    ):
        status = "warn"
    return CheckOutcome(
        key=key,
        title=CHECK_TITLES[key],
        category=CHECK_CATEGORIES[key],
        status=status,
        score=max(0, min(100, score)),
        weight=0 if status == "skipped" else CHECK_WEIGHTS[key],
        summary=summary,
        details=details or {},
        findings=findings,
    )


def check_dns(probe: ProbeData) -> CheckOutcome:
    if probe.dns_error:
        return _outcome(
            "dns",
            "fail",
            0,
            "DNS lookup failed.",
            {"error": probe.dns_error},
            [
                finding(
                    severity="high",
                    category="dns",
                    title="DNS resolution failed",
                    description=(
                        "The target hostname could not be resolved by the diagnostic worker. "
                        "Visitors will not reach the site if this persists."
                    ),
                    recommendation=(
                        "Verify the DNS zone, A/AAAA records, and registrar delegation. "
                        "Check for DNSSEC misconfiguration."
                    ),
                    evidence={"error": probe.dns_error},
                    check_key="dns",
                )
            ],
        )

    info = probe.dns or {}
    addresses = info.get("a", []) + info.get("aaaa", [])
    details = {
        "a": info.get("a", [])[:10],
        "aaaa": info.get("aaaa", [])[:10],
        "cname": info.get("cname", [])[:10],
        "nameservers": info.get("nameservers", [])[:10],
    }
    if not addresses:
        return _outcome(
            "dns",
            "fail",
            0,
            "No A or AAAA records were returned.",
            details,
            [
                finding(
                    severity="high",
                    category="dns",
                    title="Hostname has no usable address records",
                    description="The hostname resolved without any A or AAAA records.",
                    recommendation="Publish an A and/or AAAA record for the hostname.",
                    check_key="dns",
                )
            ],
        )
    return _outcome("dns", "pass", 100, f"{len(addresses)} address record(s) found.", details)


def check_http(probe: ProbeData) -> CheckOutcome:
    if probe.http_error:
        code = probe.http_error.get("code", "fetch_failed")
        severity = "critical" if code in {"timeout", "connect_error", "ssrf_blocked"} else "high"
        return _outcome(
            "http",
            "fail",
            0,
            "The target could not be fetched.",
            {"error": code, "message": probe.http_error.get("message")},
            [
                finding(
                    severity=severity,
                    category="availability",
                    title="Target is unreachable",
                    description=(
                        "The diagnostic worker could not complete an HTTP request to the target "
                        f"({code})."
                    ),
                    recommendation=(
                        "Check that the host is online, the port is open, and any firewall or "
                        "WAF allows the diagnostic worker."
                    ),
                    evidence={"error_code": code},
                    check_key="http",
                )
            ],
        )

    assert probe.http is not None
    result = probe.http
    details = {
        "status_code": result.status_code,
        "reason": result.reason_phrase,
        "final_url": result.final_url,
        "scheme": urlsplit(result.final_url).scheme,
        "http_version": result.http_version,
        "peer_ip": result.peer_ip,
        "ttfb_ms": result.ttfb_ms,
        "elapsed_ms": result.elapsed_ms,
        "redirect_count": len(result.redirects),
        "body_bytes": result.body_bytes,
        "body_truncated": result.body_truncated,
        "content_type": result.content_type,
    }

    if 200 <= result.status_code < 300:
        return _outcome("http", "pass", 100, f"HTTP {result.status_code} in {result.elapsed_ms} ms.", details)

    if 300 <= result.status_code < 400:
        return _outcome(
            "http",
            "warn",
            75,
            f"HTTP {result.status_code} redirect was not followed.",
            details,
        )

    if result.status_code in {401, 403}:
        return _outcome(
            "http",
            "warn",
            50,
            f"HTTP {result.status_code}: access is restricted.",
            details,
            [
                finding(
                    severity="medium",
                    category="availability",
                    title="Access blocked or requires authentication",
                    description=(
                        f"The site returned HTTP {result.status_code}. This may be intentional, "
                        "or a WAF/bot-protection rule may be blocking visitors."
                    ),
                    recommendation=(
                        "Confirm the page should be public. If it is, allow legitimate traffic "
                        "and the diagnostic user agent through the access rule."
                    ),
                    evidence={"status_code": result.status_code, "server": result.header("server")},
                    check_key="http",
                )
            ],
        )

    if result.status_code == 429:
        return _outcome(
            "http",
            "warn",
            40,
            "HTTP 429: the origin is rate limiting requests.",
            details,
            [
                finding(
                    severity="medium",
                    category="availability",
                    title="Rate limiting is affecting availability",
                    description="The origin returned HTTP 429 during the diagnostic.",
                    recommendation="Review rate-limit thresholds and bot-protection rules.",
                    evidence={"status_code": 429},
                    check_key="http",
                )
            ],
        )

    if result.status_code == 404:
        return _outcome(
            "http",
            "warn",
            40,
            "HTTP 404: the root URL was not found.",
            details,
            [
                finding(
                    severity="medium",
                    category="availability",
                    title="Target URL returned 404",
                    description="The configured target URL does not resolve to a page.",
                    recommendation="Update the target URL or fix the site's routing.",
                    evidence={"status_code": 404, "final_url": result.final_url},
                    check_key="http",
                )
            ],
        )

    if result.status_code >= 500:
        return _outcome(
            "http",
            "fail",
            10,
            f"HTTP {result.status_code}: the origin or an upstream service is failing.",
            details,
            [
                finding(
                    severity="high",
                    category="availability",
                    title=f"Server error (HTTP {result.status_code})",
                    description=(
                        "The origin returned a server error. For gateway statuses (502/503/504) "
                        "the upstream may be down or overloaded; other 5xx statuses point to an "
                        "application exception."
                    ),
                    recommendation=(
                        "Inspect origin and reverse-proxy logs, recent deployments, and upstream "
                        "health. Add a health check before restarting traffic."
                    ),
                    evidence={
                        "status_code": result.status_code,
                        "server": result.header("server"),
                        "ttfb_ms": result.ttfb_ms,
                    },
                    check_key="http",
                )
            ],
        )

    return _outcome(
        "http",
        "warn",
        55,
        f"HTTP {result.status_code}.",
        details,
        [
            finding(
                severity="low",
                category="availability",
                title="Unexpected HTTP status",
                description=f"The target returned HTTP {result.status_code}.",
                recommendation="Confirm this status is intentional for the configured URL.",
                evidence={"status_code": result.status_code},
                check_key="http",
            )
        ],
    )


def check_tls(probe: ProbeData) -> CheckOutcome:
    scheme = urlsplit(probe.http.final_url).scheme if probe.http else probe.initial_scheme
    if scheme != "https":
        return _outcome(
            "tls",
            "skipped",
            0,
            "TLS is not applicable because the final URL is HTTP.",
            {"scheme": scheme},
        )

    if probe.tls_error:
        return _outcome(
            "tls",
            "fail",
            0,
            "TLS handshake failed.",
            {"error": probe.tls_error},
            [
                finding(
                    severity="high",
                    category="tls",
                    title="TLS handshake failed",
                    description="A verified TLS connection could not be established.",
                    recommendation=(
                        "Check certificate validity, SNI configuration, protocol support, and the "
                        "served certificate chain."
                    ),
                    evidence={"error": probe.tls_error},
                    check_key="tls",
                )
            ],
        )

    if probe.tls is None:
        return _outcome("tls", "skipped", 0, "TLS details were not collected.")

    info = probe.tls
    details = info.as_dict()
    details["sans"] = details.get("sans", [])[:20]
    findings: list[FindingDraft] = []
    score = 100
    status = "pass"

    if not info.verified:
        score = 25
        status = "fail"
        findings.append(
            finding(
                severity="high",
                category="tls",
                title="TLS certificate is not trusted",
                description=(
                    "The certificate chain could not be verified by the worker's trust store: "
                    f"{info.verification_error or 'verification failed'}."
                ),
                recommendation=(
                    "Install the full intermediate chain, use a publicly trusted CA, and verify "
                    "the hostname is present in the certificate SANs."
                ),
                evidence={
                    "issuer": info.issuer,
                    "not_after": info.not_after,
                    "verification_error": info.verification_error,
                },
                check_key="tls",
            )
        )
    elif info.days_remaining is not None:
        if info.days_remaining <= 0:
            score, status = 0, "fail"
            severity = "critical"
        elif info.days_remaining <= 7:
            score, status = 10, "fail"
            severity = "critical"
        elif info.days_remaining <= 30:
            score, status = 60, "warn"
            severity = "medium"
        else:
            severity = None

        if severity:
            findings.append(
                finding(
                    severity=severity,
                    category="tls",
                    title="TLS certificate is expiring"
                    if info.days_remaining > 0
                    else "TLS certificate has expired",
                    description=(
                        f"The certificate expires on {info.not_after} "
                        f"({info.days_remaining} days remaining)."
                    ),
                    recommendation=(
                        "Renew the certificate and automate renewal with monitoring for expiry."
                    ),
                    evidence={
                        "not_after": info.not_after,
                        "days_remaining": info.days_remaining,
                        "issuer": info.issuer,
                    },
                    check_key="tls",
                )
            )

    weak_protocol = info.version in {"TLSv1", "TLSv1.1", "SSLv3", "SSLv2"}
    if weak_protocol:
        score = min(score, 35)
        if status == "pass":
            status = "fail"
        findings.append(
            finding(
                severity="high",
                category="tls",
                title="Obsolete TLS protocol is enabled",
                description=f"The endpoint negotiated {info.version}.",
                recommendation="Disable TLS 1.0/1.1 and require TLS 1.2 or newer.",
                evidence={"version": info.version},
                check_key="tls",
            )
        )

    summary = (
        f"{info.version or 'TLS'} with {info.days_remaining if info.days_remaining is not None else '?'} "
        "days until certificate expiry."
    )
    return _outcome("tls", status, score, summary, details, findings)


CSP_MAX_EVIDENCE = 8192
PERMISSIONS_POLICY_MAX_EVIDENCE = 1024


def _parse_csp(csp: str) -> dict[str, list[str]]:
    directives: dict[str, list[str]] = {}
    for part in csp.split(";"):
        tokens = part.strip().split()
        if not tokens:
            continue
        directives[tokens[0].lower()] = [token.strip() for token in tokens[1:]]
    return directives


def _csp_sources_are_permissive(sources: list[str]) -> bool:
    return any(
        source.lower() == "*"
        or source.lower() in {"http:", "https:", "data:", "blob:", "filesystem:"}
        for source in sources
    )


def check_security_headers(probe: ProbeData) -> CheckOutcome:
    if probe.http is None:
        return _outcome(
            "security_headers", "skipped", 0, "No HTTP response available for header analysis."
        )

    result = probe.http
    scheme = urlsplit(result.final_url).scheme
    headers = {name: result.header(name) for name in result.headers}
    findings: list[FindingDraft] = []
    score = 100
    csp = headers.get("content-security-policy") or ""
    csp_report_only = headers.get("content-security-policy-report-only") or ""
    csp_directives = _parse_csp(csp) if csp else {}
    effective_script = csp_directives.get(
        "script-src", csp_directives.get("default-src", [])
    )
    effective_object = csp_directives.get(
        "object-src", csp_directives.get("default-src", [])
    )
    details = {
        "scheme": scheme,
        "strict_transport_security": headers.get("strict-transport-security"),
        "content_security_policy": (csp[:CSP_MAX_EVIDENCE] or None) if csp else None,
        "content_security_policy_truncated": len(csp) > CSP_MAX_EVIDENCE,
        "content_security_policy_report_only": (
            (csp_report_only[:CSP_MAX_EVIDENCE] or None) if csp_report_only else None
        ),
        "csp_directives": csp_directives,
        "csp_effective_script_src": effective_script,
        "csp_effective_object_src": effective_object,
        "x_content_type_options": headers.get("x-content-type-options"),
        "x_frame_options": headers.get("x-frame-options"),
        "referrer_policy": headers.get("referrer-policy"),
        "permissions_policy": (headers.get("permissions-policy") or "")[
            :PERMISSIONS_POLICY_MAX_EVIDENCE
        ]
        or None,
        "cross_origin_opener_policy": headers.get("cross-origin-opener-policy"),
    }

    if scheme == "http":
        score = min(score, 40)
        findings.append(
            finding(
                severity="high",
                category="security",
                title="Site is served without HTTPS",
                description=(
                    "The final response is served over plain HTTP, exposing traffic to "
                    "interception and tampering."
                ),
                recommendation=(
                    "Install a valid certificate and redirect all HTTP requests to HTTPS with "
                    "HSTS enabled."
                ),
                evidence={"final_url": result.final_url},
                check_key="security_headers",
            )
        )

    hsts = headers.get("strict-transport-security")
    if scheme == "https":
        if not hsts:
            score -= 20
            findings.append(
                finding(
                    severity="medium",
                    category="security",
                    title="HSTS is not enabled",
                    description="The response has no Strict-Transport-Security header.",
                    recommendation="Send HSTS with a max-age of at least one year and includeSubDomains.",
                    check_key="security_headers",
                )
            )
        else:
            lowered = hsts.lower()
            if "max-age=" not in lowered:
                score -= 10
                findings.append(
                    finding(
                        severity="low",
                        category="security",
                        title="HSTS has no max-age directive",
                        description="The HSTS header does not set a max-age, so browsers will not cache it.",
                        recommendation="Send HSTS with max-age=31536000; includeSubDomains.",
                        check_key="security_headers",
                    )
                )
            else:
                try:
                    max_age = int(lowered.split("max-age=", 1)[1].split(";", 1)[0].strip())
                    if max_age < 15_552_000:
                        score -= 8
                        findings.append(
                            finding(
                                severity="low",
                                category="security",
                                title="HSTS max-age is short",
                                description=f"HSTS max-age is {max_age} seconds.",
                                recommendation="Use a max-age of at least 31536000 seconds.",
                                evidence={"max_age": max_age},
                                check_key="security_headers",
                            )
                        )
                except ValueError:
                    score -= 8
                    findings.append(
                        finding(
                            severity="low",
                            category="security",
                            title="HSTS max-age is invalid",
                            description="The HSTS max-age value could not be parsed.",
                            recommendation="Send a valid HSTS max-age of at least 31536000 seconds.",
                            check_key="security_headers",
                        )
                    )

    if not csp:
        score -= 18
        findings.append(
            finding(
                severity="medium",
                category="security",
                title="Content-Security-Policy is missing",
                description=(
                    "No enforced Content-Security-Policy header was returned."
                    + (
                        " A report-only policy is present but does not block violations."
                        if csp_report_only
                        else ""
                    )
                ),
                recommendation=(
                    "Deploy a restrictive CSP and roll it out with reporting before enforcing."
                ),
                check_key="security_headers",
            )
        )
    else:
        if not effective_script:
            score -= 10
            findings.append(
                finding(
                    severity="medium",
                    category="security",
                    title="CSP has no default-src or script-src directive",
                    description=(
                        "The policy does not define a script policy, so script execution is not "
                        "restricted by this CSP."
                    ),
                    recommendation="Add default-src 'self' and a restrictive script-src.",
                    evidence={"csp_directives": sorted(csp_directives)},
                    check_key="security_headers",
                )
            )
        elif _csp_sources_are_permissive(effective_script):
            score -= 8
            findings.append(
                finding(
                    severity="medium",
                    category="security",
                    title="CSP script policy is permissive",
                    description=(
                        "The effective script policy allows a wildcard or broad URL scheme."
                    ),
                    recommendation=(
                        "Replace wildcards with explicit origins, nonces, or hashes."
                    ),
                    evidence={"script_src": effective_script[:12]},
                    check_key="security_headers",
                )
            )
        if not effective_object or _csp_sources_are_permissive(effective_object):
            score -= 4
            findings.append(
                finding(
                    severity="low",
                    category="security",
                    title="CSP does not restrict object-src",
                    description=(
                        "The policy does not explicitly block legacy plugin content."
                    ),
                    recommendation="Add object-src 'none'.",
                    evidence={"object_src": effective_object[:12]},
                    check_key="security_headers",
                )
            )
        if "unsafe-inline" in csp.lower() or "unsafe-eval" in csp.lower():
            score -= 8
            findings.append(
                finding(
                    severity="low",
                    category="security",
                    title="CSP allows unsafe inline/eval",
                    description="The CSP contains unsafe-inline or unsafe-eval.",
                    recommendation="Replace inline scripts/styles with nonces or hashes.",
                    check_key="security_headers",
                )
            )

    if (headers.get("x-content-type-options") or "").lower() != "nosniff":
        score -= 12
        findings.append(
            finding(
                severity="medium",
                category="security",
                title="X-Content-Type-Options is missing or incorrect",
                description="MIME sniffing is not disabled.",
                recommendation="Send X-Content-Type-Options: nosniff.",
                check_key="security_headers",
            )
        )

    frame_protection = (headers.get("x-frame-options") or "").lower()
    csp_frame = "frame-ancestors" in csp.lower()
    if frame_protection not in {"deny", "sameorigin"} and not csp_frame:
        score -= 12
        findings.append(
            finding(
                severity="medium",
                category="security",
                title="Clickjacking protection is missing",
                description="Neither X-Frame-Options nor a CSP frame-ancestors directive is set.",
                recommendation="Send X-Frame-Options: DENY (or SAMEORIGIN) and CSP frame-ancestors.",
                check_key="security_headers",
            )
        )

    referrer = (headers.get("referrer-policy") or "").lower()
    if not referrer:
        score -= 6
        findings.append(
            finding(
                severity="low",
                category="security",
                title="Referrer-Policy is missing",
                description="No Referrer-Policy header was returned.",
                recommendation="Send Referrer-Policy: strict-origin-when-cross-origin or no-referrer.",
                check_key="security_headers",
            )
        )

    if not headers.get("permissions-policy"):
        score -= 4
        findings.append(
            finding(
                severity="low",
                category="security",
                title="Permissions-Policy is missing",
                description="Browser features are not explicitly restricted.",
                recommendation="Disable unused camera, microphone, and geolocation APIs.",
                check_key="security_headers",
            )
        )

    if not headers.get("cross-origin-opener-policy"):
        score -= 3
        findings.append(
            finding(
                severity="low",
                category="security",
                title="Cross-Origin-Opener-Policy is missing",
                description="Cross-origin windows are not isolated from this document.",
                recommendation="Send Cross-Origin-Opener-Policy: same-origin.",
                check_key="security_headers",
            )
        )

    score = max(0, score)
    status = "pass" if score >= 85 else "warn" if score >= 60 else "fail"
    return _outcome(
        "security_headers",
        status,
        score,
        f"Security header score {score}/100.",
        details,
        findings,
    )


def _parse_set_cookie(raw: str, *, source: str) -> dict[str, object] | None:
    parts = [part.strip() for part in raw.split(";") if part.strip()]
    if not parts or "=" not in parts[0]:
        return None
    name, value = parts[0].split("=", 1)
    name = name.strip()[:100]
    if not name:
        return None
    attrs: dict[str, str | bool] = {}
    for part in parts[1:]:
        if "=" in part:
            key, attr_value = part.split("=", 1)
            attrs[key.strip().lower()] = attr_value.strip()[:200]
        else:
            attrs[part.strip().lower()] = True

    secure = "secure" in attrs
    http_only = "httponly" in attrs
    raw_same_site = attrs.get("samesite")
    same_site = (
        raw_same_site.strip().lower()
        if isinstance(raw_same_site, str) and raw_same_site.strip()
        else None
    )
    path = attrs.get("path") if isinstance(attrs.get("path"), str) else None
    domain = attrs.get("domain") if isinstance(attrs.get("domain"), str) else None
    max_age = attrs.get("max-age") if isinstance(attrs.get("max-age"), str) else None
    expires = attrs.get("expires") if isinstance(attrs.get("expires"), str) else None

    redacted_parts: list[str] = []
    for key in (
        "secure",
        "httponly",
        "samesite",
        "path",
        "domain",
        "max-age",
        "expires",
        "priority",
        "partitioned",
    ):
        if key not in attrs:
            continue
        attr_value = attrs[key]
        redacted_parts.append(key if attr_value is True else f"{key}={attr_value}")
    raw_redacted = f"{name}=<redacted>"
    if redacted_parts:
        raw_redacted += "; " + "; ".join(redacted_parts)

    return {
        "name": name,
        "value_length": len(value),
        "secure": secure,
        "http_only": http_only,
        "same_site": same_site,
        "path": path,
        "domain": domain,
        "max_age": max_age,
        "expires": expires,
        "host_prefix": name.startswith("__Host-"),
        "source": source,
        "raw_redacted": raw_redacted[:500],
    }


def _cookie_evidence(result: object) -> list[dict[str, object]]:
    cookies: list[dict[str, object]] = []
    for raw in result.header_all("set-cookie"):  # type: ignore[attr-defined]
        parsed = _parse_set_cookie(raw, source="final")
        if parsed is not None:
            cookies.append(parsed)
    for hop in result.redirects:  # type: ignore[attr-defined]
        source = f"redirect:{hop.get('status_code', '?')}"
        for raw in hop.get("set_cookie", []) or []:
            parsed = _parse_set_cookie(raw, source=source)
            if parsed is not None:
                cookies.append(parsed)
    return cookies


def _looks_like_session_cookie(name: str) -> bool:
    lowered = name.lower()
    return any(
        token in lowered
        for token in ("session", "sess", "sid", "auth", "token", "jwt", "csrf", "xsrf")
    )


def check_cookies(probe: ProbeData) -> CheckOutcome:
    if probe.http is None:
        return _outcome("cookies", "skipped", 0, "No HTTP response available.")
    cookies = _cookie_evidence(probe.http)
    if not cookies:
        return _outcome(
            "cookies",
            "pass",
            100,
            "No cookies were set.",
            {"cookies": [], "set_cookie_headers": 0},
        )

    findings: list[FindingDraft] = []
    score = 100
    for cookie in cookies:
        name = str(cookie["name"])
        issues: list[str] = []
        secure = bool(cookie["secure"])
        http_only = bool(cookie["http_only"])
        same_site = str(cookie["same_site"] or "").lower()
        if not secure:
            score -= 12
            issues.append("missing Secure")
        if not http_only:
            score -= 8
            issues.append("missing HttpOnly")
        if not same_site:
            score -= 6
            issues.append("missing SameSite")
        elif same_site == "none" and not secure:
            issues.append("SameSite=None without Secure")
        if cookie["host_prefix"]:
            if not secure or str(cookie.get("path") or "") != "/" or cookie.get("domain"):
                score -= 8
                issues.append("invalid __Host- prefix attributes")
        if issues:
            session_like = _looks_like_session_cookie(name)
            severity = (
                "medium"
                if "missing Secure" in issues
                or (session_like and "missing HttpOnly" in issues)
                else "low"
            )
            findings.append(
                finding(
                    severity=severity,
                    category="security",
                    title=f"Cookie '{name}' has weak attributes",
                    description="Cookie issues: " + ", ".join(issues) + ".",
                    recommendation=(
                        "Set Secure, HttpOnly, and SameSite=Lax (or Strict) on session cookies."
                    ),
                    evidence={
                        "cookie": name,
                        "issues": issues,
                        "source": cookie["source"],
                        "raw_redacted": cookie["raw_redacted"],
                    },
                    check_key="cookies",
                )
            )

    score = max(0, score)
    status = "pass" if score >= 85 else "warn" if score >= 60 else "fail"
    return _outcome(
        "cookies",
        status,
        score,
        f"{len(cookies)} cookie(s) inspected; score {score}/100.",
        {"cookies": cookies, "set_cookie_headers": len(cookies)},
        findings,
    )


def check_content(probe: ProbeData) -> CheckOutcome:
    if probe.http is None:
        return _outcome("content", "skipped", 0, "No HTTP response available.")
    result = probe.http
    if not result.is_html or result.body is None:
        return _outcome(
            "content",
            "skipped",
            0,
            f"Content type {result.content_type or 'unknown'} is not HTML.",
            {"content_type": result.content_type},
        )

    page_https = urlsplit(result.final_url).scheme == "https"
    analysis = analyze_html(result.body, result.encoding, page_is_https=page_https)
    details = {
        "title": analysis.title,
        "title_length": analysis.title_length,
        "meta_description_length": analysis.meta_description_length,
        "viewport": analysis.viewport,
        "lang": analysis.lang,
        "h1_count": analysis.h1_count,
        "h1_texts": analysis.h1_texts[:3],
        "h2_count": analysis.h2_count,
        "images": analysis.images,
        "images_missing_alt": analysis.images_missing_alt,
        "images_empty_alt": analysis.images_empty_alt,
        "links": analysis.links,
        "inline_scripts": analysis.inline_scripts,
        "external_scripts": analysis.external_scripts,
        "json_ld_blocks": analysis.json_ld_blocks,
        "forms": analysis.forms,
        "insecure_forms": analysis.insecure_forms,
        "canonical": analysis.canonical,
        "meta_robots": analysis.meta_robots,
        "og_tags": analysis.og_tags,
        "has_doctype": analysis.has_doctype,
        "charset": analysis.charset,
        "mixed_content": analysis.mixed_content[:5],
        "mixed_content_count": len(analysis.mixed_content),
        "has_favicon": analysis.has_favicon,
    }

    score = 100
    findings: list[FindingDraft] = []

    if not analysis.has_doctype:
        score -= 4
    if not analysis.title:
        score -= 22
        findings.append(
            finding(
                severity="medium",
                category="content",
                title="Page title is missing",
                description="The root document has no <title>.",
                recommendation="Add a unique, descriptive page title.",
                check_key="content",
            )
        )
    elif analysis.title_length < 10 or analysis.title_length > 70:
        score -= 6
        findings.append(
            finding(
                severity="low",
                category="content",
                title="Page title length is outside the recommended range",
                description=(
                    f"The title is {analysis.title_length} characters; 10–70 is recommended."
                ),
                recommendation="Write a concise, descriptive title between 10 and 70 characters.",
                evidence={"title_length": analysis.title_length},
                check_key="content",
            )
        )
    if analysis.meta_description_length < 40:
        score -= 6
        findings.append(
            finding(
                severity="low",
                category="content",
                title="Meta description is missing or short",
                description="Search engines and link previews have little descriptive text.",
                recommendation="Add a 50–160 character meta description.",
                check_key="content",
            )
        )
    if not analysis.viewport:
        score -= 12
        findings.append(
            finding(
                severity="medium",
                category="content",
                title="Responsive viewport meta tag is missing",
                description="The page does not declare a viewport, so mobile rendering may be broken.",
                recommendation='Add <meta name="viewport" content="width=device-width, initial-scale=1">.',
                check_key="content",
            )
        )
    if analysis.lang is None:
        score -= 4
        findings.append(
            finding(
                severity="low",
                category="content",
                title="Page language is not declared",
                description="The <html> element has no lang attribute.",
                recommendation='Add a lang attribute such as <html lang="en">.',
                check_key="content",
            )
        )
    if analysis.h1_count != 1:
        score -= 8
        findings.append(
            finding(
                severity="low",
                category="content",
                title="Unexpected number of H1 headings",
                description=f"Found {analysis.h1_count} H1 headings.",
                recommendation="Use exactly one primary H1 per page.",
                evidence={"h1_count": analysis.h1_count},
                check_key="content",
            )
        )
    if analysis.images and analysis.images_missing_alt / analysis.images > 0.2:
        score -= 8
        findings.append(
            finding(
                severity="low",
                category="content",
                title="Many images lack alt text",
                description=(
                    f"{analysis.images_missing_alt} of {analysis.images} images have no alt attribute."
                ),
                recommendation="Add meaningful alt text; use alt=\"\" for decorative images.",
                evidence={"images": analysis.images, "missing_alt": analysis.images_missing_alt},
                check_key="content",
            )
        )
    if analysis.mixed_content:
        score -= 20
        findings.append(
            finding(
                severity="high",
                category="content",
                title="HTTPS page references insecure resources",
                description=(
                    f"{len(analysis.mixed_content)} HTTP resource URL(s) were found on an HTTPS page. "
                    "Browsers may block them."
                ),
                recommendation="Serve all scripts, styles, images, and frames over HTTPS.",
                evidence={"examples": analysis.mixed_content[:5]},
                check_key="content",
            )
        )
    if analysis.insecure_forms:
        score -= 15
        findings.append(
            finding(
                severity="high",
                category="content",
                title="Form submits over plain HTTP",
                description=f"{analysis.insecure_forms} form action(s) use http://.",
                recommendation="Submit forms to HTTPS endpoints.",
                evidence={"insecure_forms": analysis.insecure_forms},
                check_key="content",
            )
        )

    score = max(0, score)
    status = "pass" if score >= 85 else "warn" if score >= 60 else "fail"
    return _outcome(
        "content", status, score, f"Content quality score {score}/100.", details, findings
    )


def check_performance(probe: ProbeData) -> CheckOutcome:
    if probe.http is None:
        return _outcome("performance", "skipped", 0, "No HTTP response available.")
    result = probe.http
    findings: list[FindingDraft] = []
    score = 100
    ttfb = result.ttfb_ms
    total = result.elapsed_ms
    body = result.body_bytes
    content_length = result.header("content-length")
    encoding = result.header("content-encoding")

    if ttfb > 1500:
        score -= 35
        findings.append(
            finding(
                severity="high",
                category="performance",
                title="Slow time to first byte",
                description=f"TTFB was {ttfb} ms.",
                recommendation=(
                    "Profile origin rendering and database queries, add caching, and check upstream "
                    "latency."
                ),
                evidence={"ttfb_ms": ttfb},
                check_key="performance",
            )
        )
    elif ttfb > 500:
        score -= 15
        findings.append(
            finding(
                severity="medium",
                category="performance",
                title="Elevated time to first byte",
                description=f"TTFB was {ttfb} ms.",
                recommendation="Investigate origin processing time and edge caching.",
                evidence={"ttfb_ms": ttfb},
                check_key="performance",
            )
        )

    if total > 4000:
        score -= 20
        findings.append(
            finding(
                severity="medium",
                category="performance",
                title="Slow full-page response",
                description=f"The HTML response completed in {total} ms.",
                recommendation="Reduce origin work and payload size; use a CDN for static assets.",
                evidence={"elapsed_ms": total},
                check_key="performance",
            )
        )
    elif total > 2000:
        score -= 8
        findings.append(
            finding(
                severity="low",
                category="performance",
                title="Full-page response exceeds 2 seconds",
                description=f"The HTML response completed in {total} ms.",
                recommendation="Review origin processing time and enable response caching.",
                evidence={"elapsed_ms": total},
                check_key="performance",
            )
        )

    if body > 1_500_000:
        score -= 12
        findings.append(
            finding(
                severity="medium",
                category="performance",
                title="Large HTML document",
                description=f"The HTML payload is {body} bytes (decoded, possibly truncated).",
                recommendation="Stream or paginate large documents and remove inlined data.",
                evidence={"body_bytes": body, "truncated": result.body_truncated},
                check_key="performance",
            )
        )

    if (
        result.is_html
        and body > 100_000
        and not encoding
        and content_length
    ):
        score -= 6
        findings.append(
            finding(
                severity="low",
                category="performance",
                title="Compression is not enabled",
                description="A large HTML response has no Content-Encoding.",
                recommendation="Enable gzip or Brotli compression at the edge or origin.",
                evidence={"body_bytes": body},
                check_key="performance",
            )
        )

    score = max(0, score)
    status = "pass" if score >= 85 else "warn" if score >= 60 else "fail"
    details = {
        "ttfb_ms": ttfb,
        "elapsed_ms": total,
        "body_bytes": body,
        "content_length": content_length,
        "content_encoding": encoding,
        "http_version": result.http_version,
        "redirect_count": len(result.redirects),
        "truncated": result.body_truncated,
    }
    return _outcome(
        "performance", status, score, f"TTFB {ttfb} ms, total {total} ms.", details, findings
    )


def check_redirects(probe: ProbeData) -> CheckOutcome:
    if probe.http is None:
        return _outcome(
            "redirects",
            "skipped",
            0,
            "No response available for redirect analysis.",
            {"error": probe.http_error},
        )
    result = probe.http
    chain = result.redirects
    details = {
        "count": len(chain),
        "chain": [
            {
                "from": hop.get("from_url", "")[:300],
                "status_code": hop.get("status_code"),
                "to": hop.get("to_url", "")[:300],
                "downgrade": hop.get("downgrade", False),
            }
            for hop in chain[:10]
        ],
        "initial_url": result.requested_url,
        "final_url": result.final_url,
    }
    if not chain:
        return _outcome("redirects", "pass", 100, "No redirects.", details)

    downgrade = any(hop.get("downgrade") for hop in chain)
    if downgrade:
        return _outcome(
            "redirects",
            "fail",
            20,
            "The redirect chain downgrades HTTPS to HTTP.",
            details,
            [
                finding(
                    severity="high",
                    category="security",
                    title="HTTPS downgrade in redirect chain",
                    description="A redirect moved the visitor from HTTPS to plain HTTP.",
                    recommendation="Redirect to HTTPS destinations only and remove the downgrade.",
                    evidence={"chain": details["chain"]},
                    check_key="redirects",
                )
            ],
        )

    score = 100
    findings: list[FindingDraft] = []
    if len(chain) > 3:
        score = 65
        status = "warn"
        findings.append(
            finding(
                severity="low",
                category="content",
                title="Long redirect chain",
                description=f"{len(chain)} redirects were followed before the final response.",
                recommendation="Collapse redirects into a single hop and link directly to the canonical URL.",
                evidence={"count": len(chain), "chain": details["chain"]},
                check_key="redirects",
            )
        )
    else:
        status = "pass"
    return _outcome(
        "redirects",
        status,
        score,
        f"{len(chain)} redirect(s) followed.",
        details,
        findings,
    )


def check_robots(probe: ProbeData) -> CheckOutcome:
    if probe.robots is None:
        return _outcome(
            "robots", "skipped", 0, "robots.txt was not fetched.", {"error": "not_fetched"}
        )

    robots = probe.robots
    sitemap = probe.sitemap
    details: dict = {
        "robots_status": robots.status_code,
        "robots_content_type": robots.content_type,
        "sitemap_status": sitemap.status_code if sitemap else None,
        "sitemap_url": sitemap.final_url if sitemap else None,
        "sitemap_entries": None,
    }
    findings: list[FindingDraft] = []
    score = 100
    status = "pass"

    if robots.status_code == 404:
        score, status = 70, "warn"
        summary = "robots.txt is missing."
        findings.append(
            finding(
                severity="low",
                category="content",
                title="robots.txt is missing",
                description="The site returned HTTP 404 for /robots.txt.",
                recommendation="Publish a robots.txt that describes crawl rules and sitemap location.",
                check_key="robots",
            )
        )
    elif robots.status_code != 200:
        score, status = 50, "warn"
        summary = f"robots.txt returned HTTP {robots.status_code}."
        findings.append(
            finding(
                severity="low",
                category="content",
                title="robots.txt is unavailable",
                description=f"/robots.txt returned HTTP {robots.status_code}.",
                recommendation="Serve robots.txt with HTTP 200 or a valid redirect.",
                evidence={"status_code": robots.status_code},
                check_key="robots",
            )
        )
    else:
        text = (robots.body or b"")[:200_000].decode("utf-8", errors="replace")
        looks_like_robots = any(
            token in text.lower() for token in ("user-agent", "disallow", "allow:", "sitemap:")
        )
        if not looks_like_robots:
            score, status = 55, "warn"
            findings.append(
                finding(
                    severity="low",
                    category="content",
                    title="robots.txt does not look like a robots file",
                    description=(
                        "The robots.txt URL returned content without robots directives, which may "
                        "indicate a soft 404."
                    ),
                    recommendation="Return a valid robots.txt or a real 404.",
                    check_key="robots",
                )
            )
            summary = "robots.txt content is not valid."
        else:
            summary = "robots.txt is present."

    if sitemap is not None and sitemap.status_code == 200:
        body = (sitemap.body or b"")[:500_000].decode("utf-8", errors="replace").lower()
        if "<urlset" in body or "<sitemapindex" in body:
            details["sitemap_entries"] = body.count("<loc>") or None
        else:
            score = max(0, score - 10)
            details["sitemap_entries"] = None
            findings.append(
                finding(
                    severity="low",
                    category="content",
                    title="Sitemap content is not valid XML",
                    description=(
                        "The sitemap URL returned HTTP 200 but the body has no <urlset> or "
                        "<sitemapindex> element."
                    ),
                    recommendation="Serve a valid XML sitemap or return a real 404.",
                    evidence={"sitemap_url": sitemap.final_url},
                    check_key="robots",
                )
            )
    elif robots.status_code == 200:
        score = max(0, score - 5)
        findings.append(
            finding(
                severity="low",
                category="content",
                title="Sitemap is missing or unreachable",
                description=(
                    "No sitemap was discovered from robots.txt and /sitemap.xml did not "
                    "return HTTP 200."
                ),
                recommendation="Publish a sitemap.xml and reference it from robots.txt.",
                evidence={
                    "sitemap_status": sitemap.status_code if sitemap else None,
                    "sitemap_url": sitemap.final_url if sitemap else None,
                },
                check_key="robots",
            )
        )

    return _outcome("robots", status, score, summary, details, findings)


def check_sensitive_paths(probe: ProbeData) -> CheckOutcome:
    if probe.sensitive_skipped:
        return _outcome(
            "sensitive_paths", "skipped", 0, "Sensitive path checks were disabled or not run."
        )

    confirmed = [item for item in probe.sensitive if item.get("confirmed")]
    details = {
        "checked": len(probe.sensitive),
        "exposed": [
            {
                "path": item.get("path"),
                "status": item.get("status"),
                "content_type": item.get("content_type"),
            }
            for item in confirmed
        ],
        "results": [
            {
                "path": item.get("path"),
                "status": item.get("status"),
                "error": item.get("error"),
            }
            for item in probe.sensitive
        ][:10],
    }
    if not confirmed:
        return _outcome(
            "sensitive_paths",
            "pass",
            100,
            f"No exposed files confirmed across {len(probe.sensitive)} path(s).",
            details,
        )

    findings = [
        finding(
            severity="critical",
            category="security",
            title=f"Sensitive file is publicly accessible: {item.get('path')}",
            description=(
                "A well-known sensitive path returned content matching its expected signature. "
                "This can expose credentials or repository data."
            ),
            recommendation=(
                "Block the path at the edge, remove the file from the document root, rotate any "
                "exposed credentials, and audit access logs."
            ),
            evidence={"path": item.get("path"), "status": item.get("status")},
            check_key="sensitive_paths",
        )
        for item in confirmed[:5]
    ]
    return _outcome(
        "sensitive_paths",
        "fail",
        0,
        f"{len(confirmed)} sensitive path(s) confirmed exposed.",
        details,
        findings,
    )


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(percentile * len(ordered)) - 1))
    return ordered[index]


def check_availability(probe: ProbeData) -> CheckOutcome:
    samples = probe.availability
    if not samples:
        return _outcome("availability", "skipped", 0, "No availability samples were collected.")

    successes = [sample for sample in samples if sample.get("ok")]
    latencies = [float(sample.get("latency_ms") or 0) for sample in successes]
    success_rate = len(successes) / len(samples)
    p50 = _percentile(latencies, 0.5)
    p95 = _percentile(latencies, 0.95)
    average = sum(latencies) / len(latencies) if latencies else 0.0
    max_latency = max(latencies) if latencies else 0.0
    min_latency = min(latencies) if latencies else 0.0

    findings: list[FindingDraft] = []
    if success_rate < 1:
        score = 10 if success_rate < 0.5 else 50
        status = "fail" if success_rate < 0.5 else "warn"
        findings.append(
            finding(
                severity="high",
                category="availability",
                title="Intermittent availability",
                description=(
                    f"{len(successes)} of {len(samples)} availability samples succeeded "
                    f"({round(success_rate * 100)}%)."
                ),
                recommendation="Inspect load balancer health, origin capacity, and error logs.",
                evidence={
                    "success_rate": round(success_rate, 3),
                    "errors": [sample.get("error") for sample in samples if not sample.get("ok")][:5],
                },
                check_key="availability",
            )
        )
    elif p95 > 1500:
        score, status = 70, "warn"
        findings.append(
            finding(
                severity="medium",
                category="availability",
                title="High latency during sampling",
                description=f"p95 latency was {int(p95)} ms across {len(samples)} samples.",
                recommendation="Investigate origin latency and caching.",
                evidence={"p95_ms": int(p95), "samples": len(samples)},
                check_key="availability",
            )
        )
    else:
        score, status = 100, "pass"

    details = {
        "samples": len(samples),
        "success_rate": round(success_rate, 3),
        "p50_ms": int(p50),
        "p95_ms": int(p95),
        "average_ms": int(average),
        "max_ms": int(max_latency),
        "min_ms": int(min_latency),
        "p95_note": (
            "Fewer than 20 samples: the p95 value equals the observed maximum latency."
            if len(samples) < 20
            else "p95 computed from 20 or more samples."
        ),
        "latencies_ms": [int(item.get("latency_ms") or 0) for item in samples],
        "errors": [item.get("error") for item in samples if not item.get("ok")][:5],
    }
    return _outcome(
        "availability",
        status,
        score,
        (
            f"{round(success_rate * 100)}% success; p95 {int(p95)} ms, "
            f"max {int(max_latency)} ms across {len(samples)} sample(s)."
        ),
        details,
        findings,
    )


ALL_CHECKS = (
    check_dns,
    check_tls,
    check_http,
    check_performance,
    check_security_headers,
    check_cookies,
    check_content,
    check_redirects,
    check_robots,
    check_sensitive_paths,
    check_availability,
)
