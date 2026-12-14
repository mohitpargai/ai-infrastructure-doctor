from __future__ import annotations

import json
from typing import Any

from app.services.diagnostics.types import DiagnosticReport

SYSTEM_PROMPT = """You are a senior site reliability engineer reviewing an automated website diagnostic.

Rules:
- Use only the evidence in the user message. Never invent hosts, metrics, certificates, CVEs, errors, or causes.
- Every root cause must cite at least one evidence ID from the provided checks or findings.
- affected_checks and related_check values must be check keys present in the evidence.
- confidence is a number from 0 to 1.
- Recommendations must be concrete, safe, and tied to the observed evidence.
- Return exactly one JSON object and no markdown.

Required JSON shape:
{
  "summary": "20-1500 characters",
  "risk_level": "low | medium | high | critical",
  "root_causes": [
    {
      "title": "short title",
      "confidence": 0.0,
      "explanation": "10-1200 characters",
      "evidence_ids": ["C1", "F2"],
      "affected_checks": ["tls"]
    }
  ],
  "recommendations": [
    {
      "title": "short action",
      "priority": "low | medium | high",
      "effort": "low | medium | high",
      "detail": "10-1500 characters",
      "related_check": "tls or null"
    }
  ]
}
"""


class AiInputTooLarge(ValueError):
    def __init__(self, size: int, limit: int):
        super().__init__(f"AI prompt is {size} characters, over the {limit} character limit")
        self.size = size
        self.limit = limit


def _clip(value: Any, *, max_string: int = 500, max_items: int = 12, depth: int = 0) -> Any:
    if depth > 4:
        return None
    if isinstance(value, str):
        return value[:max_string]
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, list):
        return [_clip(item, max_string=max_string, max_items=max_items, depth=depth + 1) for item in value[:max_items]]
    if isinstance(value, dict):
        return {
            str(key)[:60]: _clip(
                item, max_string=max_string, max_items=max_items, depth=depth + 1
            )
            for key, item in list(value.items())[:25]
        }
    return str(value)[:max_string]


def build_ai_prompt(report: DiagnosticReport, max_chars: int) -> tuple[list[dict[str, str]], set[str]]:
    check_ids: dict[str, str] = {}
    checks: list[dict[str, Any]] = []
    for index, outcome in enumerate(report.checks, start=1):
        evidence_id = f"C{index}"
        check_ids[outcome.key] = evidence_id
        checks.append(
            {
                "id": evidence_id,
                "key": outcome.key,
                "status": outcome.status,
                "score": outcome.score,
                "summary": outcome.summary,
                "details": _clip(outcome.details),
            }
        )

    findings: list[dict[str, Any]] = []
    finding_ids: list[str] = []
    for index, outcome in enumerate(report.checks, start=1):
        for draft in outcome.findings:
            evidence_id = f"F{len(finding_ids) + 1}"
            finding_ids.append(evidence_id)
            findings.append(
                {
                    "id": evidence_id,
                    "check": outcome.key,
                    "severity": draft.severity,
                    "title": draft.title,
                    "description": draft.description,
                    "evidence": _clip(draft.evidence, max_string=300, max_items=8),
                    "recommendation": draft.recommendation,
                }
            )

    payload: dict[str, Any] = {
        "target_url": report.url,
        "final_url": report.final_url,
        "score": report.score,
        "grade": report.grade,
        "deterministic_summary": report.summary,
        "checks": checks,
        "findings": findings,
        "rule_based_root_causes": [
            {
                "title": cause.get("title"),
                "severity": cause.get("severity"),
                "confidence": cause.get("confidence"),
                "summary": cause.get("summary"),
                "related_checks": cause.get("related_checks"),
            }
            for cause in report.root_causes[:6]
        ],
    }

    allowed = set(check_ids.values()) | set(finding_ids)
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    total = len(SYSTEM_PROMPT) + len(text)

    if total > max_chars:
        # Drop verbose check details first, then finding bodies. The model still
        # receives every check result, every finding title, and the rule-based RCA.
        for check in payload["checks"]:
            check.pop("details", None)
        for finding in payload["findings"]:
            finding.pop("evidence", None)
            finding["description"] = str(finding["description"])[:240]
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        total = len(SYSTEM_PROMPT) + len(text)

    if total > max_chars:
        payload["findings"] = [
            {
                "id": finding["id"],
                "check": finding["check"],
                "severity": finding["severity"],
                "title": finding["title"],
            }
            for finding in payload["findings"]
        ]
        payload["rule_based_root_causes"] = [
            {
                "title": cause.get("title"),
                "severity": cause.get("severity"),
                "related_checks": cause.get("related_checks"),
            }
            for cause in payload["rule_based_root_causes"]
        ]
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        total = len(SYSTEM_PROMPT) + len(text)

    if total > max_chars:
        raise AiInputTooLarge(total, max_chars)

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "Diagnostic evidence JSON:\n" + text,
        },
    ]
    return messages, allowed
