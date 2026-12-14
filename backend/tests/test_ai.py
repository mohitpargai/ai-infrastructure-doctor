from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from tests.conftest import auth_headers, register

SITE_HTML = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>AI Fixture Website</title>
<meta name="description" content="A local fixture used by AI analysis integration tests.">
<meta name="viewport" content="width=device-width, initial-scale=1">
</head><body><h1>AI fixture</h1></body></html>
"""

SECURITY_HEADERS = {
    "Content-Type": "text/html; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
}

VALID_ANALYSIS = {
    "summary": "The exposed Git metadata is confirmed by the sensitive-path probe.",
    "risk_level": "critical",
    "root_causes": [
        {
            "title": "Exposed Git metadata",
            "confidence": 0.95,
            "explanation": "The repository HEAD file is publicly readable.",
            "evidence_ids": ["C10"],
            "affected_checks": ["sensitive_paths"],
        }
    ],
    "recommendations": [
        {
            "title": "Remove exposed Git metadata",
            "priority": "high",
            "effort": "low",
            "detail": "Block .git at the edge and deploy an artifact that excludes it.",
            "related_check": "sensitive_paths",
        }
    ],
}


class SiteHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send(self, code: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        for key, value in {**SECURITY_HEADERS, **(headers or {})}.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/":
            self._send(200, SITE_HTML)
        elif path == "/robots.txt":
            self._send(200, b"User-agent: *\nDisallow:\n", {"Content-Type": "text/plain"})
        elif path == "/.git/HEAD":
            self._send(200, b"ref: refs/heads/main\n", {"Content-Type": "text/plain"})
        else:
            self._send(404, b"not found", {"Content-Type": "text/plain"})


class LlmState:
    mode = "ok"
    last_request: dict | None = None
    last_auth: str | None = None


class LlmHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send(self, code: int, payload: dict, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        for key, value in {
            "Content-Type": "application/json",
            **(headers or {}),
        }.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/v1/models":
            self._send(200, {"object": "list", "data": [{"id": "fake-model"}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path != "/v1/chat/completions":
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        LlmState.last_auth = self.headers.get("Authorization")
        try:
            LlmState.last_request = json.loads(raw)
        except json.JSONDecodeError:
            LlmState.last_request = None

        if LlmState.mode == "http_500":
            self._send(500, {"error": "provider exploded"})
            return

        if LlmState.mode == "invalid_json":
            content = "this is not json"
        elif LlmState.mode == "invalid_schema":
            content = json.dumps({"summary": "too short"})
        else:
            content = json.dumps(VALID_ANALYSIS)

        self._send(
            200,
            {
                "id": "chatcmpl-fixture",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180},
            },
        )


def _serve(handler) -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture(scope="module")
def site_url() -> str:
    server, url = _serve(SiteHandler)
    yield url
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def llm_url() -> str:
    server, url = _serve(LlmHandler)
    yield url + "/v1"
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def reset_llm_state():
    LlmState.mode = "ok"
    LlmState.last_request = None
    LlmState.last_auth = None
    yield


async def _org_and_target(client, site_url: str):
    data = await register(client, email="ai@example.com", org_name="AI Org")
    headers = auth_headers(data["access_token"])
    org_id = data["memberships"][0]["org_id"]
    project = await client.post(
        f"/api/v1/orgs/{org_id}/projects",
        headers=headers,
        json={"name": "Website"},
    )
    project_id = project.json()["id"]
    target = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project_id}/targets",
        headers=headers,
        json={"name": "Site", "url": site_url + "/", "authorized": True},
    )
    assert target.status_code == 201, target.text
    return headers, org_id, target.json()


async def _provider(
    client,
    headers,
    org_id: str,
    llm_url: str,
    *,
    name: str = "Fake provider",
    key: str = "sk-test-1234",
    is_default: bool = True,
):
    response = await client.post(
        f"/api/v1/orgs/{org_id}/llm/providers",
        headers=headers,
        json={
            "name": name,
            "base_url": llm_url,
            "api_key": key,
            "default_model": "fake-model",
            "is_default": is_default,
            "enabled": True,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _run_diagnostic(client, headers, org_id: str, target_id: str) -> str:
    queued = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target_id}/diagnostics", headers=headers
    )
    assert queued.status_code == 202, queued.text
    from app.workers.diagnostics import process_next_run

    assert await process_next_run() is True
    return queued.json()["id"]


async def test_provider_crud_masks_key_and_encrypts(client, llm_url: str, session) -> None:
    from app.core.crypto import decrypt_secret
    from app.db.models import LlmProvider
    from sqlalchemy import select

    data = await register(client, email="providers@example.com", org_name="Providers Org")
    headers = auth_headers(data["access_token"])
    org_id = data["memberships"][0]["org_id"]

    created = await _provider(client, headers, org_id, llm_url)
    assert created["api_key_last4"] == "1234"
    assert "api_key" not in created
    assert "api_key_encrypted" not in created
    assert created["is_default"] is True

    row = await session.scalar(select(LlmProvider).where(LlmProvider.id == created["id"]))
    assert row is not None
    assert row.api_key_encrypted != "sk-test-1234"
    assert decrypt_secret(row.api_key_encrypted) == "sk-test-1234"

    second = await _provider(
        client, headers, org_id, llm_url, name="Second", key="sk-other-9999", is_default=True
    )
    providers = await client.get(f"/api/v1/orgs/{org_id}/llm/providers", headers=headers)
    by_id = {item["id"]: item for item in providers.json()}
    assert by_id[created["id"]]["is_default"] is False
    assert by_id[second["id"]]["is_default"] is True

    disabled = await client.patch(
        f"/api/v1/orgs/{org_id}/llm/providers/{second['id']}",
        headers=headers,
        json={"enabled": False},
    )
    assert disabled.status_code == 200
    assert disabled.json()["is_default"] is False
    assert disabled.json()["enabled"] is False

    invalid = await client.post(
        f"/api/v1/orgs/{org_id}/llm/providers",
        headers=headers,
        json={
            "name": "Bad",
            "base_url": "file:///etc/passwd",
            "api_key": "x",
            "default_model": "nope",
        },
    )
    assert invalid.status_code == 422

    other = await register(client, email="providers-other@example.com", org_name="Other")
    other_headers = auth_headers(other["access_token"])
    other_org = other["memberships"][0]["org_id"]
    foreign = await client.patch(
        f"/api/v1/orgs/{other_org}/llm/providers/{created['id']}",
        headers=other_headers,
        json={"name": "Hijacked provider"},
    )
    assert foreign.status_code == 404


async def test_provider_health_check(client, llm_url: str) -> None:
    data = await register(client, email="health@example.com", org_name="Health Org")
    headers = auth_headers(data["access_token"])
    org_id = data["memberships"][0]["org_id"]
    provider = await _provider(client, headers, org_id, llm_url)

    health = await client.post(
        f"/api/v1/orgs/{org_id}/llm/providers/{provider['id']}/health", headers=headers
    )
    assert health.status_code == 200, health.text
    assert health.json()["status"] == "healthy"
    assert health.json()["latency_ms"] >= 0

    listed = await client.get(f"/api/v1/orgs/{org_id}/llm/providers", headers=headers)
    row = next(item for item in listed.json() if item["id"] == provider["id"])
    assert row["last_check_status"] == "healthy"


async def test_diagnostic_ai_success_and_analytics(client, site_url: str, llm_url: str) -> None:
    headers, org_id, target = await _org_and_target(client, site_url)
    await _provider(client, headers, org_id, llm_url)
    run_id = await _run_diagnostic(client, headers, org_id, target["id"])

    detail = await client.get(f"/api/v1/orgs/{org_id}/diagnostics/{run_id}", headers=headers)
    payload = detail.json()
    assert payload["status"] == "completed"
    assert payload["ai_status"] == "completed"
    analysis = payload["ai_analysis"]
    assert analysis["status"] == "completed"
    assert analysis["provider_name"] == "Fake provider"
    assert analysis["model"] == "fake-model"
    assert analysis["risk_level"] == "critical"
    assert analysis["input_tokens"] == 120
    assert analysis["output_tokens"] == 60
    assert analysis["root_causes"][0]["title"] == "Exposed Git metadata"
    assert analysis["root_causes"][0]["status"] == "potential"
    assert analysis["root_causes"][0]["source"] == "ai"
    assert analysis["recommendations"][0]["title"] == "Remove exposed Git metadata"

    assert LlmState.last_auth == "Bearer sk-test-1234"
    assert LlmState.last_request is not None
    assert LlmState.last_request["model"] == "fake-model"
    prompt = json.dumps(LlmState.last_request["messages"])
    assert "sk-test-1234" not in prompt
    assert "Diagnostic evidence JSON" in prompt

    recommendations = await client.get(
        f"/api/v1/orgs/{org_id}/recommendations", headers=headers
    )
    assert recommendations.status_code == 200
    assert any(item["source"] == "ai" for item in recommendations.json())

    ledger = await client.get(f"/api/v1/orgs/{org_id}/llm/requests", headers=headers)
    assert ledger.status_code == 200
    assert len(ledger.json()) == 1
    entry = ledger.json()[0]
    assert entry["source"] == "diagnostic_ai"
    assert entry["status"] == "success"
    assert entry["total_tokens"] == 180

    analytics = await client.get(
        f"/api/v1/orgs/{org_id}/llm/analytics?window_hours=24", headers=headers
    )
    assert analytics.status_code == 200, analytics.text
    stats = analytics.json()
    assert stats["requests"] == 1
    assert stats["errors"] == 0
    assert stats["total_tokens"] == 180
    assert stats["groups"][0]["provider_name"] == "Fake provider"
    assert stats["cost_usd"] == 0.0


async def test_invalid_json_falls_back_to_deterministic(
    client, site_url: str, llm_url: str
) -> None:
    LlmState.mode = "invalid_json"
    headers, org_id, target = await _org_and_target(client, site_url)
    await _provider(client, headers, org_id, llm_url)
    run_id = await _run_diagnostic(client, headers, org_id, target["id"])

    detail = await client.get(f"/api/v1/orgs/{org_id}/diagnostics/{run_id}", headers=headers)
    payload = detail.json()
    assert payload["status"] == "completed"
    assert payload["ai_status"] == "invalid_output"
    assert payload["ai_analysis"]["status"] == "invalid_output"
    assert payload["ai_analysis"]["error"]
    assert payload["root_causes"]

    ledger = await client.get(f"/api/v1/orgs/{org_id}/llm/requests", headers=headers)
    entry = ledger.json()[0]
    assert entry["status"] == "error"
    assert entry["error_code"] == "invalid_json"
    assert entry["total_tokens"] == 180


async def test_provider_error_falls_back_without_failing_run(
    client, site_url: str, llm_url: str
) -> None:
    LlmState.mode = "http_500"
    headers, org_id, target = await _org_and_target(client, site_url)
    await _provider(client, headers, org_id, llm_url)
    run_id = await _run_diagnostic(client, headers, org_id, target["id"])

    detail = await client.get(f"/api/v1/orgs/{org_id}/diagnostics/{run_id}", headers=headers)
    payload = detail.json()
    assert payload["status"] == "completed"
    assert payload["ai_status"] == "failed"
    assert payload["ai_analysis"]["status"] == "failed"

    ledger = await client.get(f"/api/v1/orgs/{org_id}/llm/requests", headers=headers)
    entry = ledger.json()[0]
    assert entry["status"] == "error"
    assert entry["error_code"] == "http_error"
    assert entry["error_message"] == "LLM provider returned HTTP 500"


async def test_llm_ingest_is_idempotent_and_authenticated(client) -> None:
    data = await register(client, email="ingest@example.com", org_name="Ingest Org")
    headers = auth_headers(data["access_token"])
    org_id = data["memberships"][0]["org_id"]

    key_response = await client.post(
        f"/api/v1/orgs/{org_id}/ingest-keys",
        headers=headers,
        json={"name": "LLM agent"},
    )
    assert key_response.status_code == 201
    secret = key_response.json()["secret"]

    batch = {
        "requests": [
            {
                "request_id": "req-1",
                "provider_name": "OpenAI",
                "model": "gpt-4o-mini",
                "status": "success",
                "latency_ms": 420,
                "prompt_tokens": 100,
                "completion_tokens": 40,
                "cost_usd": 0.0123,
            },
            {
                "request_id": "req-2",
                "provider_name": "OpenAI",
                "model": "gpt-4o-mini",
                "status": "error",
                "latency_ms": 900,
                "error_code": "rate_limited",
                "total_tokens": 0,
            },
        ]
    }
    first = await client.post(
        "/api/v1/ingest/llm", headers={"X-Ingest-Key": secret}, json=batch
    )
    assert first.status_code == 200, first.text
    assert first.json() == {"accepted": 2, "duplicates": 0}

    second = await client.post(
        "/api/v1/ingest/llm", headers={"X-Ingest-Key": secret}, json=batch
    )
    assert second.json() == {"accepted": 0, "duplicates": 2}

    bad = await client.post(
        "/api/v1/ingest/llm", headers={"X-Ingest-Key": "aid_ingest_wrong"}, json=batch
    )
    assert bad.status_code == 401
    missing = await client.post("/api/v1/ingest/llm", json=batch)
    assert missing.status_code == 401

    ledger = await client.get(
        f"/api/v1/orgs/{org_id}/llm/requests?provider_name=OpenAI", headers=headers
    )
    assert ledger.status_code == 200
    assert len(ledger.json()) == 2

    analytics = await client.get(
        f"/api/v1/orgs/{org_id}/llm/analytics?window_hours=24", headers=headers
    )
    stats = analytics.json()
    assert stats["requests"] == 2
    assert stats["errors"] == 1
    assert stats["error_rate"] == 0.5
    assert stats["prompt_tokens"] == 100
    assert stats["completion_tokens"] == 40
    assert stats["total_tokens"] == 140
    assert stats["cost_usd"] == 0.0123
    assert stats["p50_latency_ms"] >= 420

    revoked = await client.delete(
        f"/api/v1/orgs/{org_id}/ingest-keys/{key_response.json()['key']['id']}",
        headers=headers,
    )
    assert revoked.status_code == 200
    rejected = await client.post(
        "/api/v1/ingest/llm", headers={"X-Ingest-Key": secret}, json=batch
    )
    assert rejected.status_code == 401
