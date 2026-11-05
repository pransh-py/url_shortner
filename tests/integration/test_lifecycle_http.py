"""Owner/admin lifecycle rules are rechecked with row locks and version preconditions."""

from uuid import uuid4

import httpx
import pytest

pytestmark = pytest.mark.integration


async def create(client):
    result = await client.post(
        "/api/v1/links",
        json={"url": "https://example.com/docs"},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert result.status_code == 201
    return result.json()


async def public(client, lab, code):
    return await client.send(httpx.Request("GET", f"{lab.settings.short_origin}/{code}"))


def test_owner_versions_disable_renew_noop_and_delete(api_lab):
    async def scenario(app, client):
        body = await create(client)
        path = f"/api/v1/links/{body['id']}"
        current = await client.get(path)
        assert current.status_code == 200 and current.headers["etag"] == '"1"'
        missing = await client.patch(path, json={"state": "disabled"})
        assert missing.status_code == 428
        assert (await client.delete(path)).status_code == 428
        disabled = await client.patch(path, json={"state": "disabled"}, headers={"If-Match": '"1"'})
        assert disabled.status_code == 200 and disabled.headers["etag"] == '"2"'
        assert (await public(client, api_lab, body["code"])).status_code == 410
        stale = await client.patch(path, json={"state": "active"}, headers={"If-Match": '"1"'})
        assert stale.status_code == 412
        noop = await client.patch(path, json={"state": "disabled"}, headers={"If-Match": '"2"'})
        assert noop.status_code == 200 and noop.json()["version"] == 2
        renewed = await client.patch(
            path, json={"state": "active", "expires_at": None}, headers={"If-Match": '"2"'}
        )
        assert renewed.status_code == 200 and renewed.json()["version"] == 3
        assert (await public(client, api_lab, body["code"])).status_code == 302
        deleted = await client.delete(path, headers={"If-Match": '"3"'})
        assert deleted.status_code == 204 and deleted.content == b""
        assert (await client.delete(path)).status_code == 204
        tombstone = await client.get(path)
        assert tombstone.status_code == 200 and tombstone.json()["url"] is None
        assert tombstone.json()["state"] == "deleted" and tombstone.json()["version"] == 4
        denied = await client.patch(path, json={"state": "active"}, headers={"If-Match": '"4"'})
        assert denied.status_code == 409
        assert (await public(client, api_lab, body["code"])).status_code == 404
        await api_lab.idle(app)

    api_lab.run(scenario)


def test_ownership_and_admin_block_cannot_be_undone_by_owner(api_lab):
    async def scenario(app, client):
        body = await create(client)
        path = f"/api/v1/links/{body['id']}"
        other = {"X-Local-Fixture-User": "other"}
        assert (await client.get(path, headers=other)).status_code == 404
        assert (
            await client.patch(
                path, json={"state": "disabled"}, headers={**other, "If-Match": '"1"'}
            )
        ).status_code == 404
        assert (await client.delete(path, headers=other)).status_code == 404
        assert (await client.get(f"/api/v1/links/{uuid4()}")).status_code == 404
        admin_path = f"/api/v1/admin/links/{body['id']}"
        assert (
            await client.post(admin_path + "/block", headers={"If-Match": '"1"'})
        ).status_code == 403
        admin = {"X-Local-Fixture-User": "admin"}
        blocked = await client.post(admin_path + "/block", headers={**admin, "If-Match": '"1"'})
        assert blocked.status_code == 200 and blocked.json()["state"] == "blocked"
        assert (await public(client, api_lab, body["code"])).status_code == 404
        refused = await client.patch(path, json={"state": "active"}, headers={"If-Match": '"2"'})
        assert refused.status_code == 409
        assert (await client.delete(path, headers={"If-Match": '"2"'})).status_code == 409
        unblocked = await client.post(admin_path + "/unblock", headers={**admin, "If-Match": '"2"'})
        assert unblocked.status_code == 200 and unblocked.json()["state"] == "disabled"
        assert (await public(client, api_lab, body["code"])).status_code == 410

    api_lab.run(scenario)


def test_expiration_can_be_renewed_and_patch_validation(api_lab):
    from datetime import UTC, datetime, timedelta

    async def scenario(app, client):
        body = await create(client)
        path = f"/api/v1/links/{body['id']}"
        api_lab.observer.execute(
            "UPDATE links.links SET expires_at=clock_timestamp()-interval '1 second' WHERE id=%s",
            (body["id"],),
        )
        assert (await public(client, api_lab, body["code"])).status_code == 410
        for invalid in ({}, {"state": "blocked"}, {"expires_at": "2000-01-01T00:00:00Z"}):
            assert (
                await client.patch(path, json=invalid, headers={"If-Match": '"1"'})
            ).status_code == 422
        future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        result = await client.patch(path, json={"expires_at": future}, headers={"If-Match": '"1"'})
        assert result.status_code == 200 and not result.json()["is_expired"]
        assert (await public(client, api_lab, body["code"])).status_code == 302

    api_lab.run(scenario)


def test_concurrent_updates_allow_only_one_current_version_and_error_precedence(api_lab):
    import asyncio

    async def scenario(app, client):
        body = await create(client)
        path = f"/api/v1/links/{body['id']}"
        results = await asyncio.gather(
            *[
                client.patch(path, json={"state": "disabled"}, headers={"If-Match": '"1"'})
                for _ in range(2)
            ]
        )
        assert sorted(result.status_code for result in results) == [200, 412]
        assert (await client.get("/api/v1/links/not-a-uuid")).status_code == 404
        assert (await client.patch(path, json={"state": "active"})).status_code == 428
        admin = {"X-Local-Fixture-User": "admin"}
        assert (
            await client.post(f"/api/v1/admin/links/{uuid4()}/block", headers=admin)
        ).status_code == 404
        assert (await client.delete(path, headers={"If-Match": '"2"'})).status_code == 204
        # Deleted records cannot be blocked; this takes precedence over a missing ETag.
        assert (
            await client.post(f"/api/v1/admin/links/{body['id']}/block", headers=admin)
        ).status_code == 409
        await api_lab.idle(app)

    api_lab.run(scenario)
