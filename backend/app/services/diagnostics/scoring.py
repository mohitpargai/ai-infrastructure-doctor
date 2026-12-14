from __future__ import annotations

from app.services.diagnostics.types import CheckOutcome, FindingDraft

CHECK_WEIGHTS: dict[str, int] = {
    "dns": 5,
    "tls": 15,
    "http": 20,
    "performance": 15,
    "security_headers": 15,
    "cookies": 5,
    "content": 10,
    "redirects": 5,
    "robots": 3,
    "sensitive_paths": 5,
    "availability": 2,
}

CHECK_TITLES: dict[str, str] = {
    "dns": "DNS resolution",
    "tls": "TLS configuration",
    "http": "HTTP availability",
    "performance": "Performance budget",
    "security_headers": "Security headers",
    "cookies": "Cookie security",
    "content": "HTML & content quality",
    "redirects": "Redirect chain",
    "robots": "robots.txt & sitemap",
    "sensitive_paths": "Sensitive path exposure",
    "availability": "Availability sampling",
}

CHECK_CATEGORIES: dict[str, str] = {
    "dns": "dns",
    "tls": "tls",
    "http": "availability",
    "performance": "performance",
    "security_headers": "security",
    "cookies": "security",
    "content": "content",
    "redirects": "security",
    "robots": "content",
    "sensitive_paths": "security",
    "availability": "availability",
}


def grade_for(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


# A critical finding must never be averaged away by otherwise healthy checks.
CRITICAL_GRADE_CAP = 59


def finalize(checks: list[CheckOutcome], root_causes: list[dict]) -> tuple[int, str, str]:
    scored = [check for check in checks if check.status != "skipped" and check.weight > 0]
    total_weight = sum(check.weight for check in scored)
    score = (
        round(sum(check.score * check.weight for check in scored) / total_weight)
        if total_weight
        else 0
    )
    score = max(0, min(100, score))

    findings = [finding for check in checks for finding in check.findings]
    critical = [item for item in findings if item.severity == "critical"]
    if critical:
        score = min(score, CRITICAL_GRADE_CAP)
    grade = grade_for(score)

    high = sum(1 for item in findings if item.severity == "high")
    medium = sum(1 for item in findings if item.severity == "medium")

    summary = f"Scored {score}/100 ({grade})."
    if critical:
        summary += (
            f" {len(critical)} critical-severity issue"
            f"{'s' if len(critical) != 1 else ''} detected; the overall grade is capped at F."
        )
    elif high:
        summary += f" {high} high-severity issue{'s' if high != 1 else ''}."
    if medium:
        summary += f" {medium} medium-severity issue{'s' if medium != 1 else ''}."
    if root_causes:
        summary += " Primary concern: " + str(root_causes[0]["title"]) + "."
    if not findings:
        summary += " No significant issues detected by the configured checks."
    return score, grade, summary


def finding(
    *,
    severity: str,
    category: str,
    title: str,
    description: str,
    recommendation: str | None = None,
    evidence: dict | None = None,
    check_key: str | None = None,
) -> FindingDraft:
    return FindingDraft(
        severity=severity,
        category=category,
        title=title,
        description=description,
        recommendation=recommendation,
        evidence=evidence or {},
        check_key=check_key,
    )
