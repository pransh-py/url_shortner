"""Anonymous creation through real apps and scoped PostgreSQL/Redis connections."""

import asyncio
import json
import subprocess
from uuid import uuid4

import pytest

pytestmark = pytest.mark.integration


def public_options(**changes):
    return {
        "public_creation_enabled": True,
        "local_fixture_auth": False,
        "local_fixture_key": None,
        **changes,
    }


def headers(lab, key=None):
    return {"Origin": lab.settings.app_origin, "Idempotency-Key": str(key or uuid4())}


def test_anonymous_create_redirect_and_replay_keep_management_private(session_lab):
    lab = session_lab

    async def run(apps, browser):
        assert lab.observer.execute(
            "SELECT count(*) FROM identity.users WHERE provider='anonymous'"
        ).fetchone() == (0,)
        key = uuid4()
        first = await browser.post(
            "/api/v1/public/links",
            headers=headers(lab, key),
            json={"url": "https://example.com/docs"},
        )
        assert first.status_code == 201
        data = first.json()
        assert set(data) == {"code", "short_url", "expires_at", "created_at"}
        assert "set-cookie" not in first.headers
        assert first.headers["location"] == data["short_url"]
        replay = await browser.post(
            "/api/v1/public/links",
            headers=headers(lab, key),
            json={"url": "https://example.com/docs"},
        )
        assert replay.status_code == 201 and replay.json() == data
        assert replay.headers["idempotent-replayed"] == "true"
        redirect = await browser.get(data["short_url"])
        assert (
            redirect.status_code == 302
            and redirect.headers["location"] == "https://example.com/docs"
        )
        row = lab.observer.execute(
            "SELECT id,owner_id FROM links.links WHERE code=%s", (data["code"],)
        ).fetchone()
        assert lab.observer.execute(
            "SELECT provider,role FROM identity.users WHERE id=%s", (row[1],)
        ).fetchone() == ("anonymous", "user")
        for method, path in [
            ("GET", "/api/v1/links"),
            ("GET", f"/api/v1/links/{row[0]}"),
            ("PATCH", f"/api/v1/links/{row[0]}"),
            ("DELETE", f"/api/v1/links/{row[0]}"),
            ("GET", f"/api/v1/links/{row[0]}/stats"),
        ]:
            response = await browser.request(method, path, headers=headers(lab))
            assert response.status_code == 401, (method, path)
        assert (await browser.get("/api/v1/session")).json()["user"] is None
        conflict = await browser.post(
            "/api/v1/public/links",
            headers=headers(lab, key),
            json={"url": "https://example.com/other"},
        )
        assert conflict.status_code == 422 and conflict.json()["code"] == "idempotency_key_reused"
        assert lab.observer.execute("SELECT count(*) FROM links.links").fetchone() == (1,)
        assert lab.observer.execute("SELECT count(*) FROM identity.sessions").fetchone() == (0,)
        assert lab.observer.execute(
            "SELECT created_count FROM links.creation_quotas"
        ).fetchone() == (1,)
        proof = dict(
            zip(
                ("anonymous_users_after", "links", "quota", "sessions", "receipts"),
                lab.observer.execute(
                    "SELECT (SELECT count(*) FROM identity.users WHERE provider='anonymous'), "
                    "(SELECT count(*) FROM links.links), "
                    "(SELECT sum(created_count) FROM links.creation_quotas), "
                    "(SELECT count(*) FROM identity.sessions), "
                    "(SELECT count(*) FROM links.creation_requests)"
                ).fetchone(),
                strict=True,
            )
        )
        print("PUBLIC_SQL_PROOF " + json.dumps(proof))

    lab.run(run, **public_options(github_client_id=None, github_client_secret=None))


def test_public_creation_requires_origin_and_can_be_disabled(session_lab):
    lab = session_lab

    async def enabled(apps, browser):
        for origin in [None, "https://unrelated.example"]:
            h = {"Idempotency-Key": str(uuid4())}
            if origin is not None:
                h["Origin"] = origin
            request = browser.build_request(
                "POST", "/api/v1/public/links", headers=h, json={"url": "https://example.com/docs"}
            )
            if origin is None:
                request.headers.pop("Origin", None)
            response = await browser.send(request)
            assert response.status_code == 403
        assert lab.observer.execute(
            "SELECT count(*) FROM identity.users WHERE provider='anonymous'"
        ).fetchone() == (0,)

    lab.run(enabled, **public_options())

    async def disabled(apps, browser):
        response = await browser.post(
            "/api/v1/public/links", headers=headers(lab), json={"url": "https://example.com/docs"}
        )
        assert response.status_code == 404

    lab.run(disabled)


