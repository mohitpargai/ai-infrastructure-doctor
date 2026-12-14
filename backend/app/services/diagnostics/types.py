from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.services.fetcher import FetchResult, TlsInfo


@dataclass
class FindingDraft:
    severity: str
    category: str
    title: str
    description: str
    evidence: dict = field(default_factory=dict)
    recommendation: str | None = None
    check_key: str | None = None


@dataclass
class CheckOutcome:
    key: str
    title: str
    category: str
    status: str
    score: int
    weight: int
    summary: str
    details: dict = field(default_factory=dict)
    findings: list[FindingDraft] = field(default_factory=list)
    duration_ms: int = 0


@dataclass
class ProbeData:
    target_url: str
    initial_scheme: str
    http: FetchResult | None = None
    http_error: dict | None = None
    dns: dict | None = None
    dns_error: str | None = None
    tls: TlsInfo | None = None
    tls_error: str | None = None
    robots: FetchResult | None = None
    sitemap: FetchResult | None = None
    availability: list[dict] = field(default_factory=list)
    sensitive: list[dict] = field(default_factory=list)
    sensitive_skipped: bool = True

    @property
    def final_scheme(self) -> str | None:
        return self.http.final_url.split(":", 1)[0] if self.http else None

    @property
    def final_url(self) -> str | None:
        return self.http.final_url if self.http else None


@dataclass
class DiagnosticReport:
    url: str
    final_url: str | None
    score: int
    grade: str
    summary: str
    checks: list[CheckOutcome]
    root_causes: list[dict]
    started_at: datetime
    finished_at: datetime
    duration_ms: int


class DiagnosticError(Exception):
    def __init__(self, message: str, *, code: str = "diagnostic_failed"):
        super().__init__(message)
        self.message = message
        self.code = code
