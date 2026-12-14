from __future__ import annotations

from typing import Any

from app.services.diagnostics.types import CheckOutcome

SEVERITY_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}
MAX_ROOT_CAUSES = 6
CONFIRMED_CONFIDENCE = 0.9


def _evidence(check: CheckOutcome, keys: tuple[str, ...] | None = None) -> dict[str, Any]:
    details = check.details
    if keys is not None:
        details = {key: details[key] for key in keys if key in details}
    return {
        "source": f"check:{check.key}",
        "status": check.status,
        "summary": check.summary,
        "details": details,
    }


def _findings(by_key: dict[str, CheckOutcome], check_keys: tuple[str, ...]) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    for key in check_keys:
        check = by_key.get(key)
        if check is None:
            continue
        for finding in check.findings:
            if finding.severity not in {"critical", "high"}:
                continue
            evidence.append(
                {
                    "source": f"finding:{key}",
                    "severity": finding.severity,
                    "title": finding.title,
                    "evidence": finding.evidence,
                }
            )
    return evidence[:4]


def _cause(
    *,
    cause_id: str,
    title: str,
    severity: str,
    category: str,
    confidence: float,
    summary: str,
    evidence: list[dict[str, Any]],
    recommendations: list[str],
    check_keys: tuple[str, ...],
    status: str | None = None,
) -> dict[str, Any]:
    return {
        "id": cause_id,
        "title": title,
        "severity": severity,
        "category": category,
        "confidence": round(confidence, 2),
        "status": status
        or ("confirmed" if confidence >= CONFIRMED_CONFIDENCE else "potential"),
        "summary": summary,
        "evidence": evidence,
        "recommendations": recommendations,
        "related_checks": list(check_keys),
    }


