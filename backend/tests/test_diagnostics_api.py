from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest
from sqlalchemy import update

from tests.conftest import auth_headers, register

HTML = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Worker Fixture Site</title>
<meta name="description" content="A local fixture used by diagnostics API and worker tests.">
<meta name="viewport" content="width=device-width, initial-scale=1">
</head><body><h1>Worker fixture</h1></body></html>
"""

HEADERS = {
    "Content-Type": "text/html; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send(self, code: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        for key, value in {**HEADERS, **(headers or {})}.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/":
            self._send(200, HTML)
        elif path == "/robots.txt":
            self._send(200, b"User-agent: *\nDisallow:\n", {"Content-Type": "text/plain"})
        elif path == "/sitemap.xml":
            self._send(
                200,
                b"<urlset><url><loc>http://127.0.0.1/</loc></url></urlset>",
                {"Content-Type": "application/xml"},
            )
        elif path == "/.git/HEAD":
            self._send(200, b"ref: refs/heads/main\n", {"Content-Type": "text/plain"})
        else:
            self._send(404, b"not found", {"Content-Type": "text/plain"})


@pytest.fixture(scope="module")
def site_url() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


async def _setup(client, site_url: str, *, authorized: bool = True):
    data = await register(client, email="diagnostics@example.com", org_name="Diagnostics Org")
    headers = auth_headers(data["access_token"])
    org_id = data["memberships"][0]["org_id"]
    project = await client.post(
        f"/api/v1/orgs/{org_id}/projects",
        headers=headers,
        json={"name": "Website", "description": "Primary site"},
    )
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    target = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project_id}/targets",
        headers=headers,
        json={"name": "Fixture", "url": site_url + "/", "authorized": authorized},
    )
    assert target.status_code == 201, target.text
    return data, headers, org_id, target.json()


async def test_trigger_worker_and_read_results(client, site_url: str) -> None:
    from app.workers.diagnostics import process_next_run

    _, headers, org_id, target = await _setup(client, site_url)

    queued = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/diagnostics", headers=headers
    )
    assert queued.status_code == 202, queued.text
    run = queued.json()
    assert run["status"] == "queued"
    assert run["score"] is None
    assert run["trigger"] == "manual"

    duplicate = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/diagnostics", headers=headers
    )
    assert duplicate.status_code == 409

    assert await process_next_run() is True
    assert await process_next_run() is False

    detail = await client.get(f"/api/v1/orgs/{org_id}/diagnostics/{run['id']}", headers=headers)
    assert detail.status_code == 200, detail.text
    payload = detail.json()
    assert payload["status"] == "completed"
    assert payload["score"] is not None
    assert payload["grade"] in {"A", "B", "C", "D", "F"}
    assert payload["duration_ms"] >= 0
    assert payload["ai_status"] == "disabled"
    assert payload["ai_analysis"]["status"] == "disabled"
    assert payload["ai_analysis"]["risk_level"] in {"low", "medium", "high", "critical"}
    assert payload["finished_at"]
    assert len(payload["checks"]) == 11
    checks = {item["check_key"]: item for item in payload["checks"]}
    assert set(checks) == {
        "dns",
        "tls",
        "http",
        "performance",
        "security_headers",
        "cookies",
        "content",
        "redirects",
        "robots",
        "sensitive_paths",
        "availability",
    }
    assert checks["http"]["status"] == "pass"
    assert checks["tls"]["status"] == "skipped"
    assert checks["sensitive_paths"]["status"] == "fail"
    assert any(finding["severity"] == "critical" for finding in payload["findings"])
    assert any(cause["id"] == "sensitive_file_exposure" for cause in payload["root_causes"])

    listing = await client.get(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/diagnostics", headers=headers
    )
    assert listing.status_code == 200
    assert len(listing.json()) == 1
    assert listing.json()[0]["id"] == run["id"]

    refreshed = await client.get(f"/api/v1/orgs/{org_id}/targets/{target['id']}", headers=headers)
    assert refreshed.status_code == 200
    assert refreshed.json()["last_run_status"] == "completed"
    assert refreshed.json()["last_score"] == payload["score"]


async def test_authorization_and_enabled_are_required(client, site_url: str) -> None:
    _, headers, org_id, target = await _setup(client, site_url, authorized=False)
    denied = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/diagnostics", headers=headers
    )
    assert denied.status_code == 409
    assert "authorization" in denied.json()["error"]["message"].lower()

    patched = await client.patch(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}",
        headers=headers,
        json={"authorized": True, "enabled": False},
    )
    assert patched.status_code == 200
    disabled = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/diagnostics", headers=headers
    )
    assert disabled.status_code == 409
    assert "disabled" in disabled.json()["error"]["message"].lower()


async def test_diagnostics_are_org_scoped(client, site_url: str) -> None:
    _, owner_headers, org_id, target = await _setup(client, site_url)
    queued = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/diagnostics", headers=owner_headers
    )
    run_id = queued.json()["id"]

    other = await register(client, email="other@example.com", org_name="Other Org")
    other_headers = auth_headers(other["access_token"])
    other_org = other["memberships"][0]["org_id"]

    detail = await client.get(
        f"/api/v1/orgs/{other_org}/diagnostics/{run_id}", headers=other_headers
    )
    assert detail.status_code == 404
    trigger = await client.post(
        f"/api/v1/orgs/{other_org}/targets/{target['id']}/diagnostics", headers=other_headers
    )
    assert trigger.status_code == 404
    unauthenticated = await client.get(f"/api/v1/orgs/{org_id}/diagnostics/{run_id}")
    assert unauthenticated.status_code == 401


async def test_worker_marks_internal_failure_without_leaking_details(
    client, site_url: str, monkeypatch
) -> None:
    from app.workers import diagnostics as worker

    async def failing(*args, **kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(worker, "run_diagnostic", failing)
    _, headers, org_id, target = await _setup(client, site_url)
    queued = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/diagnostics", headers=headers
    )
    run_id = queued.json()["id"]

    assert await worker.process_next_run() is True

    detail = await client.get(f"/api/v1/orgs/{org_id}/diagnostics/{run_id}", headers=headers)
    payload = detail.json()
    assert payload["status"] == "failed"
    assert "RuntimeError" in payload["error"]
    assert "secret internal detail" not in payload["error"]


async def test_worker_refuses_run_after_authorization_revoked(client, site_url: str) -> None:
    from app.workers.diagnostics import process_next_run

    _, headers, org_id, target = await _setup(client, site_url)
    queued = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/diagnostics", headers=headers
    )
    run_id = queued.json()["id"]

    revoked = await client.patch(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}",
        headers=headers,
        json={"authorized": False},
    )
    assert revoked.status_code == 200

    assert await process_next_run() is True
    detail = await client.get(f"/api/v1/orgs/{org_id}/diagnostics/{run_id}", headers=headers)
    payload = detail.json()
    assert payload["status"] == "failed"
    assert "revoked" in payload["error"].lower()
    assert payload["checks"] == []


async def test_concurrent_workers_claim_distinct_runs(client, site_url: str) -> None:
    from app.db.session import get_sessionmaker
    from app.services.diagnostics.store import claim_next_run

    _, headers, org_id, target = await _setup(client, site_url)
    second = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{target['project_id']}/targets",
        headers=headers,
        json={"name": "Second", "url": site_url + "/second", "authorized": True},
    )
    assert second.status_code == 201, second.text

    run_ids = []
    for current in (target, second.json()):
        queued = await client.post(
            f"/api/v1/orgs/{org_id}/targets/{current['id']}/diagnostics",
            headers=headers,
        )
        assert queued.status_code == 202, queued.text
        run_ids.append(queued.json()["id"])

    async with get_sessionmaker()() as first_session, get_sessionmaker()() as second_session:
        claimed = await asyncio.gather(
            claim_next_run(first_session), claim_next_run(second_session)
        )

    claimed_ids = [run.id for run in claimed if run is not None]
    assert len(claimed_ids) == 2
    assert {str(run_id) for run_id in claimed_ids} == set(run_ids)


async def test_stale_running_run_is_reclaimed(client, session, site_url: str) -> None:
    from app.db.models import DiagnosticRun
    from app.services.diagnostics.store import claim_next_run, reclaim_stale_runs

    _, headers, org_id, target = await _setup(client, site_url)
    queued = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/diagnostics", headers=headers
    )
    run_id = queued.json()["id"]

    claimed = await claim_next_run(session)
    assert claimed is not None
    assert str(claimed.id) == run_id

    stale_start = datetime.now(timezone.utc) - timedelta(minutes=60)
    await session.execute(
        update(DiagnosticRun)
        .where(DiagnosticRun.id == claimed.id)
        .values(started_at=stale_start)
    )
    await session.commit()

    assert await reclaim_stale_runs(session) == 1
    detail = await client.get(f"/api/v1/orgs/{org_id}/diagnostics/{run_id}", headers=headers)
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["status"] == "failed"
    assert payload["finished_at"] is not None
    assert "worker stopped" in payload["error"].lower()
