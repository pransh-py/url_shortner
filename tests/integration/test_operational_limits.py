"""Actual Redis counters, database fallback and private metrics contracts."""

import subprocess
from datetime import UTC, datetime
from uuid import uuid7

import httpx
import pytest
import redis

pytestmark = pytest.mark.integration


@pytest.fixture
def stable_minute(monkeypatch):
    from url_shortener.api import auth_routes, redirect

    fixed = datetime.now(UTC).replace(second=10, microsecond=0)

    class Clock:
        @staticmethod
        def now(zone):
            return fixed

    monkeypatch.setattr(redirect, "datetime", Clock)
    monkeypatch.setattr(auth_routes, "datetime", Clock)


def test_shared_ip_limit_has_no_raw_addresses_and_429_publishes_nothing(api_lab, stable_minute):
    async def scenario(apps, client):
        created = await client.post(
            "/api/v1/links",
            json={"url": "https://example.com/docs"},
            headers={"Idempotency-Key": str(uuid7())},
        )
        link = created.json()
        events = []

        class Publisher:
            def offer(self, link_id):
                events.append(link_id)

            def snapshot(self):
                return {"publisher_alive": 1}

        apps.redirect.state.publisher = Publisher()
        address = "198.51.100.200"

        async def get(ip=address, method="GET"):
            return await client.send(
                httpx.Request(method, link["short_url"], headers={"X-Forwarded-For": ip})
            )

        assert (await get()).status_code == 302
        assert (await get()).status_code == 302
        limited = await get()
        assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
        assert len(events) == 2
        assert (await get("198.51.100.201")).status_code == 302
        assert (await get("198.51.100.202", "HEAD")).status_code == 302
        assert len(events) == 3
        with redis.Redis(host="127.0.0.1", port=api_lab.redis["limits"]["port"]) as store:
            keys = list(store.scan_iter("rl:v1:ip-redirect:*"))
            assert len(keys) == 3
            assert all(
                address.encode() not in key and len(key.split(b":")[-2]) == 32 for key in keys
            )
            assert all(0 < store.pttl(key) <= 65000 for key in keys)
        apps.redirect.state.publisher = None
        metrics = await client.send(
            httpx.Request("GET", api_lab.settings.short_origin + "/metrics")
        )
        assert metrics.status_code == 200
        assert link["id"] not in metrics.text and link["code"] not in metrics.text
        assert "/{code}" in metrics.text and 'status_class="4xx"' in metrics.text
        await api_lab.idle(apps)

    api_lab.run(scenario, redirect_changes={"redirect_rate_per_minute": 2})


def test_limits_failure_fails_creation_closed_but_redirects_open(api_lab):
    async def scenario(apps, client):
        created = await client.post(
            "/api/v1/links",
            json={"url": "https://example.com/docs"},
            headers={"Idempotency-Key": str(uuid7())},
        )
        link = created.json()
        assert (await client.send(httpx.Request("GET", link["short_url"]))).status_code == 302
        name = api_lab.redis["limits"]["name"]
        subprocess.run(["docker", "pause", name], check=True, capture_output=True)
        try:
            for _ in range(7):
                assert (
                    await client.send(httpx.Request("GET", link["short_url"]))
                ).status_code == 302
            failed = await client.post(
                "/api/v1/links",
                json={"url": "https://example.com/other"},
                headers={"Idempotency-Key": str(uuid7())},
            )
            assert failed.status_code == 503
            assert apps.redirect.state.metrics["redirect_limit_fail_open"] == 7
            assert apps.redirect.state.cache_guard.failures == 0
            assert apps.redirect.state.metrics["limits_breaker_skips"] > 0
        finally:
            subprocess.run(["docker", "unpause", name], check=True, capture_output=True)
        assert api_lab.observer.execute("SELECT count(*) FROM links.links").fetchone() == (1,)
        await api_lab.idle(apps)

    api_lab.run(scenario)


def test_oauth_start_ip_and_global_limits_are_independent(session_lab, stable_minute):
    async def scenario(apps, _client):
        from tests.support import service_apps

        async with service_apps.client(apps) as client:
            for _ in range(2):
                assert (
                    await client.get(
                        "/api/v1/auth/github/start", headers={"X-Forwarded-For": "192.0.2.10"}
                    )
                ).status_code == 302
            assert (
                await client.get(
                    "/api/v1/auth/github/start", headers={"X-Forwarded-For": "192.0.2.10"}
                )
            ).status_code == 429
            assert (
                await client.get(
                    "/api/v1/auth/github/start", headers={"X-Forwarded-For": "192.0.2.11"}
                )
            ).status_code == 302
            assert (
                await client.get(
                    "/api/v1/auth/github/start", headers={"X-Forwarded-For": "192.0.2.12"}
                )
            ).status_code == 429

    session_lab.run(scenario, sign_in_ip_rate_per_minute=2, sign_in_rate_per_minute=3)
