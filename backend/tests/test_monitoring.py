from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import select, update

from tests.conftest import auth_headers, make_settings, register

HTML = b"<html><body><h1>Monitor fixture</h1></body></html>"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    mode = "up"
    delay = 0.0

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def do_GET(self) -> None:  # noqa: N802
        if type(self).delay:
            time.sleep(type(self).delay)
        code = 200 if type(self).mode == "up" else 500
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(HTML)))
        self.end_headers()
        self.wfile.write(HTML)


@pytest.fixture(scope="module")
def site_url() -> str:
    Handler.mode = "up"
    Handler.delay = 0.0
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


async def _setup(client, site_url: str, *, authorized: bool = True):
    data = await register(client, email="monitor@example.com", org_name="Monitor Org")
    headers = auth_headers(data["access_token"])
    org_id = data["memberships"][0]["org_id"]
    project = await client.post(
        f"/api/v1/orgs/{org_id}/projects",
        headers=headers,
        json={"name": "Production"},
    )
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    target = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project_id}/targets",
        headers=headers,
        json={"name": "Monitored site", "url": site_url + "/", "authorized": authorized},
    )
    assert target.status_code == 201, target.text
    return data, headers, org_id, project_id, target.json()


async def _force_due(session, monitor_id: str) -> None:
    from app.core.security import utcnow
    from app.db.models import Monitor

    await session.execute(
        update(Monitor)
        .where(Monitor.id == uuid.UUID(monitor_id))
        .values(next_check_at=utcnow() - timedelta(seconds=1))
    )
    await session.commit()