def test_public_ip_limit_and_global_daily_budget_are_enforced(session_lab):
    lab = session_lab

    async def daily(apps, browser):
        key = uuid4()
        body = {"url": "https://example.com/docs"}
        assert (
            await browser.post("/api/v1/public/links", headers=headers(lab, key), json=body)
        ).status_code == 201
        exhausted = await browser.post("/api/v1/public/links", headers=headers(lab), json=body)
        assert exhausted.status_code == 429 and exhausted.json()["code"] == "daily_quota_exceeded"
        assert (
            await browser.post("/api/v1/public/links", headers=headers(lab, key), json=body)
        ).status_code == 201

    lab.run(daily, **public_options(public_daily_creation_limit=1))


def test_public_ip_limit_counts_invalid_attempts_before_creating_database_state(session_lab):
    lab = session_lab

    async def run(apps, browser):
        h = {**headers(lab), "Content-Type": "application/json"}
        malformed = await browser.post("/api/v1/public/links", headers=h, content="{")
        assert malformed.status_code == 400
        blocked = await browser.post(
            "/api/v1/public/links", headers=headers(lab), json={"url": "https://example.com/docs"}
        )
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) > 0
        assert lab.observer.execute(
            "SELECT count(*) FROM identity.users WHERE provider='anonymous'"
        ).fetchone() == (0,)

    lab.run(run, **public_options(public_creation_ip_rate_per_minute=1))


def test_concurrent_public_requests_share_one_owner_and_atomic_daily_budget(session_lab):
    lab = session_lab

    async def run(apps, browser):
        responses = await asyncio.gather(
            *[
                browser.post(
                    "/api/v1/public/links",
                    headers=headers(lab),
                    json={"url": "https://example.com/docs"},
                )
                for _ in range(2)
            ]
        )
        assert sorted(r.status_code for r in responses) == [201, 429]
        assert lab.observer.execute(
            "SELECT count(*) FROM identity.users WHERE provider='anonymous'"
        ).fetchone() == (1,)
        assert lab.observer.execute("SELECT count(*) FROM links.links").fetchone() == (1,)

    lab.run(run, **public_options(public_daily_creation_limit=1))


@pytest.mark.parametrize(("role", "status"), [("admin", "active"), ("user", "suspended")])
def test_public_requests_never_reset_an_existing_anonymous_owner(session_lab, role, status):
    lab = session_lab
    lab.observer.execute(
        "INSERT INTO identity.users (provider,provider_user_id,role,status) "
        "VALUES ('anonymous',1,%s,%s)",
        (role, status),
    )

    async def run(apps, browser):
        result = await browser.post(
            "/api/v1/public/links", headers=headers(lab), json={"url": "https://example.com/docs"}
        )
        assert result.status_code == 503
        assert lab.observer.execute(
            "SELECT role,status FROM identity.users WHERE provider='anonymous'"
        ).fetchone() == (role, status)
        assert lab.observer.execute("SELECT count(*) FROM links.links").fetchone() == (0,)

    lab.run(run, **public_options())


def test_signed_in_user_cannot_manage_a_public_link(session_lab):
    lab = session_lab

    async def run(apps, browser):
        result = await browser.post(
            "/api/v1/public/links", headers=headers(lab), json={"url": "https://example.com/docs"}
        )
        assert result.status_code == 201
        link_id = lab.observer.execute(
            "SELECT id FROM links.links WHERE code=%s", (result.json()["code"],)
        ).fetchone()[0]
        session = await lab.signin(browser, user_id=202)
        for method in ["GET", "PATCH", "DELETE"]:
            response = await browser.request(
                method,
                f"/api/v1/links/{link_id}",
                headers={**lab.headers(session), "If-Match": '"1"'},
                json={"state": "disabled"},
            )
            assert response.status_code == 404
        assert (await browser.get("/api/v1/links")).json()["items"] == []

    lab.run(run, **public_options())


