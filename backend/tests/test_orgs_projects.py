from __future__ import annotations

import uuid

from tests.conftest import auth_headers, register


async def _setup(client):
    data = await register(client, email="projects@example.com", org_name="Projects Org")
    headers = auth_headers(data["access_token"])
    org_id = data["memberships"][0]["org_id"]
    response = await client.post(
        f"/api/v1/orgs/{org_id}/projects",
        headers=headers,
        json={"name": "Production", "description": "Main site"},
    )
    assert response.status_code == 201, response.text
    return data, headers, org_id, response.json()


async def test_project_crud_and_lists(client) -> None:
    data, headers, org_id, project = await _setup(client)
    assert project["slug"] == "production"
    assert project["target_count"] == 0

    listing = await client.get(f"/api/v1/orgs/{org_id}/projects", headers=headers)
    assert listing.status_code == 200
    assert len(listing.json()) == 1

    patched = await client.patch(
        f"/api/v1/orgs/{org_id}/projects/{project['id']}",
        headers=headers,
        json={"name": "Production Site"},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Production Site"

    orgs = await client.get("/api/v1/orgs", headers=headers)
    assert orgs.status_code == 200
    assert orgs.json()[0]["project_count"] == 1


async def test_target_create_validation_and_duplicates(client) -> None:
    _, headers, org_id, project = await _setup(client)

    local_url = "http://127.0.0.1:9099/"
    created = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project['id']}/targets",
        headers=headers,
        json={"name": "Local site", "url": local_url, "authorized": True},
    )
    assert created.status_code == 201, created.text
    target = created.json()
    assert target["authorized"] is True
    assert target["host"] == "127.0.0.1"
    assert target["authorized_at"]

    duplicate = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project['id']}/targets",
        headers=headers,
        json={"name": "Duplicate", "url": local_url, "authorized": True},
    )
    assert duplicate.status_code == 409

    invalid = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project['id']}/targets",
        headers=headers,
        json={"name": "Bad", "url": "ftp://example.com/x", "authorized": True},
    )
    assert invalid.status_code == 422

    unauthorized = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project['id']}/targets",
        headers=headers,
        json={"name": "Pending", "url": "http://127.0.0.1:9098/", "authorized": False},
    )
    assert unauthorized.status_code == 201
    assert unauthorized.json()["authorized"] is False

    authorized = await client.patch(
        f"/api/v1/orgs/{org_id}/targets/{unauthorized.json()['id']}",
        headers=headers,
        json={"authorized": True},
    )
    assert authorized.status_code == 200
    assert authorized.json()["authorized"] is True

    targets = await client.get(
        f"/api/v1/orgs/{org_id}/projects/{project['id']}/targets", headers=headers
    )
    assert targets.status_code == 200
    assert len(targets.json()) == 2


async def test_target_delete_cascades(client, session) -> None:
    from sqlalchemy import func, select

    from app.db.models import Target

    _, headers, org_id, project = await _setup(client)
    created = await client.post(
        f"/api/v1/orgs/{org_id}/projects/{project['id']}/targets",
        headers=headers,
        json={"name": "Delete me", "url": "http://127.0.0.1:9097/", "authorized": True},
    )
    target_id = created.json()["id"]

    deleted = await client.delete(
        f"/api/v1/orgs/{org_id}/targets/{target_id}", headers=headers
    )
    assert deleted.status_code == 200
    count = await session.scalar(
        select(func.count(Target.id)).where(Target.id == uuid.UUID(target_id))
    )
    assert count == 0


async def test_org_wide_target_listing_scopes_and_paginates(client) -> None:
    _, headers, org_id, project = await _setup(client)
    second_project = await client.post(
        f"/api/v1/orgs/{org_id}/projects",
        headers=headers,
        json={"name": "Staging"},
    )
    assert second_project.status_code == 201, second_project.text

    for name, url, project_id in [
        ("Primary", "http://127.0.0.1:9096/", project["id"]),
        ("Secondary", "http://127.0.0.1:9095/", second_project.json()["id"]),
    ]:
        created = await client.post(
            f"/api/v1/orgs/{org_id}/projects/{project_id}/targets",
            headers=headers,
            json={"name": name, "url": url, "authorized": True},
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["last_score"] is None
        assert body["last_run_at"] is None
        assert body["monitor_status"] is None

    listing = await client.get(f"/api/v1/orgs/{org_id}/targets", headers=headers)
    assert listing.status_code == 200
    payload = listing.json()
    assert {item["name"] for item in payload} == {"Primary", "Secondary"}
    assert all(item["org_id"] == org_id for item in payload)

    first_page = await client.get(
        f"/api/v1/orgs/{org_id}/targets?limit=1", headers=headers
    )
    assert first_page.status_code == 200
    assert len(first_page.json()) == 1
    second_page = await client.get(
        f"/api/v1/orgs/{org_id}/targets?limit=1&offset=1", headers=headers
    )
    assert second_page.status_code == 200
    assert len(second_page.json()) == 1
    assert first_page.json()[0]["id"] != second_page.json()[0]["id"]

    other = await register(client, email="other-targets@example.com", org_name="Other Org")
    other_headers = auth_headers(other["access_token"])
    other_org_id = other["memberships"][0]["org_id"]
    other_project = await client.post(
        f"/api/v1/orgs/{other_org_id}/projects",
        headers=other_headers,
        json={"name": "Foreign"},
    )
    assert other_project.status_code == 201
    foreign = await client.post(
        f"/api/v1/orgs/{other_org_id}/projects/{other_project.json()['id']}/targets",
        headers=other_headers,
        json={"name": "Foreign target", "url": "http://127.0.0.1:9094/", "authorized": True},
    )
    assert foreign.status_code == 201

    isolated = await client.get(f"/api/v1/orgs/{org_id}/targets", headers=headers)
    assert isolated.status_code == 200
    assert len(isolated.json()) == 2

    forbidden = await client.get(
        f"/api/v1/orgs/{other_org_id}/targets", headers=headers
    )
    assert forbidden.status_code in {403, 404}


async def test_unknown_project_returns_404(client) -> None:
    data = await register(client, email="404@example.com", org_name="404 Org")
    headers = auth_headers(data["access_token"])
    org_id = data["memberships"][0]["org_id"]
    response = await client.get(
        f"/api/v1/orgs/{org_id}/projects/{uuid.uuid4()}", headers=headers
    )
    assert response.status_code == 404


async def test_member_management_and_last_owner(client) -> None:
    owner = await register(client, email="owner3@example.com", org_name="Members Org")
    headers = auth_headers(owner["access_token"])
    org_id = owner["memberships"][0]["org_id"]

    members = await client.get(f"/api/v1/orgs/{org_id}/members", headers=headers)
    assert members.status_code == 200
    assert len(members.json()) == 1

    demote = await client.patch(
        f"/api/v1/orgs/{org_id}/members/{owner['user']['id']}",
        headers=headers,
        json={"role": "admin"},
    )
    assert demote.status_code == 409

    rename = await client.patch(
        f"/api/v1/orgs/{org_id}", headers=headers, json={"name": "Renamed Org"}
    )
    assert rename.status_code == 200
    assert rename.json()["org"]["name"] == "Renamed Org"

    audit = await client.get(f"/api/v1/orgs/{org_id}/audit", headers=headers)
    assert audit.status_code == 200
    assert any(item["action"] == "org.updated" for item in audit.json())