async def _get_monitor(client, headers, org_id: str, monitor_id: str) -> dict:
    response = await client.get(
        f"/api/v1/orgs/{org_id}/monitors/{monitor_id}", headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_monitor_lifecycle_transitions_and_incidents(
    client, session, site_url: str
) -> None:
    from app.workers.monitoring import process_next_due

    Handler.mode = "up"
    Handler.delay = 0.0
    _, headers, org_id, _, target = await _setup(client, site_url)

    created = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/monitor",
        headers=headers,
        json={
            "name": "Primary HTTP",
            "interval_seconds": 60,
            "timeout_seconds": 5,
            "expected_status_codes": [200],
            "latency_threshold_ms": 60_000,
        },
    )
    assert created.status_code == 201, created.text
    monitor = created.json()
    assert monitor["status"] == "unknown"
    assert monitor["enabled"] is True
    monitor_id = monitor["id"]

    duplicate = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/monitor",
        headers=headers,
        json={"name": "Duplicate"},
    )
    assert duplicate.status_code == 409

    assert await process_next_due() is True
    assert await process_next_due() is False
    monitor = await _get_monitor(client, headers, org_id, monitor_id)
    assert monitor["status"] == "up"
    assert monitor["last_status_code"] == 200
    assert monitor["consecutive_failures"] == 0
    assert monitor["last_checked_at"] is not None

    checks = await client.get(
        f"/api/v1/orgs/{org_id}/monitors/{monitor_id}/checks", headers=headers
    )
    assert checks.status_code == 200
    assert len(checks.json()) == 1
    assert checks.json()[0]["status"] == "up"
    assert checks.json()[0]["status_code"] == 200

    Handler.mode = "fail"
    for expected_failures in (1, 2, 3):
        await _force_due(session, monitor_id)
        assert await process_next_due() is True
        monitor = await _get_monitor(client, headers, org_id, monitor_id)
        if expected_failures < 3:
            assert monitor["status"] == "up"
            assert monitor["consecutive_failures"] == expected_failures
        else:
            assert monitor["status"] == "down"
            assert monitor["consecutive_failures"] == 3
            assert monitor["last_status_code"] == 500

    incidents = await client.get(
        f"/api/v1/orgs/{org_id}/monitors/{monitor_id}/incidents",
        headers=headers,
        params={"status": "open"},
    )
    assert incidents.status_code == 200
    assert len(incidents.json()) == 1
    incident = incidents.json()[0]
    assert incident["severity"] == "high"
    assert "500" in incident["reason"]

    resolved = await client.post(
        f"/api/v1/orgs/{org_id}/incidents/{incident['id']}/resolve", headers=headers
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["resolved_at"] is not None

    Handler.mode = "up"
    await _force_due(session, monitor_id)
    assert await process_next_due() is True
    monitor = await _get_monitor(client, headers, org_id, monitor_id)
    assert monitor["status"] == "up"
    assert monitor["consecutive_failures"] == 0

    all_incidents = await client.get(
        f"/api/v1/orgs/{org_id}/incidents", headers=headers
    )
    assert all_incidents.status_code == 200
    assert all_incidents.json()[0]["status"] == "resolved"


async def test_degraded_latency_opens_medium_incident(
    client, session, site_url: str
) -> None:
    from app.workers.monitoring import process_next_due

    Handler.mode = "up"
    Handler.delay = 0.15
    try:
        _, headers, org_id, _, target = await _setup(client, site_url, authorized=True)
        created = await client.post(
            f"/api/v1/orgs/{org_id}/targets/{target['id']}/monitor",
            headers=headers,
            json={
                "name": "Latency budget",
                "interval_seconds": 60,
                "latency_threshold_ms": 50,
                "expected_status_codes": [200],
            },
        )
        assert created.status_code == 201, created.text
        monitor_id = created.json()["id"]

        assert await process_next_due() is True
        monitor = await _get_monitor(client, headers, org_id, monitor_id)
        assert monitor["status"] == "degraded"
        assert monitor["last_latency_ms"] > 50

        incidents = await client.get(
            f"/api/v1/orgs/{org_id}/monitors/{monitor_id}/incidents", headers=headers
        )
        assert len(incidents.json()) == 1
        assert incidents.json()[0]["severity"] == "medium"
        assert "latency" in incidents.json()[0]["reason"].lower()
    finally:
        Handler.delay = 0.0


async def test_monitor_validation_and_org_isolation(client, site_url: str) -> None:
    Handler.mode = "up"
    _, headers, org_id, _, target = await _setup(client, site_url, authorized=False)

    denied = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/monitor",
        headers=headers,
        json={"name": "Not allowed"},
    )
    assert denied.status_code == 409
    assert "authorization" in denied.json()["error"]["message"].lower()

    patched = await client.patch(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}",
        headers=headers,
        json={"authorized": True},
    )
    assert patched.status_code == 200

    too_fast = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/monitor",
        headers=headers,
        json={"name": "Too fast", "interval_seconds": 10},
    )
    assert too_fast.status_code == 422

    created = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/monitor",
        headers=headers,
        json={"name": "Valid", "interval_seconds": 60},
    )
    assert created.status_code == 201, created.text
    monitor_id = created.json()["id"]

    invalid_codes = await client.patch(
        f"/api/v1/orgs/{org_id}/monitors/{monitor_id}",
        headers=headers,
        json={"expected_status_codes": [900]},
    )
    assert invalid_codes.status_code == 422

    other = await register(client, email="other-monitor@example.com", org_name="Other")
    other_headers = auth_headers(other["access_token"])
    other_org = other["memberships"][0]["org_id"]
    foreign = await client.get(
        f"/api/v1/orgs/{other_org}/monitors/{monitor_id}", headers=other_headers
    )
    assert foreign.status_code == 404
    foreign_checks = await client.get(
        f"/api/v1/orgs/{other_org}/monitors/{monitor_id}/checks", headers=other_headers
    )
    assert foreign_checks.status_code == 404
    unauthenticated = await client.get(f"/api/v1/orgs/{org_id}/monitors/{monitor_id}")
    assert unauthenticated.status_code == 401