def test_global_attempt_limit_bounds_invalid_requests_and_redis_failure_is_closed(session_lab):
    lab = session_lab

    async def global_limit(apps, browser):
        h = {**headers(lab), "Content-Type": "application/json"}
        assert (
            await browser.post("/api/v1/public/links", headers=h, content="{")
        ).status_code == 400
        assert (
            await browser.post("/api/v1/public/links", headers=headers(lab), json={})
        ).status_code == 429

    lab.run(global_limit, **public_options(public_creation_rate_per_minute=1))

    async def outage(apps, browser):
        name = lab.redis["limits"]["name"]
        assert name.startswith("urlshort-test-redis-")
        subprocess.run(["docker", "pause", name], check=True, capture_output=True)
        try:
            result = await browser.post(
                "/api/v1/public/links",
                headers=headers(lab),
                json={"url": "https://example.com/docs"},
            )
            assert result.status_code == 503
            assert lab.observer.execute("SELECT count(*) FROM links.links").fetchone() == (0,)
        finally:
            subprocess.run(["docker", "unpause", name], check=True, capture_output=True)

    lab.run(outage, **public_options())


@pytest.mark.parametrize(
    "kind", ["missing", "duplicate", "v1", "invalid", "compact", "braced", "urn"]
)
def test_public_idempotency_keys_are_single_canonical_uuid4_before_owner_creation(
    session_lab, kind
):
    from uuid import UUID

    lab = session_lab

    async def run(apps, browser):
        value = str(uuid4())
        keys = {
            "missing": [],
            "duplicate": [value, value],
            "v1": [str(UUID("12345678-1234-1234-9234-123456789abc"))],
            "invalid": ["bad"],
            "compact": [value.replace("-", "")],
            "braced": ["{" + value + "}"],
            "urn": ["urn:uuid:" + value],
        }[kind]
        h = [("Origin", lab.settings.app_origin)] + [("Idempotency-Key", key) for key in keys]
        response = await browser.post(
            "/api/v1/public/links", headers=h, json={"url": "https://example.com/docs"}
        )
        assert response.status_code == 400
        assert lab.observer.execute(
            "SELECT count(*) FROM identity.users WHERE provider='anonymous'"
        ).fetchone() == (0,)
        assert lab.observer.execute("SELECT count(*) FROM links.links").fetchone() == (0,)

    lab.run(run, **public_options())


def test_invalid_public_destinations_are_safe_replayable_and_do_not_consume_daily_quota(
    session_lab,
):
    lab = session_lab

    async def run(apps, browser):
        key = uuid4()
        body = {"url": "ftp://example.com/rejected-destination"}
        first = await browser.post("/api/v1/public/links", headers=headers(lab, key), json=body)
        repeated = await browser.post("/api/v1/public/links", headers=headers(lab, key), json=body)
        assert first.status_code == repeated.status_code == 422
        assert first.json() == repeated.json() and repeated.headers["idempotent-replayed"] == "true"
        assert body["url"] not in first.text
        assert first.json()["errors"][0]["field"] == "url"
        assert lab.observer.execute("SELECT count(*) FROM links.creation_quotas").fetchone() == (0,)

    lab.run(run, **public_options())


def test_eight_concurrent_public_creations_do_not_exceed_lock_budget(session_lab):
    lab = session_lab

    async def run(apps, browser):
        results = await asyncio.gather(
            *[
                browser.post(
                    "/api/v1/public/links",
                    headers=headers(lab),
                    json={"url": "https://example.com/docs"},
                )
                for _ in range(8)
            ]
        )
        assert [response.status_code for response in results] == [201] * 8
        assert lab.observer.execute("SELECT count(*) FROM links.links").fetchone() == (8,)
        assert lab.observer.execute(
            "SELECT created_count FROM links.creation_quotas"
        ).fetchone() == (8,)

    lab.run(
        run,
        **public_options(
            public_creation_ip_rate_per_minute=100, public_creation_rate_per_minute=100
        ),
    )


def test_same_retry_key_does_not_cross_public_and_private_owners(session_lab):
    lab = session_lab

    async def run(apps, browser):
        key = uuid4()
        session = await lab.signin(browser, user_id=202)
        body = {"url": "https://example.com/docs"}
        public = await browser.post("/api/v1/public/links", headers=headers(lab, key), json=body)
        private = await browser.post(
            "/api/v1/links",
            headers={**lab.headers(session), "Idempotency-Key": str(key)},
            json=body,
        )
        assert public.status_code == private.status_code == 201
        assert public.json()["code"] != private.json()["code"]
        assert (
            "idempotent-replayed" not in public.headers
            and "idempotent-replayed" not in private.headers
        )
        assert lab.observer.execute("SELECT count(*) FROM links.creation_requests").fetchone() == (
            2,
        )

    lab.run(run, **public_options())