def build_root_causes(checks: list[CheckOutcome]) -> list[dict[str, Any]]:
    """Map deterministic check evidence to ranked root-cause hypotheses.

    Every cause is linked to the check outputs that produced it. No LLM is
    involved, so this analysis always works and is reproducible in tests.
    """

    by_key = {check.key: check for check in checks}
    causes: list[dict[str, Any]] = []

    dns = by_key.get("dns")
    if dns is not None and dns.status == "fail":
        causes.append(
            _cause(
                cause_id="dns_resolution_failure",
                title="DNS resolution failure",
                severity="high",
                category="dns",
                confidence=0.97,
                summary=(
                    "Visitors cannot reach the site because the hostname does not resolve to a "
                    "usable address from the diagnostic worker."
                ),
                evidence=[_evidence(dns)],
                recommendations=[
                    "Verify registrar delegation, the DNS zone, and A/AAAA records.",
                    "Check DNSSEC and recent nameserver changes.",
                    "Re-run the diagnostic after DNS propagation.",
                ],
                check_keys=("dns",),
            )
        )

    tls = by_key.get("tls")
    if tls is not None and tls.status == "fail":
        days = tls.details.get("days_remaining")
        verified = tls.details.get("verified")
        version = str(tls.details.get("version") or "")
        if isinstance(days, int) and days <= 0:
            causes.append(
                _cause(
                    cause_id="tls_certificate_expired",
                    title="TLS certificate has expired",
                    severity="critical",
                    category="tls",
                    confidence=0.99,
                    summary=(
                        "The serving certificate is outside its validity window, so browsers "
                        "will show a security warning."
                    ),
                    evidence=[_evidence(tls, ("not_after", "days_remaining", "issuer", "subject"))],
                    recommendations=[
                        "Renew the certificate immediately and reload the reverse proxy.",
                        "Automate renewal and add expiry alerting with 30-day notice.",
                    ],
                    check_keys=("tls",),
                )
            )
        elif verified is False:
            causes.append(
                _cause(
                    cause_id="tls_certificate_untrusted",
                    title="TLS certificate chain is not trusted",
                    severity="high",
                    category="tls",
                    confidence=0.95,
                    summary=(
                        "The certificate could not be verified against the public trust store. "
                        "This usually means a missing intermediate, a self-signed certificate, or "
                        "a hostname mismatch."
                    ),
                    evidence=[
                        _evidence(
                            tls,
                            (
                                "issuer",
                                "subject",
                                "sans",
                                "not_after",
                                "verification_error",
                            ),
                        )
                    ],
                    recommendations=[
                        "Serve the full certificate chain including intermediates.",
                        "Use a publicly trusted CA and ensure the hostname is in the SAN list.",
                    ],
                    check_keys=("tls",),
                )
            )
        elif isinstance(days, int) and days <= 30:
            causes.append(
                _cause(
                    cause_id="tls_certificate_expiring",
                    title="TLS certificate is close to expiry",
                    severity="high" if days <= 7 else "medium",
                    category="tls",
                    confidence=0.93,
                    summary=f"The certificate expires in {days} day(s).",
                    evidence=[_evidence(tls, ("not_after", "days_remaining", "issuer"))],
                    recommendations=[
                        "Renew the certificate before expiry and verify automated renewal.",
                    ],
                    check_keys=("tls",),
                )
            )
        elif tls.details.get("error"):
            causes.append(
                _cause(
                    cause_id="tls_handshake_failure",
                    title="TLS handshake failed",
                    severity="high",
                    category="tls",
                    confidence=0.9,
                    summary=(
                        "A verified TLS connection could not be established to the target. "
                        "HTTPS visitors may be unable to connect."
                    ),
                    evidence=[_evidence(tls, ("error",))],
                    recommendations=[
                        "Check SNI, protocol versions, cipher suites, and certificate chain.",
                        "Confirm the load balancer forwards TLS traffic to the origin correctly.",
                    ],
                    check_keys=("tls",),
                )
            )

        if version in {"TLSv1", "TLSv1.1", "SSLv3", "SSLv2"}:
            causes.append(
                _cause(
                    cause_id="tls_obsolete_protocol",
                    title=f"Obsolete TLS protocol negotiated ({version})",
                    severity="high",
                    category="tls",
                    confidence=0.98,
                    summary=(
                        "The endpoint negotiated a deprecated TLS version with known weaknesses."
                    ),
                    evidence=[_evidence(tls, ("version", "cipher"))],
                    recommendations=[
                        "Disable TLS 1.0/1.1 and require TLS 1.2 or newer.",
                        "Prefer TLS 1.3 and modern cipher suites.",
                    ],
                    check_keys=("tls",),
                )
            )

    http = by_key.get("http")
    if http is not None and http.status == "fail":
        error = http.details.get("error")
        if error:
            if error in {"blocked_address", "ssrf_blocked", "port_not_allowed"}:
                causes.append(
                    _cause(
                        cause_id="outbound_address_blocked",
                        title="Target address is blocked by the outbound policy",
                        severity="high",
                        category="security",
                        confidence=0.85,
                        summary=(
                            "The request, or one of its redirects, points to a private, reserved, "
                            "or disallowed address, so the diagnostic refused to connect."
                        ),
                        evidence=[_evidence(http, ("error", "message"))],
                        recommendations=[
                            "Confirm the target and redirect chain point to public infrastructure.",
                            "Remove redirects to internal or metadata addresses.",
                        ],
                        check_keys=("http",),
                    )
                )
            else:
                causes.append(
                    _cause(
                        cause_id="target_unreachable",
                        title="Origin is unreachable or timing out",
                        severity="critical" if error in {"timeout", "connect_error"} else "high",
                        category="availability",
                        confidence=0.93,
                        summary=(
                            "The diagnostic worker could not complete an HTTP request to the "
                            f"target ({error})."
                        ),
                        evidence=[_evidence(http, ("error", "message"))],
                        recommendations=[
                            "Check that the host is running and the port is open from the internet.",
                            "Review firewall, security group, and WAF rules for the diagnostic user agent.",
                            "Confirm DNS points at the intended load balancer.",
                        ],
                        check_keys=("http", "dns"),
                    )
                )
        else:
            status_code = http.details.get("status_code")
            if isinstance(status_code, int) and status_code >= 500:
                upstream = status_code in {502, 503, 504}
                causes.append(
                    _cause(
                        cause_id="origin_server_error",
                        title=(
                            "Upstream is unavailable or overloaded"
                            if upstream
                            else f"Origin application is returning HTTP {status_code}"
                        ),
                        severity="high",
                        category="availability",
                        confidence=0.9,
                        summary=(
                            f"The target returned HTTP {status_code}. "
                            + (
                                "A gateway status indicates the upstream did not answer correctly."
                                if upstream
                                else "This points to an application exception or failed dependency."
                            )
                        ),
                        evidence=[
                            _evidence(http, ("status_code", "reason", "server", "ttfb_ms", "final_url"))
                        ],
                        recommendations=[
                            "Inspect origin and reverse-proxy logs around the request time.",
                            "Check upstream health, recent deployments, and dependency availability.",
                        ],
                        check_keys=("http", "availability"),
                    )
                )

    redirects = by_key.get("redirects")
    chain = (redirects.details.get("chain") if redirects else None) or []
    if any(hop.get("downgrade") for hop in chain):
        causes.append(
            _cause(
                cause_id="https_redirect_downgrade",
                title="Redirect chain downgrades HTTPS to HTTP",
                severity="high",
                category="security",
                confidence=0.98,
                summary="A redirect sends visitors from HTTPS to plain HTTP, weakening transport security.",
                evidence=[_evidence(redirects, ("chain", "initial_url", "final_url"))]
                if redirects
                else [],
                recommendations=[
                    "Change the redirect target to an HTTPS URL.",
                    "Audit redirect rules for hard-coded http:// destinations.",
                ],
                check_keys=("redirects",),
            )
        )

    headers = by_key.get("security_headers")
    if headers is not None and headers.details.get("scheme") == "http":
        causes.append(
            _cause(
                cause_id="no_https",
                title="Site is served over plain HTTP",
                severity="high",
                category="security",
                confidence=0.96,
                summary="Traffic is not encrypted and can be intercepted or modified in transit.",
                evidence=[_evidence(headers, ("scheme",))],
                recommendations=[
                    "Install a valid certificate and serve all traffic over HTTPS.",
                    "Redirect HTTP to HTTPS and enable HSTS.",
                ],
                check_keys=("security_headers", "tls"),
            )
        )

    availability = by_key.get("availability")
    if availability is not None and availability.status in {"warn", "fail"}:
        rate = availability.details.get("success_rate")
        if isinstance(rate, (int, float)) and rate < 1:
            causes.append(
                _cause(
                    cause_id="intermittent_availability",
                    title="Intermittent availability under repeated sampling",
                    severity="critical" if rate < 0.5 else "high",
                    category="availability",
                    confidence=0.88,
                    summary=(
                        f"{round(float(rate) * 100)}% of availability samples succeeded, which "
                        "suggests flapping, capacity pressure, or rate limiting rather than a "
                        "single bad response."
                    ),
                    evidence=[_evidence(availability, ("samples", "success_rate", "errors"))],
                    recommendations=[
                        "Inspect load-balancer health checks and origin capacity.",
                        "Look for crash loops, worker saturation, and upstream timeouts.",
                    ],
                    check_keys=("availability", "http"),
                )
            )

    performance = by_key.get("performance")
    ttfb = performance.details.get("ttfb_ms") if performance else None
    p95 = availability.details.get("p95_ms") if availability else None
    slow_ttfb = isinstance(ttfb, int) and ttfb > 1500
    slow_p95 = isinstance(p95, int) and p95 > 1500
    if slow_ttfb or slow_p95:
        causes.append(
            _cause(
                cause_id="slow_origin_response",
                title="Origin response time is over budget",
                severity="high" if slow_ttfb else "medium",
                category="performance",
                confidence=0.82,
                summary=(
                    "Requests take too long before the first byte, which points at server-side "
                    "work, database latency, or an overloaded upstream rather than asset weight."
                ),
                evidence=[
                    item
                    for item in (
                        _evidence(performance, ("ttfb_ms", "elapsed_ms")) if performance else None,
                        _evidence(availability, ("p50_ms", "p95_ms", "samples", "latencies_ms"))
                        if availability
                        else None,
                    )
                    if item is not None
                ],
                recommendations=[
                    "Profile origin request handling and slow database queries.",
                    "Add caching at the edge and for expensive server-side work.",
                    "Check upstream latency and connection pool saturation.",
                ],
                check_keys=("performance", "availability"),
            )
        )

    sensitive = by_key.get("sensitive_paths")
    exposed = (sensitive.details.get("exposed") if sensitive else None) or []
    if exposed:
        causes.append(
            _cause(
                cause_id="sensitive_file_exposure",
                title="Sensitive files are publicly accessible",
                severity="critical",
                category="security",
                confidence=0.97,
                summary=(
                    f"{len(exposed)} well-known sensitive path(s) returned content matching their "
                    "expected file signature."
                ),
                evidence=[_evidence(sensitive, ("exposed", "checked"))],
                recommendations=[
                    "Block the paths at the edge and remove the files from the document root.",
                    "Rotate credentials that may have been exposed and audit access logs.",
                    "Review deployment artifacts so backups and VCS directories are never published.",
                ],
                check_keys=("sensitive_paths",),
            )
        )

    content = by_key.get("content")
    mixed = content.details.get("mixed_content_count") if content else 0
    if isinstance(mixed, int) and mixed > 0:
        causes.append(
            _cause(
                cause_id="mixed_content",
                title="HTTPS page loads insecure HTTP resources",
                severity="high",
                category="content",
                confidence=0.9,
                summary=(
                    f"{mixed} resource URL(s) use plain HTTP on an HTTPS page. Browsers may block "
                    "them or mark the page as not fully secure."
                ),
                evidence=[_evidence(content, ("mixed_content", "mixed_content_count"))],
                recommendations=[
                    "Serve scripts, styles, images, and frames over HTTPS.",
                    "Update hard-coded http:// URLs in templates and CMS content.",
                ],
                check_keys=("content",),
            )
        )

    if headers is not None and headers.score < 50 and headers.status != "skipped":
        causes.append(
            _cause(
                cause_id="missing_security_headers",
                title="Browser security header baseline is missing",
                severity="medium",
                category="security",
                confidence=0.78,
                summary=(
                    "Several protective response headers are absent, increasing exposure to "
                    "clickjacking, MIME sniffing, and script injection."
                ),
                evidence=[_evidence(headers)],
                recommendations=[
                    "Add HSTS, a restrictive Content-Security-Policy, nosniff, frame protection, "
                    "and a referrer policy.",
                    "Roll CSP out in report-only mode first, then enforce it.",
                ],
                check_keys=("security_headers",),
            )
        )

    for cause in causes:
        cause["evidence"].extend(_findings(by_key, tuple(cause["related_checks"])))

    causes.sort(
        key=lambda cause: (SEVERITY_RANK.get(str(cause["severity"]), 0), cause["confidence"]),
        reverse=True,
    )
    return causes[:MAX_ROOT_CAUSES]