async def test_retention_prunes_history_and_keeps_latest_run(
    client, session, site_url: str
) -> None:
    from app.db.models import (
        Agent,
        DiagnosticRun,
        Monitor,
        MonitorCheck,
        ServerSample,
    )
    from app.services.retention import run_retention

    _, headers, org_id, project_id, target = await _setup(client, site_url)
    monitor_response = await client.post(
        f"/api/v1/orgs/{org_id}/targets/{target['id']}/monitor",
        headers=headers,
        json={"name": "Retention monitor", "interval_seconds": 60},
    )
    assert monitor_response.status_code == 201
    monitor_id = monitor_response.json()["id"]
    agent_response = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project_id}/agents",
        headers=headers,
        json={"name": "Retention agent", "report_interval_seconds": 30},
    )
    assert agent_response.status_code == 201
    agent_id = agent_response.json()["id"]

    second_target = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project_id}/targets",
        headers=headers,
        json={"name": "Archive target", "url": site_url + "/second", "authorized": True},
    )
    assert second_target.status_code == 201, second_target.text
    second_target_id = uuid.UUID(second_target.json()["id"])

    now = datetime.now(timezone.utc)
    monitor = await session.get(Monitor, monitor_id)
    agent = await session.get(Agent, agent_id)
    assert monitor is not None and agent is not None

    session.add_all(
        [
            MonitorCheck(
                org_id=monitor.org_id,
                monitor_id=monitor.id,
                status="up",
                checked_at=now - timedelta(days=30),
                created_at=now - timedelta(days=30),
            ),
            MonitorCheck(
                org_id=monitor.org_id,
                monitor_id=monitor.id,
                status="up",
                checked_at=now - timedelta(days=1),
                created_at=now - timedelta(days=1),
            ),
            ServerSample(
                org_id=agent.org_id,
                agent_id=agent.id,
                hostname="old-host",
                cpu_percent=1,
                memory_percent=2,
                disk_percent=3,
                collected_at=now - timedelta(days=30),
                created_at=now - timedelta(days=30),
            ),
            ServerSample(
                org_id=agent.org_id,
                agent_id=agent.id,
                hostname="new-host",
                cpu_percent=1,
                memory_percent=2,
                disk_percent=3,
                collected_at=now - timedelta(days=1),
                created_at=now - timedelta(days=1),
            ),
        ]
    )
    old_run = DiagnosticRun(
        org_id=monitor.org_id,
        target_id=uuid.UUID(target["id"]),
        status="completed",
        trigger="manual",
        score=40,
        grade="F",
        root_causes=[],
        ai_status="disabled",
        created_at=now - timedelta(days=200),
    )
    newest_old_run = DiagnosticRun(
        org_id=monitor.org_id,
        target_id=uuid.UUID(target["id"]),
        status="completed",
        trigger="manual",
        score=80,
        grade="B",
        root_causes=[],
        ai_status="disabled",
        created_at=now - timedelta(days=120),
    )
    recent_run = DiagnosticRun(
        org_id=monitor.org_id,
        target_id=uuid.UUID(target["id"]),
        status="completed",
        trigger="manual",
        score=95,
        grade="A",
        root_causes=[],
        ai_status="disabled",
        created_at=now - timedelta(days=2),
    )
    archive_old_run = DiagnosticRun(
        org_id=monitor.org_id,
        target_id=second_target_id,
        status="completed",
        trigger="manual",
        score=30,
        grade="F",
        root_causes=[],
        ai_status="disabled",
        created_at=now - timedelta(days=200),
    )
    archive_latest_run = DiagnosticRun(
        org_id=monitor.org_id,
        target_id=second_target_id,
        status="completed",
        trigger="manual",
        score=70,
        grade="C",
        root_causes=[],
        ai_status="disabled",
        created_at=now - timedelta(days=120),
    )
    session.add_all(
        [old_run, newest_old_run, recent_run, archive_old_run, archive_latest_run]
    )
    await session.commit()

    result = await run_retention(
        session, make_settings(retention_days=14, diagnostic_retain_runs_days=90)
    )
    assert result == {"monitor_checks": 1, "server_samples": 1, "diagnostic_runs": 3}

    remaining_checks = list(
        await session.scalars(select(MonitorCheck).where(MonitorCheck.monitor_id == monitor.id))
    )
    assert len(remaining_checks) == 1
    remaining_samples = list(
        await session.scalars(select(ServerSample).where(ServerSample.agent_id == agent.id))
    )
    assert len(remaining_samples) == 1
    assert remaining_samples[0].hostname == "new-host"

    remaining_runs = list(
        await session.scalars(
            select(DiagnosticRun).order_by(DiagnosticRun.created_at.asc())
        )
    )
    assert [run.id for run in remaining_runs] == [
        archive_latest_run.id,
        recent_run.id,
    ]
