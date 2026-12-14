from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.conftest import auth_headers, register

SAMPLE = {
    "hostname": "agent-host-1",
    "cpu_percent": 12.5,
    "memory_percent": 44.0,
    "disk_percent": 61.5,
    "load_1": 0.4,
    "load_5": 0.3,
    "load_15": 0.2,
    "uptime_seconds": 123_456,
    "process_count": 210,
    "agent_version": "0.1.0",
    "platform": "Linux test",
    "metadata": {"python": "3.14"},
}


async def _setup(client):
    data = await register(client, email="agent@example.com", org_name="Agent Org")
    headers = auth_headers(data["access_token"])
    org_id = data["memberships"][0]["org_id"]
    project = await client.post(
        f"/api/v1/orgs/{org_id}/projects",
        headers=headers,
        json={"name": "Servers"},
    )
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    agent = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project_id}/agents",
        headers=headers,
        json={"name": "Edge node", "report_interval_seconds": 30},
    )
    assert agent.status_code == 201, agent.text
    return data, headers, org_id, project_id, agent.json()


async def _ingest(client, token: str, payload: dict):
    return await client.post(
        "/api/v1/ingest/server",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )


async def test_agent_provisioning_masks_token_and_reports_status(client) -> None:
    data, headers, org_id, project_id, agent = await _setup(client)
    token = agent["token"]
    assert token.startswith("aid_agent_")
    assert agent["token_prefix"] == token[:20]
    assert agent["status"] == "never_seen"
    assert agent["last_seen_age_seconds"] is None

    listing = await client.get(f"/api/v1/orgs/{org_id}/agents", headers=headers)
    assert listing.status_code == 200
    assert len(listing.json()) == 1
    assert "token" not in listing.json()[0]
    assert "token_hash" not in listing.json()[0]

    detail = await client.get(f"/api/v1/orgs/{org_id}/agents/{agent['id']}", headers=headers)
    assert detail.status_code == 200
    assert "token" not in detail.json()
    assert detail.json()["project_id"] == project_id


async def test_server_ingest_validation_rate_limit_and_samples(client) -> None:
    _, headers, org_id, _, agent = await _setup(client)
    token = agent["token"]

    missing = await client.post("/api/v1/ingest/server", json=SAMPLE)
    assert missing.status_code == 401
    bad_token = await _ingest(client, "aid_agent_not-a-real-token", SAMPLE)
    assert bad_token.status_code == 401
    wrong_scheme = await client.post(
        "/api/v1/ingest/server",
        headers={"Authorization": f"Basic {token}"},
        json=SAMPLE,
    )
    assert wrong_scheme.status_code == 401

    invalid_metric = await _ingest(client, token, {**SAMPLE, "cpu_percent": 140})
    assert invalid_metric.status_code == 422

    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    future_sample = await _ingest(client, token, {**SAMPLE, "collected_at": future})
    assert future_sample.status_code == 422

    too_old = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    old_sample = await _ingest(client, token, {**SAMPLE, "collected_at": too_old})
    assert old_sample.status_code == 422

    collected = datetime.now(timezone.utc).replace(microsecond=0)
    first = await _ingest(
        client, token, {**SAMPLE, "collected_at": collected.isoformat()}
    )
    assert first.status_code == 200, first.text
    assert first.json()["accepted"] is True
    assert first.json()["duplicate"] is False
    assert first.json()["sample_id"]
    assert first.json()["next_report_in_seconds"] == 30

    duplicate = await _ingest(
        client, token, {**SAMPLE, "collected_at": collected.isoformat()}
    )
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json()["accepted"] is False
    assert duplicate.json()["duplicate"] is True
    assert duplicate.json()["sample_id"] == first.json()["sample_id"]

    too_frequent = await _ingest(
        client,
        token,
        {**SAMPLE, "cpu_percent": 13, "collected_at": (collected + timedelta(seconds=2)).isoformat()},
    )
    assert too_frequent.status_code == 429
    assert too_frequent.json()["error"]["details"]["retry_after_seconds"] >= 1

    detail = await client.get(f"/api/v1/orgs/{org_id}/agents/{agent['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["status"] == "active"
    assert detail.json()["last_seen_at"] is not None
    assert detail.json()["hostname"] == "agent-host-1"
    assert detail.json()["platform"] == "Linux test"

    samples = await client.get(
        f"/api/v1/orgs/{org_id}/agents/{agent['id']}/samples", headers=headers
    )
    assert samples.status_code == 200
    assert len(samples.json()) == 1
    sample = samples.json()[0]
    assert sample["cpu_percent"] == 12.5
    assert sample["meta"] == {"python": "3.14"}

    no_auth_list = await client.get(f"/api/v1/orgs/{org_id}/agents")
    assert no_auth_list.status_code == 401


async def test_agent_revocation_and_cross_org_isolation(client) -> None:
    _, headers, org_id, _, agent = await _setup(client)
    token = agent["token"]

    other = await register(client, email="other-agent@example.com", org_name="Other Org")
    other_headers = auth_headers(other["access_token"])
    other_org = other["memberships"][0]["org_id"]

    foreign = await client.get(
        f"/api/v1/orgs/{other_org}/agents/{agent['id']}", headers=other_headers
    )
    assert foreign.status_code == 404
    foreign_samples = await client.get(
        f"/api/v1/orgs/{other_org}/agents/{agent['id']}/samples", headers=other_headers
    )
    assert foreign_samples.status_code == 404

    revoked = await client.post(
        f"/api/v1/orgs/{org_id}/agents/{agent['id']}/revoke", headers=headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    assert revoked.json()["revoked_at"] is not None

    rejected = await _ingest(client, token, SAMPLE)
    assert rejected.status_code == 401

    other_org_list = await client.get(
        f"/api/v1/orgs/{other_org}/agents", headers=other_headers
    )
    assert other_org_list.status_code == 200
    assert other_org_list.json() == []
